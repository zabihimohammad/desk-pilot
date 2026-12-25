"""AgentWorker end to end (no network): failover, audit events, persisted metrics, UI signals."""
import pytest

pytest.importorskip("PySide6")
from _fakes import FakeProvider, reply
from PySide6.QtCore import QCoreApplication

from my_ai_agent.app.bootstrap import build_services
from my_ai_agent.core.agent import AgentEngine
from my_ai_agent.core.routing.config import RoutingConfig
from my_ai_agent.core.routing.router import Candidate
from my_ai_agent.infrastructure.providers.http_providers import ProviderRequestError
from my_ai_agent.monitoring.usage import UsageTracker
from my_ai_agent.ui.desktop import AgentWorker


def run_worker(tmp_path, primary, secondary, routing=None):
    services = build_services(tmp_path)
    usage = UsageTracker()
    engine = AgentEngine(services.tools, services.tool_execution)
    worker = AgentWorker("Groq", "m1", "k" * 12, [{"role": "user", "content": "سلام"}], engine, "task-1",
                         fallbacks=[("Gemini", "m2", "k" * 12)], routing=routing or RoutingConfig(),
                         services=services, usage=usage, conversation_id="conv-1")
    worker._build_candidates = lambda: [Candidate("groq", primary, "m1"), Candidate("gemini", secondary, "m2")]
    seen = {"route": [], "finished": [], "failed": [], "record": [], "state": []}
    worker.route_event.connect(lambda *a: seen["route"].append(a))
    worker.finished.connect(seen["finished"].append)
    worker.failed.connect(seen["failed"].append)
    worker.request_finished.connect(seen["record"].append)
    worker.agent_state.connect(seen["state"].append)
    worker.run()
    return services, usage, seen


def test_failover_is_reported_audited_and_persisted(tmp_path):
    QCoreApplication.instance() or QCoreApplication([])
    primary = FakeProvider("groq", [ProviderRequestError("HTTP 429: slow", status_code=429, retry_after=5)])
    secondary = FakeProvider("gemini", [reply("پاسخ از پشتیبان", "gemini")])
    services, usage, seen = run_worker(tmp_path, primary, secondary)
    assert seen["finished"] == ["پاسخ از پشتیبان"] and not seen["failed"]
    assert seen["route"][0][0] == "failover" and seen["route"][0][1] == "gemini" and "429" in seen["route"][0][2]
    row = services.store.list_request_metrics()[0]
    assert row["status"] == "completed" and row["provider"] == "gemini" and row["failover_count"] == 1
    assert row["task_id"] == "task-1" and row["conversation_id"] == "conv-1"
    names = [e["name"] for e in services.store.recent_events(50)]
    assert "route.failover" in names and "request.completed" in names
    assert usage.summary()["requests"] == 1 and seen["state"][-1] == "بیکار"


def test_auth_error_is_surfaced_without_switching_and_is_still_recorded(tmp_path):
    primary = FakeProvider("groq", [ProviderRequestError("HTTP 401: invalid api key", status_code=401)])
    secondary = FakeProvider("gemini", [reply("نباید برسد")])
    services, usage, seen = run_worker(tmp_path, primary, secondary)
    assert seen["failed"] and "401" in seen["failed"][0] and not seen["finished"]
    assert secondary.calls == [] and not seen["route"]
    row = services.store.list_request_metrics()[0]
    assert row["status"] == "failed" and row["failover_count"] == 0 and "401" in row["error"]


def test_error_text_shown_to_the_user_never_contains_the_key(tmp_path):
    from my_ai_agent.infrastructure.logging_setup import register_secret
    key = "gsk_realkeyrealkeyrealkey1"
    register_secret(key)
    primary = FakeProvider("groq", [ProviderRequestError(f"HTTP 401: bad key {key}", status_code=401)])
    _, _, seen = run_worker(tmp_path, primary, FakeProvider("gemini", [reply("x")]))
    assert key not in seen["failed"][0] and "[REDACTED]" in seen["failed"][0]
