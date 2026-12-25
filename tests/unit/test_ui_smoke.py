import os
import time

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture
def window(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    settings = QSettings("MyAIAgent", "Desktop")
    settings.clear()
    settings.setValue("monitor/config", '{"enabled": true, "public_ip_lookup": false, "gpu": false}')
    from my_ai_agent.ui.desktop import MainWindow
    win = MainWindow()
    yield app, win
    win.close()
    settings.clear()


def pump(app, seconds):
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.02)


def test_window_builds_with_status_bar_and_sidebar_beside_chat(window):
    app, win = window
    assert win.model_bar.model_label.text().startswith("Groq")
    assert win.monitor_panel.isHidden()                      # closed by default since 0.28.0
    win._toggle_monitor_panel()                              # open it for the checks below
    win.show()
    # it is a vertical column next to the chat, not a strip above it
    assert win.monitor_panel.width() <= 360 and win.monitor_panel.height() > win.monitor_panel.width()
    assert win.monitor_panel.geometry().top() <= win.chat_view.geometry().top() + 200
    pump(app, 2.5)
    values = {k: label.text() for k, label in win.monitor_panel._values.items()}
    assert values["cpu_ram"].startswith("CPU") and "IP" in values["ip_public"] or "غیرفعال" in values["ip_public"]
    assert values["agent"] == "بیکار"
    win._toggle_monitor_panel()
    assert win.monitor_panel.isHidden() and not win.model_bar.toggle_button.isChecked()
    win._toggle_monitor_panel()
    assert not win.monitor_panel.isHidden() and win.model_bar.toggle_button.isChecked()


def test_model_bar_follows_provider_and_settings_persist(window):
    app, win = window
    win.provider_combo.setCurrentText("Gemini")
    assert win.model_bar.model_label.text().startswith("Gemini")
    item = win.routing_settings.priority_list.item(2)
    win.routing_settings.priority_list.setCurrentRow(2)
    win.routing_settings._move(-1)
    win.routing_settings.failover_check.setChecked(False)
    assert win._routing.auto_failover is False
    assert win._routing.priority.index(item.data(0x0100)) == 1
    from PySide6.QtCore import QSettings
    assert '"auto_failover": false' in QSettings("MyAIAgent", "Desktop").value("routing/config", "", type=str)


def test_closing_window_stops_monitor_threads(window):
    app, win = window
    pump(app, 0.5)
    assert win._monitor.running
    win.close()
    assert not win._monitor.running


def test_fallback_specs_follow_priority_and_skip_providers_without_keys(window, monkeypatch):
    app, win = window
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    win._credentials.get = lambda provider: {"Gemini": "k" * 12}.get(provider, "")
    specs = win._fallback_specs("Groq")
    assert [name for name, _, _ in specs] == ["Gemini", "Ollama"]
    win._credentials.get = lambda provider: ""
    assert [name for name, _, _ in win._fallback_specs("Groq")] == ["Ollama"]


