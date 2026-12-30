"""PowerShell run_command tool with destructive blocklist, read-only auto-approval, live output, timeout, and emergency stop."""
from __future__ import annotations

import os
import queue
import re
import signal
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable
from threading import Event
from typing import Any

from my_ai_agent.core.security.permissions import ActionRisk
from my_ai_agent.core.security.process_env import sanitized_environment
from my_ai_agent.core.security.workspace import Workspace, WorkspaceViolation
from my_ai_agent.core.tools.base import ToolResult, ToolSpec

MAX_OUTPUT_CHARS = 20_000
DEFAULT_TIMEOUT = 30
MAX_TIMEOUT = 180

# Patterns that are ALWAYS blocked (never allowed, never even prompted for approval).
_BLOCKED_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("format disk", re.compile(r"\bformat(?:\.com|\.exe)?\s+[a-z]:", re.I)),
    ("format-volume", re.compile(r"\bformat-volume\b", re.I)),
    ("rm -rf", re.compile(r"\brm\b[^\n]*-[a-z]*r[a-z]*f|\brm\b[^\n]*-[a-z]*f[a-z]*r", re.I)),
    ("remove-item force recurse", re.compile(r"\b(?:remove-item|ri|del|erase)\b[^\n]*(?:-r(?:e|ec|ecu|ecur|ecurs|ecurse)?\b[^\n]*-fo(?:r|rc|rce)?\b|-fo(?:r|rc|rce)?\b[^\n]*-r(?:e|ec|ecu|ecur|ecurs|ecurse)?\b)", re.I)),
    ("del /s", re.compile(r"\b(?:del|erase)\b[^\n]*/[a-z]*s\b", re.I)),
    ("rd/rmdir /s", re.compile(r"\b(?:rd|rmdir)\b[^\n]*/[a-z]*s\b", re.I)),
    ("reg delete", re.compile(r"\breg(?:\.exe)?\s+delete\b", re.I)),
    ("diskpart", re.compile(r"\bdiskpart\b", re.I)),
    ("shutdown/restart", re.compile(r"\b(?:shutdown(?:\.exe)?|restart-computer|stop-computer)\b", re.I)),
    ("bcdedit", re.compile(r"\bbcdedit\b", re.I)),
    ("clear/initialize disk", re.compile(r"\b(?:clear-disk|initialize-disk|remove-partition)\b", re.I)),
    ("cipher wipe", re.compile(r"\bcipher(?:\.exe)?\s+/w", re.I)),
    ("mkfs/dd", re.compile(r"\b(?:mkfs(?:\.[a-z0-9]+)?|dd\s+if=)\b", re.I)),
    ("invoke-expression", re.compile(r"\b(?:invoke-expression|iex)\b", re.I)),
    ("encoded command", re.compile(r"(?:-enc|-encodedcommand)\b", re.I)),
    ("net user/localgroup", re.compile(r"\bnet(?:\.exe)?\s+(?:user|localgroup)\b", re.I)),
    ("takeown/icacls", re.compile(r"\b(?:takeown|icacls)\b", re.I)),
    ("set-executionpolicy", re.compile(r"\bset-executionpolicy\b", re.I)),
    ("wmic delete", re.compile(r"\bwmic\b[^\n]*\bdelete\b", re.I)),
)

# Shell metacharacters that disqualify a command from being treated as simple read-only.
_UNSAFE_CHAIN_RE = re.compile(r"[;|&><`$]|\r|\n")

# Single-statement read-only commands that may run automatically without user approval.
_READONLY_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Only commands WITHOUT free arguments: a path or flag could leave the folder or write files.
    re.compile(r"^(?:dir|ls|get-childitem|pwd|get-location|whoami|hostname)$", re.I),
    re.compile(r"^git\s+status(?:\s+(?:-s|--short|--porcelain))?$", re.I),
    re.compile(r"^python(?:\.exe)?\s+--version$", re.I),
    re.compile(r"^pip\s+list$", re.I),
)

_NEVER_REMEMBER = frozenset({"powershell", "pwsh", "cmd", "sh", "bash", "python", "py", "node", "start",
                             "start-process", "&", "."})


def rememberable_pattern(command: str) -> str:
    """Pattern that may be approved for reuse; empty for chained commands and interpreters."""
    text = str(command or "").strip()
    key = command_pattern_key(text)
    if _UNSAFE_CHAIN_RE.search(text) or key.removesuffix(".exe") in _NEVER_REMEMBER:
        return ""
    return key


def check_blocked_command(command: str) -> str | None:
    """Return a human-readable block reason if the command matches a destructive pattern, else None."""
    text = str(command or "").strip()
    if not text:
        return "دستور خالی است."
    for label, pattern in _BLOCKED_PATTERNS:
        if pattern.search(text):
            return f"این دستور به دلیل الگوی مخرب/خطرناک ({label}) مسدود شده است."
    return None


def is_readonly_command(command: str) -> bool:
    """True only for simple, unchained, non-blocked read-only inspection commands."""
    text = str(command or "").strip()
    if not text or check_blocked_command(text) is not None:
        return False
    if _UNSAFE_CHAIN_RE.search(text):
        return False
    return any(pattern.fullmatch(text) for pattern in _READONLY_PATTERNS)


