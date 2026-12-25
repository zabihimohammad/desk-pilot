"""Headless PySide6 UI tests for 0.26.0: 3-pane layout, ActionsPanel, ApprovalDialog, CommandPalette, Desktop Control, Emergency Stop, and Multi-folder UI."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture
def window(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    settings = QSettings("MyAIAgent", "Desktop")
    settings.clear()
    settings.setValue("monitor/config", '{"enabled": false}')
    from my_ai_agent.ui.desktop import MainWindow
    win = MainWindow()
    yield app, win
    win.close()
    settings.clear()


def test_three_pane_layout_providers_and_desktop_emergency_stop(window):
    app, win = window
    assert win.conversation_sidebar is not None
    assert win.actions_panel is not None
    assert win.monitor_panel is not None

    # All providers present
    providers = [win.provider_combo.itemText(i) for i in range(win.provider_combo.count())]
    assert {"Groq", "Gemini", "Vaaya", "OpenRouter", "Custom", "Ollama"} <= set(providers)

    # Desktop control is OFF by default
    assert not win._services.desktop_control.is_enabled()
    assert not win.desktop_mode_button.isChecked()

    # Enable programmatically then trigger emergency stop
    win._services.desktop_control.set_enabled(True)
    assert win._services.desktop_control.is_enabled()
    win._emergency_stop()
    assert not win._services.desktop_control.is_enabled()
    assert "توقف اضطراری" in win.status_label.text()


def test_actions_panel_cards_plan_and_diff(window):
    app, win = window
    win._toggle_actions_panel()
    assert not win.actions_panel.isHidden()
    win._on_action_event({"kind": "tool_start", "tool": "run_command", "arguments": {"command": "dir"}})
    win.actions_panel.append_live_output("file1.txt\n")
    win._on_action_event({
        "kind": "tool_done", "tool": "run_command", "ok": True, "status": "completed",
        "duration_ms": 42.0, "output": "file1.txt", "diff": "+new line",
        "steps": [{"id": "1", "title": "بررسی فایل‌ها", "status": "done"}],
    })
    assert len(win.actions_panel._cards) == 1
    assert "+new line" in win.actions_panel.diff_view.toPlainText()
    assert "بررسی فایل‌ها" in win.actions_panel.plan_label.text()


def test_approval_dialog_diff_why_and_scope(window):
    from my_ai_agent.core.tools.execution import ApprovalScope, PendingApproval
    from my_ai_agent.ui.approval_dialog import ApprovalDialog

    approval = PendingApproval(
        "id-1", "run_command", {"command": "pytest -q"}, "pytest -q",
        "Run command", risk="execute", risk_explanation="اجرای دستور روی سیستم",
        diff="--- a/x.py\n+++ b/x.py\n-a=1\n+a=2\n", command_pattern="pytest",
    )
    dlg = ApprovalDialog(approval)
    assert dlg.diff_view is not None and "+a=2" in dlg.diff_view.toPlainText()
    assert not dlg.why_label.isVisibleTo(dlg)
    dlg.why_button.setChecked(True)
    assert dlg.why_label.isVisibleTo(dlg)
    assert dlg.scope_combo.count() == 3
    dlg.scope_combo.setCurrentIndex(2)
    assert dlg.selected_scope() == ApprovalScope.COMMAND_PATTERN


def test_command_palette_drag_drop_and_multifolder_table(window, tmp_path: Path):
    from my_ai_agent.core.security.workspace import FolderAccessMode
    from my_ai_agent.ui.command_palette import CommandPaletteDialog

    app, win = window
    ran = []
    pal = CommandPaletteDialog([("گفتگوی جدید", "Ctrl+N", lambda: ran.append("new")), ("تنظیمات", "", lambda: ran.append("cfg"))])
    pal.search_edit.setText("تنظیم")
    assert pal.list_widget.count() == 1
    pal._run_current()
    pal.execute_selected()
    assert ran == ["cfg"]

    # Drag & drop inserts path into prompt
    win._on_files_dropped([str(tmp_path / "demo.py")])
    assert "demo.py" in win.prompt_edit.toPlainText()

    # Multi-folder table reflects added read-only folder
    ro = tmp_path / "extra_ro"
    ro.mkdir()
    win._services.workspace.add_folder(ro, FolderAccessMode.READ_ONLY)
    win._refresh_folders_table()
    assert win.folders_table.rowCount() >= 2
    assert win.folders_table.item(1, 1).text() == "فقط‌خواندن"
