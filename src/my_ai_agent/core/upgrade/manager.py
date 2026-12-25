"""Apply a validated, staged upgrade to the installed application - safely.

Design rules
------------
* The *agent can never apply* an upgrade. Applying is a UI action that the user confirms after
  reviewing the diff; nothing here is exposed as an agent tool.
* Only content that was validated is applied: the staged tree's SHA-256 hashes must equal the
  hashes recorded by ``validate_package_upgrade``. Editing a file after validation blocks apply.
* Only allow-listed project paths can change. The launcher and rollback scripts are never touched,
  so the safety net cannot be rewritten by an upgrade.
* Every overwritten file is backed up outside the Workspace (``<project>/.update_backups``), which
  agent tools cannot reach. A failed write or a failed post-apply import check rolls back at once.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from my_ai_agent.core.security.process_env import sanitized_environment

EXCLUDED_PARTS = frozenset({".git", ".venv", "venv", "__pycache__", ".pytest_cache", ".mypy_cache",
                            ".ruff_cache", ".agent_data", ".update_backups", "dist", "build"})
ALLOWED_TOP_DIRS = frozenset({"src", "tests", "docs"})
ALLOWED_TOP_FILES = frozenset({"README.md", "pyproject.toml", "requirements.txt"})
# Never replaced by an upgrade: the code that starts the app and undoes a bad update.
PROTECTED_FILES = frozenset({"launch.py", "rollback.py", "ROLLBACK_LAST_UPDATE.bat",
                             "START_AGENT.bat", "install_windows.bat"})
# Allowed, but changing them alters the app's own safety rules, so the UI demands extra confirmation.
SENSITIVE_PREFIXES = (
    "src/my_ai_agent/core/security/", "src/my_ai_agent/core/upgrade/",
    "src/my_ai_agent/core/tools/self_upgrade.py", "src/my_ai_agent/core/tools/execution.py",
    "src/my_ai_agent/core/tools/system_operations.py", "src/my_ai_agent/infrastructure/credentials.py",
)
DEPENDENCY_FILES = frozenset({"requirements.txt", "pyproject.toml"})
_BUILD_ID = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{6}$")
_MAX_FILE_BYTES = 2_000_000


def hash_tree(root: Path) -> dict[str, str]:
    """SHA-256 of every regular, non-excluded file under ``root`` (posix relative paths)."""
    result: dict[str, str] = {}
    root = Path(root)
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        rel = path.relative_to(root)
        if any(part in EXCLUDED_PARTS for part in rel.parts) or path.suffix == ".pyc":
            continue
        result[rel.as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def is_allowed(rel: str) -> bool:
    parts = PurePosixPath(rel).parts
    if not parts or rel in PROTECTED_FILES:
        return False
    if len(parts) == 1:
        return parts[0] in ALLOWED_TOP_FILES
    return parts[0] in ALLOWED_TOP_DIRS


def is_sensitive(rel: str) -> bool:
    return any(rel == p or rel.startswith(p) for p in SENSITIVE_PREFIXES)


@dataclass(frozen=True, slots=True)
class FileChange:
    path: str
    kind: str                  # added | modified
    sensitive: bool = False


@dataclass(slots=True)
class UpgradePlan:
    build_id: str
    goal: str
    changes: list[FileChange] = field(default_factory=list)
    ignored: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    tests_passed: bool | None = None
    needs_install: bool = False

    @property
    def can_apply(self) -> bool:
        return not self.problems and bool(self.changes)

    @property
    def has_sensitive(self) -> bool:
        return any(change.sensitive for change in self.changes)


@dataclass(frozen=True, slots=True)
class UpgradeCandidate:
    build_id: str
    goal: str
    status: str
    tests_passed: bool | None


@dataclass(slots=True)
class ApplyResult:
    ok: bool
    message: str
    backup_id: str | None = None
    files: list[str] = field(default_factory=list)


@dataclass(slots=True)
class RollbackResult:
    ok: bool
    message: str
    backup_id: str | None = None
    files: list[str] = field(default_factory=list)


Verifier = Callable[[Path], "tuple[bool, str]"]


def import_check(project_root: Path, timeout: float = 90.0) -> tuple[bool, str]:
    """Import the application's UI module from the updated tree in a fresh interpreter."""
    code = ("import sys; sys.path.insert(0, 'src'); import my_ai_agent.ui.desktop, my_ai_agent.app.bootstrap")
    env = sanitized_environment()
    env["QT_QPA_PLATFORM"] = "offscreen"
    try:
        done = subprocess.run([sys.executable, "-I", "-c", code], cwd=project_root, capture_output=True,
                              text=True, timeout=timeout, check=False, env=env)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"{type(exc).__name__}: {exc}"
    if done.returncode != 0:
        return False, (done.stderr or done.stdout).strip()[-1500:]
    return True, "ok"


