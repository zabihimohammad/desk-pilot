"""Unit tests for 0.26.0 features: patch/glob/grep, checkpoints, autonomy, scopes, plan, budgets, AGENTS.md, providers, and SSE streaming."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from _fakes import FakeProvider, reply

from my_ai_agent.app.bootstrap import build_services
from my_ai_agent.core.agent import AgentBudget, AgentEngine, load_agents_md, summarize_history_if_needed
from my_ai_agent.core.models.base import ModelRequest
from my_ai_agent.core.routing.router import Candidate, ProviderRouter, RouterState
from my_ai_agent.core.security.permissions import AutonomyLevel
from my_ai_agent.core.security.workspace import Workspace
from my_ai_agent.core.tools.execution import ApprovalScope
from my_ai_agent.core.tools.fs_tools import PatchFileTool
from my_ai_agent.core.tools.git_checkpoint import GitCheckpointManager
from my_ai_agent.infrastructure.logging_setup import redact
from my_ai_agent.infrastructure.providers.http_providers import (
    CustomOpenAIProvider, OpenRouterProvider, VaayaProvider,
)


def test_patch_file_exact_replacement_crlf_and_diff(tmp_path: Path):
    f = tmp_path / "app.py"
    f.write_bytes(b"a = 1\r\nb = 2\r\n")
    tool = PatchFileTool(Workspace(tmp_path))
    diff_preview = tool.preview_diff({"path": "app.py", "old_str": "b = 2", "new_str": "b = 42"})
    assert "-b = 2" in diff_preview and "+b = 42" in diff_preview
    res = tool.execute({"path": "app.py", "old_str": "b = 2", "new_str": "b = 42"})
    assert res.ok and "+b = 42" in res.metadata["diff"]
    assert f.read_bytes() == b"a = 1\r\nb = 42\r\n"


def test_checkpoint_diff_and_rollback_all_snapshot_mode(tmp_path: Path):
    (tmp_path / "a.txt").write_text("original\n", encoding="utf-8")
    mgr = GitCheckpointManager(tmp_path)
    cp = mgr.create("test task")
    (tmp_path / "a.txt").write_text("modified\n", encoding="utf-8")
    (tmp_path / "new.txt").write_text("created\n", encoding="utf-8")
    diff = mgr.diff_since(cp.checkpoint_id)
    assert "-original" in diff and "+modified" in diff and "+created" in diff
    ok, msg = mgr.rollback_all(cp.checkpoint_id)
    assert ok, msg
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "original\n"
    assert not (tmp_path / "new.txt").exists()


def test_autonomy_levels_and_scoped_approvals(tmp_path: Path):
    services = build_services(tmp_path)
    sandbox = tmp_path / ".agent_sandbox"
    sandbox.mkdir()
    (tmp_path / "x.txt").write_text("v1", encoding="utf-8")
    (sandbox / "s.txt").write_text("v1", encoding="utf-8")

    # 1. Default ASK_ALL asks for write
    p1 = services.tool_execution.request("patch_file", {"path": "x.txt", "old_str": "v1", "new_str": "v2"})
    assert p1.status == "awaiting_approval" and p1.approval and "-v1" in p1.approval.diff
    # Approve with SESSION scope -> next patch_file auto-approves
    assert services.tool_execution.approve(p1.approval.approval_id, scope=ApprovalScope.SESSION).status == "completed"
    p2 = services.tool_execution.request("patch_file", {"path": "x.txt", "old_str": "v2", "new_str": "v3"})
    assert p2.status == "completed"
    services.tool_execution.clear_user_session_approvals()

    # 2. COMMAND_PATTERN scope (interpreters such as python are never remembered)
    c1 = services.tool_execution.request("run_command", {"command": "echo 1"})
    assert c1.status == "awaiting_approval" and c1.approval.command_pattern == "echo"
    assert services.tool_execution.approve(c1.approval.approval_id, scope=ApprovalScope.COMMAND_PATTERN).status == "completed"
    c2 = services.tool_execution.request("run_command", {"command": "echo 2"})
    assert c2.status == "completed" and "2" in c2.result.content
    assert services.tool_execution.request("run_command", {"command": "echo a ; echo b"}).status == "awaiting_approval"
    services.tool_execution.clear_user_session_approvals()

    # 3. AUTO_EDIT auto-approves edits, still asks for run_command and trash_file
    services.permissions.set_autonomy(AutonomyLevel.AUTO_EDIT)
    assert services.tool_execution.request("patch_file", {"path": "x.txt", "old_str": "v3", "new_str": "v4"}).status == "completed"
    assert services.tool_execution.request("run_command", {"command": "python -c \"print(3)\""}).status == "awaiting_approval"
    assert services.tool_execution.request("trash_file", {"path": "x.txt"}).status == "awaiting_approval"

    # 4. SANDBOX_AUTO auto-approves inside .agent_sandbox, asks outside
    services.permissions.set_autonomy(AutonomyLevel.SANDBOX_AUTO)
    assert services.tool_execution.request("patch_file", {"path": ".agent_sandbox/s.txt", "old_str": "v1", "new_str": "v2"}).status == "completed"
    assert services.tool_execution.request("patch_file", {"path": "x.txt", "old_str": "v4", "new_str": "v5"}).status == "awaiting_approval"


def test_plan_tool_agents_md_summarization_budget_and_planner_model(tmp_path: Path):
    (tmp_path / "AGENTS.md").write_text("Always use snake_case in this repo.", encoding="utf-8")
    loaded = load_agents_md(tmp_path)
    assert "Always use snake_case" in loaded

    # Summarization compacts long middle history
    long_hist = [{"role": "system", "content": "sys"}, {"role": "user", "content": "goal"}]
    for i in range(25):
        long_hist.append({"role": "tool", "name": "read_file", "content": "X" * 2000})
    compacted = summarize_history_if_needed(long_hist)
    assert len(compacted) < len(long_hist)
    assert any("خلاصهٔ خودکار" in m["content"] for m in compacted)

    # Plan tool + separate planner router
    services = build_services(tmp_path)
    engine = AgentEngine(services.tools, services.tool_execution, max_iterations=10, workspace_root=tmp_path)
    planner = FakeProvider("gemini", [
        reply("", tool_calls=[{"id": "p1", "name": "update_plan", "arguments": {"steps": [{"id": "1", "title": "Read", "status": "done"}]}}],
              assistant_message={"role": "assistant", "content": "", "tool_calls": []}),
    ])
    executor = FakeProvider("groq", [reply("تمام شد.")])
    actions: list[dict] = []
    res = engine.run(
        None, "m", [{"role": "user", "content": "برنامه‌ریزی کن"}],
        router=ProviderRouter([Candidate("groq", executor, "fast-model")], state=RouterState()),
        planner_router=ProviderRouter([Candidate("gemini", planner, "smart-model")], state=RouterState()),
        action_handler=actions.append,
        budget=AgentBudget(max_iterations=5, max_seconds=60.0),
    )
    assert res.content == "تمام شد."
    assert len(planner.calls) == 1 and len(executor.calls) == 1
    assert "Always use snake_case" in planner.calls[0].messages[0]["content"]
    assert any(a.get("steps") for a in actions)


def test_new_providers_redaction_and_sse_streaming():
    assert "[REDACTED]" in redact("key=vaaya_sk_K5ipKdU8BDpKGJ0qW7cf1Z06eMHaL2ewf13Xp2KGA64")
    assert "[REDACTED]" in redact("key=sk-or-v1-abcdef1234567890abcdef")
    assert VaayaProvider.BASE_URL == "https://vaaya.ai/api/llm/v1"
    assert OpenRouterProvider.BASE_URL == "https://openrouter.ai/api/v1"

    # Real local SSE server for CustomOpenAIProvider.generate_stream
    class SSEHandler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for chunk in ("سلام ", "دنیا!"):
                payload = json.dumps({"choices": [{"delta": {"content": chunk}}]})
                self.wfile.write(f"data: {payload}\n\n".encode("utf-8"))
            self.wfile.write(b"data: [DONE]\n\n")

    server = HTTPServer(("127.0.0.1", 0), SSEHandler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        provider = CustomOpenAIProvider(api_key="", base_url=f"http://127.0.0.1:{port}/v1")
        chunks: list[str] = []
        resp = provider.generate_stream(
            ModelRequest(model="local-test", messages=[{"role": "user", "content": "hi"}]),
            on_chunk=chunks.append,
        )
        assert resp.content == "سلام دنیا!"
        assert chunks == ["سلام ", "دنیا!"]
    finally:
        server.shutdown()
