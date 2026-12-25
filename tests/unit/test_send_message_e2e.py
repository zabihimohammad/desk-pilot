"""Press send in the real window against a fake OpenAI-compatible server and wait for the reply."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from PySide6.QtWidgets import QApplication

from my_ai_agent.ui.desktop import MainWindow


class Fake(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        body = json.dumps({"choices": [{"message": {"role": "assistant", "content": "PONG"}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.mark.parametrize("prompt", ["سلام", "فایل‌های پوشه را لیست کن"])
def test_send_message_gets_reply(prompt, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    window._routing.auto_failover = False
    window._routing.smart_triage = False
    window.provider_combo.setCurrentText("Custom")
    window.custom_url_edit.setText(f"http://127.0.0.1:{server.server_port}/v1")
    window.model_edit.setCurrentText("fake")
    window.prompt_edit.setPlainText(prompt)
    window.run_button.click()
    assert not window.progress.isHidden()
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline and not (
            "PONG" in window.chat_view.toPlainText() and window.run_button.isEnabled()):
        app.processEvents()
        time.sleep(0.02)
    app.processEvents()
    assert window.progress.isHidden() and window.progress.steps
    window.close()
    server.shutdown()
    assert "PONG" in window.chat_view.toPlainText() and window.run_button.isEnabled()
