"""Model status bar (top of the chat) and the vertical live-monitoring sidebar (beside the chat)."""
from __future__ import annotations

from collections import deque

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QComboBox, QFrame, QHBoxLayout, QLabel, QProgressBar, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

SIDEBAR_WIDTH = 340

PANEL_STYLE = """
    QFrame#modelBar, QFrame#modelBar QWidget { background-color: #151923; }
    QFrame#modelBar { border: 1px solid #232a3a; border-radius: 14px; }
    QFrame#modelBar QComboBox { background-color: #1b2130; border: 1px solid #2b354b; border-radius: 10px; padding: 5px 10px; color: #eef2f8; }
    QFrame#modelBar QComboBox:hover { border-color: #3b82f6; }
    QLabel#modelChip { color: #cbd5e1; font-weight: 700; font-size: 12px; }
    QLabel#routeNote { color: #fbbf24; font-weight: 600; font-size: 11px; }
    QLabel#netDot[state="ok"] { color: #10b981; font-size: 14px; }
    QLabel#netDot[state="down"] { color: #f43f5e; font-size: 14px; }
    QLabel#netDot[state="unknown"] { color: #64748b; font-size: 14px; }
    QPushButton#monitorToggle { padding: 5px 13px; background-color: #1a202d; border: 1px solid #283144; border-radius: 13px; font-weight: 600; }
    QPushButton#monitorToggle:hover { background-color: #232b3d; border-color: #3a4763; }
    QPushButton#monitorToggle:checked { background-color: #2563eb; border-color: #60a5fa; color: white; }

    QPushButton#devModeButton { padding: 7px 13px; background-color: #1b202c; border-radius: 12px; }
    QPushButton#devModeButton:checked { background-color: #5b21b6; border-color: #a78bfa; color: white; font-weight: 700; }
    QFrame#monitorPanel, QWidget#monitorContent { background-color: #141821; }
    QFrame#modelBar QLabel, QFrame#monitorPanel QLabel, QWidget#gaugeBox { background: transparent; }
    QFrame#monitorPanel { border: 1px solid #232a3a; border-radius: 16px; }
    QLabel#panelTitle { color: #f8fafc; font-size: 14px; font-weight: 800; }
    QScrollArea#monitorScroll { background-color: transparent; border: 0; }
    QFrame#card, QFrame#card QWidget { background-color: #181d28; }
    QFrame#card { border: 1px solid #242c3d; border-radius: 13px; }
    QLabel#cardTitle { color: #93c5fd; font-size: 11px; font-weight: 700; }
    QLabel#metricName { color: #8592a8; font-size: 10px; }
    QLabel#metricValue { color: #e6edf7; font-size: 12px; }
    QLabel#bigValue { color: #f8fafc; font-size: 15px; font-weight: 700; font-family: Consolas, "Cascadia Mono", monospace; }
    QLabel#bigValue[compact="true"] { font-size: 12px; font-weight: 400; font-family: inherit; color: #b4b7bf; }
    QLabel#detail { color: #8592a8; font-size: 10px; }
    QLabel#gaugeName { color: #b4bfd3; font-size: 11px; }
    QLabel#gaugeValue { color: #f1f5f9; font-size: 11px; font-weight: 700; }
    QLabel#pill { border-radius: 10px; padding: 3px 10px; font-weight: 700; font-size: 11px; }
    QLabel#pill[tone="ok"] { background: #0f2e28; color: #6ee7b7; border: 1px solid #1d5749; }
    QLabel#pill[tone="warn"] { background: #36280e; color: #fcd34d; border: 1px solid #6b5016; }
    QLabel#pill[tone="bad"] { background: #381922; color: #fda4af; border: 1px solid #752d3c; }
    QLabel#pill[tone="info"] { background: #152c4a; color: #93c5fd; border: 1px solid #2563eb; }
    QLabel#pill[tone="muted"] { background: #1a2130; color: #94a3b8; border: 1px solid #2a3346; }
    QProgressBar#gauge { background: #0e131d; border: 0; border-radius: 4px; max-height: 7px; min-height: 7px; }
    QProgressBar#gauge::chunk { border-radius: 4px; background: #10b981; }
    QProgressBar#gauge[level="warn"]::chunk { background: #f59e0b; }
    QProgressBar#gauge[level="bad"]::chunk { background: #f43f5e; }
"""

