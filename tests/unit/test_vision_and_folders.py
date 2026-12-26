import base64
from pathlib import Path

from my_ai_agent.core.models.base import ModelRequest
from my_ai_agent.core.routing.config import RoutingConfig
from my_ai_agent.core.routing.errors import FailureKind, classify_error
from my_ai_agent.core.routing.triage import LocalTriageRouter, TaskTier, heuristic_triage
from my_ai_agent.core.security.workspace import Workspace
from my_ai_agent.core.tools.fs_tools import ReadImageTool
from my_ai_agent.infrastructure.providers.http_providers import (
    GeminiProvider,
    GroqProvider,
    ProviderRequestError,
    _has_image_parts,
    _strip_image_parts,
)

TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
)


def test_read_image_tool_returns_ocr_and_base64(tmp_path):
    ws = Workspace(tmp_path)
    img = tmp_path / "shot.png"
    img.write_bytes(TINY_PNG)
    tool = ReadImageTool(ws, ocr_fn=lambda p: "Hello OCR")
    res = tool.execute({"path": "shot.png"})
    assert res.ok
    assert "Hello OCR" in res.content
    assert res.metadata["image_attachment"]["mime"] == "image/png"
    assert res.metadata["image_attachment"]["data_b64"]


def test_read_image_tool_blocks_outside_workspace_and_bad_ext(tmp_path):
    ws = Workspace(tmp_path)
    txt = tmp_path / "note.txt"
    txt.write_text("hi", encoding="utf-8")
    tool = ReadImageTool(ws, ocr_fn=lambda p: "")
    assert not tool.execute({"path": "note.txt"}).ok
    assert not tool.execute({"path": "../outside.png"}).ok


def test_gemini_payload_converts_image_url_to_inline_data():
    provider = GeminiProvider(api_key="AIza" + "x" * 24)
    b64 = base64.b64encode(TINY_PNG).decode("ascii")
    req = ModelRequest(
        model="gemini-3.5-flash-lite",
        messages=[{
            "role": "user",
            "content": [
                {"type": "text", "text": "What is in this image?"},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
            ],
        }],
    )
    payload = provider._build_gemini_payload(req)
    parts = payload["contents"][0]["parts"]
    assert parts[0] == {"text": "What is in this image?"}
    assert parts[1] == {"inlineData": {"mimeType": "image/png", "data": b64}}


def test_openai_provider_retries_text_only_when_400_on_image(monkeypatch):
    provider = GroqProvider(api_key="gsk_" + "x" * 20)
    b64 = base64.b64encode(TINY_PNG).decode("ascii")
    msgs = [{
        "role": "user",
        "content": [
            {"type": "text", "text": "OCR: Hello"},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
        ],
    }]
    assert _has_image_parts(msgs)
    assert _strip_image_parts(msgs)[0]["content"] == "OCR: Hello"

    calls = []

    def fake_post(url, payload, headers):
        calls.append(payload["messages"])
        if len(calls) == 1:
            raise ProviderRequestError("multimodal not supported", status_code=400)
        return {"choices": [{"message": {"content": "OK"}}]}

    monkeypatch.setattr(provider, "_post", fake_post)
    resp = provider.generate(ModelRequest(model="llama-3.3-70b-versatile", messages=msgs))
    assert resp.content == "OK"
    assert len(calls) == 2
    assert calls[1][0]["content"] == "OCR: Hello"


def test_smart_triage_routes_image_requests_to_vision_and_402_rate_limit():
    assert RoutingConfig(smart_triage=True).smart_triage is True
    assert heuristic_triage("این عکس Capture.PNG را ببین").tier == TaskTier.VISION
    router = LocalTriageRouter(ollama_manager=None)
    assert router.classify("تصویر صفحه را بررسی کن").tier == TaskTier.VISION

    err = ProviderRequestError("Free limit reached", status_code=402, error_code="FREE_LIMIT")
    assert classify_error(err).kind == FailureKind.RATE_LIMIT
