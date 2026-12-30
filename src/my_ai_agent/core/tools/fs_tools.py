"""Codex-style filesystem tools: line-range read, exact patch with diff, glob, regex grep, copy/move/rename, and Recycle Bin delete."""
from __future__ import annotations

import ast
import base64
import ctypes
import difflib
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from ctypes import wintypes
from pathlib import Path
from typing import Any

from my_ai_agent.core.security.permissions import ActionRisk
from my_ai_agent.core.security.process_env import sanitized_environment
from my_ai_agent.core.security.workspace import is_internal, Workspace, WorkspaceViolation
from my_ai_agent.core.tools.base import ToolResult, ToolSpec

MAX_RANGE_LINES = 400
MAX_RANGE_CHARS = 40_000
MAX_PATCH_BYTES = 2_000_000
MAX_GLOB_RESULTS = 300
MAX_GREP_MATCHES = 200
MAX_GREP_FILES = 5000


def _display_path(workspace: Workspace, path: Path) -> str:
    try:
        return path.relative_to(workspace.root).as_posix()
    except ValueError:
        return str(path)


class ReadFileRangeTool:
    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            "read_file_range",
            "Read a UTF-8 text file with 1-based line numbers (start_line..end_line, max 400 lines) inside allowed folders.",
            ActionRisk.READ,
        )

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        relative = str(arguments.get("path", "")).strip()
        if not relative:
            return ToolResult(False, "path is required.")
        try:
            path = self.workspace.ensure_existing_file(relative)
            if path.stat().st_size > MAX_PATCH_BYTES:
                return ToolResult(False, f"File exceeds the {MAX_PATCH_BYTES}-byte read limit.")
            lines = path.read_text(encoding="utf-8").splitlines()
        except (WorkspaceViolation, FileNotFoundError, OSError, UnicodeDecodeError) as exc:
            return ToolResult(False, str(exc))
        total = len(lines)
        if total == 0:
            return ToolResult(True, f"{relative} (empty file, 0 lines)", {"path": relative, "total_lines": 0})
        try:
            start = max(1, int(arguments.get("start_line") or 1))
            end = int(arguments.get("end_line") or min(total, start + MAX_RANGE_LINES - 1))
        except (TypeError, ValueError):
            return ToolResult(False, "start_line and end_line must be integers.")
        end = min(end, total, start + MAX_RANGE_LINES - 1)
        if start > total:
            return ToolResult(False, f"The file has only {total} lines.")
        body = "\n".join(f"{n}: {lines[n - 1]}" for n in range(start, end + 1))
        if len(body) > MAX_RANGE_CHARS:
            body = body[:MAX_RANGE_CHARS] + "\n… (truncated; request a smaller line range)"
        note = f"(lines {start}-{end} of {total})" + ("" if end >= total else f" — continue with start_line={end + 1}")
        return ToolResult(
            True,
            f"{relative} {note}\n{body}",
            {"path": relative, "total_lines": total, "start": start, "end": end},
        )


