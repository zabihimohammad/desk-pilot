import io

import pytest

from my_ai_agent.app.bootstrap import build_services
from my_ai_agent.core.agent import AgentEngine
from my_ai_agent.core.models.base import ModelRequest, ModelResponse
from my_ai_agent.core.routing.router import Candidate, ProviderRouter
from my_ai_agent.infrastructure.providers import http_providers as http


class Scripted:
    def __init__(self, calls=()):
        self.calls, self.seen = list(calls), []

    def generate(self, request):
        self.seen.append([dict(m) for m in request.messages])
        calls, self.calls = self.calls, []
        return ModelResponse(content="" if calls else "done", provider="x", model="m", tool_calls=calls)


def call(i):
    return {"id": f"c{i}", "name": "list_files", "arguments": "{}"}


@pytest.fixture
def engine(tmp_path):
    services = build_services(tmp_path)
    return AgentEngine(services.tools, services.tool_execution, workspace_root=tmp_path)


USER = [{"role": "user", "content": "list files"}]


@pytest.mark.parametrize("base", [None, "CUSTOM RULES"])
def test_resume_does_not_repeat_the_system_prompt(engine, base):
    messages = ([{"role": "system", "content": base}] if base else []) + USER
    saved = []
    engine.run(Scripted([call(1)]), "m", messages, checkpoint_handler=saved.append)
    first = saved[-1]["messages"][0]["content"]
    for _ in range(2):
        again = []
        engine.run(Scripted([call(2)]), "m", saved[-1]["messages"], checkpoint_handler=again.append)
        saved = again
        assert saved[-1]["messages"][0]["content"] == first


def test_resume_repairs_a_checkpoint_saved_by_an_older_version(engine):
    old = [{"role": "system", "content": AgentEngine.SYSTEM_GUIDANCE + "\n\nstale"}] + USER
    provider = Scripted()
    engine.run(provider, "m", old)
    assert provider.seen[0][0]["content"].count(AgentEngine.SYSTEM_GUIDANCE[:60]) <= 1
    assert "stale" not in provider.seen[0][0]["content"]


def test_interrupted_batch_leaves_a_resumable_checkpoint(engine, monkeypatch):
    real, count = engine.execution.request, []

    def crash_on_second(name, arguments):
        count.append(1)
        if len(count) == 2:
            raise KeyboardInterrupt  # stands in for the process dying mid-tool
        return real(name, arguments)

    monkeypatch.setattr(engine.execution, "request", crash_on_second)
    saved = []
    with pytest.raises(KeyboardInterrupt):
        engine.run(Scripted([call(1), call(2), call(3)]), "m", USER, checkpoint_handler=saved.append)
    results = {m["tool_call_id"]: m["content"] for m in saved[-1]["messages"] if m["role"] == "tool"}
    assert "[INTERRUPTED" not in results["c1"]
    assert results["c2"].startswith("[INTERRUPTED: outcome unknown]")
    assert results["c3"].startswith("[INTERRUPTED: not executed]")


class Failing:
    def generate(self, request):
        error = RuntimeError("rate limited")
        error.status_code = 429
        raise error


def test_planner_failure_falls_back_to_the_main_router(engine):
    result = engine.run(
        None, "m", USER, router=ProviderRouter([Candidate("groq", Scripted(), "m")]),
        planner_router=ProviderRouter([Candidate("gemini", Failing(), "m")], auto_failover=False))
    assert result.content == "done"
    assert any(step.kind == "planner_failed" for step in result.steps)


def stream(monkeypatch, body):
    class Response(io.BytesIO):
        headers = {"Content-Type": "text/event-stream"}

    monkeypatch.setattr(http.urllib.request, "urlopen", lambda *a, **k: Response(body))
    return http.GroqProvider(api_key="k").generate_stream(ModelRequest(model="m", messages=[]))


DELTA = b'data: {"choices":[{"delta":{"content":"half"}}]}\n'


@pytest.mark.parametrize("tail", [b"", b'data: {"error":{"message":"boom"}}\ndata: [DONE]\n'])
def test_incomplete_stream_is_an_error(monkeypatch, tail):
    with pytest.raises(http.ProviderRequestError):
        stream(monkeypatch, DELTA + tail)


@pytest.mark.parametrize("tail", [b"data: [DONE]\n", b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n'])
def test_completed_stream_is_accepted(monkeypatch, tail):
    assert stream(monkeypatch, DELTA + tail).content == "half"
