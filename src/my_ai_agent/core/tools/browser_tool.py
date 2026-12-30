"""Headless and interactive CDP browser tools using already-installed Chrome or Edge (zero extra download)."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import struct
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Any

from my_ai_agent.core.security.permissions import ActionRisk
from my_ai_agent.core.security.process_env import sanitized_environment
from my_ai_agent.core.security.workspace import Workspace, WorkspaceViolation
from my_ai_agent.core.tools.base import ToolResult, ToolSpec
from my_ai_agent.core.tools.desktop_tools import wrap_untrusted_data
from my_ai_agent.core.tools.web_tools import _html_to_text, validate_public_http_url


def find_installed_browser() -> Path | None:
    """Locate an already-installed Chrome or Microsoft Edge binary on Windows."""
    candidates = [
        Path(os.environ.get("ProgramFiles", "")) / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("ProgramFiles(x86)", "")) / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("ProgramFiles(x86)", "")) / "Microsoft/Edge/Application/msedge.exe",
        Path(os.environ.get("ProgramFiles", "")) / "Microsoft/Edge/Application/msedge.exe",
    ]
    for path in candidates:
        if str(path) and path.is_file():
            return path
    return None


class BrowsePageTool:
    """Render JS-heavy web pages or capture page screenshots using installed Chrome/Edge."""

    def __init__(self, workspace: Workspace, browser_fn=None) -> None:
        self.workspace = workspace
        self._browser_fn = browser_fn or find_installed_browser

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            "browse_page",
            "Render a public http(s) web page with headless Chrome/Edge (action='inspect' for JS-rendered text, or 'screenshot' to save PNG in workspace).",
            ActionRisk.READ,
        )

    def effective_risk(self, arguments: dict[str, Any]) -> ActionRisk:
        action = str(arguments.get("action", "inspect")).strip().casefold()
        return ActionRisk.WRITE if action == "screenshot" else ActionRisk.READ

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        url = str(arguments.get("url", "")).strip()
        action = str(arguments.get("action", "inspect")).strip().casefold() or "inspect"
        if action not in {"inspect", "screenshot"}:
            return ToolResult(False, "action must be 'inspect' or 'screenshot'.")
        try:
            validate_public_http_url(url)
        except ValueError as exc:
            return ToolResult(False, str(exc))

        browser = self._browser_fn()
        if browser is None:
            return ToolResult(False, "No installed Chrome or Microsoft Edge binary was found.")

        if action == "screenshot":
            rel = str(arguments.get("output_path", "page_screenshot.png")).strip() or "page_screenshot.png"
            try:
                out_path = self.workspace.resolve(rel, write=True)
            except WorkspaceViolation as exc:
                return ToolResult(False, str(exc))
            out_path.parent.mkdir(parents=True, exist_ok=True)
            cmd = [
                str(browser), "--headless=new", "--disable-gpu", "--no-sandbox",
                "--window-size=1280,800", f"--screenshot={out_path}", url,
            ]
            try:
                proc = subprocess.run(
                    cmd, env=sanitized_environment(), capture_output=True, text=True, timeout=30,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
                )
            except Exception as exc:
                return ToolResult(False, f"Browser screenshot failed: {type(exc).__name__}: {exc}")
            if not out_path.is_file():
                return ToolResult(False, f"Screenshot was not created (exit={proc.returncode}).")
            return ToolResult(True, f"Rendered page screenshot saved to {rel}. Use read_image to inspect it.",
                              {"url": url, "path": rel})

        cmd = [str(browser), "--headless=new", "--disable-gpu", "--no-sandbox", "--dump-dom", url]
        try:
            proc = subprocess.run(
                cmd, env=sanitized_environment(), capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=30,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
            )
        except Exception as exc:
            return ToolResult(False, f"Browser inspect failed: {type(exc).__name__}: {exc}")
        text = _html_to_text(proc.stdout or "")
        if not text:
            return ToolResult(False, f"Browser returned empty page content (exit={proc.returncode}).")
        if len(text) > 15_000:
            text = text[:15_000] + "\n\n… [truncated at 15000 chars]"
        return ToolResult(True, wrap_untrusted_data(f"browser:{url}", text), {"url": url, "chars": len(text)})


class _SimpleWebSocket:
    """Minimal RFC 6455 text WebSocket client for loopback Chrome DevTools Protocol."""

    def __init__(self, ws_url: str, timeout: float = 15.0) -> None:
        rest = ws_url.removeprefix("ws://")
        host_port, path = rest.split("/", 1)
        host, port_str = host_port.split(":", 1)
        self._sock = socket.create_connection((host, int(port_str)), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET /{path} HTTP/1.1\r\n"
            f"Host: {host_port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self._sock.sendall(req.encode("ascii"))
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise RuntimeError("WebSocket handshake failed.")
            buf += chunk
        if b"101" not in buf.split(b"\r\n", 1)[0]:
            raise RuntimeError("WebSocket upgrade rejected.")
        self._extra = buf.split(b"\r\n\r\n", 1)[1]

    def _recv_exact(self, n: int) -> bytes:
        out = bytearray()
        if self._extra:
            take = min(n, len(self._extra))
            out.extend(self._extra[:take])
            self._extra = self._extra[take:]
        while len(out) < n:
            chunk = self._sock.recv(n - len(out))
            if not chunk:
                raise RuntimeError("WebSocket closed unexpectedly.")
            out.extend(chunk)
        return bytes(out)

    def send_text(self, text: str) -> None:
        data = text.encode("utf-8")
        mask = os.urandom(4)
        header = bytearray([0x81])
        length = len(data)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        self._sock.sendall(bytes(header) + masked)

    def recv_text(self) -> str:
        while True:
            b1, b2 = self._recv_exact(2)
            opcode = b1 & 0x0F
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._recv_exact(8))[0]
            if b2 & 0x80:
                mask = self._recv_exact(4)
                raw = bytes(b ^ mask[i % 4] for i, b in enumerate(self._recv_exact(length)))
            else:
                raw = self._recv_exact(length)
            if opcode == 0x8:
                raise RuntimeError("WebSocket closed by browser.")
            if opcode == 0x9:
                continue
            if opcode in (0x1, 0x0):
                return raw.decode("utf-8", errors="replace")

    def close(self) -> None:
        try:
            self._sock.close()
        except OSError:
            pass


class InteractiveBrowserSession:
    """Stateful Chrome/Edge CDP session for navigating, reading, clicking, typing, and screenshots."""

    def __init__(self, profile_dir: Path, browser_fn=None, *, headless: bool = False) -> None:
        self.profile_dir = Path(profile_dir)
        self._browser_fn = browser_fn or find_installed_browser
        self.headless = headless
        self._proc: subprocess.Popen | None = None
        self._port: int | None = None
        self._cmd_id = 0
        self.ui_bridge: Any | None = None

    def _free_port(self) -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return int(s.getsockname()[1])

    def ensure_started(self) -> int:
        if self._proc is not None and self._proc.poll() is None and self._port is not None:
            return self._port
        browser = self._browser_fn()
        if browser is None:
            raise RuntimeError("No installed Chrome or Microsoft Edge binary was found.")
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        port = self._free_port()
        args = [
            str(browser),
            f"--remote-debugging-port={port}",
            f"--user-data-dir={self.profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
        ]
        if self.headless:
            args.append("--headless=new")
        args.append("about:blank")
        self._proc = subprocess.Popen(
            args, env=sanitized_environment(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=(getattr(subprocess, "CREATE_NO_WINDOW", 0) if (os.name == "nt" and self.headless) else 0),
        )
        deadline = time.monotonic() + 12.0
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=1.5) as resp:
                    if resp.status == 200:
                        self._port = port
                        return port
            except Exception:
                time.sleep(0.25)
        raise RuntimeError("Chrome/Edge CDP debugging port did not become ready.")

    def _page_ws_url(self) -> str:
        port = self.ensure_started()
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=5) as resp:
            targets = json.loads(resp.read().decode("utf-8"))
        for t in targets:
            if t.get("type") == "page" and t.get("webSocketDebuggerUrl"):
                return str(t["webSocketDebuggerUrl"])
        raise RuntimeError("No active browser page target found.")

    def cdp(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        ws = _SimpleWebSocket(self._page_ws_url())
        try:
            self._cmd_id += 1
            cid = self._cmd_id
            ws.send_text(json.dumps({"id": cid, "method": method, "params": params or {}}))
            while True:
                msg = json.loads(ws.recv_text())
                if msg.get("id") == cid:
                    if msg.get("error"):
                        raise RuntimeError(f"CDP error: {msg['error']}")
                    return msg.get("result") or {}
        finally:
            ws.close()

    def eval_js(self, expression: str) -> Any:
        res = self.cdp("Runtime.evaluate", {"expression": expression, "returnByValue": True})
        return (res.get("result") or {}).get("value")

    def close(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self._proc.kill()
        self._proc = None
        self._port = None


class BrowserActionTool:
    """Interactive browser tool: open URLs, read clickable elements/text, click, type, and take screenshots."""

    def __init__(self, workspace: Workspace, session: InteractiveBrowserSession) -> None:
        self.workspace = workspace
        self.session = session

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            "browser_action",
            "Operate a live Chrome/Edge browser window (action: open, read, click, type, screenshot, close) on public http(s) URLs.",
            ActionRisk.READ,
        )

    def effective_risk(self, arguments: dict[str, Any]) -> ActionRisk:
        action = str(arguments.get("action", "read")).strip().casefold()
        if action in {"click", "type"}:
            return ActionRisk.EXECUTE
        if action == "screenshot":
            return ActionRisk.WRITE
        return ActionRisk.READ

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        action = str(arguments.get("action", "read")).strip().casefold()
        if action not in {"open", "read", "click", "type", "screenshot", "close"}:
            return ToolResult(False, "action must be one of: open, read, click, type, screenshot, close.")
        if self.session.ui_bridge is not None and self.session.ui_bridge.is_available:
            return self.session.ui_bridge.execute(action, arguments, self.workspace)

        try:
            if action == "close":
                self.session.close()
                return ToolResult(True, "Browser session closed.")

            if action == "open":
                url = validate_public_http_url(str(arguments.get("url", "")))
                self.session.cdp("Page.enable", {})
                self.session.cdp("Page.navigate", {"url": url})
                deadline = time.monotonic() + 8.0
                while time.monotonic() < deadline:
                    time.sleep(0.3)
                    state = self.session.eval_js("document.readyState + '|' + location.href") or ""
                    if isinstance(state, str) and state.startswith("complete|") and not state.endswith("|about:blank"):
                        break
                title = self.session.eval_js("document.title") or ""
                return ToolResult(True, f"Opened {url} (title: {title})", {"url": url, "title": title})

            if action == "read":
                js = """(() => {
                    const els = Array.from(document.querySelectorAll('a,button,input,textarea,select,[role=button]'))
                        .slice(0, 40)
                        .map((el, i) => {
                            const txt = (el.innerText || el.textContent || el.value || el.placeholder || el.getAttribute('aria-label') || '').trim().slice(0, 60);
                            const tag = el.tagName.toLowerCase();
                            const id = el.id ? '#' + el.id : '';
                            const name = el.getAttribute('name') ? `[name="${el.getAttribute('name')}"]` : '';
                            const tp = (tag === 'input' && el.type) ? `(${el.type})` : '';
                            return `[${i}] <${tag}${id}${name}${tp}> ${txt}`;
                        });
                    const body = (document.body ? document.body.innerText : '').trim().slice(0, 8000);
                    return JSON.stringify({url: location.href, title: document.title, elements: els, text: body});
                })()"""
                raw = self.session.eval_js(js)
                data = json.loads(raw) if isinstance(raw, str) else {}
                elems = "\n".join(data.get("elements") or [])
                text = f"URL: {data.get('url', '')}\nTitle: {data.get('title', '')}\n\nInteractive elements:\n{elems}\n\nPage text:\n{data.get('text', '')}"
                return ToolResult(True, wrap_untrusted_data(f"browser:{data.get('url', '')}", text), {"url": data.get("url", "")})

            if action == "click":
                target = str(arguments.get("selector", "") or arguments.get("text", "")).strip()
                if not target:
                    return ToolResult(False, "selector or text is required for click.")
                t_json = json.dumps(target)
                js = f"""(() => {{
                    const q = {t_json}.trim();
                    const allInteractive = Array.from(document.querySelectorAll('a,button,input,textarea,select,[role=button]'));
                    let el = null;
                    const idxMatch = q.match(/^\\[?(\\d+)\\]?$/);
                    if (idxMatch) {{
                        el = allInteractive[parseInt(idxMatch[1], 10)] || null;
                    }}
                    if (!el) {{
                        try {{ el = document.querySelector(q); }} catch (e) {{}}
                    }}
                    if (!el) {{
                        el = allInteractive.find(e => (e.innerText || e.textContent || e.value || e.getAttribute('aria-label') || '').toLowerCase().includes(q.toLowerCase()));
                    }}
                    if (!el) return 'NOT_FOUND';
                    el.click();
                    return 'CLICKED:' + (el.innerText || el.value || el.tagName).trim().slice(0, 60);
                }})()"""
                res = str(self.session.eval_js(js) or "")
                if res == "NOT_FOUND":
                    return ToolResult(False, f"Could not find clickable element matching: {target}")
                time.sleep(0.8)
                return ToolResult(True, res, {"target": target})

            if action == "type":
                selector = str(arguments.get("selector", "")).strip()
                text = str(arguments.get("text", ""))
                submit = bool(arguments.get("submit", False))
                if not selector:
                    return ToolResult(False, "selector is required for type.")
                s_json, v_json, sub_json = json.dumps(selector), json.dumps(text), json.dumps(submit)
                js = f"""(() => {{
                    const q = {s_json}.trim();
                    const allInteractive = Array.from(document.querySelectorAll('a,button,input,textarea,select,[role=button]'));
                    let el = null;
                    const idxMatch = q.match(/^\\[?(\\d+)\\]?$/);
                    if (idxMatch) {{
                        el = allInteractive[parseInt(idxMatch[1], 10)] || null;
                    }}
                    if (!el) {{
                        try {{ el = document.querySelector(q); }} catch (e) {{}}
                    }}
                    if (!el) {{
                        el = Array.from(document.querySelectorAll('input,textarea')).find(
                            e => (e.placeholder || e.getAttribute('name') || e.getAttribute('aria-label') || '').toLowerCase().includes(q.toLowerCase())
                        );
                    }}
                    if (!el) return 'NOT_FOUND';
                    el.focus();
                    el.value = {v_json};
                    el.dispatchEvent(new Event('input', {{bubbles: true}}));
                    el.dispatchEvent(new Event('change', {{bubbles: true}}));
                    if ({sub_json}) {{
                        for (const evType of ['keydown', 'keypress', 'keyup']) {{
                            el.dispatchEvent(new KeyboardEvent(evType, {{key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true}}));
                        }}
                        if (el.form) {{
                            if (typeof el.form.requestSubmit === 'function') el.form.requestSubmit();
                            else el.form.submit();
                        }}
                    }}
                    return 'TYPED';
                }})()"""
                res = str(self.session.eval_js(js) or "")
                if res == "NOT_FOUND":
                    return ToolResult(False, f"Input element not found: {selector}")
                if submit:
                    time.sleep(0.8)
                return ToolResult(True, f"Typed into {selector}" + (" and submitted" if submit else ""), {"selector": selector, "submit": submit})

            # screenshot
            rel = str(arguments.get("output_path", "browser_view.png")).strip() or "browser_view.png"
            out_path = self.workspace.resolve(rel, write=True)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            shot = self.session.cdp("Page.captureScreenshot", {"format": "png"})
            out_path.write_bytes(base64.b64decode(shot["data"]))
            return ToolResult(True, f"Browser screenshot saved to {rel}. Use read_image to inspect it.", {"path": rel})
        except (WorkspaceViolation, ValueError, Exception) as exc:
            return ToolResult(False, f"Browser action '{action}' failed: {type(exc).__name__}: {exc}")