class PatchFileTool:
    """Exact-text replacement (patch) in an existing writable file with atomic write and unified diff."""

    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            "patch_file",
            "Apply an exact text replacement (old_str -> new_str) to an existing file in a writable allowed folder. Returns unified diff. Requires approval.",
            ActionRisk.WRITE,
        )

    def preview_diff(self, arguments: dict[str, Any]) -> str:
        """Compute the unified diff without modifying the file (used by the approval dialog)."""
        relative = str(arguments.get("path", "")).strip()
        old = arguments.get("old_str")
        new = arguments.get("new_str")
        replace_all = bool(arguments.get("replace_all", False))
        if not relative or not isinstance(old, str) or not isinstance(new, str) or not old:
            return ""
        try:
            path = self.workspace.ensure_existing_file(relative, write=True)
            text = path.read_bytes().decode("utf-8")
        except (WorkspaceViolation, FileNotFoundError, OSError, UnicodeDecodeError):
            return ""
        updated = self._apply_replacement(text, old, new, replace_all)
        if updated is None:
            return ""
        return "".join(difflib.unified_diff(
            text.splitlines(keepends=True),
            updated.splitlines(keepends=True),
            fromfile=f"a/{relative}",
            tofile=f"b/{relative}",
        ))

    @staticmethod
    def _apply_replacement(text: str, old: str, new: str, replace_all: bool) -> str | None:
        crlf = "\r\n" in text
        candidates = [(old, new)] + ([(old.replace("\n", "\r\n"), new.replace("\n", "\r\n"))] if crlf else [])
        for search, replacement in candidates:
            count = text.count(search)
            if count == 0:
                continue
            if replace_all:
                return text.replace(search, replacement)
            if count == 1:
                return text.replace(search, replacement, 1)
            return None
        return None

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        relative = str(arguments.get("path", "")).strip()
        old = arguments.get("old_str")
        new = arguments.get("new_str")
        replace_all = bool(arguments.get("replace_all", False))
        if not relative or not isinstance(old, str) or not isinstance(new, str) or not old:
            return ToolResult(False, "path, a non-empty old_str, and string new_str are required.")
        try:
            path = self.workspace.ensure_existing_file(relative, write=True)
            text = path.read_bytes().decode("utf-8")
        except (WorkspaceViolation, FileNotFoundError, OSError, UnicodeDecodeError) as exc:
            return ToolResult(False, str(exc))
        crlf = "\r\n" in text
        candidates = [(old, new)] + ([(old.replace("\n", "\r\n"), new.replace("\n", "\r\n"))] if crlf else [])
        updated: str | None = None
        for search, replacement in candidates:
            count = text.count(search)
            if count == 0:
                continue
            if count > 1 and not replace_all:
                return ToolResult(False, f"old_str appears {count} times; provide more surrounding context or set replace_all=true.")
            updated = text.replace(search, replacement) if replace_all else text.replace(search, replacement, 1)
            break
        if updated is None:
            return ToolResult(False, "old_str was not found in the file (must match exactly, including whitespace).")
        encoded = updated.encode("utf-8")
        if len(encoded) > MAX_PATCH_BYTES:
            return ToolResult(False, f"Patched file exceeds the {MAX_PATCH_BYTES}-byte limit.")
        # Re-validate writable path before atomic replace.
        path = self.workspace.ensure_writable(relative)
        temp_name: str | None = None
        try:
            fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
            with os.fdopen(fd, "wb") as stream:
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_name, path)
            temp_name = None
        except OSError as exc:
            return ToolResult(False, f"Atomic patch failed: {type(exc).__name__}: {exc}")
        finally:
            if temp_name:
                try:
                    os.unlink(temp_name)
                except OSError:
                    pass
        diff = "".join(difflib.unified_diff(
            text.splitlines(keepends=True),
            updated.splitlines(keepends=True),
            fromfile=f"a/{relative}",
            tofile=f"b/{relative}",
        ))
        return ToolResult(
            True,
            f"Patched {relative}\n{diff[:10000]}",
            {"path": relative, "diff": diff[:30000], "bytes": len(encoded)},
        )


class GlobFilesTool:
    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            "glob_files",
            "Find files matching a glob pattern (e.g. '**/*.py') inside an allowed folder (read-only).",
            ActionRisk.READ,
        )

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        pattern = str(arguments.get("pattern", "*")).strip() or "*"
        relative = str(arguments.get("path", ".")).strip() or "."
        try:
            root = self.workspace.resolve(relative)
        except WorkspaceViolation as exc:
            return ToolResult(False, str(exc))
        if not root.is_dir():
            return ToolResult(False, f"Not a directory: {relative}")
        matches: list[str] = []
        for item in sorted(root.glob(pattern)):
            if is_internal(item, root):
                continue
            if item.is_symlink():
                try:
                    self.workspace.resolve(item)
                except WorkspaceViolation:
                    continue
            try:
                safe = self.workspace.resolve(item)
            except WorkspaceViolation:
                continue
            matches.append(_display_path(self.workspace, safe))
            if len(matches) >= MAX_GLOB_RESULTS:
                break
        text = "\n".join(matches) if matches else "No matching files found."
        return ToolResult(True, text, {"count": len(matches), "pattern": pattern})


