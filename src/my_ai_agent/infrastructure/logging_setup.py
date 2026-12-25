"""Application logging with secret redaction."""
from __future__ import annotations

import logging
import os
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path
from threading import RLock

_PATTERNS = (
    re.compile(r"gsk_[A-Za-z0-9]{16,}"),                         # Groq keys
    re.compile(r"AIza[0-9A-Za-z_\-]{20,}"),                      # Google API keys
    re.compile(r"AQ\.[0-9A-Za-z_\-]{20,}"),                      # Google AI Studio AQ. Gemini keys
    re.compile(r"vaaya_sk_[A-Za-z0-9_\-]{12,}"),                 # Vaaya API keys
    re.compile(r"csk-[A-Za-z0-9_\-]{16,}"),                      # Cerebras API keys
    re.compile(r"nvapi-[A-Za-z0-9_\-]{16,}"),                    # NVIDIA NIM API keys
    re.compile(r"sk-or-v1-[A-Za-z0-9_\-]{16,}"),                 # OpenRouter API keys
    re.compile(r"sk-[A-Za-z0-9_\-]{20,}"),
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]{12,}"),
    re.compile(r"(?i)((?:x-goog-api-key|api[_-]?key|authorization)\s*[:=]\s*)[^\s,;'\"]+"),
)
_secrets: set[str] = set()
_lock = RLock()
_configured = False
_log_path: Path | None = None
REDACTED = "[REDACTED]"


def register_secret(value: str | None) -> None:
    """Make an exact secret value (e.g. the API key in use) invisible in every log line."""
    if value and len(value.strip()) >= 8:
        with _lock:
            _secrets.add(value.strip())


def redact(text: str) -> str:
    with _lock:
        known = sorted(_secrets, key=len, reverse=True)
    for secret in known:
        text = text.replace(secret, REDACTED)
    for pattern in _PATTERNS:
        if pattern.groups:
            text = pattern.sub(lambda m: (m.group(1) if m.lastindex else "") + REDACTED, text)
        else:
            text = pattern.sub(REDACTED, text)
    return text


class RedactingFormatter(logging.Formatter):
    """Redacts the whole rendered record, including formatted tracebacks."""

    def format(self, record: logging.LogRecord) -> str:  # noqa: A003
        return redact(super().format(record))


def default_log_dir() -> Path:
    return Path(os.getenv("LOCALAPPDATA", Path.home())) / "MyAIAgent" / "logs"


def configure_logging(log_dir: Path | None = None, level: int = logging.DEBUG) -> Path:
    """Idempotent. Returns the log file path."""
    global _configured, _log_path
    directory = Path(log_dir) if log_dir else default_log_dir()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "agent.log"
    with _lock:
        if _configured:
            return _log_path  # the file actually in use
        handler = RotatingFileHandler(path, maxBytes=20_000_000, backupCount=5, encoding="utf-8")
        handler.setFormatter(RedactingFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        root = logging.getLogger("my_ai_agent")
        root.setLevel(level)
        root.addHandler(handler)
        root.propagate = False
        logging.captureWarnings(True)
        logging.getLogger("py.warnings").addHandler(handler)
        _configured = True
        _log_path = path
    return path
