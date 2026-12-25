"""Read-only tools that let the agent study ITS OWN source code (installed copy or a staged build).

The installed application lives outside the Workspace, so ``read_file`` cannot see it. These tools expose
only text source under the project's allow-listed folders, never data, keys, backups or virtual envs.
"""
from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import Any, Iterator

from my_ai_agent.core.security.permissions import ActionRisk
from my_ai_agent.core.security.workspace import Workspace
from my_ai_agent.core.tools.base import ToolResult, ToolSpec
from my_ai_agent.core.tools.self_upgrade import _project_root, _validate_build_id
from my_ai_agent.core.upgrade.manager import EXCLUDED_PARTS

_TEXT_SUFFIXES = {".py", ".md", ".toml", ".txt", ".bat", ".json", ".cfg", ".ini"}
_TOP_DIRS = {"src", "tests", "docs"}
_TOP_FILES = {"README.md", "pyproject.toml", "requirements.txt", "launch.py", "rollback.py"}
MAX_READ_LINES = 400
MAX_READ_CHARS = 40_000
MAX_MATCHES = 60
MAX_LIST = 300


class _AppSource:
    def __init__(self, workspace: Workspace, project_root: Path | None = None) -> None:
        self._ws = workspace                      # private name: the executor must not treat paths as Workspace paths
        self._project_root = Path(project_root).resolve() if project_root else None

    def root(self, build_id: Any) -> Path:
        if build_id not in (None, ""):
            base = self._ws.resolve(f".agent_updates/builds/{_validate_build_id(str(build_id))}/project")
            if not base.is_dir():
                raise ValueError("Staged build was not found.")
            return base.resolve()
        return (self._project_root or _project_root()).resolve()

    @staticmethod
    def readable(rel: PurePosixPath) -> bool:
        parts = rel.parts
        if not parts or any(p in EXCLUDED_PARTS or p.startswith(".") for p in parts):
            return False
        if rel.suffix.casefold() not in _TEXT_SUFFIXES:
            return False
        return (parts[0] in _TOP_DIRS) if len(parts) > 1 else (parts[0] in _TOP_FILES or rel.suffix == ".bat")

    def files(self, root: Path, prefix: str = "") -> Iterator[PurePosixPath]:
        for path in sorted(root.rglob("*")):
            if path.is_symlink() or not path.is_file():
                continue
            rel = PurePosixPath(path.relative_to(root).as_posix())
            if self.readable(rel) and rel.as_posix().startswith(prefix):
                yield rel

    def file(self, root: Path, relative: str) -> Path:
        value = str(relative).replace("\\", "/").strip()
        rel = PurePosixPath(value)
        if not value or rel.is_absolute() or any(p in {"..", ""} for p in rel.parts) or not self.readable(rel):
            raise ValueError("That path is not readable source (use list_app_source to see available files).")
        target = (root / Path(*rel.parts))
        if target.is_symlink() or not target.is_file():
            raise ValueError(f"File not found: {value}")
        target.resolve().relative_to(root)
        return target


class ReadAppSourceTool(_AppSource):
    @property
    def spec(self) -> ToolSpec:
        return ToolSpec("read_app_source", "Read your own application source code with line numbers (read-only). Pass build_id to read the staged copy you are editing; omit it for the installed version. Use start_line/end_line for big files (max 400 lines per call).", ActionRisk.READ)

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        try:
            root = self.root(arguments.get("build_id"))
            target = self.file(root, arguments.get("path", ""))
            lines = target.read_text(encoding="utf-8").splitlines()
        except (ValueError, OSError, UnicodeDecodeError) as exc:
            return ToolResult(False, str(exc))
        total = len(lines)
        try:
            start = max(1, int(arguments.get("start_line") or 1))
            end = int(arguments.get("end_line") or min(total, start + MAX_READ_LINES - 1))
        except (TypeError, ValueError):
            return ToolResult(False, "start_line and end_line must be integers.")
        end = min(end, total, start + MAX_READ_LINES - 1)
        if start > total:
            return ToolResult(False, f"The file has only {total} lines.")
        body = "\n".join(f"{n}: {lines[n - 1]}" for n in range(start, end + 1))
        if len(body) > MAX_READ_CHARS:
            body = body[:MAX_READ_CHARS] + "\n… (truncated; request a smaller line range)"
        note = f"(lines {start}-{end} of {total})" + ("" if end >= total else f" — continue with start_line={end + 1}")
        return ToolResult(True, f"{arguments.get('path')} {note}\n{body}", {"total_lines": total, "start": start, "end": end})


class SearchAppSourceTool(_AppSource):
    @property
    def spec(self) -> ToolSpec:
        return ToolSpec("search_app_source", "Case-insensitive text search across your own source code (read-only). Pass build_id to search the staged copy. Returns file:line matches.", ActionRisk.READ)

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        query = str(arguments.get("query", "")).strip()
        if len(query) < 2:
            return ToolResult(False, "query must have at least 2 characters.")
        try:
            root = self.root(arguments.get("build_id"))
        except (ValueError, OSError) as exc:
            return ToolResult(False, str(exc))
        needle, hits = query.casefold(), []
        for rel in self.files(root, str(arguments.get("path_prefix", "")).replace("\\", "/")):
            try:
                text = (root / Path(*rel.parts)).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            for number, line in enumerate(text.splitlines(), 1):
                if needle in line.casefold():
                    hits.append(f"{rel}:{number}: {line.strip()[:200]}")
                    if len(hits) >= MAX_MATCHES:
                        break
            if len(hits) >= MAX_MATCHES:
                break
        if not hits:
            return ToolResult(True, f"No matches for '{query}'.", {"matches": 0})
        more = "\n(only the first matches are shown; narrow the query or path_prefix)" if len(hits) >= MAX_MATCHES else ""
        return ToolResult(True, "\n".join(hits) + more, {"matches": len(hits)})


class ListAppSourceTool(_AppSource):
    @property
    def spec(self) -> ToolSpec:
        return ToolSpec("list_app_source", "List your own readable source files (read-only). Optional path_prefix such as 'src/my_ai_agent/ui/'. Pass build_id for the staged copy.", ActionRisk.READ)

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        try:
            root = self.root(arguments.get("build_id"))
        except (ValueError, OSError) as exc:
            return ToolResult(False, str(exc))
        rows = []
        for rel in self.files(root, str(arguments.get("path_prefix", "")).replace("\\", "/")):
            try:
                count = sum(1 for _ in (root / Path(*rel.parts)).open(encoding="utf-8"))
            except (OSError, UnicodeDecodeError):
                continue
            rows.append(f"{rel}  ({count} lines)")
            if len(rows) >= MAX_LIST:
                rows.append("… (list truncated; use path_prefix)")
                break
        return ToolResult(True, "\n".join(rows) or "No files.", {"count": len(rows)})