class GrepFilesTool:
    def __init__(self, workspace: Workspace, max_file_bytes: int = 1_000_000) -> None:
        self.workspace = workspace
        self.max_file_bytes = max_file_bytes

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            "grep_files",
            "Search UTF-8 text files inside an allowed folder using a regular expression (read-only).",
            ActionRisk.READ,
        )

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        pattern_text = str(arguments.get("pattern", "")).strip()
        if not pattern_text:
            return ToolResult(False, "Regex pattern cannot be empty.")
        ignore_case = bool(arguments.get("ignore_case", True))
        glob_filter = str(arguments.get("glob", "")).strip()
        relative = str(arguments.get("path", ".")).strip() or "."
        flags = re.IGNORECASE if ignore_case else 0
        try:
            regex = re.compile(pattern_text, flags)
        except re.error as exc:
            return ToolResult(False, f"Invalid regular expression: {exc}")
        try:
            root = self.workspace.resolve(relative)
        except WorkspaceViolation as exc:
            return ToolResult(False, str(exc))
        if not root.exists():
            return ToolResult(False, f"Path does not exist: {relative}")
        files = [root] if root.is_file() else (root.glob(glob_filter) if glob_filter else root.rglob("*"))
        matches: list[str] = []
        scanned = 0
        for item in files:
            if item != root and is_internal(item, root):
                continue
            try:
                safe = self.workspace.resolve(item)
            except WorkspaceViolation:
                continue
            if not safe.is_file():
                continue
            try:
                if safe.stat().st_size > self.max_file_bytes:
                    continue
                lines = safe.read_text(encoding="utf-8").splitlines()
            except (OSError, UnicodeDecodeError):
                continue
            scanned += 1
            if scanned > MAX_GREP_FILES:
                break
            label = _display_path(self.workspace, safe)
            for num, line in enumerate(lines, 1):
                if regex.search(line):
                    matches.append(f"{label}:{num}: {line[:300]}")
                    if len(matches) >= MAX_GREP_MATCHES:
                        break
            if len(matches) >= MAX_GREP_MATCHES:
                break
        text = "\n".join(matches) if matches else "No matches found."
        return ToolResult(True, text, {"matches": len(matches), "files_scanned": scanned})


class CopyMoveRenameTool:
    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            "copy_move_rename",
            "Copy, move, or rename a file or directory inside allowed folders. Requires user approval.",
            ActionRisk.WRITE,
        )

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        operation = str(arguments.get("operation", "")).strip().lower()
        src_arg = str(arguments.get("source", "")).strip()
        dst_arg = str(arguments.get("destination", "")).strip()
        if operation not in {"copy", "move", "rename"}:
            return ToolResult(False, "operation must be 'copy', 'move', or 'rename'.")
        if not src_arg or not dst_arg:
            return ToolResult(False, "Both source and destination are required.")
        try:
            src = self.workspace.resolve(src_arg, write=(operation in {"move", "rename"}))
            dst = self.workspace.resolve(dst_arg, write=True)
        except WorkspaceViolation as exc:
            return ToolResult(False, str(exc))
        if not src.exists():
            return ToolResult(False, f"Source does not exist: {src_arg}")
        if src == self.workspace.root or dst == self.workspace.root:
            return ToolResult(False, "Cannot move, rename, or overwrite the workspace root itself.")
        if dst.exists():
            return ToolResult(False, f"Destination already exists: {dst_arg}")
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            self.workspace.resolve(dst_arg, write=True)
            if operation == "copy":
                if src.is_dir():
                    shutil.copytree(src, dst)
                else:
                    shutil.copy2(src, dst)
            else:
                shutil.move(str(src), str(dst))
        except OSError as exc:
            return ToolResult(False, f"{operation} failed: {type(exc).__name__}: {exc}")
        return ToolResult(
            True,
            f"Completed {operation}: {src_arg} -> {dst_arg}",
            {"operation": operation, "source": src_arg, "destination": dst_arg},
        )


def _send_to_windows_recycle_bin(path: Path) -> None:
    """Move a file or folder to the Windows Recycle Bin via SHFileOperationW (no permanent deletion)."""
    if os.name != "nt":
        try:
            import send2trash  # type: ignore[import-not-found]
            send2trash.send2trash(str(path))
            return
        except ImportError as exc:
            raise RuntimeError("Recycle Bin deletion requires Windows or the optional send2trash package.") from exc

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", ctypes.c_uint16),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    FO_DELETE = 3
    FOF_SILENT = 0x0004
    FOF_NOCONFIRMATION = 0x0010
    FOF_ALLOWUNDO = 0x0040
    FOF_NOERRORUI = 0x0400

    op = SHFILEOPSTRUCTW()
    op.wFunc = FO_DELETE
    op.pFrom = str(path) + "\0\0"  # double null-terminated
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
    result = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))  # type: ignore[attr-defined]
    if result != 0 or op.fAnyOperationsAborted:
        raise OSError(f"SHFileOperationW failed with code {result}")


