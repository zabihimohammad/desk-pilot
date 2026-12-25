"""Modern approval dialog with colored unified diff, Persian risk explanation, 'چرا؟' toggle, and approval scope."""
from __future__ import annotations

import hashlib
import json

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QComboBox, QDialog, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout,
)

from my_ai_agent.core.tools.execution import ApprovalScope, PendingApproval
from my_ai_agent.ui.upgrade_panel import DiffHighlighter


class ApprovalDialog(QDialog):
    """Presents full arguments, optional colored diff, Persian risk note, 'چرا؟' help, and scope choices."""

    def __init__(self, approval: PendingApproval, parent=None) -> None:
        super().__init__(parent)
        self.approval = approval
        self.setWindowTitle("تأیید عملیات Agent")
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.resize(780, 580)
        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        details = json.dumps(approval.arguments, ensure_ascii=False, indent=2)
        digest = hashlib.sha256(details.encode("utf-8")).hexdigest()[:16]

        header = QLabel(
            f"<b>ابزار:</b> {approval.tool_name} &nbsp;·&nbsp; <b>مقصد:</b> {approval.target}<br>"
            f"<b>سطح ریسک:</b> {approval.risk or 'write'} &nbsp;·&nbsp; "
            f"<b>حجم:</b> {len(details.encode('utf-8'))} بایت &nbsp;·&nbsp; SHA-256: {digest}"
        )
        header.setWordWrap(True)
        layout.addWidget(header)

        risk_box = QLabel("⚠ " + (approval.risk_explanation or "این عملیات نیاز به تأیید صریح شما دارد."))
        risk_box.setWordWrap(True)
        risk_box.setStyleSheet("background:#3b2f12;color:#fcd34d;border:1px solid #6b5518;border-radius:8px;padding:8px 10px;")
        layout.addWidget(risk_box)

        # Collapsible "چرا؟" explanation
        why_row = QHBoxLayout()
        self.why_button = QPushButton("؟ چرا این تأیید لازم است؟")
        self.why_button.setCheckable(True)
        why_row.addWidget(self.why_button)
        why_row.addStretch(1)
        layout.addLayout(why_row)

        self.why_label = QLabel(
            f"توضیح ابزار: {approval.explanation}\n"
            "برای جلوگیری از تغییرات ناخواسته یا اجرای دستورهای پرخطر، Agent تا زمان تأیید شما منتظر می‌ماند."
        )
        self.why_label.setWordWrap(True)
        self.why_label.setVisible(False)
        self.why_label.setStyleSheet("color:#cbd5e1;background:#1d1f24;border:1px solid #2b2e35;border-radius:8px;padding:8px;")
        self.why_button.toggled.connect(self.why_label.setVisible)
        layout.addWidget(self.why_label)

        mono = QFont("Consolas")
        mono.setStyleHint(QFont.StyleHint.Monospace)

        if approval.diff:
            layout.addWidget(QLabel("تغییرات پیشنهادی (Diff رنگی):"))
            self.diff_view = QPlainTextEdit(approval.diff)
            self.diff_view.setReadOnly(True)
            self.diff_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
            self.diff_view.setFont(mono)
            DiffHighlighter(self.diff_view.document())
            layout.addWidget(self.diff_view, 2)
        else:
            self.diff_view = None

        layout.addWidget(QLabel("پارامترهای کامل درخواست:"))
        self.args_view = QPlainTextEdit(details)
        self.args_view.setReadOnly(True)
        self.args_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.args_view.setFont(mono)
        layout.addWidget(self.args_view, 1)

        scope_row = QHBoxLayout()
        scope_row.addWidget(QLabel("دامنهٔ تأیید:"))
        self.scope_combo = QComboBox()
        self.scope_combo.addItem("فقط این‌بار", ApprovalScope.ONCE.value)
        self.scope_combo.addItem(f"این نشست (برای {approval.tool_name})", ApprovalScope.SESSION.value)
        if approval.command_pattern:
            self.scope_combo.addItem(f"این الگوی دستور ({approval.command_pattern})", ApprovalScope.COMMAND_PATTERN.value)
        scope_row.addWidget(self.scope_combo, 1)
        layout.addLayout(scope_row)

        buttons = QHBoxLayout()
        self.deny_button = QPushButton("رد")
        self.allow_button = QPushButton("اجازه اجرا")
        self.allow_button.setObjectName("runButton")
        self.deny_button.setDefault(True)
        self.deny_button.clicked.connect(self.reject)
        self.allow_button.clicked.connect(self.accept)
        buttons.addStretch(1)
        buttons.addWidget(self.deny_button)
        buttons.addWidget(self.allow_button)
        layout.addLayout(buttons)

    def selected_scope(self) -> ApprovalScope:
        data = self.scope_combo.currentData()
        try:
            return ApprovalScope(str(data))
        except ValueError:
            return ApprovalScope.ONCE
