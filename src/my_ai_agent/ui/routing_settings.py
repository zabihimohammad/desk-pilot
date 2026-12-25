"""Settings widgets for provider priority/failover and monitoring, plus the request-history dialog."""
from __future__ import annotations

import json
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QGroupBox, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QPlainTextEdit, QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from my_ai_agent.core.routing.config import RoutingConfig, display_name
from my_ai_agent.monitoring.service import MonitorConfig


class RoutingSettingsWidget(QGroupBox):
    changed = Signal()

    def __init__(self) -> None:
        super().__init__("مدیریت هوشمند مدل‌ها و پایش")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 18, 14, 12)
        self.failover_check = QCheckBox("سوییچ خودکار بین Providerها هنگام Timeout، خطای شبکه، 429 و 5xx")
        layout.addWidget(self.failover_check)
        self.triage_check = QCheckBox("مسیریابی هوشمند بر اساس سختی با مدل محلی (Ollama درخواست را می‌سنجد و بهترین مدل را انتخاب می‌کند)")
        layout.addWidget(self.triage_check)
        note = QLabel("خطای کلید API، احراز هویت یا نام مدل هرگز باعث سوییچ نمی‌شود. "
                      "Provider انتخاب‌شده در صفحهٔ بالا همیشه اولین انتخاب است؛ بقیه به ترتیب این فهرست امتحان می‌شوند.")
        note.setObjectName("subtitle")
        note.setWordWrap(True)
        layout.addWidget(note)
        row = QHBoxLayout()
        self.priority_list = QListWidget()
        self.priority_list.setMinimumHeight(130)
        self.priority_list.setMaximumHeight(160)
        self.priority_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        row.addWidget(self.priority_list, 1)
        buttons = QVBoxLayout()
        self.up_button, self.down_button = QPushButton("▲ بالاتر"), QPushButton("▼ پایین‌تر")
        buttons.addWidget(self.up_button)
        buttons.addWidget(self.down_button)
        buttons.addStretch(1)
        row.addLayout(buttons)
        layout.addLayout(row)

        self.monitor_check = QCheckBox("پایش زندهٔ شبکه و سخت‌افزار")
        self.ip_check = QCheckBox("نمایش IP عمومی، کشور و ISP (درخواست به سرویس خارجی ipinfo.io ارسال می‌شود)")
        self.gpu_check = QCheckBox("نمایش GPU/VRAM (فقط کارت‌های NVIDIA با nvidia-smi)")
        for box in (self.monitor_check, self.ip_check, self.gpu_check):
            layout.addWidget(box)
        interval_row = QHBoxLayout()
        interval_row.addWidget(QLabel("فاصلهٔ به‌روزرسانی پایش (ثانیه):"))
        self.interval_spin = QSpinBox()
        self.interval_spin.setRange(1, 30)
        interval_row.addWidget(self.interval_spin)
        interval_row.addStretch(1)
        layout.addLayout(interval_row)

        self.failover_check.toggled.connect(self.changed)
        self.triage_check.toggled.connect(self.changed)
        for box in (self.monitor_check, self.ip_check, self.gpu_check):
            box.toggled.connect(self.changed)
        self.interval_spin.valueChanged.connect(self.changed)
        self.priority_list.itemChanged.connect(lambda *_: self.changed.emit())
        self.up_button.clicked.connect(lambda: self._move(-1))
        self.down_button.clicked.connect(lambda: self._move(1))
        self._panel_expanded = False

    def _move(self, delta: int) -> None:
        row = self.priority_list.currentRow()
        target = row + delta
        if row < 0 or not 0 <= target < self.priority_list.count():
            return
        item = self.priority_list.takeItem(row)
        self.priority_list.insertItem(target, item)
        self.priority_list.setCurrentRow(target)
        self.changed.emit()

    def load(self, routing: RoutingConfig, monitor: MonitorConfig) -> None:
        routing, monitor = routing.normalized(), monitor.normalized()
        for widget in (self.failover_check, self.triage_check, self.monitor_check, self.ip_check, self.gpu_check,
                       self.interval_spin, self.priority_list):
            widget.blockSignals(True)
        self.failover_check.setChecked(routing.auto_failover)
        self.triage_check.setChecked(routing.smart_triage)
        self.priority_list.clear()
        for key in routing.priority:
            item = QListWidgetItem(display_name(key))
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if routing.enabled.get(key, True) else Qt.CheckState.Unchecked)
            self.priority_list.addItem(item)
        self.monitor_check.setChecked(monitor.enabled)
        self.ip_check.setChecked(monitor.public_ip_lookup)
        self.gpu_check.setChecked(monitor.gpu)
        self.interval_spin.setValue(int(monitor.interval_seconds))
        self._panel_expanded = monitor.panel_expanded
        for widget in (self.failover_check, self.triage_check, self.monitor_check, self.ip_check, self.gpu_check,
                       self.interval_spin, self.priority_list):
            widget.blockSignals(False)

    def routing_config(self) -> RoutingConfig:
        keys, enabled = [], {}
        for index in range(self.priority_list.count()):
            item = self.priority_list.item(index)
            key = str(item.data(Qt.ItemDataRole.UserRole))
            keys.append(key)
            enabled[key] = item.checkState() == Qt.CheckState.Checked
        return RoutingConfig(
            self.failover_check.isChecked(), keys, enabled, smart_triage=self.triage_check.isChecked()
        ).normalized()

    def monitor_config(self) -> MonitorConfig:
        return MonitorConfig(self.monitor_check.isChecked(), self._panel_expanded,
                             float(self.interval_spin.value()), self.ip_check.isChecked(),
                             300.0, self.gpu_check.isChecked()).normalized()


