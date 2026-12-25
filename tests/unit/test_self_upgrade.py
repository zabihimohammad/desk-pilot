from pathlib import Path

from my_ai_agent.core.security.permissions import PermissionPolicy
from my_ai_agent.core.security.workspace import Workspace
from my_ai_agent.core.tools.self_upgrade import (
    PrepareSelfUpgradeTool, WriteUpgradeFileTool, ValidateAndPackageUpgradeTool,
)
from my_ai_agent.core.tools.system_tools import InspectSystemTool, ListProcessesTool, FindWorkspaceFilesTool


def test_prepare_upgrade_creates_isolated_snapshot(tmp_path: Path):
    workspace = Workspace(tmp_path)
    result = PrepareSelfUpgradeTool(workspace).execute({"goal": "Add a feature"})
    assert result.ok
    project = Path(result.metadata["project_path"])
    assert (project / "pyproject.toml").is_file()
    assert (project / "src" / "my_ai_agent").is_dir()
    assert "staged" in (project.parent / "upgrade.json").read_text(encoding="utf-8")


def test_upgrade_writer_rejects_path_traversal_and_backs_up(tmp_path: Path):
    workspace = Workspace(tmp_path)
    build = "20260101-000000-abcdef"
    project = workspace.resolve(f".agent_updates/builds/{build}/project")
    project.mkdir(parents=True)
    (project / "hello.py").write_text("old", encoding="utf-8")
    writer = WriteUpgradeFileTool(workspace)
    denied = writer.execute({"build_id": build, "path": "../escape.py", "content": "bad"})
    assert not denied.ok
    saved = writer.execute({"build_id": build, "path": "hello.py", "content": "new"})
    assert saved.ok
    assert (project / "hello.py").read_text(encoding="utf-8") == "new"
    assert workspace.resolve(f".agent_updates/backups/{build}/hello.py.bak").read_text(encoding="utf-8") == "old"


def test_upgrade_validation_packages_only_valid_project(tmp_path: Path):
    workspace = Workspace(tmp_path)
    build = "20260101-000001-abcdef"
    project = workspace.resolve(f".agent_updates/builds/{build}/project")
    (project / "src" / "sample").mkdir(parents=True)
    (project / "src" / "sample" / "__init__.py").write_text("VALUE = 1\n", encoding="utf-8")
    (project / "pyproject.toml").write_text("[project]\nname='sample'\nversion='1.0'\n", encoding="utf-8")
    result = ValidateAndPackageUpgradeTool(workspace).execute({"build_id": build})
    assert result.ok
    assert Path(result.metadata["archive"]).is_file()


def test_read_only_system_tools(tmp_path: Path):
    assert InspectSystemTool().execute({}).ok
    assert ListProcessesTool().execute({"limit": 2}).ok
    (tmp_path / "alpha.txt").write_text("x", encoding="utf-8")
    result = FindWorkspaceFilesTool(Workspace(tmp_path)).execute({"pattern": "*.txt"})
    assert result.ok and "alpha.txt" in result.content
