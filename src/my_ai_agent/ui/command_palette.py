"""Command Palette (Ctrl+K) for quick keyboard-driven navigation and actions."""
from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QLineEdit, QListWidget, QListWidgetItem, QVBoxLayout


class CommandPaletteDialog(QDialog):
    def __init__(self, commands: list[tuple[str, str, Callable[[], None]]], parent=None) -> None:
        super().__init__(parent)
        self._commands = commands
        self._selected_callback: Callable[[], None] | None = None
        self.setWindowTitle("فرمان‌های سریع (Ctrl+K)")
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.resize(520, 380)
        layout = QVBoxLayout(self)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("جست‌وجوی دستور… (مثلاً: گفتگو، پایش، دسکتاپ، توقف، بازگردانی)")
        self.search_edit.textChanged.connect(self._filter)
        self.search_edit.returnPressed.connect(self._run_current)
        layout.addWidget(self.search_edit)

        self.list_widget = QListWidget()
        self.list_widget.itemActivated.connect(lambda _: self._run_current())
        layout.addWidget(self.list_widget, 1)
        self._filter("")
        self.search_edit.setFocus()

    def _filter(self, query: str) -> None:
        needle = query.strip().casefold()
        self.list_widget.clear()
        for title, shortcut, callback in self._commands:
            if needle and needle not in title.casefold() and needle not in shortcut.casefold():
                continue
            label = f"{title}   ({shortcut})" if shortcut else title
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, callback)
            self.list_widget.addItem(item)
        if self.list_widget.count():
            self.list_widget.setCurrentRow(0)

    def _run_current(self) -> None:
        item = self.list_widget.currentItem()
        if item is not None:
            self._selected_callback = item.data(Qt.ItemDataRole.UserRole)
            self.accept()

    def execute_selected(self) -> None:
        if self._selected_callback is not None:
            self._selected_callback()
