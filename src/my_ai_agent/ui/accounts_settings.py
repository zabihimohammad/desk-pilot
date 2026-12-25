"""Extra API accounts per provider, each with its own cooldown."""
from __future__ import annotations

from PySide6.QtWidgets import (
    QComboBox, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QListWidget, QPushButton, QVBoxLayout,
)

from my_ai_agent.infrastructure.credentials import PROVIDER_USERS, CredentialStoreError


class AccountsWidget(QGroupBox):
    def __init__(self, credentials) -> None:
        super().__init__("حساب‌های اضافه (سهمیهٔ مستقل)")
        self._credentials = credentials
        layout = QVBoxLayout(self)
        note = QLabel("فقط کلید حساب یا پروژه‌ای را اضافه کن که سهمیهٔ جدا دارد؛ دو کلید از یک پروژه "
                      "سهمیه را دو برابر نمی‌کند. برنامه نمی‌تواند این را خودش تشخیص دهد. "
                      "کلید اصلی هر Provider باید همچنان در صفحهٔ اصلی ذخیره شده باشد.")
        note.setWordWrap(True)
        layout.addWidget(note)
        row = QHBoxLayout()
        self.provider = QComboBox()
        self.provider.addItems(list(PROVIDER_USERS))
        self.name = QLineEdit()
        self.name.setPlaceholderText("نام حساب / پروژه")
        self.key = QLineEdit()
        self.key.setPlaceholderText("API Key")
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.add_button = QPushButton("افزودن")
        for widget in (self.provider, self.name, self.key, self.add_button):
            row.addWidget(widget)
        layout.addLayout(row)
        self.names = QListWidget()
        self.names.setMaximumHeight(90)
        layout.addWidget(self.names)
        self.remove_button = QPushButton("حذف حساب انتخاب‌شده")
        layout.addWidget(self.remove_button)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.provider.currentTextChanged.connect(lambda _: self.refresh())
        self.add_button.clicked.connect(self._add)
        self.remove_button.clicked.connect(self._remove)
        self.refresh()

    def refresh(self) -> None:
        self.names.clear()
        try:
            self.names.addItems(self._credentials.account_names(self.provider.currentText()))
            self.status.clear()
        except CredentialStoreError as exc:
            self.status.setText(str(exc))

    def _add(self) -> None:
        try:
            self._credentials.add_account(self.provider.currentText(), self.name.text(), self.key.text())
        except (CredentialStoreError, ValueError) as exc:
            self.status.setText(str(exc))
            return
        self.name.clear()
        self.key.clear()
        self.refresh()

    def _remove(self) -> None:
        item = self.names.currentItem()
        if item is None:
            return
        try:
            self._credentials.remove_account(self.provider.currentText(), item.text())
        except CredentialStoreError as exc:
            self.status.setText(str(exc))
            return
        self.refresh()
