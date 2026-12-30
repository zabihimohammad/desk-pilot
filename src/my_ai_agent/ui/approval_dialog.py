"""Calm, user-friendly approval dialog with progressive disclosure, colored diff, and clear scope choices."""
from __future__ import annotations

import hashlib
import json

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFrame, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget,
)

from my_ai_agent.core.tools.execution import ApprovalScope, PendingApproval
from my_ai_agent.ui.progress import TOOL_LABELS
from my_ai_agent.ui.upgrade_panel import DiffHighlighter

_RISK_BADGES = {
    "read": ("خواندن اطلاعات", "info"),
    "write": ("ایجاد یا ویرایش فایل", "warn"),
    "execute": ("اجرای عملیات سیستمی", "warn"),
    "destructive": ("حذف / انتقال به سطل بازیافت", "bad"),
    "network": ("ارتباط شبکه‌ای", "info"),
}


class ApprovalDialog(QDialog):
    """Presents a clear human summary upfront, optional colored diff, and collapsible technical JSON details."""

    def __init__(self, approval: PendingApproval, parent=None) -> None:
        super().__init__(parent)
        self.approval = approval
        self.setWindowTitle("درخواست مجوز عملیات — Desk Pilot")
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.resize(740, 520 if approval.diff else 420)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(12)

        details = json.dumps(approval.arguments, ensure_ascii=False, indent=2)
        digest = hashlib.sha256(details.encode("utf-8")).hexdigest()[:16]
        friendly_tool = TOOL_LABELS.get(approval.tool_name, approval.tool_name)
        risk_key = (approval.risk or "write").casefold()
        risk_title, risk_tone = _RISK_BADGES.get(risk_key, ("نیازمند تأیید", "warn"))

        # Top summary card
        summary_card = QFrame()
        summary_card.setObjectName("card")
        card_layout = QVBoxLayout(summary_card)
        card_layout.setContentsMargins(14, 12, 14, 12)
        card_layout.setSpacing(8)

        top_row = QHBoxLayout()
        title_lbl = QLabel(f"<span style='font-size:14pt;font-weight:800;color:#f8fafc;'>{friendly_tool}</span>")
        badge = QLabel(risk_title)
        badge.setObjectName("pill")
        badge.setProperty("tone", risk_tone)
        top_row.addWidget(title_lbl)
        top_row.addStretch(1)
        top_row.addWidget(badge)
        card_layout.addLayout(top_row)

        target_lbl = QLabel(f"<b>مسیر / هدف:</b> &nbsp;<span style='color:#93c5fd;'>{approval.target}</span>")
        target_lbl.setWordWrap(True)
        target_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        card_layout.addWidget(target_lbl)

        explain_text = approval.grant_folder and approval.explanation or (
            approval.risk_explanation or "این عملیات بدون اجازهٔ مستقیم شما اجرا نمی‌شود."
        )
        risk_box = QLabel("💡 " + explain_text)
        risk_box.setWordWrap(True)
        risk_box.setStyleSheet(
            "background:#1e2638;color:#e2e8f0;border:1px solid #2e3b56;border-radius:10px;padding:9px 12px;"
        )
        card_layout.addWidget(risk_box)
        layout.addWidget(summary_card)

        mono = QFont("Consolas")
        mono.setStyleHint(QFont.StyleHint.Monospace)
        mono.setPointSize(9)

        if approval.diff:
            layout.addWidget(QLabel("پیش‌نمایش تغییرات فایل (Diff رنگی):"))
            self.diff_view = QPlainTextEdit(approval.diff)
            self.diff_view.setReadOnly(True)
            self.diff_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
            self.diff_view.setFont(mono)
            DiffHighlighter(self.diff_view.document())
            layout.addWidget(self.diff_view, 2)
        else:
            self.diff_view = None

        # Progressive disclosure: technical JSON + tool reason + SHA-256
        why_row = QHBoxLayout()
        self.why_button = QPushButton("▾ مشاهدهٔ جزئیات فنی و پارامترها")
        self.why_button.setCheckable(True)
        why_row.addWidget(self.why_button)
        why_row.addStretch(1)
        layout.addLayout(why_row)

        self.tech_box = QWidget()
        tech_layout = QVBoxLayout(self.tech_box)
        tech_layout.setContentsMargins(0, 0, 0, 0)
        tech_layout.setSpacing(6)
        self.why_label = QLabel(
            f"ابزار داخلی: {approval.tool_name}  ·  اندازه: {len(details.encode('utf-8'))} بایت  ·  SHA-256: {digest}\n"
            f"توضیح فنی: {approval.explanation}"
        )
        self.why_label.setWordWrap(True)
        self.why_label.setStyleSheet(
            "color:#94a3b8;background:#141822;border:1px solid #232a3a;border-radius:9px;padding:8px;font-size:11px;"
        )
        tech_layout.addWidget(self.why_label)
        self.args_view = QPlainTextEdit(details)
        self.args_view.setReadOnly(True)
        self.args_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.args_view.setFont(mono)
        self.args_view.setMaximumHeight(150)
        tech_layout.addWidget(self.args_view)
        self.tech_box.setVisible(False)
        self.why_button.toggled.connect(self._toggle_tech_details)
        layout.addWidget(self.tech_box)

        layout.addStretch(1)

        scope_row = QHBoxLayout()
        scope_row.addWidget(QLabel("دامنهٔ مجوز:"))
        self.scope_combo = QComboBox()
        self.scope_combo.addItem("فقط همین یک‌بار", ApprovalScope.ONCE.value)
        if approval.grant_folder:
            self.scope_combo.addItem("تا پایان این نشست (برای همین پوشه)", ApprovalScope.SESSION.value)
        else:
            self.scope_combo.addItem(f"تا پایان این نشست (برای {friendly_tool})", ApprovalScope.SESSION.value)
        if approval.command_pattern:
            self.scope_combo.addItem(f"همیشه در این نشست برای دستور ({approval.command_pattern})", ApprovalScope.COMMAND_PATTERN.value)
        scope_row.addWidget(self.scope_combo, 1)
        layout.addLayout(scope_row)

        buttons = QHBoxLayout()
        buttons.setSpacing(10)
        self.deny_button = QPushButton("انصراف و رد")
        self.allow_button = QPushButton("✔ اجازهٔ اجرا")
        self.allow_button.setObjectName("runButton")
        self.allow_button.setMinimumWidth(140)
        self.deny_button.clicked.connect(self.reject)
        self.allow_button.clicked.connect(self.accept)
        self.allow_button.setDefault(True)
        buttons.addStretch(1)
        buttons.addWidget(self.deny_button)
        buttons.addWidget(self.allow_button)
        layout.addLayout(buttons)

    def _toggle_tech_details(self, checked: bool) -> None:
        self.tech_box.setVisible(checked)
        self.why_button.setText("▴ بستن جزئیات فنی" if checked else "▾ مشاهدهٔ جزئیات فنی و پارامترها")

    def selected_scope(self) -> ApprovalScope:
        data = self.scope_combo.currentData()
        try:
            return ApprovalScope(str(data))
        except ValueError:
            return ApprovalScope.ONCE
