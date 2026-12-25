"""Chat-driven self-development: intent, source tools, session approvals, completion gate and the truthful report."""
import pytest
from _fakes import FakeProvider, reply

from my_ai_agent.core.agent import AgentEngine
from my_ai_agent.core.application.event_bus import EventBus
from my_ai_agent.core.routing.router import Candidate, ProviderRouter, RouterState
from my_ai_agent.core.security.permissions import PermissionPolicy
from my_ai_agent.core.security.workspace import Workspace
from my_ai_agent.core.selfdev import build_dev_prompt, gate_message, looks_like_self_development
from my_ai_agent.core.tools import self_upgrade
from my_ai_agent.core.tools.app_source import ListAppSourceTool, ReadAppSourceTool, SearchAppSourceTool
from my_ai_agent.core.tools.execution import SESSION_APPROVABLE, ToolExecutionService
from my_ai_agent.core.tools.registry import ToolRegistry
from my_ai_agent.core.tools.self_upgrade import (
    PrepareSelfUpgradeTool, ReplaceInUpgradeFileTool, ValidateAndPackageUpgradeTool, WriteUpgradeFileTool,
)
from my_ai_agent.core.upgrade.manager import UpgradeManager

FILES = {
    "pyproject.toml": '[project]\nname = "demo"\n[tool.pytest.ini_options]\npythonpath = ["src", "."]\n',
    "README.md": "demo\n",
    "src/my_ai_agent/__init__.py": '__version__ = "1.0.0"\n',
    "src/my_ai_agent/ui/desktop.py": "\n".join(f"# line {i}" for i in range(1, 1001)) + "\nALIGN = 'left'\n",
    "tests/test_demo.py": "def test_ok():\n    assert True\n",
}


@pytest.fixture
def env(tmp_path, monkeypatch):
    project = tmp_path / "install"
    for rel, text in FILES.items():
        (project / rel).parent.mkdir(parents=True, exist_ok=True)
        (project / rel).write_text(text, encoding="utf-8")
    (project / ".venv").mkdir()
    (project / ".venv" / "secret.py").write_text("TOKEN='x'")
    (project / ".env").write_text("GROQ_API_KEY=gsk_secret")
    (project / ".update_backups").mkdir()
    (project / ".update_backups" / "b.py").write_text("x=1")
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    monkeypatch.setattr(self_upgrade, "_project_root", lambda: project)
    return project, Workspace(ws_dir), ws_dir


# ------------------------------------------------------------------ intent
@pytest.mark.parametrize("text", [
    "صفحه چت الان چپ نویس است برای حالت فارسی میخواهم این مشکل را حل کنی و ارتقا بدهی",
    "خودت را ارتقا بده و یک دکمه خروجی اضافه کن",
    "این برنامه را آپگرید کن",
    "upgrade yourself to support dark mode",
])
def test_self_development_requests_are_recognised(text):
    assert looks_like_self_development(text)


@pytest.mark.parametrize("text", [
    "salam", "hh", "خب ببین انجام بده", "تست کنیم", "چه شد؟",
    "یه توضیحی درباره خودت بده ، قابلیت خود ارتقایی داری؟",     # a QUESTION about the feature, not an order
    "یک ایمیل رسمی بنویس", "این فایل را بخوان و خلاصه کن",
])
def test_ordinary_messages_do_not_trigger_dev_mode(text):
    assert not looks_like_self_development(text)


def test_prompt_contains_build_id_and_forbids_prose_first():
    prompt = build_dev_prompt("چت را راست‌چین کن", "20260101-000000-abcdef")
    assert "چت را راست‌چین کن" in prompt and "20260101-000000-abcdef" in prompt
    assert "PySide6" in prompt and "اولین پاسخ تو باید فراخوانی ابزار باشد" in prompt
    assert gate_message("ready", "x") is None and "ویرایش نکرده" in gate_message("no_changes", "x")
    assert "validate_package_upgrade" in gate_message("needs_validation", "x")


