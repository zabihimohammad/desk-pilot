from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from threading import RLock


class WorkspaceViolation(ValueError):
    """Raised when a requested path escapes the configured workspace or violates its access mode."""


class FolderAccessMode(StrEnum):
    READ_ONLY = "read_only"
    READ_WRITE = "read_write"


@dataclass(frozen=True, slots=True)
class AllowedFolder:
    path: Path
    mode: FolderAccessMode = FolderAccessMode.READ_WRITE
    label: str = ""

    def to_dict(self) -> dict[str, str]:
        return {"path": str(self.path), "mode": self.mode.value, "label": self.label}

    @classmethod
    def from_dict(cls, data: dict[str, str]) -> "AllowedFolder | None":
        raw_path = str(data.get("path", "")).strip()
        if not raw_path:
            return None
        try:
            resolved = Path(raw_path).expanduser().resolve(strict=True)
        except OSError:
            return None
        if not resolved.is_dir():
            return None
        mode_raw = str(data.get("mode", FolderAccessMode.READ_ONLY.value)).strip().lower()
        mode = FolderAccessMode.READ_WRITE if mode_raw == FolderAccessMode.READ_WRITE.value else FolderAccessMode.READ_ONLY
        return cls(path=resolved, mode=mode, label=str(data.get("label", "")))


class Workspace:
    """Resolve paths while enforcing strict multi-folder workspace boundaries and read/write permissions."""

    # Application-private directories that tools must never read or modify
    # (the SQLite database holds conversations, checkpoints and audit events).
    PROTECTED_NAMES = frozenset({".agent_data"})

    def __init__(self, root: str | Path, extra_folders: Sequence[AllowedFolder] | None = None) -> None:
        self.root = Path(root).expanduser().resolve(strict=True)
        if not self.root.is_dir():
            raise NotADirectoryError(self.root)
        self._lock = RLock()
        self._extra_folders: list[AllowedFolder] = []
        if extra_folders:
            for folder in extra_folders:
                self.add_folder(folder.path, folder.mode, label=folder.label)

    def allowed_folders(self) -> list[AllowedFolder]:
        """Return primary workspace (read/write) plus all configured extra folders."""
        with self._lock:
            return [AllowedFolder(self.root, FolderAccessMode.READ_WRITE, "Workspace اصلی"), *self._extra_folders]

    def add_folder(self, path: str | Path, mode: FolderAccessMode = FolderAccessMode.READ_ONLY, *, label: str = "") -> AllowedFolder:
        resolved = Path(path).expanduser().resolve(strict=True)
        if not resolved.is_dir():
            raise NotADirectoryError(resolved)
        entry = AllowedFolder(resolved, mode, label or resolved.name)
        with self._lock:
            if resolved == self.root:
                return AllowedFolder(self.root, FolderAccessMode.READ_WRITE, "Workspace اصلی")
            self._extra_folders = [f for f in self._extra_folders if f.path != resolved]
            self._extra_folders.append(entry)
        return entry

    def remove_folder(self, path: str | Path) -> bool:
        resolved = Path(path).expanduser().resolve(strict=False)
        with self._lock:
            before = len(self._extra_folders)
            self._extra_folders = [f for f in self._extra_folders if f.path != resolved]
            return len(self._extra_folders) < before

    def set_extra_folders(self, folders: Sequence[AllowedFolder]) -> None:
        with self._lock:
            self._extra_folders.clear()
        for folder in folders:
            try:
                self.add_folder(folder.path, folder.mode, label=folder.label)
            except (OSError, NotADirectoryError):
                continue

    def _match_folder(self, resolved: Path) -> tuple[AllowedFolder, Path] | None:
        """Find the most specific allowed folder containing ``resolved``."""
        candidates: list[tuple[AllowedFolder, Path]] = []
        for folder in self.allowed_folders():
            try:
                rel = resolved.relative_to(folder.path)
            except ValueError:
                continue
            candidates.append((folder, rel))
        if not candidates:
            return None
        # Prefer the deepest/most specific matching folder so nested read-only overrides work predictably.
        candidates.sort(key=lambda item: len(item[0].path.parts), reverse=True)
        return candidates[0]

    def resolve(self, user_path: str | Path = ".", *, write: bool = False) -> Path:
        raw = Path(user_path).expanduser()
        candidate = raw if raw.is_absolute() else self.root / raw
        # strict=False still resolves '..' and existing symlink parents.
        resolved = candidate.resolve(strict=False)
        matched = self._match_folder(resolved)
        if matched is None:
            raise WorkspaceViolation(f"Path is outside allowed folders: {user_path}")
        folder, relative = matched
        if any(part.casefold() in self.PROTECTED_NAMES for part in relative.parts):
            raise WorkspaceViolation(f"Path is reserved for the application: {user_path}")
        if write and any(part.casefold() == ".git" for part in relative.parts):
            raise WorkspaceViolation(f"Git internals are not writable: {user_path}")
        if write and folder.mode == FolderAccessMode.READ_ONLY:
            raise WorkspaceViolation(f"Path is in a read-only folder: {user_path}")
        return resolved

    def ensure_writable(self, user_path: str | Path) -> Path:
        return self.resolve(user_path, write=True)

    def ensure_existing_file(self, user_path: str | Path, *, write: bool = False) -> Path:
        path = self.resolve(user_path, write=write)
        if not path.is_file():
            raise FileNotFoundError(path)
        return path


INTERNAL_DIRS = frozenset({".git", ".agent_data", ".agent_updates", ".update_backups", "__pycache__"})


def is_internal(path, root) -> bool:
    """True for the agent's own bookkeeping below a searched folder (its test copies polluted searches)."""
    return any(part in INTERNAL_DIRS for part in path.relative_to(root).parts)
