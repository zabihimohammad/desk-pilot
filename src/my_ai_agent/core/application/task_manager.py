from __future__ import annotations

from threading import RLock
import json

from my_ai_agent.core.application.event_bus import EventBus
from my_ai_agent.core.application.models import AgentTask, AppEvent, TaskStatus, TERMINAL_TASK_STATUSES, utc_now


class TaskNotFoundError(KeyError):
    pass


class InvalidTaskTransition(ValueError):
    pass


_ALLOWED: dict[TaskStatus, set[TaskStatus]] = {
    TaskStatus.QUEUED: {TaskStatus.PLANNING, TaskStatus.RUNNING, TaskStatus.CANCELLED, TaskStatus.FAILED},
    TaskStatus.PLANNING: {TaskStatus.RUNNING, TaskStatus.AWAITING_APPROVAL, TaskStatus.CANCELLED, TaskStatus.FAILED},
    TaskStatus.RUNNING: {TaskStatus.AWAITING_APPROVAL, TaskStatus.COMPLETED, TaskStatus.CANCELLED, TaskStatus.FAILED},
    TaskStatus.AWAITING_APPROVAL: {TaskStatus.RUNNING, TaskStatus.CANCELLED, TaskStatus.FAILED},
    TaskStatus.COMPLETED: set(),
    TaskStatus.FAILED: set(),
    TaskStatus.CANCELLED: set(),
}


class TaskManager:
    def __init__(self, events: EventBus, store=None) -> None:
        self._events = events
        self._store = store
        self._tasks: dict[str, AgentTask] = {}
        self._lock = RLock()
        if self._store is not None:
            for task in self._store.load_tasks():
                self._tasks[task.id] = task
                # Persist recovery state for interrupted tasks.
                self._store.save_task(task)

    def create(self, description: str, *, metadata: dict | None = None) -> AgentTask:
        if not description.strip():
            raise ValueError("Task description cannot be empty")
        task = AgentTask(description=description.strip(), metadata=dict(metadata or {}))
        with self._lock:
            self._tasks[task.id] = task
        if self._store is not None:
            self._store.save_task(task)
        self._emit("task.created", task)
        return task

    def get(self, task_id: str) -> AgentTask:
        with self._lock:
            try:
                return self._tasks[task_id]
            except KeyError as exc:
                raise TaskNotFoundError(task_id) from exc

    def list(self) -> list[AgentTask]:
        with self._lock:
            return sorted(self._tasks.values(), key=lambda item: item.created_at)

    def transition(
        self, task_id: str, status: TaskStatus, *, result: str | None = None,
        error: str | None = None,
    ) -> AgentTask:
        with self._lock:
            task = self.get(task_id)
            if status not in _ALLOWED[task.status]:
                raise InvalidTaskTransition(f"Cannot transition task from {task.status} to {status}")
            task.status = status
            task.updated_at = utc_now()
            if result is not None:
                task.result = result
            if error is not None:
                task.error = error
            snapshot = AgentTask(
                description=task.description, id=task.id, status=task.status,
                created_at=task.created_at, updated_at=task.updated_at,
                result=task.result, error=task.error, metadata=dict(task.metadata),
            )
        if self._store is not None:
            self._store.save_task(snapshot)
        self._emit("task.status_changed", snapshot)
        return snapshot


    def checkpoint(self, task_id: str, payload: dict) -> AgentTask:
        """Persist a bounded, JSON-safe execution checkpoint for explicit recovery."""
        if not isinstance(payload, dict):
            raise TypeError("checkpoint payload must be a dictionary")
        try:
            encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)
        except (TypeError, ValueError) as exc:
            raise ValueError("checkpoint payload is not JSON serializable") from exc
        if len(encoded.encode("utf-8")) > 2_000_000:
            raise ValueError("checkpoint exceeds the 2 MB safety limit")
        with self._lock:
            task = self.get(task_id)
            task.metadata["checkpoint"] = json.loads(encoded)
            task.metadata["checkpoint_updated_at"] = utc_now().isoformat()
            task.updated_at = utc_now()
            snapshot = AgentTask(
                description=task.description, id=task.id, status=task.status,
                created_at=task.created_at, updated_at=task.updated_at,
                result=task.result, error=task.error, metadata=dict(task.metadata),
            )
        if self._store is not None:
            self._store.save_task(snapshot)
        self._emit("task.checkpoint_saved", snapshot)
        return snapshot

    def get_checkpoint(self, task_id: str) -> dict | None:
        with self._lock:
            checkpoint = self.get(task_id).metadata.get("checkpoint")
            return json.loads(json.dumps(checkpoint)) if isinstance(checkpoint, dict) else None

    def requeue_from_checkpoint(self, task_id: str) -> AgentTask:
        """Explicitly requeue a failed task that has a durable checkpoint; never auto-resume."""
        if self.get_checkpoint(task_id) is None:
            raise InvalidTaskTransition("Task has no saved checkpoint to resume from")
        with self._lock:
            current = self.get(task_id)
            if current.status != TaskStatus.FAILED:
                raise InvalidTaskTransition(f"Cannot requeue task from {current.status}")
            current.status = TaskStatus.QUEUED
            current.error = None
            current.result = None
            current.updated_at = utc_now()
            task = AgentTask(
                description=current.description, id=current.id, status=current.status,
                created_at=current.created_at, updated_at=current.updated_at,
                result=current.result, error=current.error, metadata=dict(current.metadata),
            )
        if self._store is not None:
            self._store.save_task(task)
        self._emit("task.requeued_from_checkpoint", task)
        return task

    def cancel(self, task_id: str) -> AgentTask:
        return self.transition(task_id, TaskStatus.CANCELLED)

    def _emit(self, name: str, task: AgentTask) -> None:
        self._events.publish(AppEvent(name=name, task_id=task.id, payload={"status": task.status.value, "description": task.description}))