# Cards and their metric keys, in display order. Keys are shared with monitoring.formatting.
CARDS: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    ("اتصال", (("internet", "وضعیت اینترنت"), ("speed", "سرعت دریافت / ارسال"))),
    ("هویت شبکه", (("ip_public", "IP عمومی"), ("country_isp", "کشور و ISP خروجی"),
                   ("ip_local", "IP داخلی"), ("vpn", "VPN / تونل / پروکسی"))),
    ("سخت‌افزار", (("cpu_ram", "جزئیات"), ("gpu", "کارت گرافیک"))),
    ("مدل‌ها و سرویس‌ها", (("agent", "وضعیت Agent"), ("ollama", "Ollama"), ("cooldown", "Providerهای در استراحت"))),
    ("مصرف", (("tokens", "توکن‌ها"), ("rate_limit", "محدودیت API"))),
)
_PILL_KEYS = {"internet", "vpn", "agent", "ollama", "cooldown"}
_INLINE_KEYS = {"internet", "speed", "ip_local", "vpn", "ollama"}   # short values share a line with their caption
_DETAIL_KEYS = {"cpu_ram", "gpu"}                                           # small caption lines under the gauges


class ModelStatusBar(QFrame):
    toggle_requested = Signal()
    provider_selected = Signal(str)
    model_selected = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("modelBar")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 7, 14, 7)
        layout.setSpacing(8)
        self.net_dot = QLabel("●")
        self.net_dot.setObjectName("netDot")
        self.net_dot.setProperty("state", "unknown")
        self.model_label = QLabel("—")
        self.model_label.setObjectName("modelChip")
        self.model_label.setVisible(False)  # kept in sync for telemetry/tests; combo boxes show live selection cleanly
        self.quick_provider = QComboBox()
        self.quick_provider.setMinimumWidth(92)
        self.quick_provider.setMaximumWidth(130)
        self.quick_provider.setToolTip("تغییر سریع سرویس‌دهنده هوش مصنوعی")
        self.quick_provider.currentTextChanged.connect(self.provider_selected)
        self.quick_model = QComboBox()
        self.quick_model.setEditable(True)
        self.quick_model.setMinimumWidth(110)
        self.quick_model.setMaximumWidth(230)
        self.quick_model.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.quick_model.setToolTip("انتخاب یا تایپ نام مدل")
        self.quick_model.currentTextChanged.connect(self.model_selected)
        self.route_label = QLabel("")
        self.route_label.setObjectName("routeNote")
        self.toggle_button = QPushButton("📊 پایش")
        self.toggle_button.setObjectName("monitorToggle")
        self.toggle_button.setCheckable(True)
        self.toggle_button.setToolTip("نمایش / پنهان‌کردن نوار پایش زنده")
        self.toggle_button.clicked.connect(self.toggle_requested)
        layout.addWidget(self.net_dot)
        layout.addWidget(self.model_label)
        layout.addWidget(self.quick_provider)
        layout.addWidget(self.quick_model, 1)
        layout.addWidget(self.route_label)
        layout.addWidget(self.toggle_button)

    def set_model(self, provider: str, model: str) -> None:
        self.model_label.setText(f"{provider} · {model}")

    def sync_choices(self, providers: list[str], current_provider: str, models: list[str], current_model: str) -> None:
        self.quick_provider.blockSignals(True)
        if [self.quick_provider.itemText(i) for i in range(self.quick_provider.count())] != providers:
            self.quick_provider.clear()
            self.quick_provider.addItems(providers)
        self.quick_provider.setCurrentText(current_provider)
        self.quick_provider.blockSignals(False)

        self.quick_model.blockSignals(True)
        if [self.quick_model.itemText(i) for i in range(self.quick_model.count())] != models:
            self.quick_model.clear()
            self.quick_model.addItems(models)
        self.quick_model.setCurrentText(current_model)
        self.quick_model.blockSignals(False)

    def set_route_note(self, text: str) -> None:
        self.route_label.setText(text)

    def set_network(self, online: bool | None) -> None:
        state = "unknown" if online is None else ("ok" if online else "down")
        self.net_dot.setProperty("state", state)
        self.net_dot.setToolTip({"ok": "اینترنت متصل است", "down": "اینترنت قطع است"}.get(state, "در حال بررسی"))
        _repolish(self.net_dot)

    def set_expanded(self, expanded: bool) -> None:
        self.toggle_button.setChecked(expanded)