def command_pattern_key(command: str) -> str:
    """Normalize a command to its leading executable/verb for 'approve this command pattern'."""
    parts = str(command or "").strip().split()
    if not parts:
        return ""
    if parts[0].lower() == "git" and len(parts) >= 2:
        return f"git {parts[1].lower()}"
    return parts[0].lower()


def _kill_tree(proc: subprocess.Popen) -> None:
    """Kill the command and everything it started."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=10,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        proc.kill()


class RunCommandTool:
    """Run PowerShell commands inside allowed folders with blocklist, live output, timeout, and cancellation."""

    def __init__(
        self,
        workspace: Workspace,
        *,
        on_output: Callable[[str], None] | None = None,
        cancel_event: Event | None = None,
    ) -> None:
        self.workspace = workspace
        self._on_output = on_output
        self._cancel_event = cancel_event

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            "run_command",
            "Run a PowerShell command inside an allowed folder with timeout and sanitized environment (no API keys). "
            "Read-only inspection commands (dir, git status/diff/log, type) run automatically; other commands require approval. "
            "Destructive commands (format, rm -rf, del /s, reg delete, diskpart, shutdown) are always blocked.",
            ActionRisk.EXECUTE,
        )

    def effective_risk(self, arguments: dict[str, Any]) -> ActionRisk:
        cmd = str(arguments.get("command", "")).strip()
        if is_readonly_command(cmd):
            return ActionRisk.READ
        return ActionRisk.EXECUTE

    def is_blocked(self, arguments: dict[str, Any]) -> str | None:
        return check_blocked_command(str(arguments.get("command", "")))

    def set_runtime_hooks(self, *, on_output: Callable[[str], None] | None = None, cancel_event: Event | None = None) -> None:
        self._on_output = on_output
        self._cancel_event = cancel_event

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        command = str(arguments.get("command", "")).strip()
        blocked = check_blocked_command(command)
        if blocked:
            return ToolResult(False, blocked, {"blocked": True, "command": command})
        cwd_arg = str(arguments.get("cwd", ".") or ".").strip()
        try:
            cwd = self.workspace.resolve(cwd_arg)
        except WorkspaceViolation as exc:
            return ToolResult(False, str(exc))
        if not cwd.is_dir():
            return ToolResult(False, f"Working directory does not exist: {cwd_arg}")
        try:
            timeout = max(1, min(int(arguments.get("timeout") or DEFAULT_TIMEOUT), MAX_TIMEOUT))
        except (TypeError, ValueError):
            timeout = DEFAULT_TIMEOUT

        # For git read-only commands, disable repository hooks/pagers.
        exec_command = command
        if command.lower().startswith("git "):
            exec_command = "git -c core.fsmonitor=false -c core.pager=cat --no-optional-locks " + command[4:]

        if os.name == "nt":
            argv = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", exec_command]
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        else:
            argv = ["sh", "-c", exec_command]
            creationflags = 0

        chunks: list[str] = []
        total_chars = 0
        started = time.monotonic()
        timed_out = False
        cancelled = False

        try:
            proc = subprocess.Popen(
                argv,
                cwd=cwd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                shell=False,
                env=sanitized_environment(),
                creationflags=creationflags,
                start_new_session=os.name != "nt",
            )
        except OSError as exc:
            return ToolResult(False, f"Could not start command: {type(exc).__name__}: {exc}")

        try:
            assert proc.stdout is not None
            lines: queue.Queue = queue.Queue(maxsize=1000)

            def pump(stream=proc.stdout) -> None:
                try:
                    for text in iter(stream.readline, ""):
                        lines.put(text)
                except (OSError, ValueError):
                    pass

            reader = threading.Thread(target=pump, daemon=True)
            reader.start()
            while True:
                if self._cancel_event is not None and self._cancel_event.is_set():
                    cancelled = True
                    _kill_tree(proc)
                    break
                if time.monotonic() - started > timeout:
                    timed_out = True
                    _kill_tree(proc)
                    break
                try:
                    line = lines.get(timeout=0.05)
                except queue.Empty:
                    if proc.poll() is not None and not reader.is_alive() and lines.empty():
                        break
                    continue
                if total_chars < MAX_OUTPUT_CHARS:
                    chunks.append(line)
                    total_chars += len(line)
                if self._on_output is not None:
                    try:
                        self._on_output(line)
                    except Exception:
                        pass
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
        finally:
            if proc.stdout is not None:
                try:
                    proc.stdout.close()
                except OSError:
                    pass

        output = "".join(chunks).strip() or "(no output)"
        if cancelled:
            return ToolResult(False, f"دستور با توقف اضطراری متوقف شد.\n{output}", {"cancelled": True, "command": command})
        if timed_out:
            return ToolResult(False, f"دستور پس از {timeout} ثانیه منقضی شد (Timeout).\n{output}", {"timeout": True, "command": command})
        ok = proc.returncode == 0
        return ToolResult(
            ok,
            f"$ {command} (exit {proc.returncode})\n{output}",
            {"command": command, "returncode": proc.returncode, "readonly": is_readonly_command(command)},
        )


class _BackgroundProc:
    def __init__(self, task_id: str, command: str, proc: subprocess.Popen[str]) -> None:
        self.task_id = task_id
        self.command = command
        self.proc = proc
        self.lines: deque[str] = deque(maxlen=400)
        self.lock = threading.Lock()
        self._reader = threading.Thread(target=self._drain, daemon=True)
        self._reader.start()

    def _drain(self) -> None:
        try:
            if self.proc.stdout is not None:
                for line in self.proc.stdout:
                    with self.lock:
                        self.lines.append(line.rstrip("\r\n"))
        except Exception:
            pass


class BackgroundTaskManager:
    """Thread-safe registry for background PowerShell processes started by the agent."""

    def __init__(self) -> None:
        self._tasks: dict[str, _BackgroundProc] = {}
        self._seq = 0
        self._lock = threading.Lock()

    def start(self, command: str, cwd: str) -> str:
        if os.name == "nt":
            argv = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command]
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        else:
            argv = ["sh", "-c", command]
            creationflags = 0
        proc = subprocess.Popen(
            argv,
            cwd=cwd,
            env=sanitized_environment(),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=creationflags,
            start_new_session=os.name != "nt",
        )
        with self._lock:
            self._seq += 1
            task_id = f"bg-{self._seq}"
            self._tasks[task_id] = _BackgroundProc(task_id, command, proc)
            return task_id

    def read(self, task_id: str, tail_lines: int = 50) -> tuple[bool, int | None, list[str]] | None:
        with self._lock:
            item = self._tasks.get(task_id)
        if item is None:
            return None
        code = item.proc.poll()
        with item.lock:
            tail = list(item.lines)[-max(1, min(200, tail_lines)):]
        return (code is None, code, tail)

    def stop(self, task_id: str) -> bool:
        with self._lock:
            item = self._tasks.get(task_id)
        if item is None:
            return False
        if item.proc.poll() is None:
            _kill_tree(item.proc)
            try:
                item.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                item.proc.kill()
        return True

    def stop_all(self) -> None:
        with self._lock:
            ids = list(self._tasks)
        for tid in ids:
            self.stop(tid)


class StartBackgroundTaskTool:
    def __init__(self, workspace: Workspace, manager: BackgroundTaskManager) -> None:
        self.workspace = workspace
        self.manager = manager

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            "start_background_task",
            "Start a long-running PowerShell command in the background (servers, watchers). Destructive commands are blocked; requires approval.",
            ActionRisk.EXECUTE,
        )

    def is_blocked(self, arguments: dict[str, Any]) -> str | None:
        return check_blocked_command(str(arguments.get("command", "")))

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        command = str(arguments.get("command", "")).strip()
        if not command:
            return ToolResult(False, "command is required.")
        blocked = check_blocked_command(command)
        if blocked:
            return ToolResult(False, f"Blocked dangerous command ({blocked}): {command}")
        rel_cwd = str(arguments.get("cwd", ".")).strip() or "."
        try:
            cwd = self.workspace.resolve(rel_cwd, write=False)
        except WorkspaceViolation as exc:
            return ToolResult(False, str(exc))
        if not cwd.is_dir():
            return ToolResult(False, f"Working directory does not exist: {rel_cwd}")
        try:
            task_id = self.manager.start(command, str(cwd))
        except Exception as exc:
            return ToolResult(False, f"Could not start background task: {type(exc).__name__}: {exc}")
        return ToolResult(True, f"Background task started: {task_id} ($ {command})", {"task_id": task_id, "command": command})


class ReadBackgroundTaskTool:
    def __init__(self, manager: BackgroundTaskManager) -> None:
        self.manager = manager

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            "read_background_task",
            "Check status and recent output lines of a running or finished background task.",
            ActionRisk.READ,
        )

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        task_id = str(arguments.get("task_id", "")).strip()
        if not task_id:
            return ToolResult(False, "task_id is required.")
        try:
            tail_lines = int(arguments.get("tail_lines", 50))
        except (TypeError, ValueError):
            tail_lines = 50
        info = self.manager.read(task_id, tail_lines=tail_lines)
        if info is None:
            return ToolResult(False, f"Unknown background task: {task_id}")
        running, code, tail = info
        state = "running" if running else f"exited ({code})"
        body = "\n".join(tail) or "(no output yet)"
        return ToolResult(True, f"[{task_id}] {state}\n{body}", {"task_id": task_id, "running": running, "returncode": code})


class StopBackgroundTaskTool:
    def __init__(self, manager: BackgroundTaskManager) -> None:
        self.manager = manager

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            "stop_background_task",
            "Stop a running background task by task_id. Requires approval.",
            ActionRisk.EXECUTE,
        )

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        task_id = str(arguments.get("task_id", "")).strip()
        if not task_id:
            return ToolResult(False, "task_id is required.")
        if not self.manager.stop(task_id):
            return ToolResult(False, f"Unknown background task: {task_id}")
        return ToolResult(True, f"Stopped background task: {task_id}", {"task_id": task_id})
