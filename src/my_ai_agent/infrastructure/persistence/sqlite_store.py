from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from threading import RLock
from typing import Any

from my_ai_agent.core.application.models import AppEvent, AgentTask, Conversation, ConversationMessage, TaskStatus


def _dt(value: datetime) -> str:
    return value.isoformat()


def _parse_dt(value: str) -> datetime:
    return datetime.fromisoformat(value)


class SQLiteStore:
    """SQLite persistence for conversations and an append-only application event log."""

    def __init__(self, database_path: str | Path) -> None:
        self.path = Path(database_path).expanduser()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def _initialize(self) -> None:
        with self._lock, self._connect() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS conversations (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS messages (
                    id TEXT PRIMARY KEY,
                    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    metadata_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_messages_conversation
                    ON messages(conversation_id, created_at);
                CREATE TABLE IF NOT EXISTS tasks (
                    id TEXT PRIMARY KEY,
                    description TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    result TEXT,
                    error TEXT,
                    metadata_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_tasks_updated ON tasks(updated_at);
                CREATE TABLE IF NOT EXISTS app_events (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    occurred_at TEXT NOT NULL,
                    conversation_id TEXT,
                    task_id TEXT,
                    payload_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_events_time ON app_events(occurred_at);
                CREATE TABLE IF NOT EXISTS request_metrics (
                    id TEXT PRIMARY KEY,
                    started_at TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    model TEXT NOT NULL,
                    model_ms REAL NOT NULL,
                    tokens_in INTEGER NOT NULL,
                    tokens_out INTEGER NOT NULL,
                    total_ms REAL NOT NULL,
                    failover_count INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    task_id TEXT,
                    conversation_id TEXT,
                    payload_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_metrics_started ON request_metrics(started_at);
                """
            )

    def save_conversation(self, conversation: Conversation) -> None:
        with self._lock, self._connect() as db:
            db.execute(
                "INSERT INTO conversations(id,title,created_at,updated_at) VALUES(?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET title=excluded.title, updated_at=excluded.updated_at",
                (conversation.id, conversation.title, _dt(conversation.created_at), _dt(conversation.updated_at)),
            )
            for message in conversation.messages:
                db.execute(
                    "INSERT INTO messages(id,conversation_id,role,content,created_at,metadata_json) "
                    "VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET content=excluded.content, metadata_json=excluded.metadata_json",
                    (message.id, conversation.id, message.role, message.content, _dt(message.created_at), json.dumps(message.metadata, ensure_ascii=False)),
                )

    def load_conversation(self, conversation_id: str) -> Conversation | None:
        with self._lock, self._connect() as db:
            row = db.execute("SELECT * FROM conversations WHERE id=?", (conversation_id,)).fetchone()
            if row is None:
                return None
            conversation = Conversation(
                id=row["id"], title=row["title"],
                created_at=_parse_dt(row["created_at"]), updated_at=_parse_dt(row["updated_at"]),
            )
            messages = db.execute(
                "SELECT * FROM messages WHERE conversation_id=? ORDER BY created_at, rowid",
                (conversation_id,),
            ).fetchall()
            conversation.messages = [
                ConversationMessage(
                    id=item["id"], role=item["role"], content=item["content"],
                    created_at=_parse_dt(item["created_at"]),
                    metadata=json.loads(item["metadata_json"]),
                ) for item in messages
            ]
            return conversation

    def list_conversations(self, limit: int = 100) -> list[dict[str, Any]]:
        if not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        with self._lock, self._connect() as db:
            rows = db.execute(
                "SELECT id,title,created_at,updated_at FROM conversations ORDER BY updated_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(row) for row in rows]


    def save_task(self, task: AgentTask) -> None:
        with self._lock, self._connect() as db:
            db.execute(
                "INSERT INTO tasks(id,description,status,created_at,updated_at,result,error,metadata_json) "
                "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                "description=excluded.description,status=excluded.status,updated_at=excluded.updated_at,"
                "result=excluded.result,error=excluded.error,metadata_json=excluded.metadata_json",
                (task.id, task.description, task.status.value, _dt(task.created_at),
                 _dt(task.updated_at), task.result, task.error,
                 json.dumps(task.metadata, ensure_ascii=False, default=str)),
            )

    def load_tasks(self, limit: int = 200) -> list[AgentTask]:
        if not 1 <= limit <= 2000:
            raise ValueError("limit must be between 1 and 2000")
        with self._lock, self._connect() as db:
            rows = db.execute("SELECT * FROM tasks ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        tasks: list[AgentTask] = []
        for row in rows:
            status = TaskStatus(row["status"])
            error = row["error"]
            updated_at = _parse_dt(row["updated_at"])
            if status in {TaskStatus.QUEUED, TaskStatus.PLANNING, TaskStatus.RUNNING, TaskStatus.AWAITING_APPROVAL}:
                status = TaskStatus.FAILED
                error = "اجرای این وظیفه با بسته‌شدن برنامه قطع شد؛ برای ادامه، درخواست را دوباره اجرا کن."
                updated_at = datetime.now(updated_at.tzinfo)
            tasks.append(AgentTask(
                id=row["id"], description=row["description"], status=status,
                created_at=_parse_dt(row["created_at"]), updated_at=updated_at,
                result=row["result"], error=error,
                metadata=json.loads(row["metadata_json"]),
            ))
        return tasks

    def list_tasks(self, limit: int = 200) -> list[dict[str, Any]]:
        if not 1 <= limit <= 2000:
            raise ValueError("limit must be between 1 and 2000")
        with self._lock, self._connect() as db:
            rows = db.execute(
                "SELECT id,description,status,created_at,updated_at,result,error FROM tasks "
                "ORDER BY updated_at DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(row) for row in rows]

    def add_request_metrics(self, record: dict[str, Any]) -> None:
        """Persist one request's timing/usage record (additive table; existing data is untouched)."""
        details = {key: record.get(key) for key in
                   ("tool_timings", "generations", "failover_reasons", "error")}
        with self._lock, self._connect() as db:
            db.execute(
                "INSERT OR REPLACE INTO request_metrics(id,started_at,provider,model,model_ms,tokens_in,tokens_out,"
                "total_ms,failover_count,status,task_id,conversation_id,payload_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (record["request_id"], record["started_at"], record.get("provider", ""), record.get("model", ""),
                 float(record.get("model_ms", 0)), int(record.get("tokens_in", 0)), int(record.get("tokens_out", 0)),
                 float(record.get("total_ms", 0)), int(record.get("failover_count", 0)), record.get("status", ""),
                 record.get("task_id"), record.get("conversation_id"),
                 json.dumps(details, ensure_ascii=False, default=str)),
            )

    def list_request_metrics(self, limit: int = 200) -> list[dict[str, Any]]:
        if not 1 <= limit <= 5000:
            raise ValueError("limit must be between 1 and 5000")
        with self._lock, self._connect() as db:
            rows = db.execute("SELECT * FROM request_metrics ORDER BY started_at DESC, rowid DESC LIMIT ?",
                              (limit,)).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item.update(json.loads(item.pop("payload_json")))
            result.append(item)
        return result

    def append_event(self, event: AppEvent) -> None:
        with self._lock, self._connect() as db:
            db.execute(
                "INSERT OR IGNORE INTO app_events(id,name,occurred_at,conversation_id,task_id,payload_json) VALUES(?,?,?,?,?,?)",
                (event.id, event.name, _dt(event.occurred_at), event.conversation_id,
                 event.task_id, json.dumps(event.payload, ensure_ascii=False, default=str)),
            )

    def recent_events(self, limit: int = 200, *, name_contains: str | None = None,
                      task_id: str | None = None, conversation_id: str | None = None) -> list[dict[str, Any]]:
        """Read the append-only audit log with optional exact task/conversation and name filters."""
        if not 1 <= limit <= 5000:
            raise ValueError("limit must be between 1 and 5000")
        clauses: list[str] = []
        values: list[Any] = []
        if name_contains:
            clauses.append("name LIKE ?")
            values.append(f"%{name_contains.strip()}%")
        if task_id:
            clauses.append("task_id=?")
            values.append(task_id)
        if conversation_id:
            clauses.append("conversation_id=?")
            values.append(conversation_id)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self._lock, self._connect() as db:
            rows = db.execute(
                f"SELECT * FROM app_events{where} ORDER BY occurred_at DESC, rowid DESC LIMIT ?",
                (*values, limit),
            ).fetchall()
            result = []
            for row in rows:
                item = dict(row)
                item["payload"] = json.loads(item.pop("payload_json"))
                result.append(item)
            return result
