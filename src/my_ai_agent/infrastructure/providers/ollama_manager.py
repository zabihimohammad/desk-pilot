"""Detect, inspect and pre-flight a local Ollama installation."""
from __future__ import annotations

import os
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from threading import RLock

from my_ai_agent.core.routing.errors import FailureKind
from my_ai_agent.infrastructure.providers.ollama_provider import OllamaProvider, OllamaProviderError


@dataclass(frozen=True, slots=True)
class OllamaStatus:
    installed: bool          # an ollama executable was found (PATH or the default install folder)
    running: bool            # the local HTTP service answered
    models: tuple[str, ...]
    error: str | None = None


def _normalize(name: str) -> str:
    name = name.strip().casefold()
    return name[:-7] if name.endswith(":latest") else name


class OllamaManager:
    def __init__(self, provider: OllamaProvider | None = None, *, ttl: float = 8.0,
                 clock: Callable[[], float] = time.monotonic,
                 which: Callable[[str], str | None] = shutil.which,
                 default_paths: tuple[Path, ...] | None = None) -> None:
        self.provider = provider or OllamaProvider()
        self._ttl = ttl
        self._clock = clock
        self._which = which
        self._cached: tuple[float, OllamaStatus] | None = None
        self._lock = RLock()
        if default_paths is None:
            local = os.environ.get("LOCALAPPDATA")
            default_paths = (Path(local) / "Programs" / "Ollama" / "ollama.exe",) if local else ()
        self._default_paths = default_paths

    def is_installed(self) -> bool:
        if self._which("ollama"):
            return True
        return any(path.is_file() for path in self._default_paths)

    def status(self, force: bool = False) -> OllamaStatus:
        with self._lock:
            now = self._clock()
            if not force and self._cached and now - self._cached[0] < self._ttl:
                return self._cached[1]
        installed = self.is_installed()
        try:
            models = tuple(self.provider.list_models())
            status = OllamaStatus(installed or True, True, models)  # a running service implies installed
        except OllamaProviderError as exc:
            status = OllamaStatus(installed, False, (), str(exc))
        with self._lock:
            self._cached = (self._clock(), status)
        return status

    def has_model(self, model: str, status: OllamaStatus | None = None) -> bool:
        status = status or self.status()
        wanted = _normalize(model)
        return any(_normalize(name) == wanted for name in status.models)

    def tool_support(self, model: str) -> bool:
        return self.provider.supports_tools(model)

    def preflight(self, model: str) -> tuple[FailureKind, str] | None:
        """None when Ollama is up and the model is installed; otherwise why it cannot be used."""
        status = self.status()
        if not status.running:
            return FailureKind.UNAVAILABLE, status.error or "Ollama در دسترس نیست."
        if not self.has_model(model, status):
            return FailureKind.MODEL, f"مدل «{model}» در Ollama نصب نشده است (ollama pull {model})."
        return None
