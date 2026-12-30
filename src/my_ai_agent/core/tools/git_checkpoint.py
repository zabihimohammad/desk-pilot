"""Git-based (with non-git fallback) workspace checkpointing, full-session diff, and rollback-all."""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from my_ai_agent.core.security.process_env import sanitized_environment

_IGNORED = frozenset({".git", ".agent_data", ".agent_updates", ".venv", "venv", "__pycache__", ".pytest_cache", "node_modules"})


@dataclass(frozen=True, slots=True)
class CheckpointInfo:
    checkpoint_id: str
    mode: str              # "git" | "snapshot"
    created_at: str
    ref: str               # git commit/stash hash or snapshot directory path
    label: str = ""


def _run_git(cwd: Path, *args: str, timeout: float = 20.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-c", "core.fsmonitor=false", "-c", "core.pager=cat", "--no-optional-locks", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
        env=sanitized_environment(),
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
    )


class GitCheckpointManager:
    """Creates a pre-task checkpoint, computes the full diff after the task, and rolls back all changes."""

    def __init__(self, workspace_root: Path) -> None:
        self.root = Path(workspace_root).resolve()
        self.store_dir = self.root / ".agent_data" / "checkpoints"
        self.store_dir.mkdir(parents=True, exist_ok=True)

    def is_git_repo(self) -> bool:
        if shutil.which("git") is None:
            return False
        res = _run_git(self.root, "rev-parse", "--is-inside-work-tree")
        return res.returncode == 0 and res.stdout.strip().lower() == "true"

    def create(self, label: str = "") -> CheckpointInfo:
        cid = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:6]
        created = time.strftime("%Y-%m-%dT%H:%M:%S")
        if self.is_git_repo():
            head = _run_git(self.root, "rev-parse", "HEAD")
            if head.returncode == 0:
                base_commit = head.stdout.strip()
                # Also capture any existing dirty working-tree state via snapshot of modified/untracked files
                # so rollback restores the exact pre-task state without touching user's staged/unstaged work.
                untracked_before = self._git_untracked()
                dirty_backup = self._backup_dirty_git_files(cid)
                meta = {
                    "checkpoint_id": cid,
                    "mode": "git",
                    "created_at": created,
                    "ref": base_commit,
                    "label": label[:200],
                    "untracked_before": sorted(untracked_before),
                    "dirty_files": sorted(dirty_backup),
                }
                (self.store_dir / f"{cid}.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
                return CheckpointInfo(cid, "git", created, base_commit, label[:200])

        # Fallback for non-git workspaces: lightweight file snapshot (bounded to 500 text/small files).
        snap_dir = self.store_dir / cid
        snap_dir.mkdir(parents=True, exist_ok=True)
        manifest: dict[str, str] = {}
        count = 0
        for item in sorted(self.root.rglob("*")):
            if item.is_symlink() or not item.is_file():
                continue
            rel = item.relative_to(self.root)
            if any(part in _IGNORED for part in rel.parts):
                continue
            try:
                if item.stat().st_size > 2_000_000:
                    continue
                data = item.read_bytes()
            except OSError:
                continue
            manifest[rel.as_posix()] = hashlib.sha256(data).hexdigest()
            dest = snap_dir / "files" / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            count += 1
            if count >= 500:
                break
        meta = {
            "checkpoint_id": cid,
            "mode": "snapshot",
            "created_at": created,
            "ref": str(snap_dir),
            "label": label[:200],
            "files": manifest,
        }
        (self.store_dir / f"{cid}.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return CheckpointInfo(cid, "snapshot", created, str(snap_dir), label[:200])

    def _git_untracked(self) -> set[str]:
        res = _run_git(self.root, "ls-files", "--others", "--exclude-standard")
        if res.returncode != 0:
            return set()
        return {line.strip() for line in res.stdout.splitlines() if line.strip()}

    def _backup_dirty_git_files(self, cid: str) -> set[str]:
        res = _run_git(self.root, "diff", "--name-only")
        dirty = {line.strip() for line in res.stdout.splitlines() if line.strip()} if res.returncode == 0 else set()
        if not dirty:
            return set()
        backup_dir = self.store_dir / cid / "dirty"
        for rel in dirty:
            src = self.root / rel
            if src.is_file():
                dst = backup_dir / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
        return dirty

    def _load(self, checkpoint_id: str) -> dict | None:
        path = self.store_dir / f"{checkpoint_id}.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            return None

    def diff_since(self, checkpoint_id: str, max_chars: int = 40_000) -> str:
        meta = self._load(checkpoint_id)
        if meta is None:
            return ""
        if meta.get("mode") == "git":
            parts: list[str] = []
            diff_res = _run_git(self.root, "diff", str(meta.get("ref", "HEAD")))
            if diff_res.stdout.strip():
                parts.append(diff_res.stdout.strip())
            untracked_now = self._git_untracked()
            untracked_before = set(meta.get("untracked_before", []))
            for added in sorted(untracked_now - untracked_before):
                target = self.root / added
                if target.is_file() and target.stat().st_size <= 200_000:
                    try:
                        lines = target.read_text(encoding="utf-8").splitlines(keepends=True)
                        parts.append("".join(difflib.unified_diff([], lines, fromfile="/dev/null", tofile=f"b/{added}")))
                    except (OSError, UnicodeDecodeError):
                        parts.append(f"+++ b/{added} (binary)")
            combined = "\n".join(p for p in parts if p)
            return combined[:max_chars] + ("\n… (ادامه حذف شد)" if len(combined) > max_chars else "")

        # Snapshot mode diff
        files_before: dict[str, str] = meta.get("files", {})
        snap_files = Path(meta["ref"]) / "files"
        diffs: list[str] = []
        seen: set[str] = set()
        for item in sorted(self.root.rglob("*")):
            if item.is_symlink() or not item.is_file():
                continue
            rel_path = item.relative_to(self.root)
            if any(part in _IGNORED for part in rel_path.parts):
                continue
            rel = rel_path.as_posix()
            seen.add(rel)
            try:
                data = item.read_bytes()
            except OSError:
                continue
            digest = hashlib.sha256(data).hexdigest()
            if files_before.get(rel) == digest:
                continue
            old_path = snap_files / rel
            try:
                old_lines = old_path.read_text(encoding="utf-8").splitlines(keepends=True) if old_path.is_file() else []
                new_lines = data.decode("utf-8").splitlines(keepends=True)
                diffs.append("".join(difflib.unified_diff(old_lines, new_lines, fromfile=f"a/{rel}", tofile=f"b/{rel}")))
            except (OSError, UnicodeDecodeError):
                diffs.append(f"Binary file changed: {rel}")
        for removed in sorted(set(files_before) - seen):
            old_path = snap_files / removed
            try:
                old_lines = old_path.read_text(encoding="utf-8").splitlines(keepends=True) if old_path.is_file() else []
                diffs.append("".join(difflib.unified_diff(old_lines, [], fromfile=f"a/{removed}", tofile="/dev/null")))
            except (OSError, UnicodeDecodeError):
                diffs.append(f"Binary file removed: {removed}")
        combined = "\n".join(d for d in diffs if d)
        return combined[:max_chars] + ("\n… (ادامه حذف شد)" if len(combined) > max_chars else "")

    def rollback_all(self, checkpoint_id: str) -> tuple[bool, str]:
        meta = self._load(checkpoint_id)
        if meta is None:
            return False, "نقطهٔ بازگشت پیدا نشد."
        if meta.get("mode") == "git":
            ref = str(meta.get("ref", "HEAD"))
            res = _run_git(self.root, "checkout", ref, "--", ".")
            if res.returncode != 0:
                return False, f"بازگردانی Git ناموفق بود: {res.stderr.strip()}"
            # Remove files created after checkpoint.
            untracked_before = set(meta.get("untracked_before", []))
            removed = 0
            for added in sorted(self._git_untracked() - untracked_before):
                target = self.root / added
                if target.is_file():
                    target.unlink(missing_ok=True)
                    removed += 1
            # Restore files that were already dirty before the checkpoint.
            dirty_dir = self.store_dir / checkpoint_id / "dirty"
            for rel in meta.get("dirty_files", []):
                src = dirty_dir / rel
                if src.is_file():
                    dst = self.root / rel
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)
            return True, f"همهٔ تغییرات به checkpoint ({checkpoint_id}) بازگردانده شد ({removed} فایل جدید حذف شد)."

        # Snapshot rollback
        files_before: dict[str, str] = meta.get("files", {})
        snap_files = Path(meta["ref"]) / "files"
        restored = 0
        removed = 0
        # Remove newly added files
        for item in list(self.root.rglob("*")):
            if item.is_symlink() or not item.is_file():
                continue
            rel_path = item.relative_to(self.root)
            if any(part in _IGNORED for part in rel_path.parts):
                continue
            rel = rel_path.as_posix()
            if rel not in files_before:
                item.unlink(missing_ok=True)
                removed += 1
        # Restore modified or deleted files
        for rel, digest in files_before.items():
            target = self.root / rel
            src = snap_files / rel
            if not src.is_file():
                continue
            if not target.is_file() or hashlib.sha256(target.read_bytes()).hexdigest() != digest:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, target)
                restored += 1
        return True, f"همهٔ تغییرات بازگردانده شد ({restored} فایل بازیابی، {removed} فایل جدید حذف شد)."

    def revert_file(self, checkpoint_id: str, rel_path: str) -> tuple[bool, str]:
        """Revert a single workspace file back to its state at ``checkpoint_id``."""
        meta = self._load(checkpoint_id)
        if meta is None:
            return False, "نقطهٔ بازگشت پیدا نشد."
        clean_rel = str(rel_path or "").strip().replace("\\", "/").lstrip("/")
        if not clean_rel or ".." in Path(clean_rel).parts:
            return False, "مسیر فایل معتبر نیست."
        target = (self.root / clean_rel).resolve()
        try:
            target.relative_to(self.root)
        except ValueError:
            return False, "مسیر فایل خارج از Workspace است."

        if meta.get("mode") == "git":
            dirty_backup = self.store_dir / checkpoint_id / "dirty" / clean_rel
            if dirty_backup.is_file():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dirty_backup, target)
                return True, f"فایل {clean_rel} به وضعیت قبل از شروع کار بازگردانده شد."
            untracked_before = set(meta.get("untracked_before", []))
            if clean_rel in (self._git_untracked() - untracked_before):
                target.unlink(missing_ok=True)
                return True, f"فایل جدید {clean_rel} حذف شد."
            ref = str(meta.get("ref", "HEAD"))
            res = _run_git(self.root, "checkout", ref, "--", clean_rel)
            if res.returncode != 0:
                return False, f"بازگردانی فایل ناموفق بود: {(res.stderr or res.stdout).strip()}"
            return True, f"فایل {clean_rel} به وضعیت قبل بازگردانده شد."

        files_before: dict[str, str] = meta.get("files", {})
        snap_src = Path(meta["ref"]) / "files" / clean_rel
        if clean_rel not in files_before:
            if target.is_file():
                target.unlink(missing_ok=True)
                return True, f"فایل جدید {clean_rel} حذف شد."
            return False, f"فایل {clean_rel} در نقطهٔ بازگشت وجود نداشت."
        if not snap_src.is_file():
            return False, f"نسخهٔ پشتیبان {clean_rel} پیدا نشد."
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(snap_src, target)
        return True, f"فایل {clean_rel} بازیابی شد."
