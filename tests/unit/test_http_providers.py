from my_ai_agent.core.models.base import ModelRequest
from my_ai_agent.infrastructure.providers.http_providers import GeminiProvider, GroqProvider


def test_groq_provider_maps_completion(monkeypatch):
    provider = GroqProvider(api_key="test-secret")
    monkeypatch.setattr(provider, "_post", lambda *args, **kwargs: {
        "choices": [{"message": {"content": "hello"}}],
        "usage": {"prompt_tokens": 4, "completion_tokens": 2},
    })
    response = provider.generate(ModelRequest(model="test-model", messages=[{"role": "user", "content": "hi"}]))
    assert response.content == "hello"
    assert response.provider == "groq"
    assert response.usage == {"prompt_tokens": 4, "completion_tokens": 2}


def test_gemini_provider_maps_messages_and_response(monkeypatch):
    provider = GeminiProvider(api_key="test-secret")
    captured = {}

    def fake_post(url, payload, headers):
        captured.update(payload)
        assert "test-secret" not in url
        assert headers["x-goog-api-key"] == "test-secret"
        return {
            "candidates": [{"content": {"parts": [{"text": "hello "}, {"text": "world"}]}}],
            "usageMetadata": {"promptTokenCount": 3, "candidatesTokenCount": 5},
        }

    monkeypatch.setattr(provider, "_post", fake_post)
    response = provider.generate(ModelRequest(model="gemini-test", messages=[
        {"role": "system", "content": "Be concise"},
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello"},
    ]))
    assert response.content == "hello world"
    assert captured["systemInstruction"]["parts"][0]["text"] == "Be concise"
    assert captured["contents"][1]["role"] == "model"
    assert response.usage == {"prompt_tokens": 3, "completion_tokens": 5}


def test_groq_provider_requires_environment_key(monkeypatch):
    from my_ai_agent.infrastructure.providers.http_providers import ProviderConfigurationError

    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    try:
        GroqProvider.from_environment()
    except ProviderConfigurationError as exc:
        assert "GROQ_API_KEY" in str(exc)
    else:
        raise AssertionError("Expected missing API key to be rejected")


def test_groq_list_models(monkeypatch):
    provider = GroqProvider(api_key="test-secret")
    captured = {}

    def fake_request(url, *, method="POST", payload=None, headers=None):
        captured.update(url=url, method=method, headers=headers)
        return {"data": [{"id": "model-b"}, {"id": "model-a", "active": True}]}

    monkeypatch.setattr(provider, "_request", fake_request)
    assert provider.list_models() == ["model-a", "model-b"]
    assert captured["method"] == "GET"
    assert captured["url"].endswith("/models")
    assert captured["headers"]["Authorization"] == "Bearer test-secret"


def test_http_error_preserves_status_and_provider_error_code(monkeypatch):
    import io
    import urllib.error
    from my_ai_agent.infrastructure.providers.http_providers import ProviderRequestError

    provider = GroqProvider(api_key="test-secret")
    headers = {"x-request-id": "req-test-123"}
    error = urllib.error.HTTPError(
        "https://api.groq.com/openai/v1/models", 403, "Forbidden", headers,
        io.BytesIO(b'{"error":{"message":"Model blocked","code":"model_permission_blocked_project"}}'),
    )
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: (_ for _ in ()).throw(error))
    try:
        provider.list_models()
    except ProviderRequestError as exc:
        assert exc.status_code == 403
        assert exc.error_code == "model_permission_blocked_project"
        assert exc.request_id == "req-test-123"
        assert "Model blocked" in str(exc)
    else:
        raise AssertionError("Expected a provider permission error")


def test_http_request_sends_descriptive_user_agent(monkeypatch):
    import io
    from unittest.mock import Mock
    provider = GroqProvider(api_key="test-secret")
    captured = {}
    response = Mock()
    response.read.return_value = b'{"data": []}'
    response.__enter__ = lambda self: self
    response.__exit__ = lambda *args: None
    def fake_urlopen(request, timeout):
        captured["ua"] = request.get_header("User-agent")
        return response
    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    provider.list_models()
    assert captured["ua"].startswith("MyAIAgent/")
    assert "Mozilla" not in captured["ua"]


