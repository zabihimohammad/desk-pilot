"""Tests for Hermes-inspired Cross-Session Memory and Self-Improving Skill Library."""
from __future__ import annotations

from pathlib import Path

import pytest
from _fakes import FakeProvider, reply

from my_ai_agent.app.bootstrap import build_services
from my_ai_agent.core.agent import AgentEngine
from my_ai_agent.core.routing.router import Candidate, ProviderRouter, RouterState
from my_ai_agent.core.tools.memory_skills import MemoryStore, SkillLibrary, load_memory_and_skills_context


def test_memory_store_persists_searches_redacts_secrets_and_deletes(tmp_path: Path):
    store = MemoryStore(tmp_path)
    store.upsert("style", "Use Persian RTL and pytest; key=gsk_supersecret1234567890", tags=["prefs"])
    items = store.list_all("rtl")
    assert len(items) == 1
    assert "[REDACTED]" in items[0]["content"]
    assert "gsk_supersecret" not in items[0]["content"]
    assert store.delete("style") is True
    assert store.list_all() == []


def test_skill_library_validates_slug_redacts_and_reads(tmp_path: Path):
    lib = SkillLibrary(tmp_path)
    for bad in ("../evil", "a/b", "", "x", "bad slug!", ".hidden"):
        with pytest.raises(ValueError):
            lib.save_skill(bad, "t", "body")
    path = lib.save_skill("fix-rtl", "Fix RTL layout", "Step 1: check chat_renderer.py (AQ.Ab8RN6KCVEZeUQar6xDsK0FTCbVUCy)", tags=["ui"])
    assert path.is_file()
    skills = lib.list_skills()
    assert len(skills) == 1 and skills[0]["slug"] == "fix-rtl"
    body = lib.read_skill("fix-rtl")
    assert "chat_renderer.py" in body and "AQ.Ab8RN6" not in body and "[REDACTED]" in body
    assert lib.delete_skill("fix-rtl") is True
    assert lib.list_skills() == []


def test_memory_and_skills_auto_inject_into_agent_context(tmp_path: Path):
    services = build_services(tmp_path)
    services.memory_store.upsert("user_lang", "کاربر پاسخ فارسی و کوتاه ترجیح می‌دهد.")
    services.skill_library.save_skill("run-pytest", "Run Tests", "Execute pytest -q")

    ctx = load_memory_and_skills_context(tmp_path)
    assert "user_lang" in ctx and "run-pytest" in ctx

    engine = AgentEngine(services.tools, services.tool_execution, workspace_root=tmp_path)
    provider = FakeProvider("groq", [reply("باشه")])
    res = engine.run(
        None, "m", [{"role": "user", "content": "سلام"}],
        router=ProviderRouter([Candidate("groq", provider, "m")], state=RouterState()),
    )
    assert res.content == "باشه"
    system_prompt = provider.calls[0].messages[0]["content"]
    assert "user_lang" in system_prompt and "run-pytest" in system_prompt
