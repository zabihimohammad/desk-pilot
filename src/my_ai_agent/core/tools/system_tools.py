from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from my_ai_agent.core.security.permissions import ActionRisk
from my_ai_agent.core.security.workspace import is_internal, Workspace
from my_ai_agent.core.tools.base import ToolResult, ToolSpec


class InspectSystemTool:
    @property
    def spec(self) -> ToolSpec:
        return ToolSpec("inspect_system", "Read operating-system, Python, CPU, memory and disk information. This tool is read-only.", ActionRisk.READ)

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        info: dict[str, Any] = {
            "os": platform.platform(), "system": platform.system(),
            "release": platform.release(), "architecture": platform.machine(),
            "python": sys.version.split()[0], "python_executable": sys.executable,
            "cpu": platform.processor() or os.environ.get("PROCESSOR_IDENTIFIER", "unknown"),
            "logical_cpu_count": os.cpu_count(),
        }
        try:
            import psutil  # type: ignore[import-not-found]
            memory = psutil.virtual_memory()
            info["memory_total_gb"] = round(memory.total / (1024 ** 3), 2)
            info["memory_available_gb"] = round(memory.available / (1024 ** 3), 2)
            info["memory_used_percent"] = memory.percent
        except ImportError:
            if hasattr(os, "sysconf"):
                try:
                    info["memory_total_gb"] = round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / (1024 ** 3), 2)
                except (ValueError, OSError):
                    pass
            info["memory_note"] = "Install optional psutil for detailed memory metrics."
        usage = shutil.disk_usage(Path.home())
        info["home_disk_total_gb"] = round(usage.total / (1024 ** 3), 2)
        info["home_disk_free_gb"] = round(usage.free / (1024 ** 3), 2)
        return ToolResult(True, "\n".join(f"{key}: {value}" for key, value in info.items()), info)


class ListProcessesTool:
    @property
    def spec(self) -> ToolSpec:
        return ToolSpec("list_processes", "List running process names and PIDs (read-only; no process termination).", ActionRisk.READ)

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        limit = max(1, min(int(arguments.get("limit", 40)), 100))
        if os.name == "nt":
            command = ["tasklist", "/FO", "CSV", "/NH"]
        else:
            command = ["ps", "-eo", "pid=,comm="]
        try:
            completed = subprocess.run(command, capture_output=True, text=True, timeout=10, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return ToolResult(False, f"Could not inspect processes: {type(exc).__name__}: {exc}")
        if completed.returncode != 0:
            return ToolResult(False, completed.stderr.strip() or "Process listing failed.")
        lines = completed.stdout.splitlines()[:limit]
        return ToolResult(True, "\n".join(lines) or "No processes returned.", {"shown": len(lines), "limit": limit})


class FindWorkspaceFilesTool:
    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec("find_workspace_files", "Find files by filename pattern inside the active Workspace only.", ActionRisk.READ)

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        pattern = str(arguments.get("pattern", "*")).strip() or "*"
        relative = str(arguments.get("path", "."))
        root = self.workspace.resolve(relative)
        if not root.is_dir():
            return ToolResult(False, f"Not a directory: {relative}")
        found: list[str] = []
        for item in root.rglob(pattern):
            if is_internal(item, root):
                continue
            try:
                safe = self.workspace.resolve(item)
            except ValueError:
                continue
            inside = safe.is_relative_to(self.workspace.root)  # extra folders are reported in full
            found.append(str(safe.relative_to(self.workspace.root) if inside else safe))
            if len(found) >= 300:
                break
        return ToolResult(True, "\n".join(found) if found else "No matching files found.", {"count": len(found)})
