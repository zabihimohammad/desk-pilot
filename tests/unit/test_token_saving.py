"""Unit tests for token-saving optimizations: Zero-Tools mode, On-Demand tool groups, compact guidance, and tighter caps."""
from __future__ import annotations

import json
from pathlib import Path

from _fakes import FakeProvider, reply

from my_ai_agent.app.bootstrap import build_services
from my_ai_agent.core.agent import (
    CONTEXT_COMPACT_CHAR_LIMIT,
    CONTEXT_KEEP_RECENT,
    TOOL_GROUPS,
    TOOL_OUTPUT_HISTORY_LIMIT,
    AgentEngine,
    select_tool_names_for_prompt,
    summarize_history_if_needed,
)
from my_ai_agent.core.routing.router import Candidate, ProviderRouter, RouterState


def test_zero_tools_mode_for_ordinary_chat(tmp_path: Path):
    services = build_services(tmp_path)
    names = services.tools.names()
    for prompt in ("سلام", "چه توانایی هایی داری؟", "این متن انگلیسی را ترجمه کن", "یک ایمیل کوتاه بنویس"):
        assert select_tool_names_for_prompt(prompt, names) == frozenset(), prompt

    engine = AgentEngine(services.tools, services.tool_execution, workspace_root=tmp_path)
    provider = FakeProvider("groq", [reply("سلام!")])
    engine.run(
        None, "m", [{"role": "user", "content": "چه توانایی هایی داری؟"}],
        router=ProviderRouter([Candidate("groq", provider, "m")], state=RouterState()),
        include_tools=frozenset(),
    )
    req = provider.calls[0]
    assert req.tools == []
    assert "No tools are attached" in req.messages[0]["content"]

    full_size = len(json.dumps(engine.tool_schemas())) + len(engine.SYSTEM_GUIDANCE)
    compact_size = len(req.messages[0]["content"])
    assert compact_size < full_size * 0.25


def test_on_demand_tool_groups_only_include_relevant_tools(tmp_path: Path):
    services = build_services(tmp_path)
    names = services.tools.names()

    file_tools = select_tool_names_for_prompt("فایل notes.txt را بخوان", names)
    assert file_tools == (TOOL_GROUPS["files"] & set(names))
    assert "run_command" not in file_tools
    assert "list_windows" not in file_tools
    assert "prepare_self_upgrade" not in file_tools

    mem_tools = select_tool_names_for_prompt("یادت باشد همیشه فارسی جواب بدهی", names)
    assert mem_tools == (TOOL_GROUPS["memory"] & set(names))

    # Desktop tools excluded while desktop_enabled=False, included when True
    assert not (select_tool_names_for_prompt("اسکرین شات بگیر", names, desktop_enabled=False) & TOOL_GROUPS["desktop"])
    assert TOOL_GROUPS["desktop"] <= select_tool_names_for_prompt("اسکرین شات بگیر", names, desktop_enabled=True)

    # Self-dev includes self_upgrade tools
    dev_tools = select_tool_names_for_prompt("دکمه اضافه کن", names, self_dev=True)
    assert "prepare_self_upgrade" in dev_tools and "replace_in_upgrade_file" in dev_tools

    # Build/save requests attach file tools immediately
    build_tools = select_tool_names_for_prompt("یک بازی شطرنج نمونه بساز", names)
    assert "write_file" in build_tools and "patch_file" in build_tools

    # Short confirmations ("بله", "تایید") inherit tools from recent context
    confirm_tools = select_tool_names_for_prompt(
        "بله", names,
        recent_context="آیا می‌خواهید این بازی شطرنج را در پوشه Workspace با write_file ایجاد کنم؟",
    )
    assert "write_file" in confirm_tools

    # Standalone "بله" with no tool context stays Zero-Tools
    assert select_tool_names_for_prompt("بله", names, recent_context="خوبی؟") == frozenset()


def test_tighter_history_compaction_and_tool_output_truncation():
    assert CONTEXT_COMPACT_CHAR_LIMIT == 10_000
    assert CONTEXT_KEEP_RECENT == 6

    long_hist = [{"role": "system", "content": "sys"}, {"role": "user", "content": "goal"}]
    for i in range(12):
        long_hist.append({"role": "tool", "name": "read_file", "content": "A" * 1200})
    compacted = summarize_history_if_needed(long_hist)
    assert len(compacted) == 2 + 1 + CONTEXT_KEEP_RECENT
    assert "خلاصهٔ خودکار" in compacted[2]["content"]

    msg = AgentEngine._tool_message({"id": "c1", "name": "read_file"}, "Z" * (TOOL_OUTPUT_HISTORY_LIMIT + 500))
    assert "truncated 500 chars" in msg["content"]
    assert "read_file_range" in msg["content"]
