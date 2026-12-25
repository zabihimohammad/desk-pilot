import pytest

from my_ai_agent.core.routing.config import (
    DEFAULT_ENABLED_PROVIDERS,
    DISPLAY_NAMES,
    KNOWN_PROVIDERS,
    RoutingConfig,
    display_name,
)
from my_ai_agent.core.routing.triage import TIER_PROVIDER_ORDER, TaskTier
from my_ai_agent.infrastructure.credentials import ENV_NAMES, PROVIDER_USERS
from my_ai_agent.infrastructure.logging_setup import REDACTED, redact
from my_ai_agent.infrastructure.providers.http_providers import (
    CerebrasProvider,
    MistralProvider,
    NvidiaProvider,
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
    for key in ("cerebras", "nvidia", "mistral"):
        assert key in KNOWN_PROVIDERS
        assert key in DISPLAY_NAMES
        for tier in TaskTier:
            assert key in TIER_PROVIDER_ORDER[tier]
    assert display_name("nvidia") == "NVIDIA"
    assert DEFAULT_ENABLED_PROVIDERS == frozenset({"groq", "gemini", "ollama"})

    cfg = RoutingConfig()
    order = cfg.order_for("cerebras")
    assert order[0] == "cerebras"
    assert "groq" in order
