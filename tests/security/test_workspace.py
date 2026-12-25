from pathlib import Path

import pytest

from my_ai_agent.core.security.workspace import Workspace, WorkspaceViolation


def test_resolves_relative_path_inside_workspace(tmp_path: Path) -> None:
    workspace = Workspace(tmp_path)
    assert workspace.resolve("notes/todo.txt") == (tmp_path / "notes/todo.txt").resolve()


def test_rejects_parent_traversal(tmp_path: Path) -> None:
    workspace = Workspace(tmp_path)
    with pytest.raises(WorkspaceViolation):
        workspace.resolve("../outside.txt")


def test_rejects_absolute_path_outside_workspace(tmp_path: Path) -> None:
    workspace = Workspace(tmp_path)
    outside = tmp_path.parent / "outside.txt"
    with pytest.raises(WorkspaceViolation):
        workspace.resolve(outside)


def test_rejects_symlink_escape(tmp_path: Path) -> None:
    outside_dir = tmp_path.parent / f"{tmp_path.name}-outside"
    outside_dir.mkdir()
    link = tmp_path / "escape"
    try:
        link.symlink_to(outside_dir, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation is not permitted on this platform")
    workspace = Workspace(tmp_path)
    with pytest.raises(WorkspaceViolation):
        workspace.resolve("escape/secret.txt")