class UpgradeManager:
    def __init__(self, workspace_root: Path, project_root: Path, *, verifier: Verifier | None = None) -> None:
        self.workspace_root = Path(workspace_root).resolve()
        self.project_root = Path(project_root).resolve()
        self.builds_dir = self.workspace_root / ".agent_updates" / "builds"
        self.backups_dir = self.project_root / ".update_backups"
        self._verifier = verifier or import_check

    # ------------------------------------------------------------------ discovery
    def _build(self, build_id: str) -> Path:
        if not _BUILD_ID.fullmatch(str(build_id)):
            raise ValueError("شناسهٔ ساخت نامعتبر است.")
        return self.builds_dir / build_id

    def _manifest(self, build_id: str) -> dict:
        path = self._build(build_id) / "upgrade.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def candidates(self) -> list[UpgradeCandidate]:
        if not self.builds_dir.is_dir():
            return []
        found = []
        for entry in sorted(self.builds_dir.iterdir(), reverse=True):
            if not (entry.is_dir() and _BUILD_ID.fullmatch(entry.name)):
                continue
            manifest = self._manifest(entry.name)
            found.append(UpgradeCandidate(entry.name, str(manifest.get("goal", ""))[:300],
                                          str(manifest.get("status", "staged")), manifest.get("tests_passed")))
        return found

    # ------------------------------------------------------------------ planning
    def plan(self, build_id: str) -> UpgradePlan:
        base = self._build(build_id)
        manifest = self._manifest(build_id)
        plan = UpgradePlan(build_id, str(manifest.get("goal", "")), tests_passed=manifest.get("tests_passed"))
        staged = base / "project"
        if not staged.is_dir():
            plan.problems.append("پروژهٔ مرحله‌بندی‌شده پیدا نشد.")
            return plan
        if manifest.get("status") not in {"validated"}:
            plan.problems.append("این ساخت هنوز اعتبارسنجی نشده یا قبلاً اعمال شده است (validate_package_upgrade).")
        if manifest.get("tests_passed") is False:
            plan.problems.append("تست‌های این ساخت ناموفق بوده‌اند.")
        recorded = manifest.get("validated_hashes")
        current = hash_tree(staged)
        if not isinstance(recorded, dict) or not recorded:
            plan.problems.append("هش اعتبارسنجی ثبت نشده؛ validate_package_upgrade را دوباره اجرا کن.")
        elif recorded != current:
            changed = sorted(set(recorded) ^ set(current) | {k for k in recorded if k in current and recorded[k] != current[k]})
            plan.problems.append("فایل‌ها بعد از اعتبارسنجی تغییر کرده‌اند (" + ", ".join(changed[:5]) + ")؛ دوباره اعتبارسنجی کن.")
        for rel, digest in current.items():
            target = self.project_root / rel
            same = target.is_file() and not target.is_symlink() and hashlib.sha256(target.read_bytes()).hexdigest() == digest
            if same:
                continue
            if not is_allowed(rel):
                plan.ignored.append(rel)
                continue
            if (staged / rel).stat().st_size > _MAX_FILE_BYTES:
                plan.problems.append(f"فایل خیلی بزرگ است: {rel}")
                continue
            plan.changes.append(FileChange(rel, "modified" if target.is_file() else "added", is_sensitive(rel)))
        plan.needs_install = any(change.path in DEPENDENCY_FILES for change in plan.changes)
        for change in plan.changes:
            if change.path.endswith(".py"):
                try:
                    compile((staged / change.path).read_text(encoding="utf-8"), change.path, "exec")
                except (SyntaxError, ValueError, UnicodeDecodeError) as exc:
                    plan.problems.append(f"خطای نحوی در {change.path}: {exc}")
        if not plan.changes and not plan.problems:
            plan.problems.append("هیچ تغییری نسبت به نسخهٔ نصب‌شده وجود ندارد.")
        return plan

    def progress(self, build_id: str) -> str:
        """no_changes | needs_validation | ready | <problem text> - ground truth about a staged build."""
        plan = self.plan(build_id)
        if not plan.changes:
            return "no_changes"
        if plan.can_apply:
            return "ready"
        if any("اعتبارسنجی" in problem for problem in plan.problems):
            return "needs_validation"
        return "؛ ".join(plan.problems)

    def unified_diff(self, build_id: str, rel: str, max_chars: int = 60_000) -> str:
        staged = self._build(build_id) / "project" / rel
        current = self.project_root / rel
        try:
            new = staged.read_text(encoding="utf-8").splitlines(keepends=True)
            old = current.read_text(encoding="utf-8").splitlines(keepends=True) if current.is_file() else []
        except (OSError, UnicodeDecodeError):
            return "(فایل متنی UTF-8 نیست)"
        text = "".join(difflib.unified_diff(old, new, f"a/{rel}", f"b/{rel}"))
        return text[:max_chars] + ("\n… (ادامه حذف شد)" if len(text) > max_chars else "")

    # ------------------------------------------------------------------ apply
    def apply(self, build_id: str) -> ApplyResult:
        plan = self.plan(build_id)
        if not plan.can_apply:
            return ApplyResult(False, "؛ ".join(plan.problems) or "چیزی برای اعمال نیست.")
        staged = self._build(build_id) / "project"
        backup_id = time.strftime("%Y%m%d-%H%M%S")
        backup = self.backups_dir / backup_id
        files_dir = backup / "files"
        files_dir.mkdir(parents=True, exist_ok=False)
        record = {"backup_id": backup_id, "build_id": build_id, "goal": plan.goal,
                  "created": time.strftime("%Y-%m-%d %H:%M:%S"), "version_before": self._version(),
                  "files": [{"path": c.path, "existed": (self.project_root / c.path).is_file()} for c in plan.changes],
                  "rolled_back": False}
        try:
            for item in record["files"]:
                if item["existed"]:
                    dest = files_dir / item["path"]
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(self.project_root / item["path"], dest)
            (backup / "backup.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
            for change in plan.changes:
                target = self.project_root / change.path
                target.parent.mkdir(parents=True, exist_ok=True)
                tmp = target.with_name(target.name + ".upd-tmp")
                shutil.copyfile(staged / change.path, tmp)
                os.replace(tmp, target)
        except Exception as exc:
            self._restore(backup_id)
            return ApplyResult(False, f"اعمال به‌روزرسانی شکست خورد و همه‌چیز بازگردانده شد: {type(exc).__name__}: {exc}", backup_id)
        ok, detail = self._verifier(self.project_root)
        if not ok:
            self._restore(backup_id)
            return ApplyResult(False, "نسخهٔ جدید در بررسی بارگذاری رد شد و به‌طور خودکار بازگردانده شد:\n" + detail, backup_id)
        (self.backups_dir / "pending.json").write_text(
            json.dumps({"backup_id": backup_id, "build_id": build_id}), encoding="utf-8")
        manifest_path = self._build(build_id) / "upgrade.json"
        manifest = self._manifest(build_id)
        manifest.update({"status": "applied", "backup_id": backup_id})
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        note = " (پس از راه‌اندازی مجدد، install_windows.bat را اجرا کن؛ وابستگی‌ها تغییر کرده‌اند.)" if plan.needs_install else ""
        return ApplyResult(True, f"{len(plan.changes)} فایل اعمال شد. پشتیبان: {backup_id}{note}", backup_id,
                           [c.path for c in plan.changes])

    def _version(self) -> str:
        try:
            text = (self.project_root / "src" / "my_ai_agent" / "__init__.py").read_text(encoding="utf-8")
            match = re.search(r'__version__\s*=\s*"([^"]+)"', text)
            return match.group(1) if match else "?"
        except OSError:
            return "?"

    # ------------------------------------------------------------------ rollback
    def backups(self) -> list[dict]:
        if not self.backups_dir.is_dir():
            return []
        result = []
        for entry in sorted(self.backups_dir.iterdir(), reverse=True):
            try:
                data = json.loads((entry / "backup.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict):
                result.append(data)
        return result

    def _restore(self, backup_id: str) -> list[str]:
        backup = self.backups_dir / backup_id
        record = json.loads((backup / "backup.json").read_text(encoding="utf-8")) if (backup / "backup.json").is_file() else None
        restored: list[str] = []
        if record is None:
            return restored
        for item in record["files"]:
            rel = item["path"]
            if not is_allowed(rel):          # never trust a backup record to touch protected files
                continue
            target = self.project_root / rel
            if item["existed"]:
                source = backup / "files" / rel
                if source.is_file():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, target)
                    restored.append(rel)
            elif target.is_file():
                target.unlink()
                restored.append(rel)
        record["rolled_back"] = True
        (backup / "backup.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        (self.backups_dir / "pending.json").unlink(missing_ok=True)
        return restored

    def rollback(self, backup_id: str | None = None) -> RollbackResult:
        candidates = [b for b in self.backups() if not b.get("rolled_back")]
        if backup_id is not None:
            candidates = [b for b in candidates if b.get("backup_id") == backup_id]
        if not candidates:
            return RollbackResult(False, "پشتیبانِ قابل بازگردانی وجود ندارد.")
        chosen = candidates[0]["backup_id"]
        files = self._restore(chosen)
        return RollbackResult(True, f"{len(files)} فایل به نسخهٔ قبل برگشت.", chosen, files)

    # ------------------------------------------------------------------ post-start confirmation
    def pending(self) -> dict | None:
        try:
            return json.loads((self.backups_dir / "pending.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def confirm_pending(self) -> bool:
        """Called once the updated app has started successfully; disarms the automatic rollback."""
        path = self.backups_dir / "pending.json"
        existed = path.is_file()
        path.unlink(missing_ok=True)
        return existed
