"""Live 'اقدامات و تغییرات' right-hand panel: step cards with collapsible output, TODO plan, full diff, and Rollback All."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QComboBox, QFrame, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QScrollArea, QTabWidget, QVBoxLayout, QWidget,
)

from my_ai_agent.ui.upgrade_panel import DiffHighlighter


class CollapsibleActionCard(QFrame):
    """One step card showing tool name, status badge, elapsed time, and collapsible output."""

    def __init__(self, tool_name: str, summary: str = "") -> None:
        super().__init__()
        self.setObjectName("card")
        self.tool_name = tool_name
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(4)

        header = QHBoxLayout()
        self.status_badge = QLabel("⏳ در حال اجرا")
        self.status_badge.setObjectName("pill")
        self.status_badge.setProperty("tone", "info")
        self.title_label = QLabel(f"{tool_name}" + (f" · {summary[:60]}" if summary else ""))
        self.title_label.setObjectName("metricValue")
        self.title_label.setWordWrap(True)
        self.time_label = QLabel("")
        self.time_label.setObjectName("detail")
        self.toggle_btn = QPushButton("▾ جزئیات")
        self.toggle_btn.setCheckable(True)
        self.toggle_btn.setMaximumHeight(24)
        self.toggle_btn.toggled.connect(self._toggle_body)
        header.addWidget(self.status_badge)
        header.addWidget(self.title_label, 1)
        header.addWidget(self.time_label)
        header.addWidget(self.toggle_btn)
        layout.addLayout(header)

        self.output_view = QPlainTextEdit()
        self.output_view.setReadOnly(True)
        self.output_view.setMaximumHeight(160)
        self.output_view.setVisible(False)
        mono = QFont("Consolas")
        mono.setStyleHint(QFont.StyleHint.Monospace)
        mono.setPointSize(9)
        self.output_view.setFont(mono)
        layout.addWidget(self.output_view)

    def _toggle_body(self, checked: bool) -> None:
        self.output_view.setVisible(checked)
        self.toggle_btn.setText("▴ بستن" if checked else "▾ جزئیات")

    def append_output(self, chunk: str) -> None:
        self.output_view.insertPlainText(chunk)

    def finish(self, ok: bool, status: str, duration_ms: float, output: str = "") -> None:
        if status == "denied":
            self.status_badge.setText("⛔ رد شد")
            self.status_badge.setProperty("tone", "warn")
        elif ok:
            self.status_badge.setText("✔ موفق")
            self.status_badge.setProperty("tone", "ok")
        else:
            self.status_badge.setText("✘ ناموفق")
            self.status_badge.setProperty("tone", "bad")
        self.status_badge.style().unpolish(self.status_badge)
        self.status_badge.style().polish(self.status_badge)
        self.time_label.setText(f"{duration_ms:.0f} ms" if duration_ms < 1000 else f"{duration_ms / 1000:.1f} s")
        if output and not self.output_view.toPlainText():
            self.output_view.setPlainText(output[:6000])


class ActionsPanel(QFrame):
    """Live panel showing what the agent read/ran, its TODO plan, cumulative diff, per-file revert, and Rollback All."""

    rollback_all_requested = Signal()
    file_revert_requested = Signal(str)
    memory_delete_requested = Signal(str)
    skill_delete_requested = Signal(str)
    memory_refresh_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("monitorPanel")
        self.setMinimumWidth(290)
        self.setMaximumWidth(400)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 10, 10, 10)
        outer.setSpacing(8)

        header = QHBoxLayout()
        title = QLabel("اقدامات و تغییرات")
        title.setObjectName("panelTitle")
        self.clear_btn = QPushButton("پاک‌کردن")
        self.clear_btn.setMaximumHeight(26)
        self.clear_btn.clicked.connect(self.clear)
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(self.clear_btn)
        outer.addLayout(header)

        self.tabs = QTabWidget()
        # Tab 1: Live Steps & Plan
        steps_tab = QWidget()
        steps_layout = QVBoxLayout(steps_tab)
        steps_layout.setContentsMargins(2, 6, 2, 2)
        steps_layout.setSpacing(6)

        self.plan_label = QLabel("")
        self.plan_label.setObjectName("detail")
        self.plan_label.setWordWrap(True)
        self.plan_label.setVisible(False)
        steps_layout.addWidget(self.plan_label)

        scroll = QScrollArea()
        scroll.setObjectName("monitorScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._cards_host = QWidget()
        self._cards_host.setObjectName("monitorContent")
        self._cards_layout = QVBoxLayout(self._cards_host)
        self._cards_layout.setContentsMargins(0, 0, 2, 0)
        self._cards_layout.setSpacing(6)
        self._cards_layout.addStretch(1)
        scroll.setWidget(self._cards_host)
        steps_layout.addWidget(scroll, 1)
        self.tabs.addTab(steps_tab, "مراحل اجرا")

        # Tab 2: Diff & Rollback All
        diff_tab = QWidget()
        diff_layout = QVBoxLayout(diff_tab)
        diff_layout.setContentsMargins(2, 6, 2, 2)
        diff_layout.setSpacing(6)
        self.diff_view = QPlainTextEdit()
        self.diff_view.setReadOnly(True)
        self.diff_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.diff_view.setPlaceholderText("هنوز تغییری در فایل‌ها ثبت نشده است.")
        mono = QFont("Consolas")
        mono.setStyleHint(QFont.StyleHint.Monospace)
        mono.setPointSize(9)
        self.diff_view.setFont(mono)
        DiffHighlighter(self.diff_view.document())
        file_row = QHBoxLayout()
        self.changed_files_combo = QComboBox()
        self.changed_files_combo.setMinimumWidth(160)
        self.revert_file_button = QPushButton("بازگردانی فایل انتخاب‌شده")
        self.revert_file_button.setEnabled(False)
        self.revert_file_button.clicked.connect(self._emit_revert_selected)
        file_row.addWidget(self.changed_files_combo, 1)
        file_row.addWidget(self.revert_file_button)
        diff_layout.addLayout(file_row)
        diff_layout.addWidget(self.diff_view, 1)
        self.rollback_all_button = QPushButton("↩ بازگردانی همه")
        self.rollback_all_button.setObjectName("stopButton")
        self.rollback_all_button.setEnabled(False)
        self.rollback_all_button.clicked.connect(self.rollback_all_requested)
        diff_layout.addWidget(self.rollback_all_button)
        self.tabs.addTab(diff_tab, "تغییرات (Diff)")

        # Tab 3: Cross-Session Memory & Learned Skills (Hermes-inspired)
        from PySide6.QtWidgets import QListWidget
        mem_tab = QWidget()
        mem_layout = QVBoxLayout(mem_tab)
        mem_layout.setContentsMargins(2, 6, 2, 2)
        mem_layout.setSpacing(6)
        mem_layout.addWidget(QLabel("حافظهٔ بین‌نشستی:"))
        self.memory_list = QListWidget()
        mem_layout.addWidget(self.memory_list, 1)
        mem_layout.addWidget(QLabel("مهارت‌های خودآموز (Skills):"))
        self.skills_list = QListWidget()
        mem_layout.addWidget(self.skills_list, 1)
        mem_btns = QHBoxLayout()
        self.refresh_mem_btn = QPushButton("بازخوانی")
        self.refresh_mem_btn.clicked.connect(self.memory_refresh_requested)
        self.del_mem_btn = QPushButton("حذف مورد انتخاب‌شده")
        self.del_mem_btn.clicked.connect(self._delete_selected_memory_or_skill)
        mem_btns.addWidget(self.refresh_mem_btn)
        mem_btns.addWidget(self.del_mem_btn)
        mem_layout.addLayout(mem_btns)
        self.tabs.addTab(mem_tab, "حافظه / مهارت")

        outer.addWidget(self.tabs, 1)
        self._cards: list[CollapsibleActionCard] = []

    def start_action(self, tool_name: str, summary: str = "") -> CollapsibleActionCard:
        card = CollapsibleActionCard(tool_name, summary)
        self._cards.append(card)
        self._cards_layout.insertWidget(self._cards_layout.count() - 1, card)
        return card

    def append_live_output(self, chunk: str) -> None:
        if self._cards:
            self._cards[-1].append_output(chunk)

    def finish_action(self, tool_name: str, ok: bool, status: str, duration_ms: float, output: str = "", diff: str = "") -> None:
        target = next((c for c in reversed(self._cards) if c.tool_name == tool_name), None)
        if target is None:
            target = self.start_action(tool_name)
        target.finish(ok, status, duration_ms, output)
        if diff:
            existing = self.diff_view.toPlainText()
            self.diff_view.setPlainText((existing + "\n\n" + diff).strip() if existing else diff)

    def set_plan(self, steps: list[dict[str, str]]) -> None:
        if not steps:
            self.plan_label.setVisible(False)
            return
        icons = {"pending": "○", "in_progress": "◐", "done": "✔", "failed": "✘", "skipped": "—"}
        lines = [f"{icons.get(s.get('status', 'pending'), '○')} {s.get('title', '')}" for s in steps]
        self.plan_label.setText("برنامهٔ کار:\n" + "\n".join(lines))
        self.plan_label.setVisible(True)

    def set_session_diff(self, diff_text: str, can_rollback: bool) -> None:
        if diff_text.strip():
            self.diff_view.setPlainText(diff_text)
        self.rollback_all_button.setEnabled(can_rollback)
        import re
        files = sorted({m.group(1) for m in re.finditer(r"^\+\+\+ b/(.+)$", diff_text, re.M)})
        self.changed_files_combo.clear()
        self.changed_files_combo.addItems(files)
        self.revert_file_button.setEnabled(bool(files) and can_rollback)

    def _emit_revert_selected(self) -> None:
        path = self.changed_files_combo.currentText().strip()
        if path:
            self.file_revert_requested.emit(path)

    def set_memory_and_skills(self, memories: list[dict], skills: list[dict]) -> None:
        from PySide6.QtWidgets import QListWidgetItem
        self.memory_list.clear()
        for m in memories:
            item = QListWidgetItem(f"{m.get('key', '')}: {str(m.get('content', ''))[:90]}")
            item.setData(Qt.ItemDataRole.UserRole, m.get("key", ""))
            self.memory_list.addItem(item)
        self.skills_list.clear()
        for s in skills:
            item = QListWidgetItem(f"{s.get('slug', '')} — {s.get('title', '')}")
            item.setData(Qt.ItemDataRole.UserRole, s.get("slug", ""))
            self.skills_list.addItem(item)

    def _delete_selected_memory_or_skill(self) -> None:
        mem_item = self.memory_list.currentItem()
        if mem_item is not None and self.memory_list.hasFocus():
            key = str(mem_item.data(Qt.ItemDataRole.UserRole) or "")
            if key:
                self.memory_delete_requested.emit(key)
            return
        skill_item = self.skills_list.currentItem()
        if skill_item is not None:
            slug = str(skill_item.data(Qt.ItemDataRole.UserRole) or "")
            if slug:
                self.skill_delete_requested.emit(slug)
            return
        if mem_item is not None:
            key = str(mem_item.data(Qt.ItemDataRole.UserRole) or "")
            if key:
                self.memory_delete_requested.emit(key)

    def clear(self) -> None:
        for card in self._cards:
            card.setParent(None)
            card.deleteLater()
        self._cards.clear()
        self.plan_label.setVisible(False)
        self.diff_view.clear()
