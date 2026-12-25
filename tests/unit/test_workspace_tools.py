from pathlib import Path

import pytest

from my_ai_agent.app.bootstrap import build_services
from my_ai_agent.core.tools.workspace_tools import ListFilesTool, ReadFileTool, SearchFilesTool, WriteFileTool


def test_registered_workspace_tools_and_read_search(tmp_path: Path) -> None:
    (tmp_path / "notes").mkdir()
    (tmp_path / "notes" / "todo.txt").write_text("RF study\nantenna design\n", encoding="utf-8")
    services = build_services(tmp_path)
    assert {"list_files", "read_file", "search_files", "write_file"}.issubset(services.tools.names())
    listing = services.tool_execution.request("list_files", {"path": "notes"})
    assert listing.result and "todo.txt" in listing.result.content
    reading = services.tool_execution.request("read_file", {"path": "notes/todo.txt"})
    assert reading.result and "RF study" in reading.result.content
    search = services.tool_execution.request("search_files", {"query": "antenna"})
    assert search.result and "todo.txt:2" in search.result.content


def test_write_requires_approval_and_is_one_time(tmp_path: Path) -> None:
    services = build_services(tmp_path)
    pending = services.tool_execution.request("write_file", {"path": "drafts/new.txt", "content": "hello"})
    assert pending.status == "awaiting_approval"
    assert not (tmp_path / "drafts" / "new.txt").exists()
    assert pending.approval is not None
    completed = services.tool_execution.approve(pending.approval.approval_id)
    assert completed.status == "completed"
    assert (tmp_path / "drafts" / "new.txt").read_text(encoding="utf-8") == "hello"
    replay = services.tool_execution.approve(pending.approval.approval_id)
    assert replay.status == "denied"


def test_rejected_write_does_not_change_file(tmp_path: Path) -> None:
    target = tmp_path / "keep.txt"
    target.write_text("original", encoding="utf-8")
    services = build_services(tmp_path)
    pending = services.tool_execution.request("write_file", {"path": "keep.txt", "content": "changed"})
    assert pending.approval is not None
    assert services.tool_execution.reject(pending.approval.approval_id)
    assert target.read_text(encoding="utf-8") == "original"


def test_tools_reject_paths_outside_workspace(tmp_path: Path) -> None:
    services = build_services(tmp_path)
    with pytest.raises(ValueError):
        services.tool_execution.request("read_file", {"path": "../secret.txt"})
    with pytest.raises(ValueError):
        services.tool_execution.request("write_file", {"path": "../outside.txt", "content": "x"})


def test_read_file_rejects_binary_and_large_file(tmp_path: Path) -> None:
    (tmp_path / "binary.bin").write_bytes(b"\xff\xfe")
    (tmp_path / "large.txt").write_text("x" * 20, encoding="utf-8")
    from my_ai_agent.core.security.workspace import Workspace
    assert not ReadFileTool(Workspace(tmp_path), max_bytes=10).execute({"path": "large.txt"}).ok
    assert not ReadFileTool(Workspace(tmp_path)).execute({"path": "binary.bin"}).ok


def test_tool_actions_are_recorded_in_sqlite_event_log(tmp_path: Path) -> None:
    services = build_services(tmp_path)
    pending = services.tool_execution.request("write_file", {"path": "audit.txt", "content": "ok"})
    assert pending.approval is not None
    services.tool_execution.approve(pending.approval.approval_id)
    names = [event["name"] for event in services.store.recent_events()]
    assert "tool.approval_requested" in names
    assert "tool.approval_resolved" in names


def test_write_approval_revalidates_symlink_boundary(tmp_path: Path):
    import pytest
    from my_ai_agent.core.security.workspace import WorkspaceViolation

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("keep", encoding="utf-8")
    services = build_services(workspace)
    pending = services.tool_execution.request(
        "write_file", {"path": "target.txt", "content": "must not escape"}
    )
    assert pending.approval is not None
    try:
        (workspace / "target.txt").symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    with pytest.raises(WorkspaceViolation):
        services.tool_execution.approve(pending.approval.approval_id)
    assert outside.read_text(encoding="utf-8") == "keep"


def test_file_info_reports_metadata_without_exposing_absolute_path(tmp_path: Path) -> None:
    target = tmp_path / "notes.txt"
    target.write_text("hello", encoding="utf-8")
    services = build_services(tmp_path)
    result = services.tool_execution.request("file_info", {"path": "notes.txt"})
    assert result.result and result.result.ok
    assert result.result.metadata["kind"] == "file"
    assert result.result.metadata["size_bytes"] == 5
    assert result.result.metadata["path"] == "notes.txt"
    assert str(tmp_path) not in result.result.content


def test_create_directory_requires_approval_and_stays_in_workspace(tmp_path: Path) -> None:
    services = build_services(tmp_path)
    pending = services.tool_execution.request("create_directory", {"path": "reports/2026"})
    assert pending.status == "awaiting_approval"
    assert not (tmp_path / "reports").exists()
    assert pending.approval is not None
    completed = services.tool_execution.approve(pending.approval.approval_id)
    assert completed.result and completed.result.ok
    assert (tmp_path / "reports" / "2026").is_dir()


def test_create_directory_rejects_workspace_escape(tmp_path: Path) -> None:
    services = build_services(tmp_path)
    with pytest.raises(ValueError):
        services.tool_execution.request("create_directory", {"path": "../outside"})


def test_atomic_write_preserves_original_when_replace_fails(tmp_path: Path, monkeypatch) -> None:
    from my_ai_agent.core.tools.workspace_tools import WriteFileTool
    from my_ai_agent.core.security.workspace import Workspace

    target = tmp_path / "safe.txt"
    target.write_text("original", encoding="utf-8")
    tool = WriteFileTool(Workspace(tmp_path))

    def fail_replace(_source, _destination):
        raise OSError("simulated replace failure")

    monkeypatch.setattr("my_ai_agent.core.tools.workspace_tools.os.replace", fail_replace)
    result = tool.execute({"path": "safe.txt", "content": "replacement"})
    assert not result.ok
    assert target.read_text(encoding="utf-8") == "original"
    assert list(tmp_path.glob(".safe.txt.*.tmp")) == []


def test_pending_approvals_are_inspectable_without_mutating_internal_arguments(tmp_path: Path) -> None:
    services = build_services(tmp_path)
    pending = services.tool_execution.request(
        "write_file", {"path": "safe.txt", "content": "original"}
    )
    assert pending.approval is not None
    listed = services.tool_execution.pending_approvals()
    assert len(listed) == 1
    listed[0].arguments["content"] = "tampered"
    completed = services.tool_execution.approve(pending.approval.approval_id)
    assert completed.result and completed.result.ok
    assert (tmp_path / "safe.txt").read_text(encoding="utf-8") == "original"


def test_tool_execution_audit_records_start_and_completion_without_file_contents(tmp_path: Path) -> None:
    services = build_services(tmp_path)
    services.tool_execution.request("list_files", {})
    events = services.store.recent_events()
    names = [event["name"] for event in events]
    assert "tool.execution_started" in names
    assert "tool.executed" in names
    serialized = str(events)
    assert "content" not in serialized
    assert str(tmp_path) not in serialized
