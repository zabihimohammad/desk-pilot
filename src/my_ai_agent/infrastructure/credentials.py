"""Secure local credential storage and legacy .env import helpers."""
from __future__ import annotations

import json
from pathlib import Path

SERVICE_NAME = "MyAIAgent"
PROVIDER_USERS = {
    "Groq": "groq",
    "Gemini": "gemini",
    "Vaaya": "vaaya",
    "Cerebras": "cerebras",
    "NVIDIA": "nvidia",
    "Mistral": "mistral",
    "OpenRouter": "openrouter",
    "Custom": "custom",
}
# Local/keyless providers have no mandatory API key; asking for one is not an error.
KEYLESS_PROVIDERS = frozenset({"Ollama", "FreeLLMPool", "Pollinations", "AI Horde"})
ENV_NAMES = {
    "GROQ_API_KEY": "groq",
    "GEMINI_API_KEY": "gemini",
    "GOOGLE_API_KEY": "gemini",
    "VAAYA_API_KEY": "vaaya",
    "CEREBRAS_API_KEY": "cerebras",
    "NVIDIA_API_KEY": "nvidia",
    "MISTRAL_API_KEY": "mistral",
    "OPENROUTER_API_KEY": "openrouter",
    "CUSTOM_OPENAI_API_KEY": "custom",
}


class CredentialStoreError(RuntimeError):
    """Raised when the operating-system credential store is unavailable."""


class CredentialStore:
    """Store API keys in the OS credential vault via the keyring package."""

    def __init__(self, backend=None) -> None:
        if backend is None:
            try:
                import keyring
                backend = keyring
            except ImportError as exc:  # pragma: no cover - depends on installation
                raise CredentialStoreError("Secure credential support is not installed.") from exc
        self._backend = backend

    def get(self, provider: str) -> str:
        if provider in KEYLESS_PROVIDERS:
            return ""
        username = PROVIDER_USERS.get(provider)
        if username is None:
            raise ValueError(f"Unsupported provider: {provider}")
        try:
            return self._backend.get_password(SERVICE_NAME, username) or ""
        except Exception as exc:
            raise CredentialStoreError("Could not read credentials from Windows Credential Manager.") from exc

    def set(self, provider: str, api_key: str) -> None:
        username = PROVIDER_USERS.get(provider)
        if username is None:
            raise ValueError(f"Unsupported provider: {provider}")
        if not api_key.strip():
            raise ValueError("API key cannot be empty.")
        try:
            self._backend.set_password(SERVICE_NAME, username, api_key.strip())
        except Exception as exc:
            raise CredentialStoreError("Could not save credentials to Windows Credential Manager.") from exc

    def delete(self, provider: str) -> None:
        username = PROVIDER_USERS.get(provider)
        if username is None:
            raise ValueError(f"Unsupported provider: {provider}")
        try:
            self._backend.delete_password(SERVICE_NAME, username)
        except Exception as exc:
            # Deleting a missing credential is equivalent to an already-cleared state.
            if type(exc).__name__ not in {"PasswordDeleteError", "CredentialNotFoundError"}:
                raise CredentialStoreError("Could not remove credentials from Windows Credential Manager.") from exc


    # Extra accounts. One secret per entry: Windows Credential Manager limits the size of each one.
    MAX_ACCOUNTS = 5

    def _read(self, username: str) -> str:
        try:
            return self._backend.get_password(SERVICE_NAME, username) or ""
        except Exception as exc:
            raise CredentialStoreError("Could not read credentials from Windows Credential Manager.") from exc

    def _write(self, username: str, value: str) -> None:
        try:
            self._backend.set_password(SERVICE_NAME, username, value)
        except Exception as exc:
            raise CredentialStoreError("Could not save credentials to Windows Credential Manager.") from exc

    def account_names(self, provider: str) -> list[str]:
        user = PROVIDER_USERS.get(provider)
        if user is None:
            return []
        try:
            names = json.loads(self._read(f"{user}.accounts") or "[]")
        except json.JSONDecodeError:
            return []
        return [n for n in names if isinstance(n, str)] if isinstance(names, list) else []

    def accounts(self, provider: str) -> list[tuple[str, str]]:
        user = PROVIDER_USERS.get(provider)
        pairs = [(name, self._read(f"{user}.account.{name}")) for name in self.account_names(provider)]
        return [(name, key) for name, key in pairs if key]

    def add_account(self, provider: str, name: str, api_key: str) -> None:
        """Save the key of another account/project. Re-using a name replaces its key."""
        user = PROVIDER_USERS.get(provider)
        name, api_key = name.strip(), api_key.strip()
        if user is None:
            raise ValueError(f"Unsupported provider: {provider}")
        if not name or len(name) > 40 or not api_key:
            raise ValueError("نام حساب (حداکثر ۴۰ نویسه) و کلید API هر دو لازم‌اند.")
        names = self.account_names(provider)
        if name not in names and len(names) >= self.MAX_ACCOUNTS:
            raise ValueError(f"حداکثر {self.MAX_ACCOUNTS} حساب اضافه برای هر Provider.")
        if api_key == self.get(provider) or any(k == api_key for n, k in self.accounts(provider) if n != name):
            raise ValueError("این کلید قبلاً ثبت شده است.")
        self._write(f"{user}.account.{name}", api_key)
        if name not in names:
            self._write(f"{user}.accounts", json.dumps([*names, name], ensure_ascii=False))

    def remove_account(self, provider: str, name: str) -> None:
        user = PROVIDER_USERS.get(provider)
        names = self.account_names(provider)
        if user is None or name not in names:
            return
        self._write(f"{user}.accounts", json.dumps([n for n in names if n != name], ensure_ascii=False))
        try:
            self._backend.delete_password(SERVICE_NAME, f"{user}.account.{name}")
        except Exception as exc:
            if type(exc).__name__ not in {"PasswordDeleteError", "CredentialNotFoundError"}:
                raise CredentialStoreError("Could not remove credentials from Windows Credential Manager.") from exc


def parse_legacy_env(path: str | Path) -> dict[str, str]:
    """Read only supported provider keys from a legacy .env file."""
    source = Path(path)
    values: dict[str, str] = {}
    try:
        lines = source.read_text(encoding="utf-8-sig").splitlines()
    except OSError as exc:
        raise CredentialStoreError(f"Could not read the selected .env file: {exc}") from exc

    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            continue
        name, value = line.split("=", 1)
        name = name.strip()
        if name not in ENV_NAMES:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        else:
            value = value.split(" #", 1)[0].strip()
        if value:
            values[ENV_NAMES[name]] = value
    return values
