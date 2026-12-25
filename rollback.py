"""Standalone safety net: restore the files saved before the most recent applied update.

Uses only the standard library on purpose, so it still works if an update broke the application.
Usage:  python rollback.py          (or double-click ROLLBACK_LAST_UPDATE.bat)
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

PROTECTED = {"launch.py", "rollback.py", "ROLLBACK_LAST_UPDATE.bat", "START_AGENT.bat", "install_windows.bat"}
ALLOWED_DIRS = {"src", "tests", "docs"}
ALLOWED_FILES = {"README.md", "pyproject.toml", "requirements.txt"}


def _allowed(rel: str) -> bool:
    parts = Path(rel).parts
    if not parts or rel in PROTECTED or ".." in parts or Path(rel).is_absolute():
        return False
    return parts[0] in ALLOWED_FILES if len(parts) == 1 else parts[0] in ALLOWED_DIRS


def rollback_latest(project_dir: Path) -> tuple[bool, str]:
    backups = project_dir / ".update_backups"
    records = []
    if backups.is_dir():
        for entry in sorted(backups.iterdir(), reverse=True):
            try:
                data = json.loads((entry / "backup.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict) and not data.get("rolled_back"):
                records.append((entry, data))
    if not records:
        return False, "No update backup to restore."
    entry, record = records[0]
    restored = 0
    for item in record.get("files", []):
        rel = str(item.get("path", ""))
        if not _allowed(rel):
            continue
        target = project_dir / rel
        if item.get("existed"):
            source = entry / "files" / rel
            if source.is_file():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
                restored += 1
        elif target.is_file():
            target.unlink()
            restored += 1
    record["rolled_back"] = True
    (entry / "backup.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    (backups / "pending.json").unlink(missing_ok=True)
    return True, f"Restored {restored} file(s) from backup {record.get('backup_id')}."


if __name__ == "__main__":
    ok, message = rollback_latest(Path(__file__).resolve().parent)
    print(message)
    raise SystemExit(0 if ok else 1)
