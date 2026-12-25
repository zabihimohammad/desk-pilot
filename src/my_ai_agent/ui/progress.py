"""Live "what is the agent doing" indicator: three pulsing dots, current stage, elapsed time and recent steps."""
import time

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

TOOL_LABELS = {
    "list_files": "دیدن فهرست فایل‌ها", "read_file": "خواندن فایل", "read_file_range": "خواندن فایل",
    "glob_files": "پیدا کردن فایل‌ها", "grep_files": "جست‌وجو در فایل‌ها", "search_files": "جست‌وجو در فایل‌ها",
    "write_file": "نوشتن فایل", "patch_file": "ویرایش فایل", "run_command": "اجرای دستور",
    "update_plan": "به‌روزرسانی برنامهٔ کار", "read_app_source": "مطالعهٔ کد برنامه",
    "search_app_source": "جست‌وجو در کد برنامه", "replace_in_upgrade_file": "ویرایش نسخهٔ آزمایشی",
    "validate_package_upgrade": "اجرای تست‌ها",
}


class Dots(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.phase = 0
        self.setFixedSize(40, 14)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        for i in range(3):
            active = self.phase % 3 == i
            painter.setBrush(QColor("#6ea0ff" if active else "#4a4e58"))
            size = 9 if active else 7
            painter.drawEllipse(3 + i * 13 - size // 2 + 3, 7 - size // 2, size, size)


class ProgressIndicator(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)  # never squeezed by the chat
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 4, 12, 4)
        row = QHBoxLayout()
        self.dots = Dots()
        self.stage = QLabel()
        self.clock = QLabel()
        self.clock.setStyleSheet("color: #8b8e96;")
        row.addWidget(self.dots)
        row.addWidget(self.stage, 1)
        row.addWidget(self.clock)
        layout.addLayout(row)
        self.history = QLabel()
        self.history.setTextFormat(Qt.TextFormat.PlainText)
        self.history.setMinimumWidth(1)
        self.history.setStyleSheet("color: #8b8e96; font-size: 11px;")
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
        self.setFixedHeight(36)
        self.clock.clear()
        self.stage.setText("آماده‌سازی درخواست…")
        self.timer.start(300)
        self.show()

    def stop(self) -> None:
        self.timer.stop()
        self.hide()

    def set_stage(self, text: str) -> None:
        if not text or text == "بیکار" or text == self.stage.text():
            return
        self.steps.append(self.stage.text().rstrip("…"))
        self.history.setText("\n".join(f"✓ {step}" for step in self.steps[-4:]))
        self.stage.setText(text)
        lines = len(self.steps[-4:])  # explicit height so the layout never clips the lines
        self.history.setFixedHeight(lines * (self.history.fontMetrics().lineSpacing() + 3) + 4)
        self.setFixedHeight(self.history.height() + 40)

    def on_action(self, event: dict) -> None:
        name = str(event.get("tool", ""))
        label = TOOL_LABELS.get(name, name)
        if event.get("kind") == "tool_start":
            args = event.get("arguments") or {}
            target = str(args.get("path") or args.get("pattern") or args.get("command") or "")[:60]
            self.set_stage(f"{label}: {target}" if target else label)
        elif event.get("kind") == "tool_done" and not event.get("ok"):
            self.set_stage(f"{label} ناموفق بود؛ بررسی نتیجه…")

    def _tick(self) -> None:
        self.dots.phase += 1
        self.dots.update()
        self.clock.setText(f"{int(time.monotonic() - self.started)} ثانیه")
