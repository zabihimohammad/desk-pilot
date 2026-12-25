"""Local Ollama provider using its stable JSON HTTP API."""
from __future__ import annotations

import json
import re
import socket
import threading
import time
import urllib.error
import urllib.request
from typing import Any

from my_ai_agent.core.models.base import ModelCapabilities, ModelRequest, ModelResponse


class OllamaProviderError(RuntimeError):
    """A local Ollama service or model error.

    ``kind`` is one of: unreachable, timeout, model_not_found, server, bad_response,
    tools_unsupported. The routing layer uses it to decide whether a failover is justified.
    """

    def __init__(self, message: str, *, kind: str = "server", status_code: int | None = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.status_code = status_code


def _parse_arguments(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            return {}
    return {}


class OllamaProvider:
    name = "ollama"
    DEFAULT_BASE_URL = "http://127.0.0.1:11434"
    DEFAULT_MODEL = "qwen3-local"
    CAPABILITY_TTL = 300.0
    DEFAULT_NUM_CTX = 16384

    def __init__(self, base_url: str = DEFAULT_BASE_URL, timeout: float = 240.0, *, num_ctx: int = DEFAULT_NUM_CTX) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.num_ctx = max(4096, int(num_ctx))
        self._capability_cache: dict[str, tuple[float, frozenset[str]]] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ capabilities
    def model_capabilities(self, model: str) -> frozenset[str]:
        """Capabilities reported by ``/api/show`` (e.g. completion, tools, vision).

        Returns an empty set when Ollama is down, too old to report capabilities, or the model
        is unknown; the lookup is cached so it never slows down a request.
        """
        now = time.monotonic()
        with self._lock:
            cached = self._capability_cache.get(model)
            if cached and now - cached[0] < self.CAPABILITY_TTL:
                return cached[1]
        try:
            data = self._request("/api/show", payload={"model": model}, timeout=5.0)
            raw = data.get("capabilities", [])
            capabilities = frozenset(str(item).casefold() for item in raw) if isinstance(raw, list) else frozenset()
        except OllamaProviderError:
            return frozenset()  # do not cache failures
        with self._lock:
            self._capability_cache[model] = (now, capabilities)
        return capabilities

    def supports_tools(self, model: str) -> bool:
        return "tools" in self.model_capabilities(model)

    def capabilities(self, model: str) -> ModelCapabilities:
        caps = self.model_capabilities(model)
        return ModelCapabilities(streaming=False, tool_calling="tools" in caps, vision="vision" in caps)

    def list_models(self) -> list[str]:
        data = self._request("/api/tags", method="GET", timeout=min(self.timeout, 8.0))
        models = data.get("models", [])
        if not isinstance(models, list):
            raise OllamaProviderError("پاسخ Ollama برای فهرست مدل‌ها معتبر نیست.", kind="bad_response")
        return sorted({str(item.get("name") or item.get("model")) for item in models
                       if isinstance(item, dict) and (item.get("name") or item.get("model"))})

    # ------------------------------------------------------------------ chat
    @staticmethod
    def _convert_messages(messages: list[dict[str, Any]], native_tools: bool) -> list[dict[str, Any]]:
        """Neutral (OpenAI-style) history -> Ollama messages.

        With native tool calling, tool calls/results use Ollama's own shape. Without it, they are
        flattened into plain text so the model still sees what the tools returned; silently
        dropping tool results would make a failover answer from incomplete information.
        """
        converted: list[dict[str, Any]] = []
        for message in messages:
            role = str(message.get("role", "user"))
            content = str(message.get("content", "") or "")
            if role in {"system", "user"}:
                converted.append({"role": role, "content": content})
            elif role == "assistant":
                calls = message.get("tool_calls") or []
                if calls and native_tools:
                    converted.append({"role": "assistant", "content": content, "tool_calls": [
                        {"function": {"name": (c.get("function") or {}).get("name", ""),
                                      "arguments": _parse_arguments((c.get("function") or {}).get("arguments"))}}
                        for c in calls]})
                elif calls:
                    described = "\n".join(
                        f"[درخواست ابزار: {(c.get('function') or {}).get('name', '')}"
                        f"({json.dumps(_parse_arguments((c.get('function') or {}).get('arguments')), ensure_ascii=False)[:400]})]"
                        for c in calls)
                    converted.append({"role": "assistant", "content": (content + "\n" + described).strip()})
                else:
                    converted.append({"role": "assistant", "content": content})
            elif role == "tool":
                name = str(message.get("name", "tool"))
                if native_tools:
                    converted.append({"role": "tool", "content": content, "tool_name": name})
                else:
                    converted.append({"role": "user", "content": f"[نتیجهٔ ابزار {name}]\n{content}"})
        return converted

    def generate(self, request: ModelRequest) -> ModelResponse:
        native_tools = bool(request.tools)
        if native_tools and not self.supports_tools(request.model):
            raise OllamaProviderError(
                "فراخوانی ابزارها برای این مدل محلی پشتیبانی نمی‌شود؛ ابزارها را غیرفعال کن یا از Groq/Gemini استفاده کن.",
                kind="tools_unsupported")
        payload: dict[str, Any] = {
            "model": request.model,
            "messages": self._convert_messages(request.messages, native_tools),
            "stream": False,
            "options": {"temperature": request.temperature, "num_ctx": self.num_ctx},
        }
        if native_tools:
            payload["tools"] = request.tools
        data = self._request("/api/chat", payload=payload)
        message = data.get("message", {})
        content = message.get("content", "") if isinstance(message, dict) else ""
        if not isinstance(content, str):
            raise OllamaProviderError("Ollama پاسخ متنی معتبری برنگرداند.", kind="bad_response")
        usage: dict[str, int] = {}
        if isinstance(data.get("prompt_eval_count"), int):
            usage["prompt_tokens"] = data["prompt_eval_count"]
        if isinstance(data.get("eval_count"), int):
            usage["completion_tokens"] = data["eval_count"]
        # Some reasoning-tuned local models include private reasoning in <think> tags.
        # Never surface that internal trace in the chat UI or conversation history.
        content = re.sub(r"<think>.*?</think>", "", content, flags=re.IGNORECASE | re.DOTALL).strip()
        tool_calls: list[dict[str, Any]] = []
        raw_calls = message.get("tool_calls") if isinstance(message, dict) else None
        if native_tools and isinstance(raw_calls, list):
            for index, item in enumerate(raw_calls):
                function = item.get("function") if isinstance(item, dict) else None
                if isinstance(function, dict) and function.get("name"):
                    tool_calls.append({"id": f"ollama-call-{index}", "name": str(function["name"]),
                                       "arguments": _parse_arguments(function.get("arguments"))})
        assistant_message = None
        if tool_calls:
            assistant_message = {"role": "assistant", "content": content, "tool_calls": [
                {"id": call["id"], "type": "function", "function": {
                    "name": call["name"], "arguments": json.dumps(call["arguments"], ensure_ascii=False)}}
                for call in tool_calls]}
        return ModelResponse(content=content, provider=self.name, model=request.model, tool_calls=tool_calls,
                             usage=usage, assistant_message=assistant_message)

    # ------------------------------------------------------------------ transport
    def _request(self, path: str, *, method: str = "POST", payload: dict[str, Any] | None = None,
                 timeout: float | None = None) -> dict[str, Any]:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(self.base_url + path, data=body,
            headers={"Accept": "application/json", "Content-Type": "application/json",
                     "User-Agent": "MyAIAgent/0.25.0"}, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as response:
                result = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read(2000).decode("utf-8", errors="replace")
            try:
                parsed = json.loads(detail)
                detail = str(parsed.get("error", detail))
            except (ValueError, AttributeError):
                pass
            if exc.code == 404:
                raise OllamaProviderError(
                    f"مدل «{payload.get('model', '') if payload else ''}» در Ollama پیدا نشد. نام مدل را بررسی کن.",
                    kind="model_not_found", status_code=404) from None
            raise OllamaProviderError(f"خطای Ollama (HTTP {exc.code}): {detail}",
                                      kind="server" if exc.code >= 500 else "bad_request",
                                      status_code=exc.code) from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", None)
            timed_out = (isinstance(exc, (TimeoutError, socket.timeout))
                         or isinstance(reason, (TimeoutError, socket.timeout)))
            if timed_out:
                raise OllamaProviderError("Ollama در مهلت مقرر پاسخ نداد (Timeout).", kind="timeout") from None
            raise OllamaProviderError("به Ollama وصل نشدم. مطمئن شو برنامه Ollama اجراست و سرویس محلی روی پورت 11434 فعال است. "
                                      f"جزئیات: {reason or type(exc).__name__}", kind="unreachable") from None
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise OllamaProviderError("Ollama پاسخ JSON/UTF-8 معتبری برنگرداند.", kind="bad_response") from None
        if not isinstance(result, dict):
            raise OllamaProviderError("ساختار پاسخ Ollama معتبر نیست.", kind="bad_response")
        if result.get("error"):
            raise OllamaProviderError(str(result["error"]), kind="server")
        return result
