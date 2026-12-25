import logging

from my_ai_agent.infrastructure import trace
from my_ai_agent.infrastructure.logging_setup import configure_logging, redact, register_secret


def test_trace_records_tool_call_and_hides_keys(tmp_path):
    from my_ai_agent.core.tools.execution import ToolExecutionService

    assert getattr(ToolExecutionService.request, "_traced", False)
    path = configure_logging()
    register_secret("supersecretvalue123")
    trace.event("probe", key="supersecretvalue123", text="سلام")
    for handler in logging.getLogger("my_ai_agent").handlers:
        handler.flush()
    text = path.read_text(encoding="utf-8")
    assert "probe" in text and "سلام" in text and "supersecretvalue123" not in text
    assert redact("supersecretvalue123") == "[REDACTED]"
