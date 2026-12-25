"""Structured TODO / planning tool so the agent can track multi-step work visibly in the UI."""
from __future__ import annotations

from dataclasses import dataclass
from threading import RLock
from typing import Any

from my_ai_agent.core.application.event_bus import EventBus
from my_ai_agent.core.application.models import AppEvent
from my_ai_agent.core.security.permissions import ActionRisk
from my_ai_agent.core.tools.base import ToolResult, ToolSpec

VALID_STATUSES = frozenset({"pending", "in_progress", "done", "failed", "skipped"})


@dataclass(frozen=True, slots=True)
class PlanItem:
    id: str
    title: str
    status: str = "pending"


class UpdatePlanTool:
    def __init__(self, events: EventBus | None = None) -> None:
        self._events = events
        self._lock = RLock()
        self._items: list[PlanItem] = []

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            "update_plan",
            "Create or update the structured TODO/plan checklist for a multi-step task. Each step has id, title, and status (pending|in_progress|done|failed|skipped).",
            ActionRisk.READ,
        )

    def current_items(self) -> list[dict[str, str]]:
        with self._lock:
            return [{"id": i.id, "title": i.title, "status": i.status} for i in self._items]

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        raw_steps = arguments.get("steps")
        if not isinstance(raw_steps, list) or not raw_steps:
            return ToolResult(False, "steps must be a non-empty list of {id, title, status} objects.")
        parsed: list[PlanItem] = []
        for idx, item in enumerate(raw_steps[:30], 1):
            if not isinstance(item, dict):
                continue
            title = str(item.get("title", "")).strip()
            if not title:
                continue
            status = str(item.get("status", "pending")).strip().lower()
            if status not in VALID_STATUSES:
                status = "pending"
            step_id = str(item.get("id") or f"step-{idx}").strip()
            parsed.append(PlanItem(step_id, title[:200], status))
        if not parsed:
            return ToolResult(False, "No valid plan steps were provided.")
        with self._lock:
            self._items = parsed
        payload = [{"id": i.id, "title": i.title, "status": i.status} for i in parsed]
        if self._events is not None:
            self._events.publish(AppEvent("agent.plan_updated", payload={"steps": payload}))
        icons = {"pending": "○", "in_progress": "◐", "done": "✔", "failed": "✘", "skipped": "—"}
        summary = "\n".join(f"{icons.get(i.status, '○')} [{i.status}] {i.title}" for i in parsed)
        return ToolResult(True, "برنامه به‌روزرسانی شد:\n" + summary, {"steps": payload})
