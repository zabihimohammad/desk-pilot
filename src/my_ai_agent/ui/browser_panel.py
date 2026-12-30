"""Embedded interactive QtWebEngine browser panel + thread-safe bridge for Desk Pilot."""
from __future__ import annotations

import json
import threading
import urllib.parse
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, QTimer, QUrl, Qt, Signal
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLineEdit, QProgressBar, QPushButton, QSizePolicy, QVBoxLayout,
)

try:
    from PySide6.QtWebEngineWidgets import QWebEngineView
    HAS_WEBENGINE = True
except ImportError:  # pragma: no cover - fallback when WebEngine is not installed
    QWebEngineView = None  # type: ignore[assignment,misc]
    HAS_WEBENGINE = False

from my_ai_agent.core.security.workspace import Workspace, WorkspaceViolation
from my_ai_agent.core.tools.base import ToolResult
from my_ai_agent.core.tools.desktop_tools import wrap_untrusted_data
from my_ai_agent.core.tools.web_tools import validate_public_http_url

DEFAULT_HOME_URL = "https://duckduckgo.com"


def normalize_address_input(raw: str) -> str:
    """Turn a user address-bar entry into a URL or a DuckDuckGo search URL."""
    text = raw.strip()
    if not text:
        return DEFAULT_HOME_URL
    lower = text.casefold()
    if lower.startswith(("http://", "https://")):
        return text
    if " " not in text and "." in text and not text.startswith("."):
        return f"https://{text}"
    return f"https://duckduckgo.com/?q={urllib.parse.quote_plus(text)}"


class QtBrowserBridge(QObject):
    """Thread-safe bridge from worker-thread BrowserActionTool to GUI-thread BrowserPanel."""

    command_requested = Signal(object)

    def __init__(self, panel: BrowserPanel) -> None:
        super().__init__(panel)
        self._panel = panel
        self.command_requested.connect(panel.handle_agent_command, Qt.ConnectionType.QueuedConnection)

    @property
    def is_available(self) -> bool:
        return HAS_WEBENGINE

    def execute(self, action: str, arguments: dict[str, Any], workspace: Workspace) -> ToolResult:
        if not self.is_available:
            raise RuntimeError("Embedded WebEngine browser is not available.")
        done = threading.Event()
        box: dict[str, Any] = {}
        payload = {
            "action": action,
            "arguments": dict(arguments),
            "workspace": workspace,
            "done": done,
            "box": box,
        }
        self.command_requested.emit(payload)
        if not done.wait(timeout=20.0):
            return ToolResult(False, f"Embedded browser timed out on action '{action}'.")
        result = box.get("result")
        if isinstance(result, ToolResult):
            return result
        return ToolResult(False, f"Embedded browser failed on action '{action}'.")


