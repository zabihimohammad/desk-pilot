from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from my_ai_agent.core.security.permissions import ActionRisk
from my_ai_agent.core.security.process_env import sanitized_environment
from my_ai_agent.core.security.workspace import Workspace
from my_ai_agent.core.tools.base import ToolResult, ToolSpec


_APPLICATIONS = {
    "notepad": "notepad.exe" if os.name == "nt" else "gedit",
    "calculator": "calc.exe" if os.name == "nt" else "gnome-calculator",
    "explorer": "explorer.exe" if os.name == "nt" else "xdg-open",
    "task_manager": "taskmgr.exe" if os.name == "nt" else "gnome-system-monitor",
}


def _system_application_path(executable: str, *, windows: bool | None = None) -> str:
    """Resolve a built-in application from trusted system folders, never from the CWD."""
    if (os.name == "nt") if windows is None else windows:
        root = os.environ.get("SystemRoot", r"C:\Windows")
        for folder in (Path(root) / "System32", Path(root)):
            candidate = folder / executable
            if candidate.is_file():
                return str(candidate)
        return executable
    return shutil.which(executable) or executable


class OpenApplicationTool:
    """Launch a known desktop app or an explicitly supplied executable under trusted roots."""

    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            "open_application",
            "Launch a known application (notepad, calculator, explorer, task_manager) or an existing executable in the Workspace/Program Files. Requires user approval.",
            ActionRisk.EXECUTE,
        )

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        requested = str(arguments.get("application", "")).strip()
        if not requested:
            return ToolResult(False, "application is required.")
        executable = _APPLICATIONS.get(requested.lower())
        if executable is None:
            candidate = Path(requested).expanduser()
            if not candidate.is_absolute():
                try:
                    candidate = self.workspace.resolve(candidate)
                except ValueError:
                    return ToolResult(False, "Use a known application name or an executable inside Workspace/Program Files.")
            try:
                resolved = candidate.resolve(strict=True)
            except OSError:
                return ToolResult(False, "Executable was not found.")
            trusted_roots = [self.workspace.root]
            if os.name == "nt":
                for env_name in ("ProgramFiles", "ProgramFiles(x86)"):
                    value = os.environ.get(env_name)
                    if value:
                        trusted_roots.append(Path(value).resolve())
            if not any(_is_relative_to(resolved, root) for root in trusted_roots):
                return ToolResult(False, "Executable must be inside Workspace or Program Files.")
            if not resolved.is_file() or resolved.suffix.lower() not in {".exe", ".com"}:
                return ToolResult(False, "Only existing .exe/.com files can be launched.")
            executable = str(resolved)
        else:
            executable = _system_application_path(executable)
        try:
            process = subprocess.Popen([executable], shell=False, close_fds=True)
        except OSError as exc:
            return ToolResult(False, f"Could not launch application: {type(exc).__name__}: {exc}")
        return ToolResult(True, f"Application launch requested: {requested} (PID {process.pid}).", {"application": requested, "pid": process.pid})


def _is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


class RunWorkspaceCommandTool:
    """Run fixed diagnostic/development commands; never accepts arbitrary shell text."""

    _COMMANDS = {
        # "-I" (isolated mode) keeps the Workspace out of sys.path, so a file such as
        # Workspace/pip.py cannot shadow the module being run, and ignores PYTHON* variables.
        "python_version": ([sys.executable, "-I", "--version"], 15),
        "pip_list": ([sys.executable, "-I", "-m", "pip", "list", "--format=columns"], 30),
        "run_tests": ([sys.executable, "-I", "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"], 180),
        "compile_project": ([sys.executable, "-I", "-m", "compileall", "-q", "src"], 60),
        # Repository config can name programs to run (core.fsmonitor, core.pager, ...); disable them.
        "git_status": (["git", "-c", "core.fsmonitor=false", "-c", "core.pager=cat",
                        "--no-optional-locks", "status", "--short", "--branch"], 15),
    }

    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            "run_workspace_command",
            "Run one fixed command in Workspace: python_version, pip_list, run_tests, compile_project, or git_status. No arbitrary shell commands or arguments are accepted. WARNING: run_tests executes the Python code of the Workspace test files (conftest.py/test_*.py) with the user's privileges; approve it only for projects you trust. API keys are removed from the child environment. Requires user approval.",
            ActionRisk.EXECUTE,
        )

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        name = str(arguments.get("command", "")).strip()
        entry = self._COMMANDS.get(name)
        if entry is None:
            return ToolResult(False, "Unsupported command. Allowed: " + ", ".join(self._COMMANDS))
        command, timeout = entry
        if name == "git_status" and shutil.which("git") is None:
            return ToolResult(False, "Git is not installed or not on PATH.")
        try:
            completed = subprocess.run(
                command, cwd=self.workspace.root, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=timeout, check=False,
                shell=False, env=sanitized_environment(),
            )
        except subprocess.TimeoutExpired:
            return ToolResult(False, f"Command timed out after {timeout} seconds.")
        except OSError as exc:
            return ToolResult(False, f"Could not run command: {type(exc).__name__}: {exc}")
        output = (completed.stdout + ("\n" + completed.stderr if completed.stderr else "")).strip()
        output = output[-16000:] or "(no output)"
        ok = completed.returncode == 0
        return ToolResult(ok, f"{name} | exit code: {completed.returncode}\n{output}", {"command": name, "returncode": completed.returncode})
