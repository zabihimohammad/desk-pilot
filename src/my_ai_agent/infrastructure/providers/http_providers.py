from __future__ import annotations

import http.client
import json
import os
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any

from my_ai_agent.core.models.base import ModelCapabilities, ModelRequest, ModelResponse


class ProviderConfigurationError(RuntimeError):
    pass


class ProviderRequestError(RuntimeError):
    def __init__(self, message: str, *, status_code: int | None = None,
                 error_code: str | None = None, request_id: str | None = None,
                 kind: str | None = None, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        self.request_id = request_id
        self.kind = kind                # "timeout" | "network" | "bad_response" (no HTTP status)
        self.retry_after = retry_after  # seconds, from the Retry-After header when present


_RATE_HEADER_PREFIXES = ("x-ratelimit", "ratelimit", "retry-after")


def _rate_limit_headers(headers: Any) -> dict[str, str]:
    """Keep only rate-limit related response headers (never anything credential-like)."""
    found: dict[str, str] = {}
    try:
        for name, value in headers.items():
            lowered = str(name).casefold()
            if lowered.startswith(_RATE_HEADER_PREFIXES):
                found[lowered] = str(value)[:80]
    except Exception:  # header parsing is informational and must never fail a request
        return {}
    return found


def _retry_after_seconds(headers: Any) -> float | None:
    try:
        value = headers.get("retry-after")
    except AttributeError:
        return None
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


@dataclass(slots=True)
class _JsonHttpProvider:
    api_key: str
    timeout: float = 60.0
    last_rate_limit: dict[str, str] = field(default_factory=dict, repr=False, compare=False)

    def _request(self, url: str, *, method: str = "POST",
                 payload: dict[str, Any] | None = None,
                 headers: dict[str, str] | None = None) -> dict[str, Any]:
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        request_headers = {
            "Accept": "application/json",
            # Cloudflare Error 1010 can reject urllib's default Python-urllib UA.
            # Identify this application honestly; do not impersonate a browser.
            "User-Agent": "MyAIAgent/0.34.1",
            **(headers or {}),
        }
        if body is not None:
            request_headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=body, headers=request_headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read()
                self.last_rate_limit = _rate_limit_headers(response.headers)
                data = json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                raw_error = exc.read(4096).decode("utf-8", errors="replace")
            except Exception:
                raw_error = ""
            safe_error = raw_error.replace(self.api_key, "[REDACTED]")[:1200]
            request_id = (exc.headers.get("x-request-id") or exc.headers.get("request-id")
                          or exc.headers.get("cf-ray"))
            error_code = None
            detail = safe_error
            cloudflare_error = False
            try:
                parsed = json.loads(raw_error)
                if isinstance(parsed, dict):
                    error = parsed.get("error", {})
                    if isinstance(error, dict) and error:
                        detail = str(error.get("message") or safe_error)
                        error_code = error.get("code")
                    else:
                        # Cloudflare error pages use top-level fields, not {"error": ...}.
                        detail = str(parsed.get("detail") or parsed.get("title") or safe_error)
                        error_code = parsed.get("error_code")
                        cloudflare_error = bool(parsed.get("cloudflare_error")) or str(error_code) == "1010"
            except (json.JSONDecodeError, TypeError):
                pass
            if raw_error.lstrip().lower().startswith(("<!doctype html", "<html")):
                if "google" in (exc.url or "").casefold():
                    detail = ("Google returned an HTML 403 page instead of a Gemini API error. "
                              "The request may be blocked by project/API-key restrictions or the network path. "
                              "Check that the key belongs to a project with Gemini API enabled and that the "
                              "key's API restrictions allow Generative Language API.")
                else:
                    detail = "The provider returned an HTML access-denied page instead of a JSON API response."
            if not detail:
                detail = str(exc.reason or "No response body")
            if cloudflare_error:
                detail += ("\nCloudflare Error 1010: درخواست پیش از رسیدن به API مسدود شده است. "
                           "این نسخه User-Agent مشخص MyAIAgent را می‌فرستد؛ درخواست را پشت‌سرهم تکرار نکنید. "
                           "اگر ادامه داشت، Ray ID را به پشتیبانی Groq ارسال کنید.")
            elif str(error_code) in {"NOT_FOUND", "model_not_found", "MODEL_NOT_FOUND"} and "generativelanguage.googleapis.com" in (exc.url or "").casefold():
                detail += ("\nراهنما: مدل Gemini انتخاب‌شده دیگر برای این API قابل استفاده نیست یا به پروژه شما اختصاص ندارد. "
                           "فهرست مدل‌ها را با «بررسی اتصال» تازه‌سازی کن و یک مدل جدید از فهرست انتخاب کن. "
                           "اگر مدل در فهرست هست ولی تولید پاسخ شکست می‌خورد، ممکن است دسترسی پروژه به آن مدل محدود باشد.")
            elif str(error_code) == "model_not_found":
                detail += ("\nراهنما: شناسه مدل انتخاب‌شده در دسترس این کلید نیست یا دیگر وجود ندارد. "
                           "در برنامه روی «بررسی اتصال» بزن تا فهرست مدل‌ها تازه‌سازی شود، "
                           "سپس یکی از مدل‌های متنی موجود را انتخاب کن.")
            elif exc.code == 429 and "generativelanguage.googleapis.com" in (exc.url or "").casefold():
                detail += ("\nراهنما: سهمیه یا محدودیت نرخ Gemini برای پروژه متصل به این API Key تمام شده یا صفر است. "
                           "ساختن کلید جدید در همان پروژه سهمیهٔ تازه ایجاد نمی‌کند. "
                           "مدل دیگری را امتحان کن یا وضعیت سهمیه و Billing همان پروژه را در Google AI Studio/Cloud بررسی کن.")
            elif exc.code == 403:
                detail += ("\nراهنما: سرویس درخواست را از نظر دسترسی رد کرده است؛ "
                           "ممکن است محدودیت مدل در سطح پروژه/سازمان، مجوز endpoint یا محدودیت دسترسی حساب باشد. "
                           "این خطا به‌تنهایی ثابت نمی‌کند API Key اشتباه است.")
            suffix = f" | error_code={error_code}" if error_code else ""
            suffix += f" | request_id={request_id}" if request_id else ""
            self.last_rate_limit = _rate_limit_headers(exc.headers)
            raise ProviderRequestError(
                f"HTTP {exc.code}: {detail}{suffix}",
                status_code=exc.code, error_code=error_code, request_id=request_id,
                retry_after=_retry_after_seconds(exc.headers),
            ) from None
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", None)
            reason_text = str(reason) if reason else type(exc).__name__
            timed_out = (isinstance(exc, (TimeoutError, socket.timeout))
                         or isinstance(reason, (TimeoutError, socket.timeout))
                         or "timed out" in reason_text.casefold())
            raise ProviderRequestError(
                f"Could not reach provider: {reason_text}",
                kind="timeout" if timed_out else "network",
            ) from None
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise ProviderRequestError("Provider returned an invalid JSON response.", kind="bad_response") from None
        if not isinstance(data, dict):
            raise ProviderRequestError("Provider returned an unexpected response format.", kind="bad_response")
        return data

    def _post(self, url: str, payload: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
        return self._request(url, method="POST", payload=payload, headers=headers)


def _has_image_parts(messages: list[dict[str, Any]]) -> bool:
    return any(
        isinstance(m.get("content"), list)
        and any(isinstance(p, dict) and p.get("type") == "image_url" for p in m["content"])
        for m in messages
    )


def _strip_image_parts(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    cleaned: list[dict[str, Any]] = []
    for m in messages:
        content = m.get("content")
        if isinstance(content, list):
            texts = [str(p.get("text", "")) for p in content if isinstance(p, dict) and p.get("type") == "text"]
            cleaned.append({**m, "content": "\n".join(t for t in texts if t).strip() or "[image omitted]"})
        else:
            cleaned.append(m)
    return cleaned


class GroqProvider(_JsonHttpProvider):
    name = "groq"
    # Prefer generally available chat-completion models; never assume a legacy ID exists.
    DEFAULT_MODEL = "openai/gpt-oss-120b"
    CHAT_MODEL_PREFERENCES = (
        "openai/gpt-oss-120b",
        "openai/gpt-oss-20b",
        "qwen/qwen3.8-27b",
    )
    NON_CHAT_MODEL_MARKERS = ("whisper", "prompt-guard", "safeguard", "orpheus")
    BASE_URL = "https://api.groq.com/openai/v1"

    @classmethod
    def from_environment(cls) -> "GroqProvider":
        key = os.getenv("GROQ_API_KEY", "").strip()
        if not key:
            raise ProviderConfigurationError("GROQ_API_KEY is not configured.")
        return cls(api_key=key)

    def capabilities(self, model: str) -> ModelCapabilities:
        return ModelCapabilities(streaming=True, tool_calling=True, context_window=None)

    def list_models(self) -> list[str]:
        data = self._request(
            f"{self.BASE_URL}/models", method="GET",
            headers={"Authorization": f"Bearer {self.api_key}"},
        )
        items = data.get("data", [])
        if not isinstance(items, list):
            raise ProviderRequestError("Groq returned an unexpected models list.")
        return sorted(
            str(item["id"]) for item in items
            if isinstance(item, dict) and item.get("id") and item.get("active", True)
        )

    @classmethod
    def chat_models_from(cls, models: list[str]) -> list[str]:
        """Filter obvious audio/guard models that are not general chat models."""
        return sorted(
            model for model in models
            if not any(marker in model.casefold() for marker in cls.NON_CHAT_MODEL_MARKERS)
        )

    @classmethod
    def preferred_chat_model(cls, models: list[str]) -> str | None:
        available = set(cls.chat_models_from(models))
        for candidate in cls.CHAT_MODEL_PREFERENCES:
            if candidate in available:
                return candidate
        return sorted(available)[0] if available else None

    def list_chat_models(self) -> list[str]:
        return self.chat_models_from(self.list_models())

    def generate(self, request: ModelRequest) -> ModelResponse:
        payload: dict[str, Any] = {
            "model": request.model, "messages": request.messages,
            "temperature": request.temperature,
        }
        if request.tools:
            payload["tools"] = request.tools
            payload["tool_choice"] = "auto"
        try:
            data = self._post(
                f"{self.BASE_URL}/chat/completions", payload,
                self._auth_headers(),
            )
        except ProviderRequestError as exc:
            if exc.status_code == 400 and _has_image_parts(request.messages):
                payload = {**payload, "messages": _strip_image_parts(request.messages)}
                data = self._post(f"{self.BASE_URL}/chat/completions", payload, self._auth_headers())
            else:
                raise
        try:
            message = data["choices"][0]["message"]
            content = message.get("content") or ""
        except (KeyError, IndexError, TypeError):
            raise ProviderRequestError("Groq response did not contain a valid assistant message.") from None
        tool_calls: list[dict[str, Any]] = []
        for item in message.get("tool_calls") or []:
            function = item.get("function") or {}
            tool_calls.append({
                "id": str(item.get("id", "")),
                "name": str(function.get("name", "")),
                "arguments": function.get("arguments", "{}"),
            })
        usage = data.get("usage") or {}
        return ModelResponse(
            content=str(content), provider=self.name, model=request.model,
            tool_calls=tool_calls, assistant_message=dict(message),
            usage={k: int(v) for k, v in usage.items() if k.endswith("tokens") and isinstance(v, (int, float))},
        )

    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}

    def generate_stream(self, request: ModelRequest, on_chunk=None) -> ModelResponse:
        """Stream OpenAI-compatible SSE chat completions, emitting text chunks live via on_chunk."""
        payload: dict[str, Any] = {
            "model": request.model, "messages": request.messages,
            "temperature": request.temperature, "stream": True,
        }
        if request.tools:
            payload["tools"] = request.tools
            payload["tool_choice"] = "auto"
        body = json.dumps(payload).encode("utf-8")
        headers = {
            "Accept": "text/event-stream, application/json",
            "Content-Type": "application/json",
            "User-Agent": "MyAIAgent/0.34.1",
            **self._auth_headers(),
        }
        req = urllib.request.Request(f"{self.BASE_URL}/chat/completions", data=body, headers=headers, method="POST")
        content_parts: list[str] = []
        tool_buffers: dict[int, dict[str, str]] = {}
        usage: dict[str, int] = {}
        completed = False
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as response:
                self.last_rate_limit = _rate_limit_headers(response.headers)
                ctype = str(response.headers.get("Content-Type", "")).lower()
                if "application/json" in ctype:
                    data = json.loads(response.read().decode("utf-8"))
                    message = data["choices"][0]["message"]
                    text = str(message.get("content") or "")
                    if text and on_chunk:
                        on_chunk(text)
                    calls = [
                        {"id": str(i.get("id", "")), "name": str((i.get("function") or {}).get("name", "")),
                         "arguments": (i.get("function") or {}).get("arguments", "{}")}
                        for i in (message.get("tool_calls") or [])
                    ]
                    return ModelResponse(content=text, provider=self.name, model=request.model,
                                         tool_calls=calls, assistant_message=dict(message))
                for raw_line in response:
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line or not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        completed = True
                        break
                    try:
                        event = json.loads(data_str)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(event.get("usage"), dict):
                        for k, v in event["usage"].items():
                            if k.endswith("tokens") and isinstance(v, (int, float)):
                                usage[k] = int(v)
                    if event.get("error"):
                        raise ProviderRequestError("Provider reported an error during streaming.", kind="server")
                    choices = event.get("choices") or []
                    if not choices:
                        continue
                    if choices[0].get("finish_reason"):
                        completed = True
                    delta = choices[0].get("delta") or {}
                    piece = delta.get("content")
                    if piece:
                        content_parts.append(str(piece))
                        if on_chunk is not None:
                            try:
                                on_chunk(str(piece))
                            except Exception:
                                pass
                    for tc in delta.get("tool_calls") or []:
                        idx = int(tc.get("index", 0))
                        buf = tool_buffers.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                        if tc.get("id"):
                            buf["id"] = str(tc["id"])
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            buf["name"] += str(fn["name"])
                        if fn.get("arguments"):
                            buf["arguments"] += str(fn["arguments"])
        except urllib.error.HTTPError as exc:
            raise ProviderRequestError(f"HTTP {exc.code}: {exc.reason}", status_code=exc.code,
                                       retry_after=_retry_after_seconds(exc.headers)) from None
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", None)
            timed_out = isinstance(exc, (TimeoutError, socket.timeout)) or isinstance(reason, (TimeoutError, socket.timeout))
            raise ProviderRequestError(f"Could not reach provider: {reason or type(exc).__name__}",
                                       kind="timeout" if timed_out else "network") from None

        if not completed:
            raise ProviderRequestError("The stream ended before the reply was complete.", kind="network")
        full_text = "".join(content_parts)
        tool_calls = [tool_buffers[idx] for idx in sorted(tool_buffers)]
        assistant_msg: dict[str, Any] = {"role": "assistant", "content": full_text}
        if tool_calls:
            assistant_msg["tool_calls"] = [
                {"id": c["id"] or f"call-{i}", "type": "function",
                 "function": {"name": c["name"], "arguments": c["arguments"] or "{}"}}
                for i, c in enumerate(tool_calls)
            ]
        return ModelResponse(content=full_text, provider=self.name, model=request.model,
                             tool_calls=tool_calls, assistant_message=assistant_msg, usage=usage)


class VaayaProvider(GroqProvider):
    """OpenAI-compatible Vaaya AI LLM gateway (https://vaaya.ai/api/llm/v1)."""

    name = "vaaya"
    DEFAULT_MODEL = "vaaya/free"
    CHAT_MODEL_PREFERENCES = ("vaaya/free",)
    NON_CHAT_MODEL_MARKERS = ("whisper", "embedding", "tts", "transcribe", "moderation")
    BASE_URL = "https://vaaya.ai/api/llm/v1"

    @classmethod
    def from_environment(cls) -> "VaayaProvider":
        key = os.getenv("VAAYA_API_KEY", "").strip()
        if not key:
            raise ProviderConfigurationError("VAAYA_API_KEY is not configured.")
        return cls(api_key=key)


class CerebrasProvider(GroqProvider):
    """Cerebras Cloud OpenAI-compatible inference API (https://api.cerebras.ai/v1)."""

    name = "cerebras"
    DEFAULT_MODEL = "llama-3.3-70b"
    CHAT_MODEL_PREFERENCES = ("llama-3.3-70b", "llama3.1-8b", "qwen-3-32b")
    NON_CHAT_MODEL_MARKERS = ("whisper", "embedding", "tts", "transcribe", "moderation")
    BASE_URL = "https://api.cerebras.ai/v1"

    @classmethod
    def from_environment(cls) -> "CerebrasProvider":
        key = os.getenv("CEREBRAS_API_KEY", "").strip()
        if not key:
            raise ProviderConfigurationError("CEREBRAS_API_KEY is not configured.")
        return cls(api_key=key)


class NvidiaProvider(GroqProvider):
    """NVIDIA NIM OpenAI-compatible API (https://integrate.api.nvidia.com/v1)."""

    name = "nvidia"
    DEFAULT_MODEL = "meta/llama-3.3-70b-instruct"
    CHAT_MODEL_PREFERENCES = (
        "meta/llama-3.3-70b-instruct",
        "qwen/qwen2.5-coder-32b-instruct",
        "deepseek-ai/deepseek-r1",
        "meta/llama-3.1-8b-instruct",
    )
    NON_CHAT_MODEL_MARKERS = ("whisper", "embedding", "embed", "rerank", "tts", "moderation", "guard", "clip", "cosmos")
    BASE_URL = "https://integrate.api.nvidia.com/v1"

    @classmethod
    def from_environment(cls) -> "NvidiaProvider":
        key = os.getenv("NVIDIA_API_KEY", "").strip()
        if not key:
            raise ProviderConfigurationError("NVIDIA_API_KEY is not configured.")
        return cls(api_key=key)


class MistralProvider(GroqProvider):
    """Mistral AI La Plateforme OpenAI-compatible API (https://api.mistral.ai/v1)."""

    name = "mistral"
    DEFAULT_MODEL = "mistral-small-latest"
    CHAT_MODEL_PREFERENCES = ("mistral-small-latest", "codestral-latest", "open-mistral-nemo")
    NON_CHAT_MODEL_MARKERS = ("embed", "moderation", "ocr")
    BASE_URL = "https://api.mistral.ai/v1"

    @classmethod
    def from_environment(cls) -> "MistralProvider":
        key = os.getenv("MISTRAL_API_KEY", "").strip()
        if not key:
            raise ProviderConfigurationError("MISTRAL_API_KEY is not configured.")
        return cls(api_key=key)


@dataclass(slots=True)
class FreeLLMPoolProvider(GroqProvider):
    """Local FreeLLMPool OpenAI-compatible proxy (default http://127.0.0.1:4010/v1)."""

    api_key: str = "local"
    base_url: str = "http://127.0.0.1:4010/v1"
    name = "freellmpool"
    DEFAULT_MODEL = "auto"
    CHAT_MODEL_PREFERENCES = ("auto", "agent", "fast", "fair", "kilo/kilo-auto/free")
    NON_CHAT_MODEL_MARKERS = ("whisper", "embedding", "tts", "transcribe", "moderation")

    def __post_init__(self) -> None:
        env_url = os.getenv("FREELLMPOOL_BASE_URL", "").strip()
        if env_url and self.base_url == "http://127.0.0.1:4010/v1":
            self.base_url = env_url
        self.base_url = self.base_url.rstrip("/")

    @property
    def BASE_URL(self) -> str:  # type: ignore[override]
        return self.base_url

    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key or 'local'}"}

    @classmethod
    def from_environment(cls) -> "FreeLLMPoolProvider":
        return cls(
            api_key=os.getenv("FREELLMPOOL_API_KEY", "local").strip() or "local",
            base_url=os.getenv("FREELLMPOOL_BASE_URL", "http://127.0.0.1:4010/v1").strip(),
        )


@dataclass(slots=True)
class PollinationsProvider(GroqProvider):
    """Pollinations AI keyless OpenAI-compatible endpoint (https://text.pollinations.ai/openai)."""

    api_key: str = ""
    name = "pollinations"
    DEFAULT_MODEL = "openai"
    CHAT_MODEL_PREFERENCES = ("openai", "openai-fast")
    NON_CHAT_MODEL_MARKERS = ("whisper", "embedding", "tts", "transcribe", "moderation", "flux", "image")
    BASE_URL = "https://text.pollinations.ai/openai"

    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"} if self.api_key.strip() else {}

    @classmethod
    def from_environment(cls) -> "PollinationsProvider":
        return cls(api_key=os.getenv("POLLINATIONS_API_KEY", "").strip())


@dataclass(slots=True)
class AiHordeProvider(GroqProvider):
    """AI Horde OpenAI-compatible community cluster (https://oai.aihorde.net/v1)."""

    api_key: str = "0000000000"
    name = "aihorde"
    DEFAULT_MODEL = "Qwen/Qwen3.8-Flash-Next"
    CHAT_MODEL_PREFERENCES = ("Qwen/Qwen3.8-Flash-Next", "Qwen/Qwen4-35B-A3B")
    NON_CHAT_MODEL_MARKERS = ("whisper", "embedding", "tts", "transcribe", "moderation")
    BASE_URL = "https://oai.aihorde.net/v1"

    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key.strip() or '0000000000'}"}

    @classmethod
    def from_environment(cls) -> "AiHordeProvider":
        return cls(api_key=os.getenv("AIHORDE_API_KEY", "0000000000").strip() or "0000000000")


