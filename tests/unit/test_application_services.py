from pathlib import Path

import pytest

from my_ai_agent.app.bootstrap import build_services
from my_ai_agent.core.application.models import TaskStatus
from my_ai_agent.core.application.task_manager import InvalidTaskTransition


def test_conversation_round_trip_and_event_log(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    services = build_services(workspace)
    conversation = services.conversations.create()
    services.conversations.add_message(conversation.id, "user", "Build a report")
    services.conversations.add_message(conversation.id, "assistant", "I can help.")

    loaded = services.conversations.get(conversation.id)
    assert loaded is not None
    assert loaded.title == "Build a report"
    assert [m.role for m in loaded.messages] == ["user", "assistant"]
    assert len(services.store.recent_events()) == 2


def test_task_lifecycle_and_persisted_events(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    services = build_services(workspace)
    task = services.tasks.create("Inspect project")
    services.tasks.transition(task.id, TaskStatus.PLANNING)
    services.tasks.transition(task.id, TaskStatus.RUNNING)
    completed = services.tasks.transition(task.id, TaskStatus.COMPLETED, result="ok")

    assert completed.status == TaskStatus.COMPLETED
    assert completed.result == "ok"
    assert len(services.store.recent_events()) == 4

    with pytest.raises(InvalidTaskTransition):
        services.tasks.transition(task.id, TaskStatus.RUNNING)


def test_empty_task_is_rejected(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    services = build_services(workspace)
    with pytest.raises(ValueError):
        services.tasks.create("  ")


def test_conversations_survive_service_restart(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    first = build_services(workspace)
    conversation = first.conversations.create("Persistent chat")
    first.conversations.add_message(conversation.id, "user", "Remember this context")
    first.conversations.add_message(conversation.id, "assistant", "Context saved")

    second = build_services(workspace)
    restored = second.conversations.get(conversation.id)
    assert restored is not None
    assert restored.title == "Persistent chat"
    assert [message.content for message in restored.messages] == ["Remember this context", "Context saved"]


def test_task_state_survives_restart_and_running_task_is_recovered(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    first = build_services(workspace)
    task = first.tasks.create("Long running task", metadata={"provider": "Groq", "model": "test-model"})
    first.tasks.transition(task.id, TaskStatus.RUNNING)

    second = build_services(workspace)
    recovered = second.tasks.get(task.id)
    assert recovered.status == TaskStatus.FAILED
    assert "بسته‌شدن برنامه" in (recovered.error or "")
    assert recovered.metadata["provider"] == "Groq"


def test_completed_task_is_restored_without_status_change(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    first = build_services(workspace)
    task = first.tasks.create("Completed task")
    first.tasks.transition(task.id, TaskStatus.RUNNING)
    first.tasks.transition(task.id, TaskStatus.COMPLETED, result="finished")

    second = build_services(workspace)
    restored = second.tasks.get(task.id)
    assert restored.status == TaskStatus.COMPLETED
    assert restored.result == "finished"


def test_task_checkpoint_persists_and_can_be_explicitly_requeued(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    first = build_services(workspace)
    task = first.tasks.create("Recoverable work")
    first.tasks.transition(task.id, TaskStatus.RUNNING)
    checkpoint = {"version": 1, "iteration": 2, "messages": [{"role": "user", "content": "continue"}]}
    first.tasks.checkpoint(task.id, checkpoint)

    second = build_services(workspace)
    recovered = second.tasks.get(task.id)
    assert recovered.status == TaskStatus.FAILED
    assert second.tasks.get_checkpoint(task.id) == checkpoint

    queued = second.tasks.requeue_from_checkpoint(task.id)
    assert queued.status == TaskStatus.QUEUED
    assert queued.error is None
    assert queued.result is None
    assert second.tasks.get_checkpoint(task.id) == checkpoint


def test_failed_task_without_checkpoint_cannot_be_requeued(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    services = build_services(workspace)
    task = services.tasks.create("No checkpoint")
    services.tasks.transition(task.id, TaskStatus.FAILED, error="stopped")
    with pytest.raises(InvalidTaskTransition):
        services.tasks.requeue_from_checkpoint(task.id)


def test_audit_log_can_filter_by_event_name_and_task(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    services = build_services(workspace)
    task = services.tasks.create("Audit this task")
    services.tasks.transition(task.id, TaskStatus.RUNNING)
    services.tasks.transition(task.id, TaskStatus.COMPLETED, result="ok")
    services.tool_execution.request("list_files", {})

    task_events = services.store.recent_events(task_id=task.id)
    assert task_events
    assert all(item["task_id"] == task.id for item in task_events)
    tool_events = services.store.recent_events(name_contains="tool.")
    assert tool_events
    assert all("tool." in item["name"] for item in tool_events)
    assert len(services.store.recent_events(limit=1)) == 1