class RequestHistoryDialog(QDialog):
    HEADERS = ("زمان ارسال", "Provider / مدل", "زمان مدل", "توکن ورودی/خروجی", "زمان ابزارها",
               "زمان کل", "Failover", "وضعیت")

    def __init__(self, rows: list[dict[str, Any]], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("تاریخچهٔ درخواست‌ها")
        self.resize(980, 520)
        layout = QVBoxLayout(self)
        self.table = QTableWidget(len(rows), len(self.HEADERS))
        self.table.setHorizontalHeaderLabels(self.HEADERS)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.horizontalHeader().setStretchLastSection(True)
        self._rows = rows
        for r, row in enumerate(rows):
            tools = row.get("tool_timings") or []
            tool_ms = sum(float(t.get("duration_ms", 0)) for t in tools)
            values = (str(row.get("started_at", "")).replace("T", " "),
                      f"{row.get('provider', '')} / {row.get('model', '')}",
                      f"{float(row.get('model_ms', 0)):.0f} ms",
                      f"{row.get('tokens_in', 0)} / {row.get('tokens_out', 0)}",
                      f"{tool_ms:.0f} ms ({len(tools)})", f"{float(row.get('total_ms', 0)):.0f} ms",
                      str(row.get("failover_count", 0)), str(row.get("status", "")))
            for c, value in enumerate(values):
                self.table.setItem(r, c, QTableWidgetItem(value))
        layout.addWidget(self.table, 3)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setPlaceholderText("برای دیدن جزئیات (زمان هر ابزار، دلیل Failover) یک ردیف را انتخاب کن.")
        layout.addWidget(self.details, 2)
        self.table.itemSelectionChanged.connect(self._show_details)

    def _show_details(self) -> None:
        index = self.table.currentRow()
        if not 0 <= index < len(self._rows):
            return
        row = self._rows[index]
        lines = []
        for tool in row.get("tool_timings") or []:
            lines.append(f"ابزار {tool.get('name')}: {float(tool.get('duration_ms', 0)):.0f} ms — {tool.get('status')}")
        for reason in row.get("failover_reasons") or []:
            lines.append(f"Failover: {reason}")
        for gen in row.get("generations") or []:
            ok = "موفق" if gen.get("ok") else f"ناموفق ({gen.get('failure_kind')})"
            lines.append(f"فراخوانی مدل {gen.get('provider')}/{gen.get('model')}: "
                         f"{float(gen.get('duration_ms', 0)):.0f} ms — {ok}")
        if row.get("error"):
            lines.append(f"خطا: {row['error']}")
        self.details.setPlainText("\n".join(lines) or json.dumps({"request": row.get("id")}))