class OpenRouterProvider(GroqProvider):
    """OpenRouter OpenAI-compatible gateway (https://openrouter.ai/api/v1)."""

    name = "openrouter"
    DEFAULT_MODEL = "openai/gpt-4o-mini"
    CHAT_MODEL_PREFERENCES = (
        "anthropic/claude-3.5-sonnet",
        "openai/gpt-4o-mini",
        "deepseek/deepseek-chat",
    )
    NON_CHAT_MODEL_MARKERS = ("whisper", "embedding", "tts", "moderation", "image")
    BASE_URL = "https://openrouter.ai/api/v1"

    def _auth_headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "HTTP-Referer": "https://local.my-ai-agent",
            "X-Title": "Desk Pilot",
        }

    def list_models(self) -> list[str]:
        data = self._request(f"{self.BASE_URL}/models", method="GET", headers=self._auth_headers())
        items = data.get("data", [])
        if not isinstance(items, list):
            raise ProviderRequestError("OpenRouter returned an unexpected models list.")
        return sorted(str(item["id"]) for item in items if isinstance(item, dict) and item.get("id"))

    def generate(self, request: ModelRequest) -> ModelResponse:
        payload: dict[str, Any] = {
            "model": request.model, "messages": request.messages, "temperature": request.temperature,
        }
        if request.tools:
            payload["tools"] = request.tools
            payload["tool_choice"] = "auto"
        data = self._post(f"{self.BASE_URL}/chat/completions", payload, self._auth_headers())
        try:
            message = data["choices"][0]["message"]
            content = message.get("content") or ""
        except (KeyError, IndexError, TypeError):
            raise ProviderRequestError("OpenRouter response did not contain a valid assistant message.") from None
        tool_calls = [
            {"id": str(i.get("id", "")), "name": str((i.get("function") or {}).get("name", "")),
             "arguments": (i.get("function") or {}).get("arguments", "{}")}
            for i in (message.get("tool_calls") or [])
        ]
        usage = data.get("usage") or {}
        return ModelResponse(
            content=str(content), provider=self.name, model=request.model,
            tool_calls=tool_calls, assistant_message=dict(message),
            usage={k: int(v) for k, v in usage.items() if k.endswith("tokens") and isinstance(v, (int, float))},
        )

    @classmethod
    def from_environment(cls) -> "OpenRouterProvider":
        key = os.getenv("OPENROUTER_API_KEY", "").strip()
        if not key:
            raise ProviderConfigurationError("OPENROUTER_API_KEY is not configured.")
        return cls(api_key=key)


