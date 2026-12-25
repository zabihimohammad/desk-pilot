from pathlib import Path

from my_ai_agent.app.bootstrap import build_services
from my_ai_agent.core.security.workspace import Workspace
from my_ai_agent.core.tools.system_operations import OpenApplicationTool, RunWorkspaceCommandTool


def test_open_application_requires_approval(tmp_path: Path):
    services = build_services(tmp_path)
    pending = services.tool_execution.request("open_application", {"application": "notepad"})
    assert pending.status == "awaiting_approval"
    assert pending.approval is not None
    assert services.tool_execution.reject(pending.approval.approval_id)


def test_open_application_uses_argument_list_and_no_shell(tmp_path: Path, monkeypatch):
    import my_ai_agent.core.tools.system_operations as module

    captured = {}

    class FakeProcess:
        pid = 4321

    def fake_popen(args, **kwargs):
        captured["args"] = args
        captured.update(kwargs)
        return FakeProcess()

    monkeypatch.setattr(module.shutil, "which", lambda _name: r"C:\Windows\System32\notepad.exe")
    monkeypatch.setattr(module.subprocess, "Popen", fake_popen)
    result = OpenApplicationTool(Workspace(tmp_path)).execute({"application": "notepad"})
    assert result.ok
    assert captured["args"] == [r"C:\Windows\System32\notepad.exe"]
    assert captured["shell"] is False


def test_open_application_rejects_untrusted_executable(tmp_path: Path):
    outside = tmp_path.parent / "untrusted.exe"
    outside.write_bytes(b"not really an executable")
    result = OpenApplicationTool(Workspace(tmp_path)).execute({"application": str(outside)})
    assert not result.ok
    assert "Program Files" in result.content


def test_workspace_command_is_allowlisted_and_approval_gated(tmp_path: Path):
    services = build_services(tmp_path)
    pending = services.tool_execution.request("run_workspace_command", {"command": "python_version"})
    assert pending.status == "awaiting_approval"
    assert pending.approval is not None
    result = services.tool_execution.approve(pending.approval.approval_id)
    assert result.result and result.result.ok
    assert "python_version" in result.result.content


def test_workspace_command_rejects_arbitrary_shell_text(tmp_path: Path):
    result = RunWorkspaceCommandTool(Workspace(tmp_path)).execute({"command": "python --version && del *"})
    assert not result.ok
    assert "Unsupported command" in result.content


def test_workspace_command_only_runs_in_workspace(tmp_path: Path, monkeypatch):
    import my_ai_agent.core.tools.system_operations as module

    seen = {}

    class Completed:
        returncode = 0
        stdout = "ok"
        stderr = ""

    def fake_run(command, **kwargs):
        seen["command"] = command
        seen.update(kwargs)
        return Completed()

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    result = RunWorkspaceCommandTool(Workspace(tmp_path)).execute({"command": "python_version"})
    assert result.ok
    assert seen["cwd"] == tmp_path.resolve()
    assert seen["shell"] is False
    assert seen["timeout"] == 15
