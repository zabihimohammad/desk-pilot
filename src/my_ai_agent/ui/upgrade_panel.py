"""«توسعهٔ Agent» tab: ask the agent to improve itself, review its staged changes, apply or undo them."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFont, QSyntaxHighlighter, QTextCharFormat
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QHBoxLayout, QHeaderView, QLabel, QListWidget, QListWidgetItem, QPlainTextEdit,
    QPushButton, QSplitter, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from my_ai_agent.core.upgrade.manager import UpgradeManager, UpgradePlan

STATUS_TEXT = {"staged": "در حال ساخت", "validated": "آمادهٔ بررسی", "applied": "اعمال‌شده"}


class DiffHighlighter(QSyntaxHighlighter):
    def __init__(self, document) -> None:
        super().__init__(document)
        self._formats = {}
        for key, color in (("+", "#6ee7b7"), ("-", "#fda4af"), ("@", "#b9bcc4")):
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(color))
            self._formats[key] = fmt

    def highlightBlock(self, text: str) -> None:  # noqa: N802
        if text.startswith(("+++", "---")):
            return
        fmt = self._formats.get(text[:1])
        if fmt is not None:
            self.setFormat(0, len(text), fmt)


class UpgradeReviewDialog(QDialog):
    """Shows exactly what would change. Nothing is applied until the user confirms here."""

    def __init__(self, manager: UpgradeManager, plan: UpgradePlan, parent=None) -> None:
        super().__init__(parent)
        self.manager, self.plan = manager, plan
        self.setWindowTitle("مرور تغییرات پیشنهادی Agent")
        self.resize(1050, 680)
        layout = QVBoxLayout(self)
        goal = QLabel(f"هدف: {plan.goal or '—'}")
        goal.setWordWrap(True)
        layout.addWidget(goal)
        tests = {True: "✔ تست‌ها پاس شده‌اند", False: "✘ تست‌ها ناموفق بودند", None: "تست انجام نشده"}[plan.tests_passed]
        layout.addWidget(QLabel(f"{tests} · {len(plan.changes)} فایل تغییر می‌کند · نسخهٔ فعلی با پشتیبان‌گیری خودکار قابل بازگشت است"))
        for problem in plan.problems:
            warn = QLabel("⛔ " + problem)
            warn.setWordWrap(True)
            warn.setStyleSheet("color: #fda4af;")
            layout.addWidget(warn)
        if plan.ignored:
            note = QLabel("نادیده گرفته می‌شود (فایل‌های حفاظت‌شدهٔ راه‌انداز/بازگردانی یا خارج از فهرست مجاز): " + "، ".join(plan.ignored[:8]))
            note.setWordWrap(True)
            note.setStyleSheet("color: #fcd34d;")
            layout.addWidget(note)
        if plan.needs_install:
            note = QLabel("ℹ وابستگی‌ها تغییر کرده‌اند؛ بعد از راه‌اندازی مجدد، install_windows.bat را یک بار اجرا کن.")
            note.setWordWrap(True)
            layout.addWidget(note)

        split = QSplitter(Qt.Orientation.Horizontal)
        self.file_list = QListWidget()
        for change in plan.changes:
            marker = "＋" if change.kind == "added" else "✎"
            item = QListWidgetItem(f"{marker} {change.path}" + ("   ⚠ حساس" if change.sensitive else ""))
            item.setData(Qt.ItemDataRole.UserRole, change.path)
            if change.sensitive:
                item.setForeground(QColor("#fda4af"))
            self.file_list.addItem(item)
        split.addWidget(self.file_list)
        self.diff_view = QPlainTextEdit()
        self.diff_view.setReadOnly(True)
        self.diff_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        mono = QFont("Consolas")
        mono.setStyleHint(QFont.StyleHint.Monospace)
        self.diff_view.setFont(mono)
        DiffHighlighter(self.diff_view.document())
        split.addWidget(self.diff_view)
        split.setStretchFactor(1, 3)
        layout.addWidget(split, 1)

        self.sensitive_check = QCheckBox("تغییر در بخش‌های امنیتی/ارتقا را دیده‌ام و می‌پذیرم (قوانین حفاظتی خود برنامه را عوض می‌کند)")
        self.sensitive_check.setVisible(plan.has_sensitive)
        self.sensitive_check.toggled.connect(self._update_apply)
        layout.addWidget(self.sensitive_check)
        buttons = QHBoxLayout()
        self.cancel_button = QPushButton("انصراف")
        self.apply_button = QPushButton("اعمال تغییرات")
        self.apply_button.setObjectName("runButton")
        self.cancel_button.clicked.connect(self.reject)
        self.apply_button.clicked.connect(self.accept)
        buttons.addStretch(1)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.apply_button)
        layout.addLayout(buttons)
        self.file_list.currentRowChanged.connect(self._show_diff)
        if plan.changes:
            self.file_list.setCurrentRow(0)
        self._update_apply()

    def _show_diff(self, row: int) -> None:
        if 0 <= row < len(self.plan.changes):
            path = self.plan.changes[row].path
            self.diff_view.setPlainText(self.manager.unified_diff(self.plan.build_id, path))

    def _update_apply(self) -> None:
        ok = self.plan.can_apply and (not self.plan.has_sensitive or self.sensitive_check.isChecked())
        self.apply_button.setEnabled(ok)


class UpgradePanel(QWidget):
    development_requested = Signal(str)
    apply_requested = Signal(str)
    rollback_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)
        intro = QLabel("از Agent بخواه خودش را توسعه بدهد. او یک نسخهٔ آزمایشی از کد می‌سازد، تغییر می‌دهد و تست می‌کند؛ "
                       "تو تغییرات را مرور می‌کنی و فقط با تأیید خودت اعمال می‌شود. نسخهٔ فعلی همیشه پشتیبان‌گیری می‌شود.")
        intro.setWordWrap(True)
        intro.setObjectName("subtitle")
        layout.addWidget(intro)
        self.version_label = QLabel("")
        self.version_label.setObjectName("sectionLabel")
        layout.addWidget(self.version_label)
        self.request_edit = QPlainTextEdit()
        self.request_edit.setPlaceholderText("مثلاً: یک دکمه برای خروجی‌گرفتن گفتگو به فایل Markdown اضافه کن")
        self.request_edit.setMaximumHeight(90)
        layout.addWidget(self.request_edit)
        row = QHBoxLayout()
        self.send_button = QPushButton("ارسال درخواست توسعه به Agent")
        self.send_button.setObjectName("runButton")
        self.send_button.clicked.connect(self._send)
        row.addStretch(1)
        row.addWidget(self.send_button)
        layout.addLayout(row)

        layout.addWidget(QLabel("نسخه‌های ساخته‌شده توسط Agent"))
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(("شناسه", "هدف", "وضعیت", "تست"))
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        header = self.table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)       # the goal gets the free width
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.table.verticalHeader().setVisible(False)
        self.table.itemSelectionChanged.connect(self._sync_buttons)
        layout.addWidget(self.table, 1)
        actions = QHBoxLayout()
        self.review_button = QPushButton("مرور تغییرات و اعمال…")
        self.rollback_button = QPushButton("بازگردانی آخرین به‌روزرسانی")
        self.refresh_button = QPushButton("بازخوانی")
        self.review_button.clicked.connect(self._review)
        self.rollback_button.clicked.connect(self.rollback_requested)
        for button in (self.review_button, self.rollback_button, self.refresh_button):
            actions.addWidget(button)
        actions.addStretch(1)
        layout.addLayout(actions)
        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        self._sync_buttons()

    def _send(self) -> None:
        text = self.request_edit.toPlainText().strip()
        if text:
            self.development_requested.emit(text)

    def selected_build(self) -> str | None:
        row = self.table.currentRow()
        item = self.table.item(row, 0) if row >= 0 else None
        return item.text() if item else None

    def _sync_buttons(self) -> None:
        self.review_button.setEnabled(self.selected_build() is not None)

    def _review(self) -> None:
        build = self.selected_build()
        if build:
            self.apply_requested.emit(build)

    def set_candidates(self, candidates, version: str, can_rollback: bool) -> None:
        self.version_label.setText(f"نسخهٔ در حال اجرا: {version}")
        self.table.setRowCount(len(candidates))
        for r, cand in enumerate(candidates):
            tests = {True: "پاس", False: "ناموفق", None: "—"}[cand.tests_passed]
            for c, text in enumerate((cand.build_id, cand.goal, STATUS_TEXT.get(cand.status, cand.status), tests)):
                self.table.setItem(r, c, QTableWidgetItem(text))
        self.rollback_button.setEnabled(can_rollback)
        self._sync_buttons()

    def set_status(self, text: str) -> None:
        self.status_label.setText(text)
