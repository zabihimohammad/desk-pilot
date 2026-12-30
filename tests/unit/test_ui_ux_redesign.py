"""Tests for the redesigned cognitive UX: Welcome Hero starter cards, Enter/Shift+Enter ergonomics, responsive panels, and progressive-disclosure ApprovalDialog."""
from __future__ import annotations

import os

import pytest
from PySide6.QtCore import QEvent, QSettings, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication, QPushButton

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture
def ux_window(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    app = QApplication.instance() or QApplication([])
    settings = QSettings("MyAIAgent", "Desktop")
    settings.clear()
    settings.setValue("monitor/config", '{"enabled": false}')
    from my_ai_agent.ui.desktop import MainWindow

    win = MainWindow()
    win.show()
    app.processEvents()
    yield app, win
    win.close()
    settings.clear()


def test_welcome_hero_starter_cards_and_auto_hide_on_chat(ux_window) -> None:
    app, win = ux_window
    assert not win.welcome_hero.isHidden()
    assert win.chat_view.isHidden()

    cards = [b for b in win.welcome_hero.findChildren(QPushButton) if b.objectName() == "starterCard"]
    assert len(cards) == 4
    cards[0].click()
    assert "duckduckgo.com" in win.prompt_edit.toPlainText()

    win._append_chat_message("user", "سلام")
    app.processEvents()
    assert win.welcome_hero.isHidden()
    assert not win.chat_view.isHidden()


def test_composer_enter_sends_and_shift_enter_inserts_newline(ux_window, monkeypatch) -> None:
    app, win = ux_window
    sent: list[str] = []
    monkeypatch.setattr(win, "_start_agent", lambda: sent.append(win.prompt_edit.toPlainText()))
    win.prompt_edit.setPlainText("خط اول")

    # Shift+Enter inserts newline without emitting send_requested
    shift_ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier, "\n")
    win.prompt_edit.keyPressEvent(shift_ev)
    assert not sent
    assert "\n" in win.prompt_edit.toPlainText()

    # Plain Enter triggers send_requested
    enter_ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier, "\r")
    win.prompt_edit.keyPressEvent(enter_ev)
    assert len(sent) == 1


def test_primary_send_button_not_clipped_and_action_badge_updates(ux_window) -> None:
    app, win = ux_window
    assert win.run_button.minimumWidth() >= 100
    assert win.quick_provider.isHidden() and win.quick_model.isHidden()

    win._on_action_event({"kind": "tool_start", "tool": "web_search", "arguments": {"query": "test"}})
    assert "(1)" in win.actions_toggle_button.text()


def test_responsive_side_panels_and_progressive_approval_dialog(ux_window, monkeypatch) -> None:
    app, win = ux_window
    from my_ai_agent.core.tools.execution import PendingApproval
    from my_ai_agent.ui.approval_dialog import ApprovalDialog

    win.resize(1100, 760)
    monkeypatch.setattr(win.browser_panel, "_ensure_web_view", lambda: None)
    monkeypatch.setattr(win.browser_panel, "navigate_to", lambda _u: None)
    win._toggle_actions_panel()
    assert not win.actions_panel.isHidden()
    win._toggle_browser_panel()
    app.processEvents()
    # Opening browser on a compact window auto-collapses actions_panel to protect chat width
    assert win.actions_panel.isHidden()

    approval = PendingApproval(
        approval_id="ap-1",
        tool_name="write_file",
        arguments={"path": "C:/Users/Test/Desktop/shot.png", "content": "x"},
        target="C:/Users/Test/Desktop/shot.png",
        explanation="نیاز به مجوز نوشتن در دسکتاپ",
        risk="write",
        grant_folder="C:/Users/Test/Desktop",
        grant_write=True,
    )
    dlg = ApprovalDialog(approval, win)
    dlg.show()
    app.processEvents()
    assert dlg.tech_box.isHidden()
    dlg.why_button.click()
    app.processEvents()
    assert not dlg.tech_box.isHidden()
    dlg.close()