@pytest.mark.parametrize("saved_provider", ["Groq", "Gemini", "Ollama"])
def test_window_starts_with_every_saved_provider(tmp_path, monkeypatch, saved_provider):
    """Regression for the startup.log crash: the window must build whichever provider was saved last."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    settings = QSettings("MyAIAgent", "Desktop")
    settings.clear()
    settings.setValue("provider", saved_provider)
    settings.setValue("monitor/config", '{"enabled": false}')
    from my_ai_agent.ui.desktop import MainWindow
    win = MainWindow()
    try:
        assert win.provider_combo.currentText() == saved_provider
        assert win.model_bar.model_label.text().startswith(saved_provider)
        if saved_provider == "Ollama":
            assert win._credentials.get("Ollama") == ""
            assert not win.api_key_edit.isEnabled()
            assert win._fallback_specs("Ollama") is not None
    finally:
        win.close()
        settings.clear()


def test_upgrade_tab_review_dialog_and_development_request(window, tmp_path, monkeypatch):
    """The «توسعهٔ Agent» tab: dev request starts the agent with the right prompt; review dialog gates apply."""
    app, win = window
    from my_ai_agent.core.upgrade.manager import FileChange, UpgradeManager, UpgradePlan
    from my_ai_agent.ui.upgrade_panel import UpgradeReviewDialog

    assert any(win.main_tabs.tabText(i) == "توسعهٔ Agent" for i in range(win.main_tabs.count()))
    started = []
    monkeypatch.setattr(win, "_start_agent", lambda: started.append(win.prompt_edit.toPlainText()))
    win.upgrade_panel.request_edit.setPlainText("دکمهٔ خروجی Markdown اضافه کن")
    win.upgrade_panel.send_button.click()
    assert started and "دکمهٔ خروجی Markdown" in started[0] and "prepare_self_upgrade" in started[0]
    assert win.main_tabs.currentIndex() == 0

    project = tmp_path / "proj"
    (project / "src").mkdir(parents=True)
    manager = UpgradeManager(tmp_path / "ws", project)
    ok_plan = UpgradePlan("20260101-000000-abcdef", "هدف", [FileChange("src/a.py", "added")], tests_passed=True)
    dialog = UpgradeReviewDialog(manager, ok_plan)
    assert dialog.apply_button.isEnabled() and not dialog.sensitive_check.isVisibleTo(dialog)
    sensitive = UpgradePlan("20260101-000000-abcdef", "هدف", [FileChange("src/my_ai_agent/core/security/x.py", "modified", True)])
    guarded = UpgradeReviewDialog(manager, sensitive)
    assert not guarded.apply_button.isEnabled()              # extra confirmation required for security code
    guarded.sensitive_check.setChecked(True)
    assert guarded.apply_button.isEnabled()
    blocked = UpgradeReviewDialog(manager, UpgradePlan("20260101-000000-abcdef", "x", [FileChange("src/a.py", "added")],
                                                       problems=["تست‌ها ناموفق"]))
    assert not blocked.apply_button.isEnabled()


def test_busy_agent_blocks_apply_and_rollback(window, monkeypatch):
    app, win = window
    shown = []
    monkeypatch.setattr(win, "_agent_busy", lambda: True)
    from PySide6.QtWidgets import QMessageBox
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: shown.append(a[1]))
    win._review_and_apply_upgrade("20260101-000000-abcdef")
    win._rollback_last_update()
    assert len(shown) == 2


# ------------------------------------------------------------------ chat-driven self-development
@pytest.fixture
def dev_window(window, tmp_path, monkeypatch):
    app, win = window
    from my_ai_agent.core.tools import self_upgrade
    project = tmp_path / "install"
    files = {
        "pyproject.toml": '[project]\nname = "demo"\n[tool.pytest.ini_options]\npythonpath = ["src", "."]\n',
        "src/my_ai_agent/__init__.py": '__version__ = "1.0.0"\n',
        "src/my_ai_agent/ui/desktop.py": "ALIGN = 'left'\n",
        "tests/test_demo.py": "def test_ok():\n    assert True\n",
    }
    for rel, text in files.items():
        (project / rel).parent.mkdir(parents=True, exist_ok=True)
        (project / rel).write_text(text, encoding="utf-8")
    monkeypatch.setattr(self_upgrade, "_project_root", lambda: project)
    import my_ai_agent.ui.desktop as desktop
    monkeypatch.setattr(desktop, "_project_root", lambda: project)
    win.api_key_edit.setText("k" * 12)
    launched = []
    monkeypatch.setattr(win, "_launch_agent_worker", lambda *a, **k: launched.append((a, k)))
    return app, win, project, launched


def test_dev_mode_stages_a_build_and_gives_the_model_instructions_but_not_the_history(dev_window):
    app, win, project, launched = dev_window
    win.dev_mode_button.setChecked(True)
    request = "صفحه چت را راست‌چین کن"
    win.prompt_edit.setPlainText(request)
    win._start_agent()
    (args, kwargs), = launched
    messages, gate = args[3], kwargs["finish_gate"]
    build_id = win._dev_build_id
    assert build_id and (win._workspace / ".agent_updates" / "builds" / build_id / "project").is_dir()
    assert build_id in messages[-1]["content"] and "PySide6" in messages[-1]["content"]
    assert win._history[-1]["content"] == request                  # stored conversation = the user's own words
    assert "ویرایش نکرده" in gate()                                  # nothing edited yet -> the gate would block "done"
    assert win._services.tool_execution._session_grants == {"replace_in_upgrade_file", "write_upgrade_file"}


def test_phrase_detection_asks_first_and_declining_keeps_a_normal_chat(dev_window, monkeypatch):
    app, win, project, launched = dev_window
    from PySide6.QtWidgets import QMessageBox
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: asked.append(a[1]) or QMessageBox.StandardButton.No)
    win.prompt_edit.setPlainText("صفحه چت الان چپ نویس است میخواهم این مشکل را حل کنی و ارتقا بدهی")
    win._start_agent()
    assert asked and win._dev_build_id is None and launched[0][1]["finish_gate"] is None
    assert not (win._workspace / ".agent_updates" / "builds").exists() or not any((win._workspace / ".agent_updates" / "builds").iterdir())
    asked.clear()
    win.prompt_edit.setPlainText("یه توضیحی درباره خودت بده، قابلیت خود ارتقایی داری؟")
    win._start_agent()
    assert not asked                                               # a question about the feature never prompts


def test_truthful_report_contradicts_a_model_that_claimed_success(dev_window):
    app, win, project, launched = dev_window
    win.dev_mode_button.setChecked(True)
    win.prompt_edit.setPlainText("دکمه‌ای اضافه کن")
    win._start_agent()
    win._append_chat_message("assistant", "تغییرات با موفقیت اعمال شد!")        # the model's (false) claim
    win._finish_dev_session()
    text = win.chat_view.toPlainText()
    assert "هیچ فایلی تغییر نکرد" in text and "انجام نشده است" in text
    assert win._dev_build_id is None and win._services.tool_execution._session_grants == set()


def test_report_for_a_validated_build_sends_the_user_to_the_review_tab(dev_window):
    app, win, project, launched = dev_window
    from my_ai_agent.core.security.workspace import Workspace
    from my_ai_agent.core.tools.self_upgrade import ReplaceInUpgradeFileTool, ValidateAndPackageUpgradeTool
    win.dev_mode_button.setChecked(True)
    win.prompt_edit.setPlainText("جهت را عوض کن")
    win._start_agent()
    ws, build = Workspace(win._workspace), win._dev_build_id
    assert ReplaceInUpgradeFileTool(ws).execute({"build_id": build, "path": "src/my_ai_agent/ui/desktop.py",
                                                 "old_str": "'left'", "new_str": "'right'"}).ok
    assert ValidateAndPackageUpgradeTool(ws).execute({"build_id": build}).ok
    win._finish_dev_session()
    assert "آمادهٔ مرور است" in win.chat_view.toPlainText() and win.main_tabs.currentIndex() == 2
    assert win.upgrade_panel.table.item(0, 0).text() == build
    assert "ALIGN = 'left'" in (project / "src/my_ai_agent/ui/desktop.py").read_text()   # live app untouched
