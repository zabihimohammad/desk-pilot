"""SQLite-backed scheduled automations and agent tools for recurring tasks."""
from __future__ import annotations

import sqlite3
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from my_ai_agent.core.security.permissions import ActionRisk
from my_ai_agent.core.tools.base import ToolResult, ToolSpec


@dataclass(slots=True)
class AutomationJob:
    job_id: str
    name: str
    prompt: str
    interval_minutes: int
    enabled: bool = True
    last_run_ts: float = 0.0
    last_status: str = ""


class AutomationStore:
    """Persist scheduled automation jobs in SQLite and find due jobs."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS automations (
                    job_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    prompt TEXT NOT NULL,
                    interval_minutes INTEGER NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    last_run_ts REAL NOT NULL DEFAULT 0.0,
                    last_status TEXT NOT NULL DEFAULT ''
                )"""
            )

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self.db_path), timeout=10)

    def create(self, name: str, prompt: str, interval_minutes: int, *, enabled: bool = True) -> AutomationJob:
        clean_name = name.strip()[:80]
        clean_prompt = prompt.strip()[:4000]
        mins = max(1, min(10_080, int(interval_minutes)))
        job = AutomationJob(
            job_id=f"auto-{uuid.uuid4().hex[:8]}",
            name=clean_name,
            prompt=clean_prompt,
            interval_minutes=mins,
            enabled=enabled,
            last_run_ts=0.0,
            last_status="pending",
        )
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO automations (job_id, name, prompt, interval_minutes, enabled, last_run_ts, last_status) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (job.job_id, job.name, job.prompt, job.interval_minutes, int(job.enabled), job.last_run_ts, job.last_status),
            )
        return job

    def list_jobs(self) -> list[AutomationJob]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT job_id, name, prompt, interval_minutes, enabled, last_run_ts, last_status "
                "FROM automations ORDER BY name"
            ).fetchall()
        return [
            AutomationJob(r[0], r[1], r[2], int(r[3]), bool(r[4]), float(r[5]), str(r[6]))
            for r in rows
        ]

    def delete(self, job_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM automations WHERE job_id = ?", (job_id,))
            return cur.rowcount > 0

    def due_jobs(self, now: float | None = None) -> list[AutomationJob]:
        ts = time.time() if now is None else now
        return [
            j for j in self.list_jobs()
            if j.enabled and (j.last_run_ts == 0.0 or (ts - j.last_run_ts) >= j.interval_minutes * 60)
        ]

    def mark_ran(self, job_id: str, status: str, now: float | None = None) -> None:
        ts = time.time() if now is None else now
        with self._connect() as conn:
            conn.execute(
                "UPDATE automations SET last_run_ts = ?, last_status = ? WHERE job_id = ?",
                (ts, status[:200], job_id),
            )


class CreateAutomationTool:
    def __init__(self, store: AutomationStore) -> None:
        self.store = store

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            "create_automation",
            "Create a recurring scheduled automation job (interval_minutes >= 1) that runs a prompt automatically.",
            ActionRisk.WRITE,
        )

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        name = str(arguments.get("name", "")).strip()
        prompt = str(arguments.get("prompt", "")).strip()
        if not name or not prompt:
            return ToolResult(False, "Both 'name' and 'prompt' are required.")
        try:
            mins = int(arguments.get("interval_minutes", 60))
        except (TypeError, ValueError):
            return ToolResult(False, "'interval_minutes' must be an integer.")
        job = self.store.create(name, prompt, mins)
        return ToolResult(
            True,
            f"Scheduled automation created: {job.job_id} ('{job.name}' every {job.interval_minutes} min)",
            {"job_id": job.job_id, "interval_minutes": job.interval_minutes},
        )


class ListAutomationsTool:
    def __init__(self, store: AutomationStore) -> None:
        self.store = store

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec("list_automations", "List all configured scheduled automation jobs.", ActionRisk.READ)

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        jobs = self.store.list_jobs()
        if not jobs:
            return ToolResult(True, "هیچ اتوماسیون زمان‌بندی‌شده‌ای ثبت نشده است.", {"count": 0})
        lines = [
            f"- {j.job_id} | {j.name} | every {j.interval_minutes}m | {'enabled' if j.enabled else 'paused'} | {j.last_status}"
            for j in jobs
        ]
        return ToolResult(True, "\n".join(lines), {"count": len(jobs)})


class DeleteAutomationTool:
    def __init__(self, store: AutomationStore) -> None:
        self.store = store

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec("delete_automation", "Delete a scheduled automation job by job_id.", ActionRisk.WRITE)

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        job_id = str(arguments.get("job_id", "")).strip()
        if not job_id:
            return ToolResult(False, "job_id is required.")
        if not self.store.delete(job_id):
            return ToolResult(False, f"Automation not found: {job_id}")
        return ToolResult(True, f"Deleted automation: {job_id}", {"job_id": job_id})