def test_cloudflare_1010_is_parsed_and_ray_id_preserved(monkeypatch):
    import io
    import urllib.error
    from my_ai_agent.infrastructure.providers.http_providers import ProviderRequestError
    provider = GroqProvider(api_key="test-secret")
    body = (b'{"title":"Error 1010: Access denied",'
            b'"detail":"The site owner has blocked access based on your browser signature.",'
            b'"status":403,"error_code":1010,"error_name":"browser_signature_banned",'
            b'"cloudflare_error":true}')
    error = urllib.error.HTTPError("https://api.groq.com/openai/v1/models",403,"Forbidden",
        {"cf-ray":"ray-test-1010"},io.BytesIO(body))
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: (_ for _ in ()).throw(error))
    try:
        provider.list_models()
    except ProviderRequestError as exc:
        assert exc.error_code == 1010
        assert exc.request_id == "ray-test-1010"
        assert "Cloudflare Error 1010" in str(exc)
    else:
        raise AssertionError("Expected Cloudflare 1010 to be raised")


def test_groq_chat_model_filter_excludes_audio_and_guard_models():
    models = [
        "allam-2-7b", "canopylabs/orpheus-v1-english", "meta-llama/llama-prompt-guard-2-22m",
        "openai/gpt-oss-120b", "openai/gpt-oss-20b", "whisper-large-v3",
        "qwen/qwen3.8-27b",
    ]
    assert GroqProvider.chat_models_from(models) == [
        "allam-2-7b", "openai/gpt-oss-120b", "openai/gpt-oss-20b", "qwen/qwen3.8-27b",
    ]


def test_groq_preferred_model_uses_available_priority_and_fallback():
    models = ["openai/gpt-oss-20b", "qwen/qwen3.8-27b"]
    assert GroqProvider.preferred_chat_model(models) == "openai/gpt-oss-20b"
    assert GroqProvider.preferred_chat_model(["custom/chat-model"]) == "custom/chat-model"
    assert GroqProvider.preferred_chat_model(["whisper-large-v3"]) is None


def test_model_not_found_error_has_actionable_guidance(monkeypatch):
    import io
    import urllib.error
    from my_ai_agent.infrastructure.providers.http_providers import ProviderRequestError
    provider = GroqProvider(api_key="test-secret")
    body = b'{"error":{"message":"The model does not exist","type":"invalid_request_error","code":"model_not_found"}}'
    error = urllib.error.HTTPError("https://api.groq.com/openai/v1/chat/completions", 404,
                                   "Not Found", {}, io.BytesIO(body))
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: (_ for _ in ()).throw(error))
    try:
        provider.generate(ModelRequest(model="old-model", messages=[{"role": "user", "content": "hi"}]))
    except ProviderRequestError as exc:
        assert exc.error_code == "model_not_found"
        assert "بررسی اتصال" in str(exc)
        assert "فهرست مدل‌ها" in str(exc)
    else:
        raise AssertionError("Expected model_not_found to be raised")



def test_gemini_list_models_filters_to_generate_content(monkeypatch):
    provider = GeminiProvider(api_key="test-secret")
    captured = {}
    def fake_request(url, *, method="POST", payload=None, headers=None):
        captured.update(url=url, method=method, headers=headers)
        return {"models": [
            {"name": "models/gemini-3.8-flash", "supportedGenerationMethods": ["generateContent", "countTokens"]},
            {"name": "models/gemini-3.5-flash-lite", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-3.5-flash", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-2.0-flash", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-3.1-flash-image", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/text-embedding-004", "supportedGenerationMethods": ["embedContent"]},
            {"name": "models/gemini-no-chat", "supportedGenerationMethods": ["countTokens"]},
        ]}
    monkeypatch.setattr(provider, "_request", fake_request)
    assert provider.list_models() == ["gemini-3.5-flash-lite", "gemini-3.8-flash"]
    assert captured["method"] == "GET"
    assert captured["url"].endswith("/v1beta/models")
    assert captured["headers"]["x-goog-api-key"] == "test-secret"


def test_gemini_preferred_model_uses_current_available_model_then_fallback():
    assert GeminiProvider.preferred_model([
        "gemini-2.5-flash", "gemini-3.5-flash-lite", "gemini-3.8-flash"
    ]) == "gemini-3.5-flash-lite"
    assert GeminiProvider.preferred_model(["gemini-custom-flash"]) == "gemini-custom-flash"
    assert GeminiProvider.preferred_model(["gemini-4-carbon", "gemini-3.8-flash"]) == "gemini-3.8-flash"
    assert GeminiProvider.preferred_model(["gemini-2.5-flash", "gemini-2.0-flash"]) is None
    assert GeminiProvider.preferred_model([]) is None