# ------------------------------------------------------------------ source tools
def test_agent_can_read_its_own_source_by_line_range_and_search(env):
    project, ws, _ = env
    read, search, lst = ReadAppSourceTool(ws, project), SearchAppSourceTool(ws, project), ListAppSourceTool(ws, project)
    first = read.execute({"path": "src/my_ai_agent/ui/desktop.py"})
    assert first.ok and "(lines 1-400 of 1001)" in first.content and "continue with start_line=401" in first.content
    tail = read.execute({"path": "src/my_ai_agent/ui/desktop.py", "start_line": 1000, "end_line": 1001})
    assert "ALIGN = 'left'" in tail.content
    hit = search.execute({"query": "align ="})
    assert hit.ok and "src/my_ai_agent/ui/desktop.py:1001:" in hit.content
    assert "src/my_ai_agent/ui/desktop.py  (1001 lines)" in lst.execute({"path_prefix": "src/"}).content


def test_source_tools_never_expose_secrets_or_escape(env):
    project, ws, _ = env
    read, search, lst = ReadAppSourceTool(ws, project), SearchAppSourceTool(ws, project), ListAppSourceTool(ws, project)
    for bad in (".env", ".venv/secret.py", ".update_backups/b.py", "../install/.env", "/etc/passwd", "..\\..\\x.py"):
        assert not read.execute({"path": bad}).ok, bad
    for needle in ("gsk_secret", "TOKEN"):                      # present only in .env / .venv, which must stay invisible
        found = search.execute({"query": needle})
        assert found.ok and found.metadata == {"matches": 0}, needle
    listing = lst.execute({}).content
    assert ".venv" not in listing and ".env" not in listing and ".update_backups" not in listing
    assert not read.execute({"path": "src/my_ai_agent/ui/desktop.py", "build_id": "../../x"}).ok


def test_source_tools_can_read_the_staged_copy(env):
    project, ws, _ = env
    build = PrepareSelfUpgradeTool(ws).execute({"goal": "x"}).metadata["build_id"]
    ReplaceInUpgradeFileTool(ws).execute({"build_id": build, "path": "src/my_ai_agent/ui/desktop.py",
                                          "old_str": "ALIGN = 'left'", "new_str": "ALIGN = 'right'"})
    staged = ReadAppSourceTool(ws, project).execute({"path": "src/my_ai_agent/ui/desktop.py", "build_id": build,
                                                     "start_line": 1001, "end_line": 1001})
    installed = ReadAppSourceTool(ws, project).execute({"path": "src/my_ai_agent/ui/desktop.py", "start_line": 1001, "end_line": 1001})
    assert "right" in staged.content and "left" in installed.content


# ------------------------------------------------------------------ session approvals
def test_session_grant_only_skips_prompts_for_staged_edit_tools(env):
    project, ws, _ = env
    registry = ToolRegistry()
    for tool in (PrepareSelfUpgradeTool(ws), WriteUpgradeFileTool(ws), ReplaceInUpgradeFileTool(ws), ValidateAndPackageUpgradeTool(ws)):
        registry.register(tool)
    from my_ai_agent.core.tools.workspace_tools import WriteFileTool
    registry.register(WriteFileTool(ws))
    service = ToolExecutionService(registry, PermissionPolicy(), EventBus())
    build = PrepareSelfUpgradeTool(ws).execute({"goal": "x"}).metadata["build_id"]
    edit = {"build_id": build, "path": "README.md", "old_str": "demo", "new_str": "demo2"}
    assert service.request("replace_in_upgrade_file", edit).status == "awaiting_approval"      # normal behaviour
    service.grant_session(SESSION_APPROVABLE | {"write_file", "validate_package_upgrade"})     # extras are ignored
    assert service.request("replace_in_upgrade_file", edit).status == "completed"
    assert service.request("write_file", {"path": "a.txt", "content": "x"}).status == "awaiting_approval"
    assert service.request("validate_package_upgrade", {"build_id": build}).status == "awaiting_approval"
    service.clear_session_grants()
    edit2 = {"build_id": build, "path": "README.md", "old_str": "demo2", "new_str": "demo3"}
    assert service.request("replace_in_upgrade_file", edit2).status == "awaiting_approval"


# ------------------------------------------------------------------ the real scenario: a lazy model
def call(name, **args):
    return {"id": f"c-{name}", "name": name, "arguments": args}


def tool_reply(*calls):
    return reply("", tool_calls=list(calls), assistant_message={"role": "assistant", "content": "", "tool_calls": []})


