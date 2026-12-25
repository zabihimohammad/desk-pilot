import pytest
from pathlib import Path

from my_ai_agent.infrastructure.credentials import CredentialStore, parse_legacy_env


class FakeKeyring:
    def __init__(self):
        self.values = {}

    def get_password(self, service, username):
        return self.values.get((service, username))

    def set_password(self, service, username, password):
        self.values[(service, username)] = password

    def delete_password(self, service, username):
        self.values.pop((service, username), None)


def test_credential_store_round_trip():
    backend = FakeKeyring()
    store = CredentialStore(backend=backend)
    store.set("Groq", "  secret-value  ")
    assert store.get("Groq") == "secret-value"
    store.delete("Groq")
    assert store.get("Groq") == ""


def test_legacy_env_import_only_reads_supported_provider_keys(tmp_path: Path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        'GROQ_API_KEY="groq-secret"\n'
        "GEMINI_API_KEY=gemini-secret # comment\n"
        "UNRELATED_TOKEN=ignore-me\n"
        "# GEMINI_API_KEY=commented-out\n",
        encoding="utf-8",
    )
    assert parse_legacy_env(env_file) == {
        "groq": "groq-secret",
        "gemini": "gemini-secret",
    }


def test_legacy_env_supports_export_and_google_alias(tmp_path: Path):
    env_file = tmp_path / ".env"
    env_file.write_text("export GOOGLE_API_KEY='google-secret'\n", encoding="utf-8")
    assert parse_legacy_env(env_file) == {"gemini": "google-secret"}


def test_keyless_local_provider_returns_empty_key_instead_of_crashing():
    """Regression: startup crashed with "Unsupported provider: Ollama" when Ollama was the saved provider."""
    class NoBackend:
        def get_password(self, *a):
            raise AssertionError("the OS vault must not be queried for a keyless provider")
    store = CredentialStore(backend=NoBackend())
    assert store.get("Ollama") == ""
    with pytest.raises(ValueError):
        store.get("SomethingElse")
    with pytest.raises(ValueError):
        store.set("Ollama", "x" * 12)
