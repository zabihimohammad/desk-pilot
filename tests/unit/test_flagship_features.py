import io
import json
import sys
import zipfile
from pathlib import Path

from pypdf import PdfWriter
from PySide6.QtWidgets import QApplication

from _fakes import FakeProvider, reply
from my_ai_agent.app.bootstrap import build_services
from my_ai_agent.core.agent import AgentEngine
from my_ai_agent.core.automation import AutomationStore, CreateAutomationTool, DeleteAutomationTool, ListAutomationsTool
from my_ai_agent.core.security.permissions import ActionRisk
from my_ai_agent.core.security.workspace import Workspace
from my_ai_agent.core.tools.browser_tool import BrowsePageTool, BrowserActionTool, InteractiveBrowserSession, find_installed_browser
from my_ai_agent.core.tools.document_tools import ReadDocumentTool
from my_ai_agent.core.tools.fs_tools import RepoMapTool, VerifyProjectTool
from my_ai_agent.core.tools.mcp_client import McpCallTool, McpListServersTool, McpManager, McpServerConfig
from my_ai_agent.ui.actions_panel import ActionsPanel
from my_ai_agent.ui.chat_renderer import render_markdown


def test_read_document_pdf_docx_xlsx_and_boundary(tmp_path: Path):
    ws = Workspace(tmp_path)
    tool = ReadDocumentTool(ws)

    # Real PDF
    pdf_path = tmp_path / "doc.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    with pdf_path.open("wb") as f:
        writer.write(f)
    res_pdf = tool.execute({"path": "doc.pdf"})
    assert res_pdf.ok and res_pdf.metadata["total_pages"] == 1

    # Real DOCX OOXML
    docx_path = tmp_path / "note.docx"
    with zipfile.ZipFile(docx_path, "w") as zf:
        zf.writestr(
            "word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body><w:p><w:r><w:t>Hello Word Doc</w:t></w:r></w:p></w:body></w:document>",
        )
    res_docx = tool.execute({"path": "note.docx"})
    assert res_docx.ok and "Hello Word Doc" in res_docx.content

    # Real XLSX OOXML
    xlsx_path = tmp_path / "sheet.xlsx"
    with zipfile.ZipFile(xlsx_path, "w") as zf:
        zf.writestr(
            "xl/sharedStrings.xml",
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><si><t>Revenue</t></si></sst>',
        )
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<sheetData><row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1"><v>420</v></c></row></sheetData></worksheet>',
        )
    res_xlsx = tool.execute({"path": "sheet.xlsx"})
    assert res_xlsx.ok and "Revenue" in res_xlsx.content and "420" in res_xlsx.content

    assert not tool.execute({"path": "../outside.pdf"}).ok


def test_repo_map_and_verify_project(tmp_path: Path):
    ws = Workspace(tmp_path)
    (tmp_path / "app.py").write_text("class Engine:\n    pass\n\ndef run():\n    return 1\n", encoding="utf-8")
    rm = RepoMapTool(ws).execute({})
    assert rm.ok and "app.py -> Engine, run" in rm.content

    vp = VerifyProjectTool(ws).execute({})
    assert vp.ok and "[py_compile] exit=0" in vp.content


def test_mcp_real_stdio_server_roundtrip(tmp_path: Path):
    server_py = tmp_path / "fake_mcp.py"
    server_py.write_text(
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    msg = json.loads(line)\n"
        "    rid = msg.get('id')\n"
        "    m = msg.get('method')\n"
        "    if m == 'initialize':\n"
        "        print(json.dumps({'jsonrpc':'2.0','id':rid,'result':{'protocolVersion':'2024-11-05'}}), flush=True)\n"
        "    elif m == 'tools/list':\n"
        "        print(json.dumps({'jsonrpc':'2.0','id':rid,'result':{'tools':[{'name':'ping','description':'Ping tool'}]}}), flush=True)\n"
        "    elif m == 'tools/call':\n"
        "        arg = msg['params']['arguments'].get('msg', '')\n"
        "        print(json.dumps({'jsonrpc':'2.0','id':rid,'result':{'content':[{'type':'text','text':'PONG:' + arg}]}}), flush=True)\n",
        encoding="utf-8",
    )
    mgr = McpManager(tmp_path / "mcp.json")
    mgr.register(McpServerConfig(name="demo", command=sys.executable, args=[str(server_py)]))
    try:
        listed = McpListServersTool(mgr).execute({"server": "demo"})
        assert listed.ok and "ping" in listed.content
        called = McpCallTool(mgr).execute({"server": "demo", "tool": "ping", "arguments": {"msg": "hi"}})
        assert called.ok and "PONG:hi" in called.content and "[UNTRUSTED_DATA" in called.content
    finally:
        mgr.close_all()