@dataclass(slots=True)
class CustomOpenAIProvider(GroqProvider):
    """Any OpenAI-compatible HTTP endpoint (custom gateway, LM Studio, vLLM, LiteLLM, etc.)."""

    base_url: str = "http://127.0.0.1:8000/v1"
    name = "custom"
    DEFAULT_MODEL = "gpt-4o-mini"
    CHAT_MODEL_PREFERENCES = ("gpt-4o-mini",)
    NON_CHAT_MODEL_MARKERS = ("whisper", "embedding", "tts")

    def __post_init__(self) -> None:
        cleaned = str(self.base_url or "").strip().rstrip("/")
        if not cleaned.startswith(("http://", "https://")):
            raise ProviderConfigurationError("Custom OpenAI endpoint URL must start with http:// or https://.")
        self.base_url = cleaned

    @property
    def BASE_URL(self) -> str:  # type: ignore[override]
        return self.base_url

    def list_models(self) -> list[str]:
        data = self._request(f"{self.base_url}/models", method="GET", headers=self._auth_headers())
        items = data.get("data", [])
        if not isinstance(items, list):
            raise ProviderRequestError("Custom endpoint returned an unexpected models list.")
        return sorted(str(item["id"]) for item in items if isinstance(item, dict) and item.get("id"))

    def generate(self, request: ModelRequest) -> ModelResponse:
        payload: dict[str, Any] = {
            "model": request.model, "messages": request.messages, "temperature": request.temperature,
        }
        if request.tools:
            payload["tools"] = request.tools
            payload["tool_choice"] = "auto"
        try:
            data = self._post(f"{self.base_url}/chat/completions", payload, self._auth_headers())
        except ProviderRequestError as exc:
            if exc.status_code == 400 and _has_image_parts(request.messages):
                payload = {**payload, "messages": _strip_image_parts(request.messages)}
                data = self._post(f"{self.base_url}/chat/completions", payload, self._auth_headers())
            else:
                raise
        try:
            message = data["choices"][0]["message"]
            content = message.get("content") or ""
        except (KeyError, IndexError, TypeError):
            raise ProviderRequestError("Custom endpoint response did not contain a valid assistant message.") from None
        tool_calls = [
            {"id": str(i.get("id", "")), "name": str((i.get("function") or {}).get("name", "")),
             "arguments": (i.get("function") or {}).get("arguments", "{}")}
            for i in (message.get("tool_calls") or [])
        ]
        usage = data.get("usage") or {}
        return ModelResponse(
            content=str(content), provider=self.name, model=request.model,
            tool_calls=tool_calls, assistant_message=dict(message),
            usage={k: int(v) for k, v in usage.items() if k.endswith("tokens") and isinstance(v, (int, float))},
        )

    @classmethod
    def from_environment(cls) -> "CustomOpenAIProvider":
        url = os.getenv("CUSTOM_OPENAI_BASE_URL", "").strip()
        if not url:
            raise ProviderConfigurationError("CUSTOM_OPENAI_BASE_URL is not configured.")
        return cls(api_key=os.getenv("CUSTOM_OPENAI_API_KEY", "").strip(), base_url=url)


