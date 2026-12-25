"""Hermes-inspired Cross-Session Memory and Self-Improving Skill Library (zero external dependencies)."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from threading import RLock
from typing import Any

from my_ai_agent.core.security.permissions import ActionRisk
from my_ai_agent.core.security.workspace import Workspace
from my_ai_agent.core.tools.base import ToolResult, ToolSpec
from my_ai_agent.infrastructure.logging_setup import redact

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,50}$")
MAX_MEMORIES = 100
MAX_MEMORY_CHARS = 1000
MAX_SKILL_CHARS = 16_000
MAX_CONTEXT_CHARS = 3500


class MemoryStore:
    """Thread-safe, secret-redacted cross-session memory stored in Workspace/.agent_data/memories.json."""

    def __init__(self, workspace_root: Path) -> None:
        self.path = Path(workspace_root).resolve() / ".agent_data" / "memories.json"
        self._lock = RLock()

    def _load(self) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except (OSError, ValueError):
            return []

    def _save(self, items: list[dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def upsert(self, key: str, content: str, tags: list[str] | None = None) -> dict[str, Any]:
        clean_key = " ".join(str(key).split())[:80]
        clean_content = redact(str(content).strip())[:MAX_MEMORY_CHARS]
        clean_tags = [str(t).strip().casefold()[:30] for t in (tags or []) if str(t).strip()][:8]
        if not clean_key or not clean_content:
            raise ValueError("key and content are required.")
        entry = {
            "key": clean_key,
            "content": clean_content,
            "tags": clean_tags,
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        with self._lock:
            items = [i for i in self._load() if str(i.get("key", "")).casefold() != clean_key.casefold()]
            items.insert(0, entry)
            items = items[:MAX_MEMORIES]
            self._save(items)
        return entry

    def list_all(self, query: str = "") -> list[dict[str, Any]]:
        needle = str(query or "").strip().casefold()
        with self._lock:
            items = self._load()
        if not needle:
            return items
        return [
            i for i in items
            if needle in str(i.get("key", "")).casefold()
            or needle in str(i.get("content", "")).casefold()
            or any(needle in str(t).casefold() for t in (i.get("tags") or []))
        ]

    def delete(self, key: str) -> bool:
        target = str(key).strip().casefold()
        with self._lock:
            items = self._load()
            kept = [i for i in items if str(i.get("key", "")).casefold() != target]
            if len(kept) == len(items):
                return False
            self._save(kept)
            return True


class SkillLibrary:
    """Reusable Markdown skill files stored in Workspace/.agent_skills/<slug>.md."""

    def __init__(self, workspace_root: Path) -> None:
        self.root = Path(workspace_root).resolve() / ".agent_skills"

    @staticmethod
    def validate_slug(slug: str) -> str:
        clean = str(slug or "").strip().lower().replace(" ", "-")
        if not _SLUG_RE.fullmatch(clean):
            raise ValueError("Skill slug must be 2-51 chars of lowercase a-z, 0-9, '-', or '_'.")
        return clean

    def save_skill(self, slug: str, title: str, instructions: str, tags: list[str] | None = None) -> Path:
        clean_slug = self.validate_slug(slug)
        clean_title = " ".join(str(title).split())[:120] or clean_slug
        clean_body = redact(str(instructions).strip())[:MAX_SKILL_CHARS]
        clean_tags = ", ".join(str(t).strip()[:30] for t in (tags or []) if str(t).strip())[:120]
        if not clean_body:
            raise ValueError("Skill instructions cannot be empty.")
        self.root.mkdir(parents=True, exist_ok=True)
        target = (self.root / f"{clean_slug}.md").resolve()
        target.relative_to(self.root.resolve())
        doc = (
            f"# {clean_title}\n"
            f"tags: {clean_tags}\n"
            f"updated_at: {time.strftime('%Y-%m-%d %H:%M:%S')}\n\n"
            f"{clean_body}\n"
        )
        target.write_text(doc, encoding="utf-8")
        return target

    def list_skills(self) -> list[dict[str, str]]:
        if not self.root.is_dir():
            return []
        found: list[dict[str, str]] = []
        for path in sorted(self.root.glob("*.md")):
            if path.is_symlink() or not path.is_file():
                continue
            slug = path.stem
            if not _SLUG_RE.fullmatch(slug):
                continue
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except (OSError, UnicodeDecodeError):
                continue
            title = lines[0].lstrip("# ").strip() if lines else slug
            tags = ""
            for line in lines[1:5]:
                if line.lower().startswith("tags:"):
                    tags = line.split(":", 1)[1].strip()
                    break
            found.append({"slug": slug, "title": title[:120], "tags": tags[:120]})
        return found

    def read_skill(self, slug: str) -> str:
        clean_slug = self.validate_slug(slug)
        target = (self.root / f"{clean_slug}.md").resolve()
        target.relative_to(self.root.resolve())
        if not target.is_file() or target.is_symlink():
            raise FileNotFoundError(f"Skill not found: {clean_slug}")
        return target.read_text(encoding="utf-8")[:MAX_SKILL_CHARS]

    def delete_skill(self, slug: str) -> bool:
        clean_slug = self.validate_slug(slug)
        target = (self.root / f"{clean_slug}.md").resolve()
        target.relative_to(self.root.resolve())
        if target.is_file():
            target.unlink()
            return True
        return False


def load_memory_and_skills_context(workspace_root: Path | None) -> str:
    """Compact system-prompt addendum listing remembered facts and available skill slugs."""
    if workspace_root is None:
        return ""
    sections: list[str] = []
    memories = MemoryStore(workspace_root).list_all()[:15]
    if memories:
        lines = [f"- {m['key']}: {m['content'][:160]}" for m in memories]
        sections.append("SAVED CROSS-SESSION MEMORY (user preferences/project facts):\n" + "\n".join(lines))
    skills = SkillLibrary(workspace_root).list_skills()[:20]
    if skills:
        lines = [f"- {s['slug']}: {s['title']}" + (f" [{s['tags']}]" if s["tags"] else "") for s in skills]
        sections.append("AVAILABLE LEARNED SKILLS (call read_skill when relevant):\n" + "\n".join(lines))
    if not sections:
        return ""
    combined = "\n\n--- MEMORY & SKILLS ---\n" + "\n\n".join(sections)
    return combined[:MAX_CONTEXT_CHARS]


# ------------------------------------------------------------------ Agent tools
class SaveMemoryTool:
    def __init__(self, workspace: Workspace) -> None:
        self._store = MemoryStore(workspace.root)

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            "save_memory",
            "Save a concise cross-session fact or user preference (never store secrets/keys).",
            ActionRisk.READ,
        )

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        try:
            entry = self._store.upsert(
                str(arguments.get("key", "")),
                str(arguments.get("content", "")),
                arguments.get("tags") if isinstance(arguments.get("tags"), list) else None,
            )
        except ValueError as exc:
            return ToolResult(False, str(exc))
        return ToolResult(True, f"حافظه ذخیره شد: {entry['key']}", entry)


class RecallMemoryTool:
    def __init__(self, workspace: Workspace) -> None:
        self._store = MemoryStore(workspace.root)

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec("recall_memory", "Search or list saved cross-session memories.", ActionRisk.READ)

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        query = str(arguments.get("query", "")).strip()
        items = self._store.list_all(query)
        if not items:
            return ToolResult(True, "هیچ حافظه‌ای پیدا نشد.", {"count": 0})
        text = "\n".join(f"- [{i['key']}] {i['content']}" for i in items[:30])
        return ToolResult(True, text, {"count": len(items), "items": items[:30]})


class SaveSkillTool:
    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace
        self._lib = SkillLibrary(workspace.root)

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            "save_skill",
            "Save a reusable step-by-step skill to Workspace/.agent_skills/<slug>.md after completing a repeatable workflow.",
            ActionRisk.WRITE,
        )

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        try:
            path = self._lib.save_skill(
                str(arguments.get("slug", "")),
                str(arguments.get("title", "")),
                str(arguments.get("instructions", "")),
                arguments.get("tags") if isinstance(arguments.get("tags"), list) else None,
            )
        except (ValueError, OSError) as exc:
            return ToolResult(False, str(exc))
        return ToolResult(True, f"مهارت ذخیره شد: {path.name}", {"slug": path.stem, "path": str(path)})


class ListSkillsTool:
    def __init__(self, workspace: Workspace) -> None:
        self._lib = SkillLibrary(workspace.root)

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec("list_skills", "List all reusable learned skills in Workspace/.agent_skills.", ActionRisk.READ)

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        skills = self._lib.list_skills()
        if not skills:
            return ToolResult(True, "هنوز مهارتی ذخیره نشده است.", {"count": 0})
        text = "\n".join(f"- {s['slug']}: {s['title']}" + (f" ({s['tags']})" if s["tags"] else "") for s in skills)
        return ToolResult(True, text, {"count": len(skills), "skills": skills})


class ReadSkillTool:
    def __init__(self, workspace: Workspace) -> None:
        self._lib = SkillLibrary(workspace.root)

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec("read_skill", "Read a learned skill's instructions by its slug.", ActionRisk.READ)

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        try:
            body = self._lib.read_skill(str(arguments.get("slug", "")))
        except (ValueError, FileNotFoundError, OSError) as exc:
            return ToolResult(False, str(exc))
        return ToolResult(True, body, {"slug": str(arguments.get("slug", ""))})
