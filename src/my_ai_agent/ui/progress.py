"""Live 'what is the agent doing' card: pulsing dots, friendly Persian stage label, elapsed timer, and recent steps."""
from __future__ import annotations

import time

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

TOOL_LABELS = {
    "list_files": "📂 مشاهدهٔ فهرست فایل‌ها",
    "read_file": "📄 خواندن فایل",
    "read_file_range": "📄 خواندن بخش مشخصی از فایل",
    "read_image": "🖼 بررسی تصویر و استخراج متن (OCR)",
    "read_document": "📑 استخراج محتوای سند (PDF/Word/Excel)",
    "code_outline": "🧭 استخراج ساختار کد",
    "repo_map": "🗺 ساخت نقشهٔ پروژه",
    "verify_project": "🧪 اجرای تست و اعتبارسنجی پروژه",
    "git_inspect": "🌿 بررسی وضعیت Git",
    "glob_files": "🔍 جست‌وجوی نام فایل‌ها",
    "grep_files": "🔍 جست‌وجو در متن فایل‌ها",
    "search_files": "🔍 جست‌وجو در فایل‌ها",
    "find_workspace_files": "🔍 یافتن فایل در Workspace",
    "file_info": "ℹ دریافت مشخصات فایل",
    "create_directory": "📁 ساخت پوشهٔ جدید",
    "write_file": "✍ نوشتن فایل",
    "patch_file": "🔧 ویرایش دقیق فایل",
    "copy_move_rename": "📦 کپی / جابه‌جایی فایل",
    "trash_file": "🗑 انتقال به سطل بازیافت",
    "web_search": "🌐 جست‌وجو در وب",
    "fetch_url": "🌐 خواندن محتوای صفحهٔ وب",
    "browse_page": "🌐 رندر صفحهٔ وب",
    "browser_action": "🧭 تعامل با مرورگر داخلی",
    "open_target": "📂 باز کردن پوشه / فایل در سیستم",
    "run_command": "⚡ اجرای دستور PowerShell",
    "start_background_task": "⚙ شروع پردازش پس‌زمینه",
    "read_background_task": "📋 خواندن خروجی پردازش پس‌زمینه",
    "stop_background_task": "⏹ توقف پردازش پس‌زمینه",
    "run_workspace_command": "⚡ اجرای دستور پروژه",
    "update_plan": "📝 به‌روزرسانی برنامهٔ گام‌به‌گام",
    "mcp_list_servers": "🔌 بررسی سرورهای MCP",
    "mcp_call_tool": "🔌 فراخوانی ابزار MCP",
    "create_automation": "⏰ ثبت اتوماسیون زمان‌بندی‌شده",
    "list_automations": "⏰ مشاهدهٔ اتوماسیون‌ها",
    "delete_automation": "⏰ حذف اتوماسیون",
    "save_memory": "🧠 ذخیره در حافظهٔ بلندمدت",
    "recall_memory": "🧠 بازیابی از حافظه",
    "save_skill": "✨ ذخیرهٔ مهارت جدید",
    "list_skills": "✨ فهرست مهارت‌ها",
    "read_skill": "✨ خواندن مهارت",
    "inspect_system": "💻 بررسی منابع سیستم",
    "list_processes": "📊 بررسی پردازش‌های فعال",
    "open_application": "🚀 باز کردن برنامه",
    "list_windows": "🪟 مشاهدهٔ پنجره‌های باز",
    "capture_screenshot": "📸 ثبت تصویر صفحه",
    "desktop_clipboard": "📋 کار با کلیپ‌بورد",
    "desktop_input": "🖱 ارسال کلیک / تایپ دسکتاپ",
    "delegate_tasks": "🤝 اجرای موازی زیرکارها",
    "prepare_self_upgrade": "🏗 ساخت محیط آزمایشی ارتقا",
    "read_app_source": "📖 مطالعهٔ کد برنامه",
    "list_app_source": "📂 فهرست کدهای برنامه",
    "search_app_source": "🔍 جست‌وجو در کد برنامه",
    "write_upgrade_file": "✍ نوشتن فایل در نسخهٔ آزمایشی",
    "replace_in_upgrade_file": "🔧 ویرایش نسخهٔ آزمایشی",
    "validate_package_upgrade": "✅ تست و اعتبارسنجی ارتقا",
}


class Dots(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.phase = 0
        self.setFixedSize(42, 16)

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        for i in range(3):
            active = self.phase % 3 == i
            painter.setBrush(QColor("#3b82f6" if active else "#334155"))
            size = 9 if active else 6
            painter.drawEllipse(4 + i * 13 - size // 2 + 3, 8 - size // 2, size, size)


class ProgressIndicator(QFrame):
    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("progressCard")
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 8, 14, 8)
        layout.setSpacing(4)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.dots = Dots()
        self.stage = QLabel()
        self.stage.setStyleSheet("color: #e2e8f0; font-weight: 600; font-size: 12px;")
        self.clock = QLabel()
        self.clock.setStyleSheet("color: #7c8aa1; font-size: 11px; font-weight: 600;")
        row.addWidget(self.dots)
        row.addWidget(self.stage, 1)
        row.addWidget(self.clock)
        layout.addLayout(row)
        self.history = QLabel()
        self.history.setTextFormat(Qt.TextFormat.PlainText)
        self.history.setMinimumWidth(1)
        self.history.setStyleSheet("color: #7c8aa1; font-size: 11px;")
        layout.addWidget(self.history)
        self.steps: list[str] = []
        self.started = 0.0
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.hide()

    def start(self) -> None:
        self.steps = []
        self.started = time.monotonic()
        self.history.clear()
        self.history.setFixedHeight(0)
        self.setFixedHeight(42)
        self.clock.setText("۰ ثانیه")
        self.stage.setText("در حال تحلیل و آماده‌سازی پاسخ…")
        self.timer.start(300)
        self.show()

    def stop(self) -> None:
        self.timer.stop()
        self.hide()

    def set_stage(self, text: str) -> None:
        if not text or text == "بیکار" or text == self.stage.text():
            return
        prev = self.stage.text().rstrip("…").strip()
        if prev:
            self.steps.append(prev)
        recent = self.steps[-3:]
        self.history.setText("\n".join(f"✓ {step}" for step in recent))
        self.stage.setText(text)
        lines = len(recent)
        self.history.setFixedHeight(lines * (self.history.fontMetrics().lineSpacing() + 3) + (4 if lines else 0))
        self.setFixedHeight(self.history.height() + 44)

    def on_action(self, event: dict) -> None:
        name = str(event.get("tool", ""))
        label = TOOL_LABELS.get(name, name)
        if event.get("kind") == "tool_start":
            args = event.get("arguments") or {}
            target = str(
                args.get("path") or args.get("output_path") or args.get("url")
                or args.get("query") or args.get("target") or args.get("pattern")
                or args.get("command") or args.get("action") or ""
            )[:65]
            self.set_stage(f"{label}: {target}" if target else label)
        elif event.get("kind") == "tool_done" and not event.get("ok"):
            self.set_stage(f"{label} با خطا مواجه شد؛ بررسی مسیر جایگزین…")

    def _tick(self) -> None:
        self.dots.phase += 1
        self.dots.update()
        self.clock.setText(f"{int(time.monotonic() - self.started)} ثانیه")