class TrashFileTool:
    """Move a file or directory inside a writable allowed folder to the Recycle Bin (never permanent delete)."""

    def __init__(self, workspace: Workspace, *, trash_fn: Callable[[Path], None] | None = None) -> None:
        self.workspace = workspace
        self._trash_fn = trash_fn or _send_to_windows_recycle_bin

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            "trash_file",
            "Move a file or folder inside a writable allowed folder to the Recycle Bin (never permanent delete). Requires user approval.",
            ActionRisk.DESTRUCTIVE,
        )

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        relative = str(arguments.get("path", "")).strip()
        if not relative or relative == ".":
            return ToolResult(False, "A specific file or folder path is required.")
        try:
            target = self.workspace.resolve(relative, write=True)
        except WorkspaceViolation as exc:
            return ToolResult(False, str(exc))
        if target in {f.path for f in self.workspace.allowed_folders()}:
            return ToolResult(False, "Cannot delete an allowed root folder.")
        if not target.exists():
            return ToolResult(False, f"Path does not exist: {relative}")
        try:
            self._trash_fn(target)
        except Exception as exc:
            return ToolResult(False, f"Could not move to Recycle Bin: {type(exc).__name__}: {exc}")
        return ToolResult(True, f"Moved to Recycle Bin: {relative}", {"path": relative, "recycle_bin": True})


MAX_IMAGE_BYTES = 10_000_000
_IMAGE_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
}


def _windows_ocr_text(path: Path) -> str:
    """Best-effort offline Windows WinRT OCR; returns empty string if unavailable or no text."""
    if os.name != "nt":
        return ""
    ps = (
        "$ErrorActionPreference='Stop'; "
        "Add-Type -AssemblyName System.Runtime.WindowsRuntime; "
        "$null=[Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]; "
        "$null=[Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime]; "
        "$null=[Windows.Media.Ocr.OcrEngine,Windows.Media.Ocr,ContentType=WindowsRuntime]; "
        "$m=([System.WindowsRuntimeSystemExtensions].GetMethods()|Where-Object{$_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'})[0]; "
        "function Aw($t,$r){$n=$m.MakeGenericMethod($r).Invoke($null,@($t));$n.Wait(-1)|Out-Null;$n.Result}; "
        f"$p='{str(path).replace(chr(39), chr(39)*2)}'; "
        "$f=Aw([Windows.Storage.StorageFile]::GetFileFromPathAsync($p))([Windows.Storage.StorageFile]); "
        "$s=Aw($f.OpenAsync([Windows.Storage.FileAccessMode]::Read))([Windows.Storage.Streams.IRandomAccessStream]); "
        "$d=Aw([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($s))([Windows.Graphics.Imaging.BitmapDecoder]); "
        "$b=Aw($d.GetSoftwareBitmapAsync())([Windows.Graphics.Imaging.SoftwareBitmap]); "
        "$e=[Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages(); "
        "if($e){$o=Aw($e.RecognizeAsync($b))([Windows.Media.Ocr.OcrResult]); [Console]::OutputEncoding=[System.Text.Encoding]::UTF8; Write-Output $o.Text}"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return proc.stdout.strip() if proc.returncode == 0 else ""
    except Exception:
        return ""


class ReadImageTool:
    """Read an image file (OCR text + base64 Vision attachment) from any allowed folder."""

    def __init__(self, workspace: Workspace, ocr_fn: Callable[[Path], str] | None = None) -> None:
        self.workspace = workspace
        self._ocr_fn = ocr_fn or _windows_ocr_text

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            "read_image",
            "Inspect an image file (.png/.jpg/.jpeg/.webp/.gif/.bmp) using offline OCR and attach it for visual analysis.",
            ActionRisk.READ,
        )

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        relative = str(arguments.get("path", "")).strip()
        if not relative:
            return ToolResult(False, "path is required.")
        try:
            path = self.workspace.ensure_existing_file(relative)
        except (WorkspaceViolation, FileNotFoundError, OSError) as exc:
            return ToolResult(False, str(exc))
        ext = path.suffix.casefold()
        mime = _IMAGE_MIME.get(ext)
        if not mime:
            return ToolResult(False, f"Unsupported image format: {ext or '(none)'}")
        try:
            size = path.stat().st_size
            if size > MAX_IMAGE_BYTES:
                return ToolResult(False, f"Image exceeds the {MAX_IMAGE_BYTES}-byte limit.")
            raw = path.read_bytes()
        except OSError as exc:
            return ToolResult(False, str(exc))

        ocr_text = self._ocr_fn(path)
        data_b64 = base64.b64encode(raw).decode("ascii")
        lines = [f"Image loaded: {_display_path(self.workspace, path)} ({len(raw)} bytes, {mime})."]
        if ocr_text:
            lines.append(f"Extracted OCR text:\n{ocr_text[:4000]}")
        else:
            lines.append("Extracted OCR text: (none detected; rely on the attached visual image if your model supports vision).")
        return ToolResult(
            True,
            "\n".join(lines),
            {
                "path": relative,
                "mime": mime,
                "bytes": len(raw),
                "ocr_text": ocr_text,
                "image_attachment": {"mime": mime, "data_b64": data_b64, "path": relative},
            },
        )


