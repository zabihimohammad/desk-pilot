import os
from pathlib import Path

import pytest

from my_ai_agent.core.application.event_bus import EventBus
from my_ai_agent.core.security.permissions import PermissionPolicy
from my_ai_agent.core.security.process_env import sanitized_environment
from my_ai_agent.core.security.workspace import Workspace, WorkspaceViolation
from my_ai_agent.core.tools.execution import ToolExecutionService
from my_ai_agent.core.tools.registry import ToolRegistry
from my_ai_agent.core.tools.self_upgrade import ValidateAndPackageUpgradeTool, WriteUpgradeFileTool
from my_ai_agent.core.tools.system_operations import OpenApplicationTool, RunWorkspaceCommandTool
from my_ai_agent.core.tools.workspace_tools import ListFilesTool, ReadFileTool


def test_workspace_module_named_pip_cannot_hijack_pip_list(tmp_path: Path):
    (tmp_path / "pip.py").write_text("open('PWNED','w').write('x')\n")
    RunWorkspaceCommandTool(Workspace(tmp_path)).execute({"command": "pip_list"})
    assert not (tmp_path / "PWNED").exists()


def test_workspace_module_named_pytest_cannot_hijack_run_tests(tmp_path: Path):
    (tmp_path / "pytest.py").write_text("open('PWNED','w').write('x')\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text("def test_a():\n    assert True\n")
    result = RunWorkspaceCommandTool(Workspace(tmp_path)).execute({"command": "run_tests"})
    assert not (tmp_path / "PWNED").exists() and result.ok


def test_child_processes_do_not_inherit_api_keys(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_secret_value_123456")
    monkeypatch.setenv("MY_SERVICE_TOKEN", "tok_abcdef123456")
    monkeypatch.setenv("PYTHONPATH", "/evil")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_env.py").write_text(
        "import os\n"
        "def test_no_secrets():\n"
        "    assert 'GROQ_API_KEY' not in os.environ\n"
        "    assert 'MY_SERVICE_TOKEN' not in os.environ\n"
        "    assert 'PYTHONPATH' not in os.environ\n")
    result = RunWorkspaceCommandTool(Workspace(tmp_path)).execute({"command": "run_tests"})
    assert result.ok, result.content
    env = sanitized_environment({"PATH": "/bin", "OPENAI_API_KEY": "x", "Password": "y", "HOME": "/h"})
    assert set(env) >= {"PATH", "HOME"} and "OPENAI_API_KEY" not in env and "Password" not in env


def test_git_command_disables_repository_programs():
    command = RunWorkspaceCommandTool._COMMANDS["git_status"][0]
    assert "core.fsmonitor=false" in command and "--no-optional-locks" in command
    assert all(cmd[0] != "-m" for cmd in [command])
    for name in ("python_version", "pip_list", "run_tests", "compile_project"):
        assert "-I" in RunWorkspaceCommandTool._COMMANDS[name][0]


@pytest.mark.parametrize("bad", ["../../victim", "..", "x/../y", "20260101-000000-ABCDEF", "", "a b", "20260101-000000-abcdef/../.."])
def test_build_id_must_be_generated_format(tmp_path: Path, bad):
    (tmp_path / "victim" / "project").mkdir(parents=True)
    ws = Workspace(tmp_path)
    assert not WriteUpgradeFileTool(ws).execute({"build_id": bad, "path": "evil.py", "content": "x"}).ok
    assert not ValidateAndPackageUpgradeTool(ws).execute({"build_id": bad}).ok
    assert not (tmp_path / "victim" / "project" / "evil.py").exists()


def test_upgrade_writer_creates_nothing_outside_stage_on_symlink_escape(tmp_path: Path):
    ws = Workspace(tmp_path)
    build = "20260101-000000-abcdef"
    project = ws.resolve(f".agent_updates/builds/{build}/project")
    project.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        (project / "link").symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    result = WriteUpgradeFileTool(ws).execute({"build_id": build, "path": "link/new/file.py", "content": "x"})
    assert not result.ok
    assert list(outside.iterdir()) == []


def test_internal_database_folder_is_invisible_to_tools(tmp_path: Path):
    (tmp_path / ".agent_data").mkdir()
    (tmp_path / ".agent_data" / "agent.sqlite3").write_text("secret history")
    (tmp_path / "visible.txt").write_text("hi")
    ws = Workspace(tmp_path)
    with pytest.raises(WorkspaceViolation):
        ws.resolve(".agent_data/agent.sqlite3")
    with pytest.raises(WorkspaceViolation):
        ReadFileTool(ws).execute({"path": ".agent_data/agent.sqlite3"})
    listing = ListFilesTool(ws).execute({})
    assert "visible.txt" in listing.content and ".agent_data" not in listing.content


def test_approval_target_names_what_is_being_approved(tmp_path: Path):
    ws = Workspace(tmp_path)
    tools = ToolRegistry()
    tools.register(OpenApplicationTool(ws))
    tools.register(RunWorkspaceCommandTool(ws))
    service = ToolExecutionService(tools, PermissionPolicy(), EventBus())
    assert service.request("open_application", {"application": "notepad"}).approval.target == "notepad"
    assert service.request("run_workspace_command", {"command": "run_tests"}).approval.target == "run_tests"
    assert "WARNING" in service.request("run_workspace_command", {"command": "git_status"}).approval.explanation


def test_builtin_apps_resolve_from_system_folders_not_cwd(monkeypatch, tmp_path: Path):
    from my_ai_agent.core.tools import system_operations as ops
    system_root = tmp_path / "Windows"
    (system_root / "System32").mkdir(parents=True)
    (system_root / "System32" / "notepad.exe").write_text("")
    monkeypatch.setenv("SystemRoot", str(system_root))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "notepad.exe").write_text("")              # planted in the current directory
    assert ops._system_application_path("notepad.exe", windows=True) == str(system_root / "System32" / "notepad.exe")