class BrowserPanel(QFrame):
    """Embedded live web browser side-panel (usable by both user and Desk Pilot agent)."""

    visibility_changed = Signal(bool)

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("monitorPanel")
        self.setMinimumWidth(460)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 10, 10, 10)
        outer.setSpacing(6)

        header = QHBoxLayout()
        header.setSpacing(6)
        title = QLabel("مرورگر وب")
        title.setObjectName("panelTitle")
        self.status_pill = QLabel("آماده")
        self.status_pill.setObjectName("pill")
        self.status_pill.setProperty("tone", "ok")
        self.close_btn = QPushButton("✕")
        self.close_btn.setMaximumWidth(28)
        self.close_btn.setMaximumHeight(26)
        self.close_btn.setToolTip("بستن پنل مرورگر")
        self.close_btn.clicked.connect(lambda: self.setVisible(False))
        header.addWidget(title)
        header.addWidget(self.status_pill)
        header.addStretch(1)
        header.addWidget(self.close_btn)
        outer.addLayout(header)

        nav = QHBoxLayout()
        nav.setSpacing(4)
        self.back_btn = QPushButton("◀")
        self.forward_btn = QPushButton("▶")
        self.reload_btn = QPushButton("↻")
        self.home_btn = QPushButton("⌂")
        for btn, tip in (
            (self.back_btn, "بازگشت"),
            (self.forward_btn, "جلو"),
            (self.reload_btn, "بارگذاری مجدد"),
            (self.home_btn, "صفحه جستجو"),
        ):
            btn.setMaximumWidth(30)
            btn.setMaximumHeight(28)
            btn.setToolTip(tip)
            nav.addWidget(btn)

        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("آدرس سایت یا عبارت جست‌وجو…")
        self.url_edit.returnPressed.connect(self._navigate_from_bar)
        nav.addWidget(self.url_edit, 1)

        self.go_btn = QPushButton("برو")
        self.go_btn.setMaximumHeight(28)
        self.go_btn.clicked.connect(self._navigate_from_bar)
        nav.addWidget(self.go_btn)
        outer.addLayout(nav)

        self.progress_bar = QProgressBar()
        self.progress_bar.setMaximumHeight(4)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setVisible(False)
        outer.addWidget(self.progress_bar)

        self._outer = outer
        self.web_view = None
        if not HAS_WEBENGINE:
            fallback = QLabel("QtWebEngine در این محیط نصب نیست.")
            fallback.setWordWrap(True)
            outer.addWidget(fallback, 1)

        self.bridge = QtBrowserBridge(self)

    def _ensure_web_view(self) -> None:
        if not HAS_WEBENGINE or self.web_view is not None:
            return
        self.web_view = QWebEngineView(self)
        self.web_view.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.back_btn.clicked.connect(self.web_view.back)
        self.forward_btn.clicked.connect(self.web_view.forward)
        self.reload_btn.clicked.connect(self.web_view.reload)
        self.home_btn.clicked.connect(lambda: self.navigate_to(DEFAULT_HOME_URL))
        self.web_view.urlChanged.connect(lambda u: self.url_edit.setText(u.toString()))
        self.web_view.loadStarted.connect(self._on_load_started)
        self.web_view.loadProgress.connect(self.progress_bar.setValue)
        self.web_view.loadFinished.connect(self._on_load_finished)
        self._outer.addWidget(self.web_view, 1)

    def setVisible(self, visible: bool) -> None:
        if visible:
            self._ensure_web_view()
        super().setVisible(visible)
        if visible and self.web_view is not None and not self.web_view.url().toString():
            self.navigate_to(DEFAULT_HOME_URL)
        self.visibility_changed.emit(visible)

    def navigate_to(self, raw_input: str) -> None:
        self._ensure_web_view()
        if self.web_view is None:
            return
        url = normalize_address_input(raw_input)
        self.url_edit.setText(url)
        self.web_view.setUrl(QUrl(url))

    def _navigate_from_bar(self) -> None:
        self.navigate_to(self.url_edit.text())

    def _on_load_started(self) -> None:
        self.progress_bar.setValue(5)
        self.progress_bar.setVisible(True)
        self._set_pill("در حال بارگذاری…", "info")

    def _on_load_finished(self, ok: bool) -> None:
        self.progress_bar.setVisible(False)
        self._set_pill("آماده" if ok else "خطا در بارگذاری", "ok" if ok else "warn")

    def _set_pill(self, text: str, tone: str) -> None:
        self.status_pill.setText(text)
        self.status_pill.setProperty("tone", tone)
        self.status_pill.style().unpolish(self.status_pill)
        self.status_pill.style().polish(self.status_pill)

    def handle_agent_command(self, payload: dict[str, Any]) -> None:
        """Execute a BrowserActionTool request on the GUI-thread QWebEngineView."""
        action = str(payload.get("action", "read"))
        args: dict[str, Any] = payload.get("arguments") or {}
        workspace: Workspace = payload["workspace"]
        done: threading.Event = payload["done"]
        box: dict[str, Any] = payload["box"]

        if action != "close":
            self._ensure_web_view()
        if self.web_view is None and action != "close":
            box["result"] = ToolResult(False, "Embedded WebEngine browser is not available.")
            done.set()
            return

        try:
            if action == "close":
                self.setVisible(False)
                box["result"] = ToolResult(True, "Embedded browser panel closed.")
                done.set()
                return

            if not self.isVisible():
                self.setVisible(True)

            if action == "open":
                url = validate_public_http_url(str(args.get("url", "")))
                self._set_pill("عامل: باز کردن صفحه…", "info")
                self.web_view.stop()
                finished = {"done": False}

                def _finish_open(_ok: bool = True) -> None:
                    if finished["done"]:
                        return
                    finished["done"] = True
                    try:
                        self.web_view.loadFinished.disconnect(_finish_open)
                    except Exception:
                        pass
                    cur_url = self.web_view.url().toString() or url
                    title = self.web_view.title() or ""
                    box["result"] = ToolResult(True, f"Opened {cur_url} (title: {title})", {"url": cur_url, "title": title})
                    done.set()

                self.web_view.setUrl(QUrl(url))
                self.web_view.loadFinished.connect(_finish_open)
                QTimer.singleShot(12_000, lambda: _finish_open(True))
                return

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

                def _on_read(raw: Any) -> None:
                    data = json.loads(raw) if isinstance(raw, str) else {}
                    elems = "\n".join(data.get("elements") or [])
                    cur_url = data.get("url", self.web_view.url().toString())
                    text = (
                        f"URL: {cur_url}\nTitle: {data.get('title', '')}\n\n"
                        f"Interactive elements:\n{elems}\n\nPage text:\n{data.get('text', '')}"
                    )
                    box["result"] = ToolResult(True, wrap_untrusted_data(f"browser:{cur_url}", text), {"url": cur_url})
                    done.set()

                self.web_view.page().runJavaScript(js, _on_read)
                return

            if action == "click":
                target = str(args.get("selector", "") or args.get("text", "")).strip()
                if not target:
                    box["result"] = ToolResult(False, "selector or text is required for click.")
                    done.set()
                    return
                self._set_pill("عامل: کلیک…", "info")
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
                    el.scrollIntoView({{block: 'center'}});
                    el.click();
                    return 'CLICKED:' + (el.innerText || el.value || el.tagName).trim().slice(0, 60);
                }})()"""

                def _on_click(res: Any) -> None:
                    msg = str(res or "")
                    if msg == "NOT_FOUND":
                        self._set_pill("آماده", "ok")
                        box["result"] = ToolResult(False, f"Could not find clickable element matching: {target}")
                        done.set()
                        return
                    box["result"] = ToolResult(True, msg, {"target": target})
                    QTimer.singleShot(700, lambda: (self._set_pill("آماده", "ok"), done.set()))

                self.web_view.page().runJavaScript(js, _on_click)
                return

            if action == "type":
                selector = str(args.get("selector", "")).strip()
                text = str(args.get("text", ""))
                submit = bool(args.get("submit", False))
                if not selector:
                    box["result"] = ToolResult(False, "selector is required for type.")
                    done.set()
                    return
                self._set_pill("عامل: تایپ…", "info")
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
                    el.scrollIntoView({{block: 'center'}});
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

                def _on_type(res: Any) -> None:
                    if str(res or "") == "NOT_FOUND":
                        self._set_pill("آماده", "ok")
                        box["result"] = ToolResult(False, f"Input element not found: {selector}")
                        done.set()
                        return
                    box["result"] = ToolResult(True, f"Typed into {selector}" + (" and submitted" if submit else ""), {"selector": selector, "submit": submit})
                    if submit:
                        QTimer.singleShot(700, lambda: (self._set_pill("آماده", "ok"), done.set()))
                    else:
                        self._set_pill("آماده", "ok")
                        done.set()

                self.web_view.page().runJavaScript(js, _on_type)
                return

            # screenshot
            rel = str(args.get("output_path", "browser_view.png")).strip() or "browser_view.png"
            out_path = workspace.resolve(rel, write=True)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            pixmap = self.web_view.grab()
            if not pixmap.save(str(out_path), "PNG"):
                box["result"] = ToolResult(False, f"Failed to save embedded browser screenshot to {rel}.")
            else:
                box["result"] = ToolResult(True, f"Browser screenshot saved to {rel}. Use read_image to inspect it.", {"path": rel})
            done.set()
        except (WorkspaceViolation, ValueError, Exception) as exc:
            self._set_pill("خطا", "warn")
            box["result"] = ToolResult(False, f"Browser action '{action}' failed: {type(exc).__name__}: {exc}")
            done.set()