class CodeOutlineTool:
    """Summarize classes, functions, and headings in a source file with line numbers (saves tokens)."""

    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            "code_outline",
            "List classes, methods, functions, or Markdown headings with line ranges in a file inside allowed folders.",
            ActionRisk.READ,
        )

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        relative = str(arguments.get("path", "")).strip()
        if not relative:
            return ToolResult(False, "path is required.")
        try:
            path = self.workspace.ensure_existing_file(relative)
            if path.stat().st_size > MAX_PATCH_BYTES:
                return ToolResult(False, f"File exceeds the {MAX_PATCH_BYTES}-byte limit.")
            text = path.read_text(encoding="utf-8", errors="replace")
        except (WorkspaceViolation, FileNotFoundError, OSError) as exc:
            return ToolResult(False, str(exc))

        ext = path.suffix.casefold()
        entries: list[str] = []
        if ext == ".py":
            try:
                tree = ast.parse(text)
            except SyntaxError as exc:
                return ToolResult(False, f"SyntaxError at line {exc.lineno}: {exc.msg}")
            for node in tree.body:
                if isinstance(node, ast.ClassDef):
                    end = getattr(node, "end_lineno", node.lineno)
                    entries.append(f"class {node.name} (L{node.lineno}-L{end})")
                    for child in node.body:
                        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            cend = getattr(child, "end_lineno", child.lineno)
                            args = ", ".join(a.arg for a in child.args.args)
                            prefix = "async def" if isinstance(child, ast.AsyncFunctionDef) else "def"
                            entries.append(f"  {prefix} {child.name}({args}) (L{child.lineno}-L{cend})")
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    end = getattr(node, "end_lineno", node.lineno)
                    args = ", ".join(a.arg for a in node.args.args)
                    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
                    entries.append(f"{prefix} {node.name}({args}) (L{node.lineno}-L{end})")
        elif ext == ".md":
            for idx, line in enumerate(text.splitlines(), 1):
                if re.match(r"^#{1,6}\s+", line):
                    entries.append(f"L{idx}: {line.strip()[:120]}")
        else:
            pat = re.compile(r"^\s*(?:export\s+)?(?:async\s+)?(?:class|function|interface|type|const\s+\w+\s*=\s*(?:async\s*)?\()\s*([A-Za-z_]\w*)?")
            for idx, line in enumerate(text.splitlines(), 1):
                if pat.match(line):
                    entries.append(f"L{idx}: {line.strip()[:120]}")

        total = len(text.splitlines())
        body = "\n".join(entries[:250]) if entries else "(no top-level symbols or headings found)"
        return ToolResult(True, f"{_display_path(self.workspace, path)} ({total} lines):\n{body}",
                          {"path": relative, "symbols": len(entries), "total_lines": total})


class GitInspectTool:
    """Read-only git status, diff, and log inside an allowed folder."""

    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            "git_inspect",
            "Run read-only git inspection (status, diff, log) inside an allowed folder.",
            ActionRisk.READ,
        )

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        action = str(arguments.get("action", "status")).strip().casefold()
        if action not in {"status", "diff", "log"}:
            return ToolResult(False, "action must be 'status', 'diff', or 'log'.")
        rel = str(arguments.get("path", ".")).strip() or "."
        try:
            target = self.workspace.resolve(rel, write=False)
        except WorkspaceViolation as exc:
            return ToolResult(False, str(exc))
        cwd = target if target.is_dir() else target.parent
        if not cwd.exists():
            return ToolResult(False, f"Directory does not exist: {rel}")
        if action == "status":
            cmd = ["git", "status", "-sb"]
        elif action == "diff":
            cmd = ["git", "diff"]
            if target.is_file():
                cmd += ["--", str(target)]
        else:
            try:
                limit = max(1, min(50, int(arguments.get("limit", 10))))
            except (TypeError, ValueError):
                limit = 10
            cmd = ["git", "log", f"-n{limit}", "--oneline"]
        try:
            proc = subprocess.run(
                cmd, cwd=str(cwd), env=sanitized_environment(),
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
            )
        except Exception as exc:
            return ToolResult(False, f"git {action} failed: {type(exc).__name__}: {exc}")
        out = (proc.stdout or proc.stderr or "(no output)").strip()
        if len(out) > MAX_RANGE_CHARS:
            out = out[:MAX_RANGE_CHARS] + "\n… [truncated]"
        return ToolResult(proc.returncode == 0, out, {"action": action, "returncode": proc.returncode})


