"""Real HTTP round-trips against local mock servers (no internet, no API keys).

The servers imitate the *documented* wire formats of Groq/OpenAI-compatible and Ollama APIs; they
prove our code handles real sockets, status codes, headers and timeouts - not that the live
services behave identically.
"""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from my_ai_agent.core.models.base import ModelRequest
from my_ai_agent.core.routing.cooldown import CooldownTracker
from my_ai_agent.core.routing.errors import FailureKind, classify_error
from my_ai_agent.core.routing.router import Candidate, ProviderRouter, RouterState
from my_ai_agent.infrastructure.providers.http_providers import GroqProvider, ProviderRequestError
from my_ai_agent.infrastructure.providers.ollama_manager import OllamaManager
from my_ai_agent.infrastructure.providers.ollama_provider import OllamaProvider, OllamaProviderError


class Server:
    def __init__(self, handler_fn):
        outer = self
        self.requests: list[tuple[str, str, dict | None]] = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # silence
                pass

            def _handle(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else None
                outer.requests.append((self.command, self.path, body))
                status, headers, payload = handler_fn(self.command, self.path, body)
                raw = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                for k, v in headers.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(raw)

            do_GET = do_POST = _handle

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def servers():
    made = []

    def make(fn):
        server = Server(fn)
        made.append(server)
        return server

    yield make
    for server in made:
        server.close()


def groq_ok(text="from groq"):
    return 200, {"x-ratelimit-remaining-requests": "29", "x-ratelimit-limit-requests": "30"}, {
        "choices": [{"message": {"role": "assistant", "content": text}}],
        "usage": {"prompt_tokens": 11, "completion_tokens": 4, "total_tokens": 15}}


def test_http_429_carries_retry_after_and_rate_limit_headers(servers, monkeypatch):
    server = servers(lambda *a: (429, {"retry-after": "12", "x-ratelimit-remaining-requests": "0"},
                                 {"error": {"message": "slow down", "code": "rate_limit_exceeded"}}))
    monkeypatch.setattr(GroqProvider, "BASE_URL", server.url)
    provider = GroqProvider(api_key="gsk_testtesttesttest1234")
    with pytest.raises(ProviderRequestError) as info:
        provider.generate(ModelRequest(model="m", messages=[{"role": "user", "content": "hi"}]))
    assert info.value.status_code == 429 and info.value.retry_after == 12.0
    assert classify_error(info.value).kind is FailureKind.RATE_LIMIT
    assert provider.last_rate_limit["x-ratelimit-remaining-requests"] == "0"
    assert "gsk_testtest" not in str(info.value)


def test_real_socket_timeout_is_classified_and_triggers_failover(servers, monkeypatch):
    def slow(*a):
        time.sleep(0.6)
        return groq_ok("late")
    slow_server = servers(slow)
    good_server = servers(lambda *a: groq_ok("from backup"))
    monkeypatch.setattr(GroqProvider, "BASE_URL", slow_server.url)
    primary = GroqProvider(api_key="k" * 12, timeout=0.2)
    backup = GroqProvider(api_key="k" * 12, timeout=5)
    # the second provider instance must talk to the healthy server -> patch its URL via subclass
    class Backup(GroqProvider):
        BASE_URL = good_server.url
    backup = Backup(api_key="k" * 12, timeout=5)
    router = ProviderRouter([Candidate("groq", primary, "m"), Candidate("gemini", backup, "m2")],
                            state=RouterState(cooldown=CooldownTracker()))
    routed = router.generate([{"role": "user", "content": "hi"}])
    assert routed.response.content == "from backup"
    assert routed.attempts[0].failure_kind == "timeout"
    assert routed.response.usage["prompt_tokens"] == 11


def test_connection_refused_is_network_error(monkeypatch):
    monkeypatch.setattr(GroqProvider, "BASE_URL", "http://127.0.0.1:9")  # discard port: nothing listens
    with pytest.raises(ProviderRequestError) as info:
        GroqProvider(api_key="k" * 12, timeout=2).generate(ModelRequest(model="m", messages=[]))
    assert classify_error(info.value).kind in {FailureKind.NETWORK, FailureKind.TIMEOUT}


def test_http_5xx_then_success_on_backup(servers, monkeypatch):
    bad = servers(lambda *a: (503, {}, {"error": {"message": "overloaded"}}))
    good = servers(lambda *a: groq_ok("backup answer"))

    class Bad(GroqProvider):
        BASE_URL = bad.url

    class Good(GroqProvider):
        BASE_URL = good.url
    router = ProviderRouter([Candidate("groq", Bad(api_key="k" * 12), "m"), Candidate("gemini", Good(api_key="k" * 12), "m")],
                            state=RouterState())
    assert router.generate([{"role": "user", "content": "x"}]).response.content == "backup answer"


# ---------------------------------------------------------------- Ollama (mock of documented API)
def ollama_handler(models=("llama3.2:latest",), capabilities=("completion", "tools")):
    def handle(method, path, body):
        if path == "/api/tags":
            return 200, {}, {"models": [{"name": m} for m in models]}
        if path == "/api/show":
            if body["model"] not in models:
                return 404, {}, {"error": "model not found"}
            return 200, {}, {"capabilities": list(capabilities)}
        if path == "/api/chat":
            if body.get("tools"):
                return 200, {}, {"message": {"role": "assistant", "content": "", "tool_calls": [
                    {"function": {"name": "list_files", "arguments": {"path": "."}}}]},
                    "prompt_eval_count": 20, "eval_count": 6}
            return 200, {}, {"message": {"role": "assistant", "content": "پاسخ محلی"}, "prompt_eval_count": 9, "eval_count": 3}
        return 404, {}, {"error": "nope"}
    return handle


def test_ollama_detects_running_models_and_tool_capability(servers):
    server = servers(ollama_handler())
    manager = OllamaManager(OllamaProvider(server.url), which=lambda _: None, default_paths=())
    status = manager.status(force=True)
    assert status.running and status.models == ("llama3.2:latest",)
    assert manager.has_model("llama3.2") and manager.has_model("llama3.2:latest")
    assert not manager.has_model("qwen3-local")
    assert manager.tool_support("llama3.2:latest") is True
    assert manager.preflight("llama3.2") is None
    kind, message = manager.preflight("qwen3-local")
    assert kind is FailureKind.MODEL and "ollama pull" in message


def test_ollama_model_without_tool_capability(servers):
    server = servers(ollama_handler(capabilities=("completion",)))
    manager = OllamaManager(OllamaProvider(server.url), which=lambda _: None, default_paths=())
    assert manager.tool_support("llama3.2:latest") is False
    with pytest.raises(OllamaProviderError) as info:
        manager.provider.generate(ModelRequest(model="llama3.2:latest", messages=[], tools=[{"type": "function"}]))
    assert info.value.kind == "tools_unsupported"


def test_ollama_native_tool_call_round_trip(servers):
    server = servers(ollama_handler())
    provider = OllamaProvider(server.url)
    response = provider.generate(ModelRequest(model="llama3.2:latest",
                                              messages=[{"role": "user", "content": "فایل‌ها"}],
                                              tools=[{"type": "function", "function": {"name": "list_files"}}]))
    assert response.tool_calls[0]["name"] == "list_files" and response.tool_calls[0]["arguments"] == {"path": "."}
    assert response.assistant_message["tool_calls"][0]["function"]["name"] == "list_files"
    assert response.usage == {"prompt_tokens": 20, "completion_tokens": 6}


def test_ollama_not_running_is_detected_and_classified():
    manager = OllamaManager(OllamaProvider("http://127.0.0.1:9", timeout=1), which=lambda _: "C:/ollama.exe", default_paths=())
    status = manager.status(force=True)
    assert status.installed and not status.running
    kind, _ = manager.preflight("anything")
    assert kind is FailureKind.UNAVAILABLE


def test_not_installed_vs_installed_detection(tmp_path):
    exe = tmp_path / "ollama.exe"
    exe.write_text("x")
    down = OllamaProvider("http://127.0.0.1:9", timeout=1)
    assert OllamaManager(down, which=lambda _: None, default_paths=(exe,)).status(force=True).installed
    assert not OllamaManager(down, which=lambda _: None, default_paths=(tmp_path / "missing.exe",)).status(force=True).installed


def test_ollama_history_flattening_keeps_tool_results_for_text_only_models():
    messages = [
        {"role": "user", "content": "فایل‌ها را بخوان"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "1", "type": "function", "function": {"name": "list_files", "arguments": "{\"path\": \".\"}"}}]},
        {"role": "tool", "tool_call_id": "1", "name": "list_files", "content": "[FILE] a.txt"},
    ]
    flat = OllamaProvider._convert_messages(messages, native_tools=False)
    joined = "\n".join(m["content"] for m in flat)
    assert "[FILE] a.txt" in joined and "list_files" in joined      # nothing is silently dropped
    assert all(m["role"] in {"user", "assistant", "system"} for m in flat)
    native = OllamaProvider._convert_messages(messages, native_tools=True)
    assert native[2] == {"role": "tool", "content": "[FILE] a.txt", "tool_name": "list_files"}
    assert native[1]["tool_calls"][0]["function"]["arguments"] == {"path": "."}