def _repolish(widget: QWidget) -> None:
    widget.style().unpolish(widget)
    widget.style().polish(widget)


class Sparkline(QWidget):
    """Tiny area chart of the recent download speed."""

    def __init__(self, capacity: int = 60) -> None:
        super().__init__()
        self._values: deque[float] = deque(maxlen=capacity)
        self.setMinimumHeight(40)
        self.setMaximumHeight(40)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def push(self, value: float | None) -> None:
        if value is not None:
            self._values.append(max(0.0, float(value)))
            self.update()

    def values(self) -> list[float]:
        return list(self._values)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(2, 4, -2, -2)
        painter.setPen(QPen(QColor("#22314a"), 1))
        painter.drawLine(rect.bottomLeft(), rect.bottomRight())
        if len(self._values) < 2:
            return
        peak = max(max(self._values), 1024.0)
        step = rect.width() / (self._values.maxlen - 1)
        offset = rect.width() - step * (len(self._values) - 1)
        points = [QPointF(rect.left() + offset + i * step, rect.bottom() - (v / peak) * rect.height())
                  for i, v in enumerate(self._values)]
        line = QPainterPath(points[0])
        for point in points[1:]:
            line.lineTo(point)
        fill = QPainterPath(line)
        fill.lineTo(points[-1].x(), rect.bottom())
        fill.lineTo(points[0].x(), rect.bottom())
        gradient = QLinearGradient(0, rect.top(), 0, rect.bottom())
        gradient.setColorAt(0, QColor(59, 130, 246, 120))
        gradient.setColorAt(1, QColor(59, 130, 246, 8))
        painter.fillPath(fill, gradient)
        painter.setPen(QPen(QColor("#60a5fa"), 1.6))
        painter.drawPath(line)


class _Card(QFrame):
    def __init__(self, title: str) -> None:
        super().__init__()
        self.setObjectName("card")
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(12, 9, 12, 10)
        self.body.setSpacing(5)
        heading = QLabel(title)
        heading.setObjectName("cardTitle")
        self.body.addWidget(heading)


class _Gauge(QWidget):
    def __init__(self, name: str) -> None:
        super().__init__()
        self.setObjectName("gaugeBox")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(2)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        self.name = QLabel(name)
        self.name.setObjectName("gaugeName")
        self.value = QLabel("—")
        self.value.setObjectName("gaugeValue")
        row.addWidget(self.name)
        row.addStretch(1)
        row.addWidget(self.value)
        self.bar = QProgressBar()
        self.bar.setObjectName("gauge")
        self.bar.setRange(0, 100)
        self.bar.setTextVisible(False)
        self.bar.setProperty("level", "ok")
        outer.addLayout(row)
        outer.addWidget(self.bar)

    def set_value(self, percent: float | None) -> None:
        if percent is None:
            self.value.setText("—")
            self.bar.setValue(0)
            return
        percent = max(0.0, min(100.0, percent))
        self.value.setText(f"{percent:.0f}%")
        self.bar.setValue(int(round(percent)))
        self.bar.setProperty("level", "ok" if percent < 70 else "warn" if percent < 90 else "bad")
        _repolish(self.bar)