def test_gemini_chat_filter_excludes_retired_and_non_chat_models():
    models = [
        "gemini-2.5-flash", "gemini-2.0-flash", "gemini-3.8-flash",
        "gemini-3.5-flash", "gemini-3.7-flash", "gemini-4-argon",
        "gemini-3.1-flash-image", "gemini-3.8-live", "gemini-embedding-001",
        "text-embedding-004",
    ]
    assert GeminiProvider.chat_models_from(models) == ["gemini-3.8-flash"]


def test_gemini_generate_sends_api_key_in_header_not_url(monkeypatch):
    provider = GeminiProvider(api_key="private-key")
    captured = {}
    def fake_post(url, payload, headers):
        captured.update(url=url, headers=headers)
        return {"candidates": [{"content": {"parts": [{"text": "OK"}]}}]}
    monkeypatch.setattr(provider, "_post", fake_post)
    result = provider.generate(ModelRequest(model="gemini-3.8-flash", messages=[{"role":"user", "content":"test"}]))
    assert result.content == "OK"
    assert "private-key" not in captured["url"]
    assert captured["headers"]["x-goog-api-key"] == "private-key"


def test_gemini_html_403_gets_targeted_guidance(monkeypatch):
    import io
    import urllib.error
    from my_ai_agent.infrastructure.providers.http_providers import ProviderRequestError
    provider = GeminiProvider(api_key="private-key")
    error = urllib.error.HTTPError(
        "https://generativelanguage.googleapis.com/v1beta/models", 403, "Forbidden", {},
        io.BytesIO(b"<!doctype html><html><title>Error 403 (Forbidden)</title></html>"),
    )
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: (_ for _ in ()).throw(error))
    try:
        provider.list_models()
    except ProviderRequestError as exc:
        assert "HTML 403" in str(exc)
        assert "Gemini API" in str(exc)
        assert "private-key" not in str(exc)
    else:
        raise AssertionError("Expected Gemini HTML access error")


def test_groq_maps_tool_calls_and_sends_tool_schemas(monkeypatch):
    provider = GroqProvider(api_key="test-secret")
    captured = {}
    def fake_post(url, payload, headers):
        captured.update(payload)
        return {"choices": [{"message": {"role": "assistant", "content": None,
            "tool_calls": [{"id": "call-1", "type": "function", "function": {
                "name": "list_files", "arguments": '{"path":"."}'}}]}}]}
    monkeypatch.setattr(provider, "_post", fake_post)
    response = provider.generate(ModelRequest(model="test", messages=[{"role": "user", "content": "list"}],
        tools=[{"type": "function", "function": {"name": "list_files", "parameters": {"type": "object"}}}]))
    assert captured["tool_choice"] == "auto"
    assert response.tool_calls[0]["name"] == "list_files"
    assert response.tool_calls[0]["arguments"] == '{"path":"."}'
    assert response.assistant_message["tool_calls"][0]["id"] == "call-1"


