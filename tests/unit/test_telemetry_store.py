from pathlib import Path

from my_ai_agent.core.telemetry import RequestRecorder
from my_ai_agent.infrastructure.persistence.sqlite_store import SQLiteStore
from my_ai_agent.monitoring.usage import UsageTracker, summarize_rate_limit


def test_request_metrics_round_trip_and_additive_schema(tmp_path: Path):
    store = SQLiteStore(tmp_path / "db.sqlite3")
    recorder = RequestRecorder().bind(task_id="t1", conversation_id="c1", provider="groq", model="m")
    recorder.record_generation("groq", "m", 120.0, {"prompt_tokens": 7, "completion_tokens": 3})
    recorder.record_tool("read_file", 12.5, True)
    recorder.record_failover("Groq → Gemini | 429")
    record = recorder.finish("completed")
    store.add_request_metrics(record.to_dict())
    rows = store.list_request_metrics()
    assert len(rows) == 1
    row = rows[0]
    assert row["provider"] == "groq" and row["tokens_in"] == 7 and row["tokens_out"] == 3
    assert row["failover_count"] == 1 and row["failover_reasons"] == ["Groq → Gemini | 429"]
    assert row["tool_timings"][0]["name"] == "read_file"
    # reopening an existing database keeps the data (migration is additive)
    assert len(SQLiteStore(tmp_path / "db.sqlite3").list_request_metrics()) == 1


def test_old_database_without_metrics_table_is_upgraded(tmp_path: Path):
    import sqlite3
    path = tmp_path / "old.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE conversations (id TEXT PRIMARY KEY, title TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)")
        db.execute("INSERT INTO conversations VALUES ('c','قدیمی','2026-01-01','2026-01-01')")
    store = SQLiteStore(path)
    assert store.list_request_metrics() == []
    assert store.list_conversations()[0]["title"] == "قدیمی"


def test_usage_tracker_and_rate_limit_summary():
    usage = UsageTracker()
    recorder = RequestRecorder()
    recorder.record_generation("groq", "m", 10, {"prompt_tokens": 5, "completion_tokens": 2})
    usage.add_request(recorder.finish("completed"))
    usage.add_request(recorder.finish("completed"))
    assert usage.summary()["tokens_in"] == 10 and usage.summary()["requests"] == 2
    usage.set_rate_limit("Groq", {"x-ratelimit-remaining-requests": "14", "x-ratelimit-limit-requests": "30",
                                  "x-ratelimit-remaining-tokens": "5900", "x-ratelimit-limit-tokens": "6000"})
    text = usage.rate_limit_text("groq")
    assert "14/30" in text and "5900/6000" in text
    assert summarize_rate_limit({}) is None and usage.rate_limit_text("gemini") is None