class MonitorPanel(QFrame):
    """Vertical sidebar of cards. Text is word-wrapped and the column scrolls, so nothing is clipped."""

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("monitorPanel")
        self.setFixedWidth(SIDEBAR_WIDTH)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 10, 10, 10)
        outer.setSpacing(8)
        title = QLabel("پایش زنده")
        title.setObjectName("panelTitle")
        outer.addWidget(title)

        scroll = QScrollArea()
        scroll.setObjectName("monitorScroll")
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        content.setObjectName("monitorContent")
        column = QVBoxLayout(content)
        column.setContentsMargins(0, 0, 4, 0)
        column.setSpacing(10)
        self._values: dict[str, QLabel] = {}
        self.sparkline = Sparkline()
        self.cpu_gauge, self.ram_gauge = _Gauge("پردازنده (CPU)"), _Gauge("حافظه (RAM)")
        self.gpu_gauge, self.vram_gauge = _Gauge("کارت گرافیک (GPU)"), _Gauge("حافظه گرافیک (VRAM)")
        for card_title, rows in CARDS:
            card = _Card(card_title)
            if card_title == "سخت‌افزار":
                for gauge in (self.cpu_gauge, self.ram_gauge, self.gpu_gauge, self.vram_gauge):
                    card.body.addWidget(gauge)
            for key, name in rows:
                if key in _DETAIL_KEYS:
                    label = QLabel("—")
                    label.setObjectName("detail")
                else:
                    label = QLabel("—")
                    label.setObjectName("pill" if key in _PILL_KEYS else "bigValue" if key == "ip_public" else "metricValue")
                label.setWordWrap(True)
                label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                if key in _PILL_KEYS:
                    label.setProperty("tone", "muted")
                    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
                self._values[key] = label
                if key in _DETAIL_KEYS:
                    card.body.addWidget(label)
                    continue
                caption = QLabel(name)
                caption.setObjectName("metricName")
                if key in _INLINE_KEYS:
                    row = QHBoxLayout()
                    row.setContentsMargins(0, 0, 0, 0)
                    row.addWidget(caption)
                    row.addStretch(1)
                    label.setWordWrap(False)
                    label.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
                    row.addWidget(label)
                    card.body.addLayout(row)
                else:
                    card.body.addWidget(caption)
                    card.body.addWidget(label)
                if key == "speed":
                    card.body.addWidget(self.sparkline)
            column.addWidget(card)
        column.addStretch(1)
        scroll.setWidget(content)
        outer.addWidget(scroll, 1)

        actions = QHBoxLayout()
        self.refresh_button = QPushButton("بررسی دوباره")
        self.history_button = QPushButton("تاریخچهٔ درخواست‌ها")
        actions.addWidget(self.refresh_button)
        actions.addWidget(self.history_button)
        outer.addLayout(actions)

    # ------------------------------------------------------------------ updates
    @staticmethod
    def _tone(key: str, text: str) -> str:
        if key == "internet":
            return "ok" if text.startswith("متصل") else "bad" if text == "قطع" else "muted"
        if key == "vpn":
            return "info" if "فعال" in text else "muted"
        if key == "agent":
            return "muted" if text == "بیکار" else "warn" if "تأیید" in text else "info"
        if key == "ollama":
            return "ok" if text.startswith("فعال") else "warn" if "نصب" in text else "muted"
        if key == "cooldown":
            return "warn" if "ثانیه" in text else "muted"
        return "muted"

    def update_values(self, values: dict[str, str]) -> None:
        for key, label in self._values.items():
            if key in values:
                label.setText(values[key])
                if key == "ip_public":
                    compact = not any(ch.isdigit() for ch in values[key])
                    if label.property("compact") != compact:
                        label.setProperty("compact", compact)
                        _repolish(label)
                if key in _PILL_KEYS:
                    tone = self._tone(key, values[key])
                    if label.property("tone") != tone:
                        label.setProperty("tone", tone)
                        _repolish(label)
        if "vpn_detail" in values:
            self._values["vpn"].setToolTip(values["vpn_detail"])

    def update_gauges(self, *, cpu: float | None, ram: float | None, gpu: float | None,
                      vram: float | None, down_bps: float | None) -> None:
        self.cpu_gauge.set_value(cpu)
        self.ram_gauge.set_value(ram)
        self.gpu_gauge.set_value(gpu)
        self.vram_gauge.set_value(vram)
        self.sparkline.push(down_bps)
