"""Tests for the embedded QtWebEngine BrowserPanel and BrowserActionTool bridge."""
from __future__ import annotations

import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from my_ai_agent.core.security.workspace import Workspace
from my_ai_agent.core.tools.browser_tool import BrowserActionTool, InteractiveBrowserSession
from my_ai_agent.ui.browser_panel import HAS_WEBENGINE, BrowserPanel, normalize_address_input


def test_normalize_address_input() -> None:
    assert normalize_address_input("https://example.com") == "https://example.com"
    assert normalize_address_input("python.org") == "https://python.org"
    out = normalize_address_input("python tutorial")
    assert out.startswith("https://duckduckgo.com/?q=python+tutorial")


@pytest.mark.skipif(not HAS_WEBENGINE, reason="PySide6-WebEngine not installed")
def test_embedded_browser_panel_live_open_type_click_read_screenshot(tmp_path: Path, monkeypatch) -> None:
    os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--no-sandbox --disable-gpu")
    app = QApplication.instance() or QApplication([])
    # Allow localhost test server in BrowserActionTool by bypassing public IP check for this unit test only
    monkeypatch.setattr("my_ai_agent.ui.browser_panel.validate_public_http_url", lambda u: u)

    html = b"""<!doctype html>
    <html><head><title>Embedded Test</title></head>
    <body>
      <h1>Welcome</h1>
      <input id="q" type="text" placeholder="Search" />
      <button id="go" onclick="document.getElementById('out').innerText='RESULT:' + document.getElementById('q').value">Go</button>
      <div id="out">IDLE</div>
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
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()

    panel = BrowserPanel()
    panel.resize(640, 480)
    ws = Workspace(tmp_path)
    session = InteractiveBrowserSession(tmp_path / "profile")
    session.ui_bridge = panel.bridge
    tool = BrowserActionTool(ws, session)

    results: list[tuple[str, object]] = []

    def worker() -> None:
        try:
            results.append(("open", tool.execute({"action": "open", "url": f"http://127.0.0.1:{port}/"})))
            results.append(("read1", tool.execute({"action": "read"})))
            results.append(("type", tool.execute({"action": "type", "selector": "#q", "text": "hello-web"})))
            results.append(("click", tool.execute({"action": "click", "selector": "#go"})))
            results.append(("read2", tool.execute({"action": "read"})))
            results.append(("shot", tool.execute({"action": "screenshot", "output_path": "shot.png"})))
            results.append(("close", tool.execute({"action": "close"})))
        finally:
            results.append(("DONE", None))

    t = threading.Thread(target=worker, daemon=True)
    t.start()
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        app.processEvents()
        if any(k == "DONE" for k, _ in results):
            break
        time.sleep(0.02)
    t.join(timeout=2)
    server.shutdown()
    panel.close()

    by_name = dict(results)
    assert by_name["open"].ok, by_name["open"].content
    assert "Embedded Test" in by_name["open"].content
    assert by_name["read1"].ok and "Welcome" in by_name["read1"].content
    assert by_name["type"].ok
    assert by_name["click"].ok
    assert by_name["read2"].ok and "RESULT:hello-web" in by_name["read2"].content
    assert by_name["shot"].ok and (tmp_path / "shot.png").is_file()
    assert by_name["close"].ok


@pytest.mark.skipif(not HAS_WEBENGINE, reason="PySide6-WebEngine not installed")
def test_mainwindow_keeps_ui_bridge_after_load_settings(tmp_path: Path, monkeypatch) -> None:
    os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--no-sandbox --disable-gpu")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from my_ai_agent.ui.desktop import MainWindow

    app = QApplication.instance() or QApplication([])
    win = MainWindow()
    try:
        assert win._services.browser_session.ui_bridge is win.browser_panel.bridge
        assert win._services.browser_session.ui_bridge.is_available
    finally:
        win.close()
        app.processEvents()
