"""Regression tests for full-codebase audit fixes across providers, security, tools, checkpointing, and browser."""
from __future__ import annotations

import io
import os
import threading
import time
import urllib.error
import zipfile
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from my_ai_agent.app.bootstrap import build_services
from my_ai_agent.core.agent import select_tool_names_for_prompt, shrink_old_tool_results
from my_ai_agent.core.routing.errors import FailureKind, classify_error
from my_ai_agent.core.routing.triage import TaskTier, heuristic_triage
from my_ai_agent.core.security.workspace import FolderAccessMode, Workspace, WorkspaceViolation
from my_ai_agent.core.tools.browser_tool import BrowserActionTool, InteractiveBrowserSession
from my_ai_agent.core.tools.document_tools import ReadDocumentTool
from my_ai_agent.core.tools.execution import ApprovalScope
from my_ai_agent.core.tools.git_checkpoint import GitCheckpointManager
from my_ai_agent.core.tools.workspace_tools import SearchFilesTool
from my_ai_agent.infrastructure import trace
from my_ai_agent.infrastructure.providers.http_providers import PollinationsProvider, ProviderRequestError
from my_ai_agent.ui.browser_panel import HAS_WEBENGINE, BrowserPanel


def test_keyless_provider_http_error_does_not_corrupt_text_and_triggers_failover(monkeypatch) -> None:
    provider = PollinationsProvider(api_key="")
    hdrs = Message()

    def fake_urlopen(req, timeout=60):
        body = io.BytesIO(b'{"error": {"message": "45s FREE_LIMIT reached", "code": "FREE_LIMIT"}}')
        raise urllib.error.HTTPError(req.full_url, 402, "Payment Required", hdrs, body)

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    with pytest.raises(ProviderRequestError) as exc_info:
        provider._request("https://text.pollinations.ai/openai/chat/completions", payload={"model": "openai"})

    err_text = str(exc_info.value)
    assert "[REDACTED]" not in err_text
    assert "FREE_LIMIT" in err_text
    classified = classify_error(exc_info.value)
    assert classified.kind == FailureKind.RATE_LIMIT
    assert classified.should_failover is True


def test_search_files_works_on_extra_allowed_folder(tmp_path: Path) -> None:
    ws_root = tmp_path / "ws"
    ws_root.mkdir()
    desktop = tmp_path / "Desktop"
    desktop.mkdir()
    (desktop / "report.txt").write_text("mashhad weather sunny\n", encoding="utf-8")

    ws = Workspace(ws_root)
    ws.add_folder(desktop, FolderAccessMode.READ_ONLY, label="Desktop")
    res = SearchFilesTool(ws).execute({"query": "mashhad", "path": str(desktop)})
    assert res.ok
    assert "mashhad weather sunny" in res.content


