from __future__ import annotations

import html
import re
import zipfile

import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from my_ai_agent.core.security.permissions import ActionRisk
from my_ai_agent.core.security.workspace import is_internal, Workspace
from my_ai_agent.core.tools.base import ToolResult, ToolSpec


class ListFilesTool:
    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec("list_files", "List files and folders inside the active workspace.", ActionRisk.READ)

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        relative = str(arguments.get("path", "."))
        root = self.workspace.resolve(relative)
        if not root.exists() or not root.is_dir():
            return ToolResult(False, f"Not a directory: {relative}")
        entries = []
        for item in sorted(root.iterdir(), key=lambda p: (not p.is_dir(), p.name.casefold()))[:500]:
            try:
                self.workspace.resolve(item)
            except ValueError:
                continue  # protected application data or an entry that escapes the Workspace
            entries.append(("[DIR] " if item.is_dir() else "[FILE] ") + item.name)
        return ToolResult(True, "\n".join(entries) if entries else "(empty directory)", {"count": len(entries), "path": relative})


def read_document(path) -> str | None:
    """Text of a UTF-8/UTF-16/Windows-1256 file, a .docx or a .pdf; None when unreadable."""
    try:
        suffix = path.suffix.lower()
        if suffix == ".docx":
            with zipfile.ZipFile(path) as archive:
                if archive.getinfo("word/document.xml").file_size > 8_000_000:
                    return None
                xml = archive.read("word/document.xml").decode("utf-8")
            return html.unescape(re.sub(r"<[^>]+>", "", xml.replace("</w:p>", "\n")))
        if suffix == ".pdf":
            from pypdf import PdfReader
            return "\n".join(page.extract_text() or "" for page in PdfReader(path).pages[:100])
        data = path.read_bytes()
        if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
            return data.decode("utf-16") or None
        if b"\x00" in data:
            return None
        try:
            return data.decode("utf-8-sig")
        except UnicodeDecodeError:
            return data.decode("cp1256")
    except Exception:
        return None


class ReadFileTool:
    def __init__(self, workspace: Workspace, max_bytes: int = 1_000_000) -> None:
        self.workspace, self.max_bytes = workspace, max_bytes

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec("read_file", "Read a UTF-8 text file inside the active workspace.", ActionRisk.READ)

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        relative = str(arguments.get("path", ""))
        path = self.workspace.ensure_existing_file(relative)
        if path.stat().st_size > self.max_bytes:
            return ToolResult(False, f"File exceeds the {self.max_bytes}-byte read limit.")
        content = read_document(path)
        if content is None:
            return ToolResult(False, "This file is binary or unreadable; only text, PDF and DOCX are supported.")
        content = content[:self.max_bytes]
        return ToolResult(True, content, {"path": relative, "bytes": path.stat().st_size})


class SearchFilesTool:
    def __init__(self, workspace: Workspace, max_file_bytes: int = 1_000_000) -> None:
        self.workspace, self.max_file_bytes = workspace, max_file_bytes

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec("search_files", "Search text in UTF-8 files inside the active workspace.", ActionRisk.READ)

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        query = str(arguments.get("query", ""))
        if not query:
            return ToolResult(False, "Search query cannot be empty.")
        relative = str(arguments.get("path", "."))
        root = self.workspace.resolve(relative)
        if not root.is_dir():
            return ToolResult(False, f"Not a directory: {relative}")
        matches: list[str] = []
        scanned = 0
        for path in root.rglob("*"):
            if is_internal(path, root):
                continue
            try:
                safe = self.workspace.resolve(path)
            except ValueError:
                continue
            if not safe.is_file() or safe.stat().st_size > self.max_file_bytes:
                continue
            scanned += 1
            if scanned > 5000:
                break
            try:
                lines = safe.read_text(encoding="utf-8").splitlines()
            except (UnicodeDecodeError, OSError):
                continue
            try:
                label = str(safe.relative_to(self.workspace.root))
            except ValueError:
                label = str(safe)
            for number, line in enumerate(lines, 1):
                if query.casefold() in line.casefold():
                    matches.append(f"{label}:{number}: {line[:300]}")
                    if len(matches) >= 200:
                        break
            if len(matches) >= 200:
                break
        return ToolResult(True, "\n".join(matches) if matches else "No matches found.", {"matches": len(matches), "files_scanned": scanned})


class FileInfoTool:
    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec("file_info", "Get size, type, and modification time for a workspace file or directory.", ActionRisk.READ)

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        relative = str(arguments.get("path", ""))
        if not relative:
            return ToolResult(False, "A relative path is required.")
        path = self.workspace.resolve(relative)
        if not path.exists():
            return ToolResult(False, f"Path does not exist: {relative}")
        stat = path.stat()
        is_dir = path.is_dir()
        info = {
            "path": relative,
            "kind": "directory" if is_dir else "file",
            "size_bytes": None if is_dir else stat.st_size,
            "modified_at": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
        }
        return ToolResult(True, "\n".join(f"{key}: {value}" for key, value in info.items()), info)


class CreateDirectoryTool:
    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec("create_directory", "Create a directory and any missing parent directories inside the workspace.", ActionRisk.WRITE)

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        relative = str(arguments.get("path", ""))
        if not relative or relative == ".":
            return ToolResult(False, "Choose a new relative directory path.")
        path = self.workspace.resolve(relative, write=True)
        existed = path.exists()
        if existed and not path.is_dir():
            return ToolResult(False, f"A file already exists at: {relative}")
        path.mkdir(parents=True, exist_ok=True)
        # Re-resolve after creation to ensure no symlink redirected the target.
        self.workspace.resolve(relative, write=True)
        return ToolResult(True, f"{'Already exists' if existed else 'Created'} directory: {relative}", {"path": relative, "created": not existed})


class WriteFileTool:
    def __init__(self, workspace: Workspace, max_bytes: int = 1_000_000) -> None:
        self.workspace, self.max_bytes = workspace, max_bytes

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec("write_file", "Atomically create or replace a UTF-8 text file inside the active workspace.", ActionRisk.WRITE)

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        relative = str(arguments.get("path", ""))
        content = arguments.get("content")
        if not relative or not isinstance(content, str):
            return ToolResult(False, "Both path and string content are required.")
        encoded = content.encode("utf-8")
        if len(encoded) > self.max_bytes:
            return ToolResult(False, f"Content exceeds the {self.max_bytes}-byte write limit.")
        path = self.workspace.resolve(relative, write=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Resolve again after creating parents; this catches symlink escapes.
        path = self.workspace.resolve(relative, write=True)
        existed = path.exists()
        temp_name: str | None = None
        try:
            fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
            with os.fdopen(fd, "wb") as stream:
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
            # Same-directory replacement is atomic on supported local filesystems.
            os.replace(temp_name, path)
            temp_name = None
        except OSError as exc:
            return ToolResult(False, f"Atomic write failed: {type(exc).__name__}: {exc}")
        finally:
            if temp_name:
                try:
                    os.unlink(temp_name)
                except OSError:
                    pass
        return ToolResult(True, f"{'Updated' if existed else 'Created'} {relative} ({len(encoded)} bytes).", {"path": relative, "bytes": len(encoded), "replaced": existed, "atomic": True})