class GeminiProvider(_JsonHttpProvider):
    name = "gemini"
    # Gemini 2.x models are retired or access-restricted. Prefer
    # current general-purpose text/chat models, while still discovering the
    # exact set enabled for the user's API key at runtime.
    DEFAULT_MODEL = "gemini-3.5-flash-lite"
    MODEL_PREFERENCES = (
        "gemini-3.5-flash-lite",
        "gemini-3-flash-preview",
        "gemini-4-hydrogen",
        "gemini-3.8-flash",
        "gemini-3.6-flash",
        "gemini-flash-lite-latest",
        "gemini-4-carbon",
        "gemini-4-neon",
        "gemini-3.1-flash-lite",
    )
    ROTATION_MODELS = (
        "gemini-4-hydrogen",
        "gemini-3-flash-preview",
        "gemini-3.8-flash",
        "gemini-3.6-flash",
        "gemini-3.5-flash-lite",
        "gemini-flash-lite-latest",
    )
    DEPRECATED_MODEL_IDS = {"gemini-3.5-flash", "gemini-3.7-flash", "gemini-4-argon"}
    NON_CHAT_MODEL_MARKERS = (
        "-image", "-audio", "-live", "-embedding", "-tts", "-transcribe",
        "-robotics", "-computer-use",
    )

    @classmethod
    def chat_models_from(cls, models: list[str]) -> list[str]:
        """Keep current Gemini conversational models, not legacy or modality-only IDs."""
        available = []
        for model in models:
            normalized = model.casefold()
            if not normalized.startswith("gemini-"):
                continue
            # 2.x and 1.x generations are retired or being access-restricted.
            if normalized.startswith(("gemini-1.", "gemini-2.")) or normalized in cls.DEPRECATED_MODEL_IDS:
                continue
            if any(marker in normalized for marker in cls.NON_CHAT_MODEL_MARKERS):
                continue
            available.append(model)
        return sorted(set(available))

    BASE_URL = "https://generativelanguage.googleapis.com/v1beta"

    @classmethod
    def _to_gemini_schema(cls, schema: Any) -> Any:
        """Convert our OpenAI-style JSON Schema into Gemini's supported Schema shape.

        Gemini's function-declaration Schema does not accept JSON Schema's
        ``additionalProperties`` keyword. Convert recursively so nested objects
        are handled too, while preserving useful parameter descriptions,
        required fields, enums, arrays and primitive constraints.
        """
        if isinstance(schema, list):
            return [cls._to_gemini_schema(item) for item in schema]
        if not isinstance(schema, dict):
            return schema
        unsupported = {"additionalProperties", "$schema", "$id", "$defs", "definitions"}
        converted: dict[str, Any] = {}
        for key, value in schema.items():
            if key in unsupported:
                continue
            if key == "type" and isinstance(value, str):
                converted[key] = value.upper()
            else:
                converted[key] = cls._to_gemini_schema(value)
        return converted

    def list_models(self) -> list[str]:
        """Return only Gemini models that explicitly support generateContent."""
        data = self._request(
            f"{self.BASE_URL}/models", method="GET",
            headers={"x-goog-api-key": self.api_key},
        )
        items = data.get("models", [])
        if not isinstance(items, list):
            raise ProviderRequestError("Gemini returned an unexpected models list.")
        available: list[str] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name", ""))
            methods = item.get("supportedGenerationMethods", [])
            if name.startswith("models/") and isinstance(methods, list) and "generateContent" in methods:
                available.append(name.removeprefix("models/"))
        return self.chat_models_from(available)

    @classmethod
    def preferred_model(cls, models: list[str]) -> str | None:
        available = set(cls.chat_models_from(models))
        for candidate in cls.MODEL_PREFERENCES:
            if candidate in available:
                return candidate
        return sorted(available)[0] if available else None

    @classmethod
    def from_environment(cls) -> "GeminiProvider":
        key = os.getenv("GEMINI_API_KEY", "").strip() or os.getenv("GOOGLE_API_KEY", "").strip()
        if not key:
            raise ProviderConfigurationError("GEMINI_API_KEY is not configured.")
        return cls(api_key=key)

    def capabilities(self, model: str) -> ModelCapabilities:
        return ModelCapabilities(streaming=True, tool_calling=True, context_window=None)

    def _build_gemini_payload(self, request: ModelRequest) -> dict[str, Any]:
        contents = []
        system_parts: list[str] = []
        last_was_tool_response = False
        for message in request.messages:
            role = message.get("role", "user")
            if role != "tool":
                last_was_tool_response = False
            raw_content = message.get("content", "")
            content = (
                "\n".join(str(p.get("text", "")) for p in raw_content if isinstance(p, dict) and p.get("type") == "text")
                if isinstance(raw_content, list)
                else str(raw_content or "")
            )
            if role == "system":
                system_parts.append(content)
            elif role == "tool":
                try:
                    tool_content = json.loads(content) if content.startswith("{") else {"content": content}
                except json.JSONDecodeError:
                    tool_content = {"content": content}
                function_response = {"functionResponse": {
                    "name": str(message.get("name", "tool")), "response": tool_content,
                }}
                if last_was_tool_response and contents and contents[-1].get("role") == "user":
                    contents[-1]["parts"].append(function_response)
                else:
                    contents.append({"role": "user", "parts": [function_response]})
                last_was_tool_response = True
            elif role == "assistant" and message.get("_gemini_parts"):
                # Preserve Gemini thought signatures and other provider metadata verbatim.
                contents.append({"role": "model", "parts": message["_gemini_parts"]})
            elif role == "assistant" and message.get("tool_calls"):
                parts = []
                if content:
                    parts.append({"text": content})
                for call in message.get("tool_calls", []):
                    function = call.get("function") or {}
                    raw_args = function.get("arguments", "{}")
                    try:
                        args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                    except json.JSONDecodeError:
                        args = {}
                    part: dict[str, Any] = {"functionCall": {"name": function.get("name", ""), "args": args}}
                    if not parts or not any("functionCall" in earlier for earlier in parts):
                        # This call was produced by another provider (e.g. after a failover), so it
                        # has no Gemini thought signature. Google documents this placeholder for
                        # transferred conversation traces.
                        part["thoughtSignature"] = "skip_thought_signature_validator"
                    parts.append(part)
                contents.append({"role": "model", "parts": parts})
            else:
                if isinstance(raw_content, list):
                    parts: list[dict[str, Any]] = []
                    for item in raw_content:
                        if not isinstance(item, dict):
                            continue
                        if item.get("type") == "text" and item.get("text"):
                            parts.append({"text": str(item["text"])})
                        elif item.get("type") == "image_url":
                            url = str((item.get("image_url") or {}).get("url", ""))
                            if url.startswith("data:") and ";base64," in url:
                                header, b64 = url.split(";base64,", 1)
                                mime = header.removeprefix("data:") or "image/png"
                                parts.append({"inlineData": {"mimeType": mime, "data": b64}})
                    contents.append({"role": "model" if role == "assistant" else "user", "parts": parts or [{"text": content}]})
                else:
                    contents.append({"role": "model" if role == "assistant" else "user", "parts": [{"text": content}]})
        payload: dict[str, Any] = {
            "contents": contents,
            "generationConfig": {"temperature": request.temperature},
        }
        if request.tools:
            declarations = []
            for item in request.tools:
                function = item.get("function", {})
                if function.get("name"):
                    declarations.append({
                        "name": function["name"],
                        "description": function.get("description", ""),
                        "parameters": self._to_gemini_schema(
                            function.get("parameters", {"type": "object", "properties": {}})
                        ),
                    })
            if declarations:
                payload["tools"] = [{"functionDeclarations": declarations}]
        if system_parts:
            payload["systemInstruction"] = {"parts": [{"text": "\n\n".join(system_parts)}]}
        return payload

    def _parse_gemini_response(self, data: dict[str, Any], model: str) -> ModelResponse:
        try:
            candidate_content = data["candidates"][0]["content"]
            parts = candidate_content["parts"]
            content = "".join(str(part.get("text", "")) for part in parts)
        except (KeyError, IndexError, TypeError):
            raise ProviderRequestError("Gemini response did not contain a valid candidate.") from None
        tool_calls: list[dict[str, Any]] = []
        for index, part in enumerate(parts):
            function_call = part.get("functionCall")
            if isinstance(function_call, dict) and function_call.get("name"):
                tool_calls.append({
                    "id": f"gemini-call-{index}",
                    "name": str(function_call["name"]),
                    "arguments": function_call.get("args", {}),
                })
        # Normalize Gemini function calls to the same message shape used by the agent loop.
        assistant_message = {"role": "assistant", "content": content, "_gemini_parts": parts}
        if tool_calls:
            assistant_message["tool_calls"] = [
                {"id": call["id"], "type": "function", "function": {
                    "name": call["name"], "arguments": json.dumps(call["arguments"], ensure_ascii=False),
                }} for call in tool_calls
            ]
        usage_meta = data.get("usageMetadata") or {}
        usage = {
            "prompt_tokens": usage_meta.get("promptTokenCount", 0),
            "completion_tokens": usage_meta.get("candidatesTokenCount", 0),
        }
        return ModelResponse(content=content, provider=self.name, model=model,
                             tool_calls=tool_calls, assistant_message=assistant_message, usage=usage)

    @staticmethod
    def _is_rotatable_error(exc: ProviderRequestError) -> bool:
        if exc.status_code in {429, 500, 502, 503, 504}:
            return True
        return exc.kind in {"timeout", "server", "bad_response"}

    def generate(self, request: ModelRequest) -> ModelResponse:
        payload = self._build_gemini_payload(request)
        headers = {"x-goog-api-key": self.api_key}
        ordered_models = [request.model]
        for fallback in self.ROTATION_MODELS:
            if fallback != request.model and fallback not in ordered_models:
                ordered_models.append(fallback)
        last_exc: ProviderRequestError | None = None
        for index, model in enumerate(ordered_models):
            url = f"{self.BASE_URL}/models/{model}:generateContent"
            try:
                data = self._post(url, payload, headers)
                return self._parse_gemini_response(data, model)
            except ProviderRequestError as exc:
                last_exc = exc
                if not self._is_rotatable_error(exc) or index == len(ordered_models) - 1:
                    raise
        assert last_exc is not None
        raise last_exc