def test_browse_page_ssrf_and_installed_browser(tmp_path: Path):
    ws = Workspace(tmp_path)
    tool = BrowsePageTool(ws)
    assert not tool.execute({"url": "http://127.0.0.1:8000", "action": "inspect"}).ok
    assert not tool.execute({"url": "file:///C:/Windows/win.ini", "action": "inspect"}).ok
    assert find_installed_browser() is not None


def test_automations_store_and_tools(tmp_path: Path):
    store = AutomationStore(tmp_path / "auto.db")
    c_res = CreateAutomationTool(store).execute({"name": "Daily", "prompt": "Check status", "interval_minutes": 60})
    assert c_res.ok
    jid = c_res.metadata["job_id"]
    assert len(store.due_jobs(now=1000.0)) == 1
    store.mark_ran(jid, "ok", now=1000.0)
    assert len(store.due_jobs(now=1060.0)) == 0
    assert len(store.due_jobs(now=1000.0 + 3600.0)) == 1
    assert "Daily" in ListAutomationsTool(store).execute({}).content
    assert DeleteAutomationTool(store).execute({"job_id": jid}).ok


def test_streaming_callback_clickable_links_and_actions_panel_revert(tmp_path: Path):
    services = build_services(tmp_path)
    engine = AgentEngine(services.tools, services.tool_execution, workspace_root=tmp_path)
    chunks: list[str] = []
    res = engine.run(
        FakeProvider("groq", [reply("سلام!", "groq")]),
        "m1",
        [{"role": "user", "content": "سلام"}],
        on_text_chunk=chunks.append,
    )
    assert res.content == "سلام!"
    assert chunks == ["سلام!"]

    html = render_markdown(r"Check C:\Users\Noor-Rayaneh\Desktop\test.py please")
    assert 'href="file:///C:/Users/Noor-Rayaneh/Desktop/test.py"' in html

    QApplication.instance() or QApplication([])
    panel = ActionsPanel()
    reverted: list[str] = []
    panel.file_revert_requested.connect(reverted.append)
    panel.set_session_diff("--- a/foo.py\n+++ b/foo.py\n@@ -1 +1 @@\n-a\n+b", True)
    assert panel.changed_files_combo.count() == 1
    panel.revert_file_button.click()
    assert reverted == ["foo.py"]


def test_interactive_browser_action_real_chrome_cdp(tmp_path: Path):
    ws = Workspace(tmp_path)
    session = InteractiveBrowserSession(tmp_path / "profile", headless=True)
    tool = BrowserActionTool(ws, session)
    assert tool.effective_risk({"action": "click"}) == ActionRisk.EXECUTE
    assert tool.effective_risk({"action": "type"}) == ActionRisk.EXECUTE
    assert tool.effective_risk({"action": "screenshot"}) == ActionRisk.WRITE
    assert tool.effective_risk({"action": "read"}) == ActionRisk.READ
    assert not tool.execute({"action": "open", "url": "http://127.0.0.1:8080"}).ok

    try:
        opened = tool.execute({"action": "open", "url": "https://example.com"})
        assert opened.ok, opened.content
        read_res = tool.execute({"action": "read"})
        assert read_res.ok and "Example Domain" in read_res.content and "[UNTRUSTED_DATA" in read_res.content
        shot = tool.execute({"action": "screenshot", "output_path": "shot.png"})
        assert shot.ok and (tmp_path / "shot.png").is_file()
        clicked = tool.execute({"action": "click", "text": "Learn more"})
        assert clicked.ok, clicked.content
    finally:
        tool.execute({"action": "close"})