def test_gemini_maps_function_declarations_and_calls(monkeypatch):
    provider = GeminiProvider(api_key="test-secret")
    captured = {}
    def fake_post(url, payload, headers):
        captured.update(payload)
        return {"candidates": [{"content": {"role": "model", "parts": [
            {"functionCall": {"name": "list_files", "args": {"path": "docs"}}}
        ]}}]}
    monkeypatch.setattr(provider, "_post", fake_post)
    response = provider.generate(ModelRequest(model="gemini-test", messages=[{"role": "user", "content": "list"}],
        tools=[{"type": "function", "function": {"name": "list_files", "description": "List files",
            "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}}}]))
    declaration = captured["tools"][0]["functionDeclarations"][0]
    assert declaration["name"] == "list_files"
    assert response.tool_calls[0]["arguments"] == {"path": "docs"}
    assert response.assistant_message["tool_calls"][0]["function"]["name"] == "list_files"


def test_gemini_sanitizes_nested_json_schema_for_function_declarations(monkeypatch):
    provider = GeminiProvider(api_key="test-secret")
    captured = {}

    def fake_post(url, payload, headers):
        captured.update(payload)
        return {"candidates": [{"content": {"parts": [{"text": "ready"}]}}]}

    monkeypatch.setattr(provider, "_post", fake_post)
    schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Folder path"},
            "options": {
                "type": "object",
                "properties": {"recursive": {"type": "boolean"}},
                "additionalProperties": False,
            },
            "items": {"type": "array", "items": {"type": "object",
                "properties": {"name": {"type": "string"}}, "additionalProperties": False}},
        },
        "required": ["path"],
        "additionalProperties": False,
    }
    provider.generate(ModelRequest(model="gemini-test", messages=[{"role": "user", "content": "go"}],
        tools=[{"type": "function", "function": {"name": "inspect", "parameters": schema}}]))
    actual = captured["tools"][0]["functionDeclarations"][0]["parameters"]
    assert actual["type"] == "OBJECT"
    assert actual["required"] == ["path"]
    assert actual["properties"]["path"]["type"] == "STRING"
    assert actual["properties"]["options"]["type"] == "OBJECT"
    assert "additionalProperties" not in repr(actual)
    assert actual["properties"]["items"]["items"]["type"] == "OBJECT"


def test_gemini_converts_tool_round_trip_messages(monkeypatch):
    provider = GeminiProvider(api_key="test-secret")
    captured = {}
    def fake_post(url, payload, headers):
        captured.update(payload)
        return {"candidates": [{"content": {"parts": [{"text": "done"}]}}]}
    monkeypatch.setattr(provider, "_post", fake_post)
    provider.generate(ModelRequest(model="gemini-test", messages=[
        {"role": "user", "content": "list files"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function",
            "function": {"name": "list_files", "arguments": '{"path":"."}'}}]},
        {"role": "tool", "tool_call_id": "c1", "name": "list_files", "content": "a.txt"},
    ]))
    contents = captured["contents"]
    assert contents[1]["role"] == "model"
    assert contents[1]["parts"][0]["functionCall"]["name"] == "list_files"
    assert contents[2]["parts"][0]["functionResponse"]["response"]["content"] == "a.txt"


def test_gemini_preserves_function_call_thought_signature_on_next_turn(monkeypatch):
    provider = GeminiProvider(api_key="test-secret")
    captured = {}
    raw_parts = [{"functionCall": {"name": "list_files", "args": {"path": "."}},
                  "thoughtSignature": "opaque-signature"}]
    monkeypatch.setattr(provider, "_post", lambda *args, **kwargs: {
        "candidates": [{"content": {"parts": [{"text": "done"}]}}]
    })
    # First turn's exact provider parts are retained on the normalized assistant message.
    first = {
        "role": "assistant", "content": "", "_gemini_parts": raw_parts,
        "tool_calls": [{"id": "c1", "type": "function", "function": {
            "name": "list_files", "arguments": '{"path":"."}'}}],
    }
    def capture_post(url, payload, headers):
        captured.update(payload)
        return {"candidates": [{"content": {"parts": [{"text": "done"}]}}]}
    monkeypatch.setattr(provider, "_post", capture_post)
    provider.generate(ModelRequest(model="gemini-test", messages=[
        {"role": "user", "content": "list"}, first,
        {"role": "tool", "tool_call_id": "c1", "name": "list_files", "content": "ok"},
    ]))
    assert captured["contents"][1]["parts"][0]["thoughtSignature"] == "opaque-signature"


def test_gemini_groups_parallel_tool_responses_in_one_user_turn(monkeypatch):
    provider = GeminiProvider(api_key="test-secret")
    captured = {}
    def fake_post(url, payload, headers):
        captured.update(payload)
        return {"candidates": [{"content": {"parts": [{"text": "done"}]}}]}
    monkeypatch.setattr(provider, "_post", fake_post)
    provider.generate(ModelRequest(model="gemini-test", messages=[
        {"role": "user", "content": "run both"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "list_files", "arguments": "{}"}},
            {"id": "c2", "type": "function", "function": {"name": "search_files", "arguments": '{"query":"x"}'}},
        ]},
        {"role": "tool", "tool_call_id": "c1", "name": "list_files", "content": "a.txt"},
        {"role": "tool", "tool_call_id": "c2", "name": "search_files", "content": "match"},
    ]))
    assert len(captured["contents"][2]["parts"]) == 2
