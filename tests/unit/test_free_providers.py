import pytest

from my_ai_agent.core.routing.config import (
    DEFAULT_ENABLED_PROVIDERS,
    DISPLAY_NAMES,
    KNOWN_PROVIDERS,
    RoutingConfig,
    display_name,
)
from my_ai_agent.core.routing.triage import TIER_PROVIDER_ORDER, TaskTier
from my_ai_agent.infrastructure.credentials import ENV_NAMES, KEYLESS_PROVIDERS, PROVIDER_USERS
from my_ai_agent.infrastructure.logging_setup import REDACTED, redact
from my_ai_agent.infrastructure.providers.http_providers import (
    AiHordeProvider,
    CerebrasProvider,
    FreeLLMPoolProvider,
    MistralProvider,
    NvidiaProvider,
    PollinationsProvider,
    ProviderConfigurationError,
)


def test_free_providers_endpoints_and_env(monkeypatch):
    assert CerebrasProvider.BASE_URL == "https://api.cerebras.ai/v1"
    assert NvidiaProvider.BASE_URL == "https://integrate.api.nvidia.com/v1"
    assert MistralProvider.BASE_URL == "https://api.mistral.ai/v1"

    for cls, env_var in (
        (CerebrasProvider, "CEREBRAS_API_KEY"),
        (NvidiaProvider, "NVIDIA_API_KEY"),
        (MistralProvider, "MISTRAL_API_KEY"),
    ):
        monkeypatch.delenv(env_var, raising=False)
        with pytest.raises(ProviderConfigurationError):
            cls.from_environment()
        monkeypatch.setenv(env_var, "test-secret-key-12345")
        provider = cls.from_environment()
        assert provider.api_key == "test-secret-key-12345"


def test_free_providers_chat_model_filtering():
    models = ["meta/llama-3.3-70b-instruct", "nvidia/nv-embedqa-e5-v5", "nvidia/llama-3.2-nemoguard-8b"]
    chat = NvidiaProvider.chat_models_from(models)
    assert chat == ["meta/llama-3.3-70b-instruct"]
    assert NvidiaProvider.preferred_chat_model(models) == "meta/llama-3.3-70b-instruct"


def test_credentials_and_redaction_for_new_providers():
    for name, key in (("Cerebras", "cerebras"), ("NVIDIA", "nvidia"), ("Mistral", "mistral")):
        assert PROVIDER_USERS[name] == key
    assert ENV_NAMES["CEREBRAS_API_KEY"] == "cerebras"
    assert ENV_NAMES["NVIDIA_API_KEY"] == "nvidia"
    assert ENV_NAMES["MISTRAL_API_KEY"] == "mistral"

    assert redact("key=csk-abcdefghijklmnop123456") == f"key={REDACTED}"
    assert redact("token nvapi-abcdefghijklmnop123456") == f"token {REDACTED}"


def test_routing_and_triage_include_free_providers():
    for key in ("cerebras", "nvidia", "mistral", "freellmpool", "pollinations", "aihorde"):
        assert key in KNOWN_PROVIDERS
        assert key in DISPLAY_NAMES
        for tier in TaskTier:
            assert key in TIER_PROVIDER_ORDER[tier]
    assert display_name("nvidia") == "NVIDIA"
    assert display_name("freellmpool") == "FreeLLMPool"
    assert display_name("pollinations") == "Pollinations"
    assert display_name("aihorde") == "AI Horde"
    assert {"FreeLLMPool", "Pollinations", "AI Horde", "Ollama"}.issubset(KEYLESS_PROVIDERS)
    assert DEFAULT_ENABLED_PROVIDERS == frozenset({"groq", "gemini", "ollama"})

    cfg = RoutingConfig()
    order = cfg.order_for("cerebras")
    assert order[0] == "cerebras"
    assert "groq" in order


def test_keyless_providers_defaults():
    pool = FreeLLMPoolProvider.from_environment()
    assert pool.BASE_URL == "http://127.0.0.1:4010/v1"
    assert pool.DEFAULT_MODEL == "auto"

    poll = PollinationsProvider.from_environment()
    assert poll.BASE_URL == "https://text.pollinations.ai/openai"
    assert poll._auth_headers() == {}

    horde = AiHordeProvider.from_environment()
    assert horde.BASE_URL == "https://oai.aihorde.net/v1"
    assert horde._auth_headers() == {"Authorization": "Bearer 0000000000"}