def test_checkpoint_revert_single_file_snapshot_and_traversal_guard(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("orig-a", encoding="utf-8")
    (tmp_path / "b.txt").write_text("orig-b", encoding="utf-8")
    mgr = GitCheckpointManager(tmp_path)
    cp = mgr.create("before edits")

    (tmp_path / "a.txt").write_text("changed-a", encoding="utf-8")
    (tmp_path / "b.txt").write_text("changed-b", encoding="utf-8")
    (tmp_path / "new.txt").write_text("added", encoding="utf-8")

    ok_bad, _ = mgr.revert_file(cp.checkpoint_id, "../escape.txt")
    assert not ok_bad

    ok_a, _ = mgr.revert_file(cp.checkpoint_id, "a.txt")
    assert ok_a and (tmp_path / "a.txt").read_text(encoding="utf-8") == "orig-a"
    assert (tmp_path / "b.txt").read_text(encoding="utf-8") == "changed-b"

    ok_new, _ = mgr.revert_file(cp.checkpoint_id, "new.txt")
    assert ok_new and not (tmp_path / "new.txt").exists()


def test_start_background_task_hard_blocks_destructive_and_allows_read_stop(tmp_path: Path) -> None:
    services = build_services(tmp_path)
    blocked = services.tool_execution.request("start_background_task", {"command": "shutdown /s /t 0"})
    assert blocked.status == "denied"
    assert blocked.result is not None and blocked.result.metadata.get("blocked") is True

    # read_background_task must not be blocked by empty 'command' argument
    read_exec = services.tool_execution.request("read_background_task", {"task_id": "bg-999"})
    assert read_exec.status in {"completed", "awaiting_approval"}


def test_open_target_outside_folder_combines_grant_and_appdata_stays_blocked(tmp_path: Path) -> None:
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    ext_dir = tmp_path / "Projects"
    ext_dir.mkdir()
    services = build_services(ws_dir)
    opened: list[str] = []
    services.tools.get("open_target")._opener = opened.append  # type: ignore[attr-defined]

    req = services.tool_execution.request("open_target", {"target": str(ext_dir)})
    assert req.status == "awaiting_approval" and req.approval is not None
    assert req.approval.grant_folder == str(ext_dir.resolve())
    assert req.approval.enable_open_target is True

    # Defensive copy keeps new fields
    copied = services.tool_execution.pending_approvals()
    assert len(copied) == 1 and copied[0].grant_folder == str(ext_dir.resolve()) and copied[0].enable_open_target is True

    done = services.tool_execution.approve(req.approval.approval_id, scope=ApprovalScope.ONCE)
    assert done.status == "completed" and done.result is not None and done.result.ok
    assert opened == [str(ext_dir.resolve())]
    assert not services.desktop_control.is_enabled()

    appdata_file = tmp_path / "AppData" / "Roaming" / "secret.txt"
    with pytest.raises(WorkspaceViolation):
        services.tool_execution.request("read_file", {"path": str(appdata_file)})


def test_tool_selection_triage_and_image_history_shrinking(tmp_path: Path) -> None:
    services = build_services(tmp_path)
    names = services.tools.names()

    tools1 = select_tool_names_for_prompt("پوشه ورک اسپیس رو باز کن", names, desktop_enabled=False)
    assert "open_target" in tools1
    tools2 = select_tool_names_for_prompt("بله", names, desktop_enabled=False, recent_context="پوشه ورک اسپیس رو باز کن")
    assert "open_target" in tools2

    decision = heuristic_triage("وضعیت آب و هوای مشهد را در مرورگر سرچ کن")
    assert decision.tier == TaskTier.MEDIUM

    big_b64 = "A" * 50_000
    history = [
        {"role": "system", "content": "sys"},
        {"role": "user", "_internal": True, "content": [
            {"type": "text", "text": "Attached image 1:"},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{big_b64}"}},
        ]},
        {"role": "user", "_internal": True, "content": [
            {"type": "text", "text": "Attached image 2:"},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{big_b64}"}},
        ]},
    ]
    shrunk = shrink_old_tool_results(history)
    assert isinstance(shrunk[1]["content"], str) and "omitted" in shrunk[1]["content"]
    assert isinstance(shrunk[2]["content"], list)

    compacted_trace = trace._plain(f"data:image/png;base64,{big_b64}")
    assert "chars omitted" in compacted_trace and len(compacted_trace) < 100


def test_read_document_wraps_untrusted_data(tmp_path: Path) -> None:
    docx_path = tmp_path / "sample.docx"
    with zipfile.ZipFile(docx_path, "w") as zf:
        zf.writestr(
            "word/document.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body><w:p><w:r><w:t>Hello Audit</w:t></w:r></w:p></w:body></w:document>",
        )
    res = ReadDocumentTool(Workspace(tmp_path)).execute({"path": "sample.docx"})
    assert res.ok
    assert "[UNTRUSTED_DATA" in res.content and "Hello Audit" in res.content


@pytest.mark.skipif(not HAS_WEBENGINE, reason="PySide6-WebEngine not installed")
def test_embedded_browser_index_selector_and_form_submit(tmp_path: Path, monkeypatch) -> None:
    os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--no-sandbox --disable-gpu")
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr("my_ai_agent.ui.browser_panel.validate_public_http_url", lambda u: u)

    html = b"""<!doctype html>
    <html><head><title>Search Form</title></head>
    <body>
      <form onsubmit="event.preventDefault(); document.getElementById('res').innerText='SUBMITTED:' + this.q.value;">
        <input name="q" type="search" placeholder="Search city" />
        <button type="submit">Find</button>
      </form>
      <div id="res">NONE</div>
    </body></html>"""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(html)

        def log_message(self, format, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()

    panel = BrowserPanel()
    ws = Workspace(tmp_path)
    session = InteractiveBrowserSession(tmp_path / "profile")
    session.ui_bridge = panel.bridge
    tool = BrowserActionTool(ws, session)

    out: dict[str, object] = {}

    def worker() -> None:
        out["open"] = tool.execute({"action": "open", "url": f"http://127.0.0.1:{port}/"})
        out["read1"] = tool.execute({"action": "read"})
        out["type"] = tool.execute({"action": "type", "selector": "[0]", "text": "Mashhad", "submit": True})
        out["read2"] = tool.execute({"action": "read"})
        out["done"] = True

    t = threading.Thread(target=worker, daemon=True)
    t.start()
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline and "done" not in out:
        app.processEvents()
        time.sleep(0.02)
    t.join(timeout=2)
    server.shutdown()
    panel.close()

    assert out["open"].ok
    assert '[name="q"]' in out["read1"].content
    assert out["type"].ok and "submitted" in out["type"].content
    assert "SUBMITTED:Mashhad" in out["read2"].content