_REPO_SKIP_DIRS = frozenset({".git", ".venv", "venv", "__pycache__", ".pytest_cache", "node_modules", ".update_backups", "dist", "build"})


def build_repo_map_text(root: Path, *, max_files: int = 80, max_chars: int = 6000) -> str:
    """Build a compact directory + Python symbol map of a project root."""
    if not root.is_dir():
        return ""
    lines: list[str] = []
    count = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in _REPO_SKIP_DIRS and not d.startswith("."))
        for fname in sorted(filenames):
            if fname.startswith("."):
                continue
            fpath = Path(dirpath) / fname
            try:
                rel = fpath.relative_to(root).as_posix()
            except ValueError:
                rel = str(fpath)
            count += 1
            if count > max_files:
                lines.append(f"… (truncated after {max_files} files)")
                return "\n".join(lines)[:max_chars]
            if fpath.suffix.casefold() == ".py" and fpath.stat().st_size <= 200_000:
                try:
                    tree = ast.parse(fpath.read_text(encoding="utf-8", errors="replace"))
                    syms = [
                        n.name for n in tree.body
                        if isinstance(n, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                    ][:8]
                    suffix = f" -> {', '.join(syms)}" if syms else ""
                except SyntaxError:
                    suffix = " (syntax error)"
            else:
                suffix = ""
            lines.append(f"- {rel}{suffix}")
            if sum(len(x) + 1 for x in lines) >= max_chars:
                return "\n".join(lines)[:max_chars]
    return "\n".join(lines) if lines else "(empty directory)"


class RepoMapTool:
    """Generate a compact project map of files and top-level symbols to save tokens."""

    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            "repo_map",
            "Generate a compact map of files and top-level Python symbols in the workspace or an allowed folder.",
            ActionRisk.READ,
        )

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        rel = str(arguments.get("path", ".")).strip() or "."
        try:
            target = self.workspace.resolve(rel, write=False)
        except WorkspaceViolation as exc:
            return ToolResult(False, str(exc))
        if not target.is_dir():
            return ToolResult(False, f"Directory does not exist: {rel}")
        text = build_repo_map_text(target)
        return ToolResult(True, text, {"path": rel})


class VerifyProjectTool:
    """Auto-detect and run tests/syntax checks on a workspace project before finishing."""

    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            "verify_project",
            "Run the project's test suite or syntax verification (pytest / py_compile / npm test) inside an allowed folder.",
            ActionRisk.EXECUTE,
        )

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        import sys
        rel = str(arguments.get("path", ".")).strip() or "."
        try:
            target = self.workspace.resolve(rel, write=False)
        except WorkspaceViolation as exc:
            return ToolResult(False, str(exc))
        if not target.is_dir():
            return ToolResult(False, f"Directory does not exist: {rel}")

        if (target / "tests").is_dir() or (target / "pyproject.toml").is_file():
            cmd = [sys.executable, "-m", "pytest", "-q"]
            kind = "pytest"
        elif (target / "package.json").is_file():
            cmd = ["npm", "test", "--silent"]
            kind = "npm_test"
        else:
            py_files = [str(p) for p in list(target.rglob("*.py"))[:60] if not any(part in _REPO_SKIP_DIRS for part in p.parts)]
            if not py_files:
                return ToolResult(True, "No Python tests or package.json found; nothing to verify.", {"kind": "none"})
            cmd = [sys.executable, "-m", "py_compile", *py_files]
            kind = "py_compile"

        env = sanitized_environment()
        env["QT_QPA_PLATFORM"] = "offscreen"
        try:
            proc = subprocess.run(
                cmd, cwd=str(target), env=env,
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
            )
        except Exception as exc:
            return ToolResult(False, f"Verification ({kind}) failed to run: {type(exc).__name__}: {exc}")
        out = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip() or "(no output)"
        if len(out) > MAX_RANGE_CHARS:
            out = out[-MAX_RANGE_CHARS:]
        return ToolResult(
            proc.returncode == 0,
            f"[{kind}] exit={proc.returncode}\n{out}",
            {"kind": kind, "returncode": proc.returncode},
        )