def make_engine(ws):
    registry = ToolRegistry()
    for tool in (PrepareSelfUpgradeTool(ws), WriteUpgradeFileTool(ws), ReplaceInUpgradeFileTool(ws),
                 ValidateAndPackageUpgradeTool(ws)):
        registry.register(tool)
    return AgentEngine(registry, ToolExecutionService(registry, PermissionPolicy(), EventBus()), max_iterations=16), registry


def test_lazy_model_is_pushed_through_the_whole_workflow_by_the_gate(env):
    """The model first just talks ('I applied the changes!'); the gate sends it back until the build is really done."""
    project, ws, ws_dir = env
    manager = UpgradeManager(ws_dir, project, verifier=lambda root: (True, "ok"))
    build = PrepareSelfUpgradeTool(ws).execute({"goal": "راست‌چین"}).metadata["build_id"]
    engine, _ = make_engine(ws)
    engine.execution.grant_session(SESSION_APPROVABLE)
    script = [
        reply("تغییرات اعمال شد! ✅"),                                                      # hallucinated success
        tool_reply(call("replace_in_upgrade_file", build_id=build, path="src/my_ai_agent/ui/desktop.py",
                        old_str="ALIGN = 'left'", new_str="ALIGN = 'right'")),
        reply("ویرایش کردم."),                                                              # stops before validating
        tool_reply(call("validate_package_upgrade", build_id=build)),
        reply("همه‌چیز آماده است."),
    ]
    provider = FakeProvider("groq", script)
    router = ProviderRouter([Candidate("groq", provider, "m")], state=RouterState())
    result = engine.run(None, "m", [{"role": "user", "content": "راست‌چین کن"}], router=router,
                        approval_handler=lambda approval: True,                              # the user clicks "allow" for validate
                        finish_gate=lambda: gate_message(manager.progress(build), build))
    assert result.content == "همه‌چیز آماده است."
    assert sum(1 for s in result.steps if s.kind == "nudge") == 2
    assert manager.progress(build) == "ready"
    plan = manager.plan(build)
    assert [c.path for c in plan.changes] == ["src/my_ai_agent/ui/desktop.py"] and plan.can_apply


def test_model_that_never_uses_tools_ends_with_an_honest_no_changes_state(env):
    project, ws, ws_dir = env
    manager = UpgradeManager(ws_dir, project, verifier=lambda root: (True, "ok"))
    build = PrepareSelfUpgradeTool(ws).execute({"goal": "x"}).metadata["build_id"]
    engine, _ = make_engine(ws)
    provider = FakeProvider("groq", [reply("تغییرات اعمال شد!")])
    router = ProviderRouter([Candidate("groq", provider, "m")], state=RouterState())
    result = engine.run(None, "m", [{"role": "user", "content": "x"}], router=router,
                        finish_gate=lambda: gate_message(manager.progress(build), build), max_nudges=3)
    assert result.content == "تغییرات اعمال شد!"
    assert len(provider.calls) == 4                                    # 1 + 3 nudges, then it is allowed to stop
    assert manager.progress(build) == "no_changes"                     # the app can contradict the model's claim


def test_gate_is_optional_and_ordinary_chats_are_unaffected():
    registry = ToolRegistry()
    engine = AgentEngine(registry, ToolExecutionService(registry, PermissionPolicy(), EventBus()))
    provider = FakeProvider("groq", [reply("سلام")])
    result = engine.run(None, "m", [{"role": "user", "content": "salam"}],
                        router=ProviderRouter([Candidate("groq", provider, "m")], state=RouterState()))
    assert result.content == "سلام" and len(provider.calls) == 1


def test_every_registered_tool_is_actually_offered_to_the_model(tmp_path):
    """A tool without a schema is silently invisible to the model - exactly how a feature can 'exist' yet never be used."""
    from my_ai_agent.app.bootstrap import build_services
    services = build_services(tmp_path)
    engine = AgentEngine(services.tools, services.tool_execution)
    offered = {item["function"]["name"] for item in engine.tool_schemas()}
    assert set(services.tools.names()) <= offered
    assert {"read_app_source", "search_app_source", "list_app_source", "replace_in_upgrade_file"} <= offered