def test_cloud_to_ollama_and_ollama_to_cloud_with_real_sockets(servers, monkeypatch):
    bad = servers(lambda *a: (500, {}, {"error": {"message": "boom"}}))
    local = servers(ollama_handler(capabilities=("completion",)))

    class BadGroq(GroqProvider):
        BASE_URL = bad.url
    manager = OllamaManager(OllamaProvider(local.url), which=lambda _: None, default_paths=())
    ollama = Candidate("ollama", manager.provider, "llama3.2:latest",
                       supports_tools=lambda: manager.tool_support("llama3.2:latest"),
                       preflight=lambda: manager.preflight("llama3.2:latest"))
    # cloud -> local
    router = ProviderRouter([Candidate("groq", BadGroq(api_key="k" * 12), "m"), ollama], state=RouterState())
    routed = router.generate([{"role": "user", "content": "سلام"}], [{"type": "function", "function": {"name": "t"}}])
    assert routed.response.content == "پاسخ محلی" and routed.tools_disabled
    # local down -> cloud
    dead = OllamaManager(OllamaProvider("http://127.0.0.1:9", timeout=1), which=lambda _: None, default_paths=())
    good = servers(lambda *a: groq_ok("cloud again"))

    class GoodGroq(GroqProvider):
        BASE_URL = good.url
    router2 = ProviderRouter([
        Candidate("ollama", dead.provider, "x", preflight=lambda: dead.preflight("x")),
        Candidate("groq", GoodGroq(api_key="k" * 12), "m")], state=RouterState())
    assert router2.generate([{"role": "user", "content": "hi"}]).response.content == "cloud again"
