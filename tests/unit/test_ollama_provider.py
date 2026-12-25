from my_ai_agent.core.models.base import ModelRequest
from my_ai_agent.infrastructure.providers.ollama_provider import OllamaProvider, OllamaProviderError


def test_ollama_maps_chat_response_and_utf8_payload(monkeypatch):
    provider = OllamaProvider()
    captured = {}

    def fake_request(path, *, method="POST", payload=None):
        captured.update(path=path, method=method, payload=payload)
        return {"message": {"content": "<think>private reasoning</think>سلام، دنیا"}, "prompt_eval_count": 12, "eval_count": 4}

    monkeypatch.setattr(provider, "_request", fake_request)
    response = provider.generate(ModelRequest(model="qwen3-local", messages=[
        {"role": "user", "content": "سلام"},
    ]))
    assert response.content == "سلام، دنیا"
    assert response.provider == "ollama"
    assert response.usage == {"prompt_tokens": 12, "completion_tokens": 4}
    assert captured["path"] == "/api/chat"
    assert captured["payload"]["stream"] is False
    assert captured["payload"]["messages"][0]["content"] == "سلام"


def test_ollama_lists_local_models(monkeypatch):
    provider = OllamaProvider()
    monkeypatch.setattr(provider, "_request", lambda *a, **k: {
        "models": [{"name": "qwen3-local"}, {"name": "llama3:8b"}]
    })
    assert provider.list_models() == ["llama3:8b", "qwen3-local"]


def test_ollama_rejects_tool_calls_until_supported(monkeypatch):
    provider = OllamaProvider()
    monkeypatch.setattr(provider, "supports_tools", lambda _model: False)
    try:
        provider.generate(ModelRequest(model="qwen3-local", messages=[], tools=[{"type": "function"}]))
    except OllamaProviderError as exc:
        assert "ابزارها" in str(exc)
    else:
        raise AssertionError("Expected tool calling to be disabled")
