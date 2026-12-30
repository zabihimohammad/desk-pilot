"""Tests for on-demand folder permission and open_target approval prompts."""
from __future__ import annotations

from pathlib import Path

import pytest

from my_ai_agent.core.application.event_bus import EventBus
from my_ai_agent.core.security.permissions import AutonomyLevel, PermissionPolicy
from my_ai_agent.core.security.workspace import FolderAccessMode, Workspace, WorkspaceViolation
from my_ai_agent.core.tools.desktop_tools import DesktopControlState, OpenTargetTool
from my_ai_agent.core.tools.execution import ApprovalScope, ToolExecutionService
from my_ai_agent.core.tools.registry import ToolRegistry
from my_ai_agent.core.tools.workspace_tools import WriteFileTool


def _make_service(tmp_path: Path) -> tuple[Workspace, DesktopControlState, ToolExecutionService, list[str]]:
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    ws = Workspace(ws_dir)
    desktop_state = DesktopControlState(enabled=False)
    opened: list[str] = []
    registry = ToolRegistry()
    registry.register(WriteFileTool(ws))
    registry.register(OpenTargetTool(ws, desktop_state, opener=opened.append))
    service = ToolExecutionService(registry, PermissionPolicy(AutonomyLevel.ASK_ALL), EventBus())
    return ws, desktop_state, service, opened


def test_readonly_folder_prompts_and_restores_after_once_approval(tmp_path: Path) -> None:
    ws, _, service, _ = _make_service(tmp_path)
    ro_dir = tmp_path / "Desktop"
    ro_dir.mkdir()
    ws.add_folder(ro_dir, FolderAccessMode.READ_ONLY, label="Desktop")

    target = ro_dir / "note.txt"
    req = service.request("write_file", {"path": str(target), "content": "ok"})
    assert req.status == "awaiting_approval" and req.approval is not None
    assert req.approval.grant_folder == str(ro_dir.resolve())
    assert req.approval.grant_write is True

    res = service.approve(req.approval.approval_id, scope=ApprovalScope.ONCE)
    assert res.status == "completed" and res.result is not None and res.result.ok
    assert target.read_text(encoding="utf-8") == "ok"
    # Restored to READ_ONLY after ONCE approval
    with pytest.raises(WorkspaceViolation):
        ws.resolve(str(target), write=True)


def test_outside_folder_prompts_and_session_keeps_grant(tmp_path: Path) -> None:
    ws, _, service, _ = _make_service(tmp_path)
    ext_dir = tmp_path / "Outside"
    ext_dir.mkdir()
    target = ext_dir / "out.txt"

    req = service.request("write_file", {"path": str(target), "content": "hello"})
    assert req.status == "awaiting_approval" and req.approval is not None
    res = service.approve(req.approval.approval_id, scope=ApprovalScope.SESSION)
    assert res.status == "completed" and res.result is not None and res.result.ok
    assert target.read_text(encoding="utf-8") == "hello"
    # Session grant keeps folder writable
    assert ws.resolve(str(target), write=True) == target.resolve()


def test_protected_internal_folder_still_blocked(tmp_path: Path) -> None:
    ws, _, service, _ = _make_service(tmp_path)
    with pytest.raises(WorkspaceViolation):
        service.request("write_file", {"path": str(ws.root / ".agent_data" / "x.txt"), "content": "bad"})


def test_open_target_prompts_when_desktop_control_off_and_restores_state(tmp_path: Path) -> None:
    ws, desktop_state, service, opened = _make_service(tmp_path)
    assert not desktop_state.is_enabled()

    req = service.request("open_target", {"target": str(ws.root)})
    assert req.status == "awaiting_approval" and req.approval is not None
    assert req.approval.enable_open_target is True

    res = service.approve(req.approval.approval_id, scope=ApprovalScope.ONCE)
    assert res.status == "completed" and res.result is not None and res.result.ok
    assert opened == [str(ws.root.resolve())]
    assert not desktop_state.is_enabled()
