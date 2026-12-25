import logging
from pathlib import Path

import my_ai_agent.infrastructure.logging_setup as ls


def test_redaction_of_known_and_pattern_secrets():
    ls.register_secret("my-very-secret-key-123")
    text = ("key my-very-secret-key-123 and gsk_abcdefghijklmnopqrstuv and AIzaSyA1234567890abcdefghijklmnop "
            "Authorization: Bearer abc.def.ghijklmnop x-goog-api-key: ZZZZ1234")
    cleaned = ls.redact(text)
    for leaked in ("my-very-secret-key-123", "gsk_abcdefghij", "AIzaSyA1234567890", "abc.def.ghijklmnop", "ZZZZ1234"):
        assert leaked not in cleaned
    assert cleaned.count("[REDACTED]") >= 4


def test_log_file_never_contains_keys_even_in_tracebacks(tmp_path: Path):
    ls._configured = False
    for handler in list(logging.getLogger("my_ai_agent").handlers):
        logging.getLogger("my_ai_agent").removeHandler(handler)
    path = ls.configure_logging(tmp_path)
    ls.register_secret("topsecretvalue987654")
    log = logging.getLogger("my_ai_agent.test")
    try:
        raise RuntimeError("failed with key topsecretvalue987654")
    except RuntimeError:
        log.exception("request failed gsk_abcdefghijklmnopqrstuv")
    for handler in logging.getLogger("my_ai_agent").handlers:
        handler.flush()
    content = path.read_text(encoding="utf-8")
    assert "topsecretvalue987654" not in content and "gsk_abcdef" not in content
    assert "request failed" in content and "[REDACTED]" in content
