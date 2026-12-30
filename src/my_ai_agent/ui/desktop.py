from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path
from threading import Event
import json
import logging

from PySide6.QtCore import QProcess, QTimer, QObject, QThread, Signal, Slot, QSettings, Qt
from PySide6.QtGui import QFont, QFontDatabase, QKeySequence, QShortcut, QTextCursor, QTextOption
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QGridLayout,
    QGroupBox, QHeaderView, QLabel, QListWidget, QListWidgetItem, QScrollArea, QSpinBox, QStyle, QSystemTrayIcon,
    QTableWidget, QTableWidgetItem, QTextBrowser, QLineEdit, QInputDialog, QMainWindow, QMessageBox, QPushButton,
    QPlainTextEdit, QMenu, QTabWidget, QVBoxLayout, QWidget, QSizePolicy,
)

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from my_ai_agent.infrastructure import trace
from my_ai_agent import __version__
from my_ai_agent.app.bootstrap import build_services
from my_ai_agent.core.agent import AgentBudget, AgentEngine, select_tool_names_for_prompt
from my_ai_agent.core.application.models import AppEvent, TaskStatus
from my_ai_agent.core.models.base import ModelRequest
from my_ai_agent.core.routing.config import RoutingConfig, display_name
from my_ai_agent.core.routing.router import Candidate, ProviderRouter, RouterState
from my_ai_agent.core.routing.triage import LocalTriageRouter
from my_ai_agent.core.security.permissions import AutonomyLevel
from my_ai_agent.core.security.workspace import AllowedFolder, FolderAccessMode, Workspace
from my_ai_agent.core.telemetry import RequestRecorder
from my_ai_agent.infrastructure.logging_setup import configure_logging, redact, register_secret
from my_ai_agent.infrastructure.providers.ollama_manager import OllamaManager
from my_ai_agent.monitoring.formatting import format_snapshot
from my_ai_agent.monitoring.service import MonitorConfig, MonitorService, MonitorSnapshot
from my_ai_agent.monitoring.usage import UsageTracker
from my_ai_agent.core.selfdev import build_dev_prompt, gate_message, looks_like_self_development
from my_ai_agent.core.tools.execution import ApprovalScope, SESSION_APPROVABLE
from my_ai_agent.core.tools.self_upgrade import PrepareSelfUpgradeTool, _project_root
from my_ai_agent.core.upgrade.manager import UpgradeManager
from my_ai_agent.ui.actions_panel import ActionsPanel
from my_ai_agent.ui.approval_dialog import ApprovalDialog
from my_ai_agent.ui.browser_panel import BrowserPanel
from my_ai_agent.ui.command_palette import CommandPaletteDialog
from my_ai_agent.ui.monitor_panel import PANEL_STYLE, ModelStatusBar, MonitorPanel
from my_ai_agent.ui.upgrade_panel import UpgradePanel, UpgradeReviewDialog
from my_ai_agent.ui.accounts_settings import AccountsWidget
from my_ai_agent.ui.routing_settings import RequestHistoryDialog, RoutingSettingsWidget
from my_ai_agent.infrastructure.providers.http_providers import (
    AiHordeProvider, CerebrasProvider, CustomOpenAIProvider, FreeLLMPoolProvider,
    GeminiProvider, GroqProvider, MistralProvider, NvidiaProvider,
    OpenRouterProvider, PollinationsProvider, VaayaProvider,
)
from my_ai_agent.infrastructure.providers.ollama_provider import OllamaProvider
from my_ai_agent.ui.chat_renderer import render_markdown
from my_ai_agent.infrastructure.credentials import (
    KEYLESS_PROVIDERS, PROVIDER_USERS, CredentialStore, CredentialStoreError, parse_legacy_env,
)


from my_ai_agent.ui.theme import APP_STYLE
from my_ai_agent.ui.progress import ProgressIndicator
from my_ai_agent.core.security.workspace import WorkspaceViolation


class DropPlainTextEdit(QPlainTextEdit):
    """Chat composer that accepts dragged files and supports Enter / Ctrl+Enter to send (Shift+Enter for newline)."""

    files_dropped = Signal(list)
    send_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setAcceptDrops(True)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                super().keyPressEvent(event)
                return
            self.send_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
            if paths:
                self.files_dropped.emit(paths)
                event.acceptProposedAction()
                return
        super().dropEvent(event)


class AgentWorker(QObject):
    finished = Signal(str)
    failed = Signal(str)
    diagnostic_ok = Signal(str)
    diagnostic_failed = Signal(str)
    models_discovered = Signal(str, list)
    approval_requested = Signal(object)
    activity = Signal(str)
    checkpoint_saved = Signal(str, dict)
    route_event = Signal(str, str, str)      # type, target provider key, description
    agent_state = Signal(str)
    request_finished = Signal(object)        # dict of the finished RequestRecord
    action_event = Signal(object)            # live tool/diff/plan events for ActionsPanel
    command_output = Signal(str)             # live stdout chunks from run_command
    stream_chunk = Signal(str)               # live streamed tokens

    def __init__(self, provider_name: str, model: str, api_key: str, messages: list[dict],
                 agent_engine: AgentEngine | None = None, task_id: str | None = None, *,
                 fallbacks: list[tuple[str, str, str]] | None = None,
                 routing: RoutingConfig | None = None, router_state: RouterState | None = None,
                 services=None, usage: UsageTracker | None = None,
                 ollama_manager: OllamaManager | None = None, conversation_id: str | None = None,
                 finish_gate=None, custom_base_url: str = "", budget: AgentBudget | None = None,
                 planner_spec: tuple[str, str, str] | None = None,
                 include_tools: frozenset[str] | None = None,
                 exclude_tools: frozenset[str] | None = None,
                 accounts: dict[str, list[tuple[str, str]]] | None = None,
                 parallel: bool = False) -> None:
        super().__init__()
        self.parallel = parallel
        self.accounts = accounts or {}
        self.finish_gate = finish_gate
        self.custom_base_url = custom_base_url
        self.budget = budget
        self.planner_spec = planner_spec
        self.include_tools = include_tools
        self.exclude_tools = exclude_tools or frozenset()
        self.fallbacks = fallbacks or []
        self.routing = routing or RoutingConfig()
        self.router_state = router_state or RouterState()
        self.services = services
        self.usage = usage
        self.ollama_manager = ollama_manager
        self.conversation_id = conversation_id
        self.provider_name = provider_name
        self.model = model
        self.api_key = api_key
        self.messages = messages
        self.agent_engine = agent_engine
        self.task_id = task_id
        self.cancel_event = Event()

    @Slot()
    def run_check(self) -> None:
        try:
            if self.provider_name == "Ollama":
                provider = OllamaProvider()
                models = provider.list_models()
                self.models_discovered.emit(self.provider_name, models)
                if not models:
                    raise RuntimeError("Ollama اجراست، اما هیچ مدل محلی نصب‌شده‌ای پیدا نشد. ابتدا مدل را با دستور ollama pull یا ollama create بساز.")
                selected = self.model if self.model in models else (OllamaProvider.DEFAULT_MODEL if OllamaProvider.DEFAULT_MODEL in models else models[0])
                response = provider.generate(ModelRequest(model=selected, messages=[{"role": "user", "content": "Reply with exactly: OK"}], temperature=0))
                self.diagnostic_ok.emit(f"اتصال به Ollama موفق بود.\nمدل آزمایش‌شده: {selected}\nمدل‌های محلی: {len(models)}\nپاسخ آزمایشی: {response.content[:200]}")
            elif self.provider_name == "Groq":
                provider = GroqProvider(api_key=self.api_key)
                models = provider.list_models()
                chat_models = provider.chat_models_from(models)
                self.models_discovered.emit(self.provider_name, chat_models)
                if not chat_models:
                    raise RuntimeError("اتصال به Groq برقرار شد، اما هیچ مدل متنیِ قابل استفاده برای گفتگو پیدا نشد. فهرست مدل‌ها و دسترسی پروژه را بررسی کن.")
                result = ("اتصال به Groq موفق بود.\n"
                          f"مدل‌های متنی مناسب گفتگو: {len(chat_models)}\n"
                          + "\n".join(chat_models)
                          + "\n\nمدل‌های صوتی/حفاظتی از فهرست انتخاب پیش‌فرض کنار گذاشته شدند.")
                self.diagnostic_ok.emit(result)
            elif self.provider_name in {"Vaaya", "Cerebras", "NVIDIA", "Mistral", "FreeLLMPool", "Pollinations", "AI Horde"}:
                cls = {
                    "Vaaya": VaayaProvider,
                    "Cerebras": CerebrasProvider,
                    "NVIDIA": NvidiaProvider,
                    "Mistral": MistralProvider,
                    "FreeLLMPool": FreeLLMPoolProvider,
                    "Pollinations": PollinationsProvider,
                    "AI Horde": AiHordeProvider,
                }[self.provider_name]
                provider = cls(api_key=self.api_key)
                models = provider.list_models()
                chat_models = provider.chat_models_from(models)
                self.models_discovered.emit(self.provider_name, chat_models)
                if not chat_models:
                    raise RuntimeError(f"اتصال به {self.provider_name} برقرار شد، اما هیچ مدل متنیِ قابل استفاده برای گفتگو پیدا نشد.")
                result = (f"اتصال به {self.provider_name} موفق بود.\n"
                          f"مدل‌های متنی مناسب گفتگو: {len(chat_models)}\n"
                          + "\n".join(chat_models[:40])
                          + ("\n…" if len(chat_models) > 40 else ""))
                self.diagnostic_ok.emit(result)
            elif self.provider_name == "OpenRouter":
                provider = OpenRouterProvider(api_key=self.api_key)
                models = provider.list_models()
                chat_models = provider.chat_models_from(models)
                self.models_discovered.emit(self.provider_name, chat_models)
                if not chat_models:
                    raise RuntimeError("اتصال به OpenRouter برقرار شد، اما مدل متنی پیدا نشد.")
                self.diagnostic_ok.emit(
                    f"اتصال به OpenRouter موفق بود.\nمدل‌های موجود: {len(chat_models)}\n" + "\n".join(chat_models[:30])
                )
            elif self.provider_name == "Custom":
                provider = CustomOpenAIProvider(api_key=self.api_key, base_url=self.custom_base_url)
                models = provider.list_models()
                chat_models = provider.chat_models_from(models)
                self.models_discovered.emit(self.provider_name, chat_models)
                self.diagnostic_ok.emit(
                    f"اتصال به endpoint سفارشی موفق بود ({provider.base_url}).\nمدل‌ها: {len(chat_models)}\n"
                    + "\n".join(chat_models[:30])
                )
            else:
                provider = GeminiProvider(api_key=self.api_key)
                models = provider.list_models()
                chat_models = provider.chat_models_from(models)
                self.models_discovered.emit(self.provider_name, chat_models)
                models = chat_models
                model = self.model.strip()
                if model not in models:
                    model = GeminiProvider.preferred_model(models) or ""
                if not model:
                    raise RuntimeError("Gemini API در دسترس است، اما مدلی با قابلیت generateContent برای این پروژه برنگرداند.")
                response = provider.generate(ModelRequest(
                    model=model,
                    messages=[{"role": "user", "content": "Reply with exactly: OK"}],
                    temperature=0,
                ))
                self.diagnostic_ok.emit(
                    f"اتصال به Gemini موفق بود.\nمدل آزمایش‌شده: {model}\n"
                    f"مدل‌های قابل گفتگو: {len(models)}\nپاسخ آزمایشی: {response.content[:300]}"
                )
        except Exception as exc:
            self.diagnostic_failed.emit(str(exc))

    # ------------------------------------------------------------------ routing helpers
    def _make_candidate(self, name: str, model: str, api_key: str) -> Candidate:
        key = name.casefold()
        register_secret(api_key)
        if key == "ollama":
            manager = self.ollama_manager or OllamaManager()
            provider = manager.provider
            return Candidate(key, provider, model, supports_tools=lambda: manager.tool_support(model),
                             preflight=lambda: manager.preflight(model))
        if key == "groq":
            provider = GroqProvider(api_key=api_key)
        elif key == "vaaya":
            provider = VaayaProvider(api_key=api_key)
        elif key == "cerebras":
            provider = CerebrasProvider(api_key=api_key)
        elif key == "nvidia":
            provider = NvidiaProvider(api_key=api_key)
        elif key == "mistral":
            provider = MistralProvider(api_key=api_key)
        elif key == "freellmpool":
            provider = FreeLLMPoolProvider(api_key=api_key or "local")
        elif key == "pollinations":
            provider = PollinationsProvider(api_key=api_key)
        elif key in {"aihorde", "ai horde"}:
            provider = AiHordeProvider(api_key=api_key or "0000000000")
        elif key == "openrouter":
            provider = OpenRouterProvider(api_key=api_key)
        elif key == "custom":
            provider = CustomOpenAIProvider(api_key=api_key, base_url=self.custom_base_url or "http://127.0.0.1:8000/v1")
        else:
            provider = GeminiProvider(api_key=api_key)
        return Candidate(key, provider, model, supports_tools=True)

    def _build_candidates(self) -> list[Candidate]:
        candidates = [self._make_candidate(self.provider_name, self.model, self.api_key)]
        for name, model, key in self.fallbacks:
            if name.casefold() == "ollama":
                manager = self.ollama_manager or OllamaManager()
                status = manager.status()
                if not status.running and not status.installed:
                    continue  # not installed: nothing to fail over to
            candidates.append(self._make_candidate(name, model, key))
        expanded: list[Candidate] = []
        for candidate in candidates:
            expanded.append(candidate)
            for label, key in self.accounts.get(candidate.key, []):
                extra = self._make_candidate(display_name(candidate.key), candidate.model, key)
                extra.account = label
                expanded.append(extra)
        return expanded

    def _publish_event(self, name: str, payload: dict) -> None:
        if self.services is None:
            return
        try:
            self.services.events.publish(AppEvent(name, task_id=self.task_id,
                                                  conversation_id=self.conversation_id, payload=payload))
        except Exception:
            pass  # auditing must never break a request

    def _on_route(self, event) -> None:
        text = redact(event.describe())
        self.route_event.emit(event.type, event.to_key or "", text)
        self._publish_event(f"route.{event.type}", {
            "from": event.from_key, "to": event.to_key, "kind": event.failure_kind,
            "reason": redact(event.reason), "cooldown_seconds": event.cooldown_seconds})

    def _state_text(self, kind: str, detail: str) -> None:
        self.agent_state.emit({
            "thinking": "در حال دریافت پاسخ از مدل", "tool": f"در حال اجرای ابزار: {detail}",
            "approval": f"در انتظار تأیید شما: {detail}", "idle": "بیکار",
        }.get(kind, kind))

    def _checkpoint(self, payload: dict) -> None:
        """Persist on the worker thread so the state is on disk before the next tool starts."""
        if self.services is None:
            self.checkpoint_saved.emit(self.task_id, payload)
            return
        try:
            self.services.tasks.checkpoint(self.task_id, payload)
        except Exception as exc:
            self.activity.emit(f"ذخیرهٔ نقطهٔ بازیابی ناموفق بود: {redact(str(exc))}")

    @Slot()
    def run(self) -> None:
        recorder = RequestRecorder().bind(task_id=self.task_id, conversation_id=self.conversation_id,
                                          provider=self.provider_name.casefold(), model=self.model)
        outcome, error, content = "failed", "", ""
        candidates: list[Candidate] = []
        try:
            candidates = self._build_candidates()
            if self.routing.smart_triage and len(candidates) > 1:
                user_text = next((str(m.get("content", "")) for m in reversed(self.messages) if m.get("role") == "user" and not m.get("_internal")), "")
                triage = LocalTriageRouter(self.ollama_manager)
                decision = triage.classify(user_text, is_self_dev=(self.finish_gate is not None))
                candidates = triage.reorder_candidates(candidates, decision.tier)
                chosen = candidates[0]
                note = f"{decision.describe()} → {display_name(chosen.key)}"
                self.activity.emit(note)
                self.route_event.emit("triage", chosen.key, note)
            router = ProviderRouter(candidates, state=self.router_state,
                                    auto_failover=self.routing.auto_failover, on_event=self._on_route)
            if self.agent_engine is None:
                primary = candidates[0]
                if hasattr(primary.provider, "generate_stream") and not self.routing.auto_failover:
                    resp = primary.provider.generate_stream(
                        ModelRequest(model=primary.model, messages=self.messages, temperature=0.2),
                        on_chunk=self.stream_chunk.emit,
                    )
                    content = resp.content
                else:
                    routed = router.generate(self.messages, [], 0.2, cancelled=self.cancel_event)
                    recorder.record_routed(routed)
                    content = routed.response.content
            else:
                if self.services is not None and hasattr(self.services, "shell_tool"):
                    self.services.shell_tool.set_runtime_hooks(
                        on_output=self.command_output.emit, cancel_event=self.cancel_event,
                    )
                planner_router = None
                if self.planner_spec is not None:
                    p_name, p_model, p_key = self.planner_spec
                    planner_router = ProviderRouter(
                        [self._make_candidate(p_name, p_model, p_key)],
                        state=self.router_state, auto_failover=False, on_event=self._on_route,
                    )

                def request_approval(approval):
                    gate = {"event": Event(), "approved": False, "scope": ApprovalScope.ONCE, "approval": approval}
                    self.approval_requested.emit(gate)
                    if not gate["event"].wait(300):
                        return False, ApprovalScope.ONCE
                    return bool(gate["approved"]), gate.get("scope", ApprovalScope.ONCE)

                result = self.agent_engine.run(
                    None, self.model, self.messages,
                    approval_handler=request_approval, cancelled=self.cancel_event,
                    checkpoint_handler=self._checkpoint if self.task_id else None,
                    router=router, planner_router=planner_router,
                    worker_router=(
                        (lambda: ProviderRouter(candidates, state=self.router_state,
                                                auto_failover=self.routing.auto_failover))
                        if self.parallel and self.finish_gate is None else None
                    ),
                    recorder=recorder, state_handler=self._state_text,
                    on_text_chunk=self.stream_chunk.emit,
                    action_handler=self.action_event.emit,
                    finish_gate=self.finish_gate, budget=self.budget,
                    include_tools=self.include_tools,
                    exclude_tools=self.exclude_tools,
                )
                for step in result.steps:
                    if step.kind != "route":  # route events were already reported live
                        self.activity.emit(f"{step.kind}: {step.tool_name or ''} {step.detail[:350]}")
                content = result.content
            outcome = "cancelled" if self.cancel_event.is_set() else "completed"
        except Exception as exc:
            error = redact(str(exc))
        finally:
            record = recorder.finish(outcome, error)
            self._persist(record, candidates)
            self.agent_state.emit("بیکار")
        if error:
            self.failed.emit(error)
        else:
            self.finished.emit(content)

    def _persist(self, record, candidates: list[Candidate]) -> None:
        data = record.to_dict()
        try:
            if self.services is not None:
                self.services.store.add_request_metrics(data)
            self._publish_event("request.completed", {
                "request_id": record.request_id, "provider": record.provider, "model": record.model,
                "status": record.status, "total_ms": round(record.total_ms), "tokens_in": record.tokens_in,
                "tokens_out": record.tokens_out, "failovers": record.failover_count})
            if self.usage is not None:
                self.usage.add_request(record)
                for cand in candidates:
                    self.usage.set_rate_limit(cand.key, getattr(cand.provider, "last_rate_limit", None))
        except Exception:
            pass
        self.request_finished.emit(data)


class MonitorBridge(QObject):
    """Moves snapshots from the monitor threads onto the Qt thread (queued connection)."""

    snapshot = Signal(object)


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"Desk Pilot {__version__}")
        self.resize(1100, 760)
        self._thread: QThread | None = None
        self._worker: AgentWorker | None = None
        self._conversation_id: str | None = None
        self._task_id: str | None = None
        self._history: list[dict[str, str]] = []
        self._workspace = Path.home() / "MyAIWorkspace"
        self._workspace.mkdir(parents=True, exist_ok=True)
        self._services = build_services(self._workspace)
        self._settings = QSettings("MyAIAgent", "Desktop")
        self._credentials = CredentialStore()
        self._model_cache: dict[str, list[str]] = {
            "Groq": [GroqProvider.DEFAULT_MODEL],
            "Gemini": [GeminiProvider.DEFAULT_MODEL],
            "Cerebras": [CerebrasProvider.DEFAULT_MODEL],
            "NVIDIA": [NvidiaProvider.DEFAULT_MODEL],
            "Mistral": [MistralProvider.DEFAULT_MODEL],
            "Vaaya": [VaayaProvider.DEFAULT_MODEL],
            "OpenRouter": [OpenRouterProvider.DEFAULT_MODEL],
            "FreeLLMPool": list(FreeLLMPoolProvider.CHAT_MODEL_PREFERENCES),
            "Pollinations": list(PollinationsProvider.CHAT_MODEL_PREFERENCES),
            "AI Horde": list(AiHordeProvider.CHAT_MODEL_PREFERENCES),
            "Custom": [CustomOpenAIProvider.DEFAULT_MODEL],
            "Ollama": [OllamaProvider.DEFAULT_MODEL],
        }
        raw_routing = self._settings.value("routing/config", "", type=str)
        self._routing = RoutingConfig.from_json(raw_routing)
        if not raw_routing:
            self._routing.smart_triage = True
        self._monitor_config = MonitorConfig.from_json(self._settings.value("monitor/config", "", type=str))
        self._router_state = RouterState()
        self._usage = UsageTracker()
        self._ollama = OllamaManager()
        self._last_snapshot: MonitorSnapshot | None = None
        self._agent_state = "بیکار"
        self._active_provider = ""
        self._dev_build_id: str | None = None
        self._last_run_failed = False
        self._last_checkpoint_id: str | None = None
        self._last_user_prompt: str = ""
        self._last_assistant_reply: str = ""
        self._action_step_count: int = 0
        self._mini_mode = False
        self._saved_geometry = None
        self._tray_icon: QSystemTrayIcon | None = None
        self._monitor_bridge = MonitorBridge()
        self._monitor_bridge.snapshot.connect(self._on_monitor_snapshot)
        self._monitor = MonitorService(self._monitor_config, self._monitor_bridge.snapshot.emit,
                                       ollama=self._ollama)
        self._build_ui()
        self._apply_style()
        self._setup_shortcuts()
        self._setup_tray()
        self._restore_preferences()
        self._load_saved_key()
        self._refresh_conversations()
        self._restore_recent_activity()
        self._refresh_resumable_tasks()
        self._refresh_folders_table()
        self._refresh_memory_and_skills()
        self._set_status("آماده به کار")
        self._init_monitoring_ui()
        self._refresh_upgrades()
        self._automation_timer = QTimer(self)
        self._automation_timer.timeout.connect(self._check_due_automations)
        self._automation_timer.start(60_000)
        QTimer.singleShot(10_000, self._confirm_started_ok)

    def _build_ui(self) -> None:
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.setMinimumSize(900, 640)
        central = QWidget()
        shell = QHBoxLayout(central)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)
        root = QVBoxLayout()
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)

        # Header: product identity and a compact, always-visible status indicator.
        self.status_label = QLabel("● آماده به کار")
        self.status_label.setObjectName("status")
        self.status_label.setWordWrap(True)

        # Provider settings are grouped and aligned in a grid instead of one crowded row.
        settings_box = QGroupBox("اتصال و مدل هوش مصنوعی")
        settings_box.setObjectName("settingsGroup")
        settings = QGridLayout(settings_box)
        settings.setContentsMargins(14, 18, 14, 12)
        settings.setHorizontalSpacing(10)
        settings.setVerticalSpacing(8)

        self.provider_combo = QComboBox()
        self.provider_combo.addItems([
            "Groq", "Gemini", "Cerebras", "NVIDIA", "Mistral", "Vaaya",
            "OpenRouter", "FreeLLMPool", "Pollinations", "AI Horde", "Custom", "Ollama",
        ])
        self.provider_combo.currentTextChanged.connect(self._provider_changed)
        self.model_edit = QComboBox()
        self.model_edit.setEditable(True)
        self.model_edit.setMinimumWidth(220)
        self.model_edit.setMinimumContentsLength(18)
        self.model_edit.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.model_edit.addItems(self._model_cache["Groq"])
        self.model_edit.setCurrentText(GroqProvider.DEFAULT_MODEL)
        self.model_edit.setToolTip("فهرست مدل‌ها مخصوص ارائه‌دهنده انتخاب‌شده است؛ با بررسی اتصال تازه‌سازی می‌شود.")
        self.model_edit.currentTextChanged.connect(self._save_current_model_preference)
        self.api_key_edit = QLineEdit()
        self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_edit.setPlaceholderText("کلید API؛ به‌صورت امن در Windows Credential Manager ذخیره می‌شود")
        self.api_key_edit.setMinimumWidth(240)

        settings.addWidget(QLabel("سرویس‌دهنده"), 0, 0)
        settings.addWidget(QLabel("مدل"), 0, 1)
        settings.addWidget(QLabel("کلید API"), 0, 2)
        settings.addWidget(self.provider_combo, 1, 0)
        settings.addWidget(self.model_edit, 1, 1)
        settings.addWidget(self.api_key_edit, 1, 2)
        settings.setColumnStretch(0, 1)
        settings.setColumnStretch(1, 2)
        settings.setColumnStretch(2, 4)

        settings_actions = QHBoxLayout()
        self.save_key_button = QPushButton("ذخیره کلید")
        self.save_key_button.clicked.connect(self._save_key)
        self.import_key_button = QPushButton("واردکردن کلید قبلی (.env)")
        self.import_key_button.clicked.connect(self._import_legacy_keys)
        self.check_button = QPushButton("بررسی اتصال و تازه‌سازی مدل‌ها")
        self.check_button.setObjectName("secondaryAction")
        self.check_button.setToolTip("اتصال را بررسی می‌کند و فهرست مدل‌های قابل استفاده را دریافت می‌کند.")
        self.check_button.clicked.connect(self._check_connection)
        for button in (self.save_key_button, self.import_key_button):
            settings_actions.addWidget(button)
        settings_actions.addStretch(1)
        settings_actions.addWidget(self.check_button)
        settings.addLayout(settings_actions, 2, 0, 1, 3)

        # Custom OpenAI-compatible endpoint URL (used when provider == Custom)
        custom_row = QHBoxLayout()
        custom_row.addWidget(QLabel("آدرس Endpoint سفارشی (برای Custom):"))
        self.custom_url_edit = QLineEdit()
        self.custom_url_edit.setPlaceholderText("مثلاً: http://127.0.0.1:8000/v1 یا http://127.0.0.1:4010/v1 (پروکسی محلی) یا https://api.example.com/v1")
        self.custom_url_edit.textChanged.connect(lambda txt: self._settings.setValue("provider/custom_url", txt.strip()))
        custom_row.addWidget(self.custom_url_edit, 1)
        settings.addLayout(custom_row, 3, 0, 1, 3)
        # Provider, model and credential controls are placed in a dedicated Settings tab below.

        # Workspace tools live in their own compact toolbar.
        tools_box = QGroupBox("ابزارهای سریع Workspace")
        tools_box.setObjectName("toolsGroup")
        tools_bar = QHBoxLayout(tools_box)
        tools_bar.setContentsMargins(12, 14, 12, 10)
        self.list_files_button = QPushButton("فهرست فایل‌ها")
        self.list_files_button.clicked.connect(self._tool_list_files)
        self.read_file_button = QPushButton("خواندن فایل")
        self.read_file_button.clicked.connect(self._tool_read_file)
        self.search_files_button = QPushButton("جست‌وجو در فایل‌ها")
        self.search_files_button.clicked.connect(self._tool_search_files)
        self.write_file_button = QPushButton("ایجاد / ویرایش فایل")
        self.write_file_button.clicked.connect(self._tool_write_file)
        for button in (self.list_files_button, self.read_file_button, self.search_files_button, self.write_file_button):
            button.setMinimumHeight(36)
            tools_bar.addWidget(button)
        tools_bar.addStretch(1)
        # Main work area: chat and activity are separate tabs to keep the conversation uncluttered.
        self.main_tabs = QTabWidget()
        self.main_tabs.setObjectName("mainTabs")
        chat_page = QWidget()
        page_row = QHBoxLayout(chat_page)
        page_row.setContentsMargins(4, 8, 4, 4)
        page_row.setSpacing(10)

        # Pane 1 (Sidebar): brand identity, saved conversations, primary navigation, and quick actions
        self.conversation_sidebar = QFrame()
        self.conversation_sidebar.setObjectName("sidebar")
        self.conversation_sidebar.setFixedWidth(256)
        sb_layout = QVBoxLayout(self.conversation_sidebar)
        sb_layout.setContentsMargins(10, 10, 10, 10)
        sb_layout.setSpacing(5)
        sb_title = QLabel("✦ Desk Pilot")
        sb_title.setObjectName("appTitle")
        sb_title.setToolTip(f"نسخه {__version__}")
        sb_layout.addWidget(sb_title)
        sb_sub = QLabel(f"دستیار هوشمند دسکتاپ و وب · v{__version__}")
        sb_sub.setObjectName("appSubtitle")
        sb_layout.addWidget(sb_sub)
        sb_new_btn = QPushButton("＋  گفتگوی جدید")
        sb_new_btn.setObjectName("newChat")
        sb_new_btn.clicked.connect(self._new_conversation)
        sb_layout.addWidget(sb_new_btn)
        self.history_search_edit = QLineEdit()
        self.history_search_edit.setPlaceholderText("🔍 جست‌وجو در گفتگوها…")
        self.history_search_edit.textChanged.connect(self._filter_conversation_sidebar)
        sb_layout.addWidget(self.history_search_edit)
        hist_sec = QLabel("گفتگوهای اخیر")
        hist_sec.setObjectName("sidebarSection")
        sb_layout.addWidget(hist_sec)
        self.conversation_list = QListWidget()
        self.conversation_list.itemClicked.connect(self._on_sidebar_conversation_clicked)
        sb_layout.addWidget(self.conversation_list, 1)
        nav_sec = QLabel("بخش‌های برنامه")
        nav_sec.setObjectName("sidebarSection")
        sb_layout.addWidget(nav_sec)
        self.nav_buttons = []
        nav_items = (
            "💬  گفتگو",
            "⚙  تنظیمات",
            "🚀  توسعهٔ Agent",
            "📁  فایل‌ها و Workspace",
            "📊  فعالیت‌ها و وظایف",
        )
        for index, text in enumerate(nav_items):
            nav = QPushButton(text)
            nav.setObjectName("nav")
            nav.setCheckable(True)
            nav.setChecked(index == 0)
            nav.clicked.connect(lambda _=False, i=index: self._show_page(i))
            sb_layout.addWidget(nav)
            self.nav_buttons.append(nav)
        quick_sec = QLabel("دسترسی سریع")
        quick_sec.setObjectName("sidebarSection")
        sb_layout.addWidget(quick_sec)
        grant = QPushButton("📂  افزودن پوشهٔ مجاز")
        grant.setObjectName("nav")
        grant.setToolTip("Agent می‌تواند فایل‌های این پوشه را پیدا کند و بخواند (فقط‌خواندنی)")
        grant.clicked.connect(lambda: self._add_allowed_folder(FolderAccessMode.READ_ONLY))
        sb_layout.addWidget(grant)
        open_log = QPushButton("📋  باز کردن پوشهٔ لاگ")
        open_log.setObjectName("nav")
        open_log.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(configure_logging().parent))))
        sb_layout.addWidget(open_log)
        sb_layout.addWidget(self.status_label)

        # Pane 2 (Center): main chat column
        chat_column = QWidget()
        chat_layout = QVBoxLayout(chat_column)
        chat_layout.setContentsMargins(0, 0, 0, 0)
        chat_layout.setSpacing(8)
        chat_column.setMaximumWidth(820)
        page_row.addStretch(1)
        page_row.addWidget(chat_column, 100)
        page_row.addStretch(1)

        self.model_bar = ModelStatusBar()
        self.model_bar.toggle_requested.connect(self._toggle_monitor_panel)
        self.model_bar.provider_selected.connect(self.provider_combo.setCurrentText)
        self.model_bar.model_selected.connect(self.model_edit.setCurrentText)
        bar_row = QHBoxLayout()
        bar_row.setSpacing(6)
        bar_row.addWidget(self.model_bar, 1)
        self.browser_toggle_button = QPushButton("🌐 مرورگر")
        self.browser_toggle_button.setObjectName("monitorToggle")
        self.browser_toggle_button.setCheckable(True)
        self.browser_toggle_button.setToolTip("نمایش / پنهان‌کردن پنل مرورگر وب داخلی")
        self.browser_toggle_button.clicked.connect(self._toggle_browser_panel)
        bar_row.addWidget(self.browser_toggle_button)
        self.actions_toggle_button = QPushButton("⚡ اقدامات")
        self.actions_toggle_button.setObjectName("monitorToggle")
        self.actions_toggle_button.setCheckable(True)
        self.actions_toggle_button.setToolTip("نمایش / پنهان‌کردن پنل اقدامات و تغییرات")
        self.actions_toggle_button.clicked.connect(self._toggle_actions_panel)
        bar_row.addWidget(self.actions_toggle_button)
        self.palette_button = QPushButton("⌘")
        self.palette_button.setToolTip("باز کردن Command Palette (Ctrl+K)")
        self.palette_button.clicked.connect(self._open_command_palette)
        bar_row.addWidget(self.palette_button)
        self.mini_mode_button = QPushButton("🗗")
        self.mini_mode_button.setCheckable(True)
        self.mini_mode_button.setToolTip("تغییر به حالت کوچک شناور (همیشه روی پنجره‌ها)")
        self.mini_mode_button.clicked.connect(self._toggle_mini_mode)
        bar_row.addWidget(self.mini_mode_button)
        chat_layout.addLayout(bar_row)

        self.browser_panel = BrowserPanel()
        self.browser_panel.setVisible(False)
        self.browser_panel.visibility_changed.connect(self._on_browser_panel_visibility)
        self._attach_ui_bridges()
        page_row.addWidget(self.browser_panel, 90)

        # Pane 3 (Right): live Actions & Changes panel + Monitor sidebar
        self.actions_panel = ActionsPanel()
        self.actions_panel.rollback_all_requested.connect(self._rollback_all_checkpoint)
        self.actions_panel.file_revert_requested.connect(self._revert_single_file)
        self.actions_panel.memory_refresh_requested.connect(self._refresh_memory_and_skills)
        self.actions_panel.memory_delete_requested.connect(self._delete_memory_item)
        self.actions_panel.skill_delete_requested.connect(self._delete_skill_item)
        self.actions_panel.setVisible(False)
        page_row.addWidget(self.actions_panel)

        self.monitor_panel = MonitorPanel()
        self.monitor_panel.refresh_button.clicked.connect(self._monitor.refresh_now)
        self.monitor_panel.history_button.clicked.connect(self._show_request_history)
        self.monitor_panel.setVisible(False)
        page_row.addWidget(self.monitor_panel)       # vertical sidebar beside the conversation

        history_box = QHBoxLayout()
        history_label = QLabel("گفتگوهای ذخیره‌شده")
        history_label.setObjectName("sectionLabel")
        history_box.addWidget(history_label)
        self.conversation_combo = QComboBox()
        self.conversation_combo.setMinimumWidth(260)
        self.conversation_combo.currentIndexChanged.connect(self._on_conversation_selected)
        history_box.addWidget(self.conversation_combo, 1)
        self.refresh_history_button = QPushButton("به‌روزرسانی")
        self.refresh_history_button.clicked.connect(self._refresh_conversations)
        history_box.addWidget(self.refresh_history_button)
        history_holder = QWidget(chat_column)
        history_holder.setLayout(history_box)
        history_holder.hide()

        self.chat_view = QTextBrowser()
        self.chat_view.setOpenExternalLinks(True)
        self.chat_view.setReadOnly(True)
        self.chat_view.setPlaceholderText("گفتگو با Agent اینجا نمایش داده می‌شود. برای شروع، درخواستت را در کادر پایین بنویس…")
        self.chat_view.setObjectName("chatView")
        self.chat_view.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        rtl_option = QTextOption()
        rtl_option.setTextDirection(Qt.LayoutDirection.RightToLeft)
        rtl_option.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.chat_view.document().setDefaultTextOption(rtl_option)
        self.chat_view.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        chat_layout.addWidget(self.chat_view, 1)
        self.stream_preview = QLabel("")
        self.stream_preview.setWordWrap(True)
        self.stream_preview.setVisible(False)
        self.stream_preview.setObjectName("streamPreview")
        chat_layout.addWidget(self.stream_preview)
        self.main_tabs.addTab(chat_page, "گفتگو")
        self.main_tabs.tabBar().hide()
        self.main_tabs.currentChanged.connect(self._sync_nav)

        settings_scroll = QScrollArea()
        settings_scroll.setObjectName("monitorScroll")
        settings_scroll.setWidgetResizable(True)
        settings_scroll.setFrameShape(QFrame.Shape.NoFrame)
        settings_page = QWidget()
        settings_page.setObjectName("monitorContent")
        settings_layout = QVBoxLayout(settings_page)
        settings_layout.setContentsMargins(16, 14, 16, 16)
        settings_layout.setSpacing(14)
        settings_intro = QLabel("اتصال، مدل و کلیدهای دسترسی را از این بخش مدیریت کن. این تنظیمات هنگام گفتگو از فضای اصلی پنهان می‌مانند.")
        settings_intro.setObjectName("subtitle")
        settings_intro.setWordWrap(True)
        settings_layout.addWidget(settings_intro)
        settings_layout.addWidget(settings_box)
        self.routing_settings = RoutingSettingsWidget()
        self.routing_settings.load(self._routing, self._monitor_config)
        self.routing_settings.changed.connect(self._on_routing_settings_changed)
        settings_layout.addWidget(self.routing_settings)
        self.accounts_settings = AccountsWidget(self._credentials)
        settings_layout.addWidget(self.accounts_settings)
        self.parallel_check = QCheckBox("Workerهای موازی برای بررسی فایل‌ها (فقط‌خواندنی؛ توکن بیشتری مصرف می‌کند)")
        self.parallel_check.setChecked(bool(self._settings.value("parallel/enabled", False, type=bool)))
        self.parallel_check.toggled.connect(lambda v: self._settings.setValue("parallel/enabled", v))
        settings_layout.addWidget(self.parallel_check)

        # Autonomy, budget, and separate planner model settings
        autonomy_box = QGroupBox("خودمختاری، بودجهٔ اجرا و مدل برنامه‌ریزی")
        autonomy_grid = QGridLayout(autonomy_box)
        autonomy_grid.setContentsMargins(14, 20, 14, 14)
        autonomy_grid.setHorizontalSpacing(10)
        autonomy_grid.setVerticalSpacing(10)
        autonomy_grid.addWidget(QLabel("سطح خودمختاری:"), 0, 0)
        self.autonomy_combo = QComboBox()
        self.autonomy_combo.setMinimumHeight(36)
        self.autonomy_combo.addItem("بپرس برای همه‌چیز (پیش‌فرض امن)", AutonomyLevel.ASK_ALL.value)
        self.autonomy_combo.addItem("ویرایش در پوشه‌های مجاز خودکار + اجرای دستور با تأیید", AutonomyLevel.AUTO_EDIT.value)
        self.autonomy_combo.addItem("خودکار فقط در Sandbox (.agent_sandbox)", AutonomyLevel.SANDBOX_AUTO.value)
        self.autonomy_combo.currentIndexChanged.connect(self._on_autonomy_changed)
        autonomy_grid.addWidget(self.autonomy_combo, 0, 1, 1, 3)

        autonomy_grid.addWidget(QLabel("سقف مراحل هر کار:"), 1, 0)
        self.max_steps_spin = QSpinBox()
        self.max_steps_spin.setMinimumHeight(34)
        self.max_steps_spin.setRange(1, 50)
        self.max_steps_spin.setValue(16)
        self.max_steps_spin.valueChanged.connect(lambda v: self._settings.setValue("budget/max_steps", v))
        autonomy_grid.addWidget(self.max_steps_spin, 1, 1)

        autonomy_grid.addWidget(QLabel("سقف زمان هر کار (ثانیه):"), 1, 2)
        self.max_seconds_spin = QSpinBox()
        self.max_seconds_spin.setMinimumHeight(34)
        self.max_seconds_spin.setRange(30, 900)
        self.max_seconds_spin.setValue(300)
        self.max_seconds_spin.valueChanged.connect(lambda v: self._settings.setValue("budget/max_seconds", v))
        autonomy_grid.addWidget(self.max_seconds_spin, 1, 3)

        self.planner_enable_check = QCheckBox("مدل جداگانه برای مرحلهٔ برنامه‌ریزی:")
        self.planner_enable_check.toggled.connect(lambda v: self._settings.setValue("planner/enabled", v))
        autonomy_grid.addWidget(self.planner_enable_check, 2, 0, 1, 2)
        self.planner_provider_combo = QComboBox()
        self.planner_provider_combo.setMinimumHeight(34)
        self.planner_provider_combo.addItems([
            "Groq", "Gemini", "Cerebras", "NVIDIA", "Mistral", "Vaaya",
            "OpenRouter", "FreeLLMPool", "Pollinations", "AI Horde", "Custom", "Ollama",
        ])
        self.planner_provider_combo.currentTextChanged.connect(lambda t: self._settings.setValue("planner/provider", t))
        autonomy_grid.addWidget(self.planner_provider_combo, 2, 2)
        self.planner_model_edit = QLineEdit()
        self.planner_model_edit.setMinimumHeight(34)
        self.planner_model_edit.setPlaceholderText("نام مدل برنامه‌ریزی")
        self.planner_model_edit.textChanged.connect(lambda t: self._settings.setValue("planner/model", t.strip()))
        autonomy_grid.addWidget(self.planner_model_edit, 2, 3)
        settings_layout.addWidget(autonomy_box)

        settings_layout.addStretch(1)
        settings_scroll.setWidget(settings_page)
        self.main_tabs.addTab(settings_scroll, "تنظیمات")

        self.upgrade_panel = UpgradePanel()
        self.upgrade_panel.development_requested.connect(self._request_self_development)
        self.upgrade_panel.apply_requested.connect(self._review_and_apply_upgrade)
        self.upgrade_panel.rollback_requested.connect(self._rollback_last_update)
        self.upgrade_panel.refresh_button.clicked.connect(self._refresh_upgrades)
        self.main_tabs.addTab(self.upgrade_panel, "توسعهٔ Agent")

        workspace_page = QWidget()
        workspace_layout = QVBoxLayout(workspace_page)
        workspace_layout.setContentsMargins(12, 14, 12, 12)
        workspace_hint = QLabel("ابزارهای مدیریت فایل فقط روی Workspace انتخاب‌شده عمل می‌کنند.")
        workspace_hint.setObjectName("subtitle")
        workspace_layout.addWidget(workspace_hint)
        workspace_header = QHBoxLayout()
        workspace_header.addWidget(QLabel("مسیر Workspace فعال:"))
        self.workspace_tab_path = QLabel(str(self._workspace))
        self.workspace_tab_path.setObjectName("footer")
        self.workspace_tab_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        workspace_header.addWidget(self.workspace_tab_path, 1)
        self.workspace_tab_button = QPushButton("انتخاب پوشه")
        self.workspace_tab_button.clicked.connect(self._choose_workspace)
        workspace_header.addWidget(self.workspace_tab_button)
        workspace_layout.addLayout(workspace_header)
        workspace_layout.addWidget(tools_box)

        # Multi-folder access control manager
        folders_box = QGroupBox("پوشه‌های مجاز دسترسی (فقط‌خواندن / خواندن و نوشتن)")
        folders_layout = QVBoxLayout(folders_box)
        self.folders_table = QTableWidget(0, 3)
        self.folders_table.setHorizontalHeaderLabels(("مسیر پوشه", "سطح دسترسی", "برچسب"))
        self.folders_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.folders_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.folders_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.folders_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.folders_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.folders_table.verticalHeader().setVisible(False)
        folders_layout.addWidget(self.folders_table)
        folder_btns = QHBoxLayout()
        self.add_ro_folder_btn = QPushButton("+ افزودن پوشه (فقط‌خواندن)")
        self.add_ro_folder_btn.clicked.connect(lambda: self._add_allowed_folder(FolderAccessMode.READ_ONLY))
        self.add_rw_folder_btn = QPushButton("+ افزودن پوشه (خواندن/نوشتن)")
        self.add_rw_folder_btn.clicked.connect(lambda: self._add_allowed_folder(FolderAccessMode.READ_WRITE))
        self.remove_folder_btn = QPushButton("حذف پوشهٔ انتخاب‌شده")
        self.remove_folder_btn.clicked.connect(self._remove_selected_folder)
        folder_btns.addWidget(self.add_ro_folder_btn)
        folder_btns.addWidget(self.add_rw_folder_btn)
        folder_btns.addWidget(self.remove_folder_btn)
        folder_btns.addStretch(1)
        folders_layout.addLayout(folder_btns)
        workspace_layout.addWidget(folders_box, 1)
        self.main_tabs.addTab(workspace_page, "فایل‌ها و Workspace")

        activity_page = QWidget()
        activity_layout = QVBoxLayout(activity_page)
        activity_layout.setContentsMargins(8, 10, 8, 8)
        activity_hint = QLabel("رویدادها، فراخوانی ابزارها و وضعیت وظایف اخیر")
        activity_hint.setObjectName("subtitle")
        activity_layout.addWidget(activity_hint)
        resume_bar = QHBoxLayout()
        self.resume_task_combo = QComboBox()
        self.resume_task_combo.setMinimumWidth(260)
        self.resume_task_combo.setPlaceholderText("وظیفهٔ قابل ادامه")
        resume_bar.addWidget(self.resume_task_combo, 1)
        self.resume_task_button = QPushButton("ادامه از آخرین نقطهٔ ذخیره‌شده")
        self.resume_task_button.clicked.connect(self._resume_selected_task)
        resume_bar.addWidget(self.resume_task_button)
        self.refresh_tasks_button = QPushButton("به‌روزرسانی")
        self.refresh_tasks_button.clicked.connect(self._refresh_resumable_tasks)
        resume_bar.addWidget(self.refresh_tasks_button)
        activity_layout.addLayout(resume_bar)
        self.activity_view = QPlainTextEdit()
        self.activity_view.setReadOnly(True)
        self.activity_view.setPlaceholderText("هنوز فعالیتی ثبت نشده است.")
        self.activity_view.setObjectName("activityView")
        activity_layout.addWidget(self.activity_view, 1)
        audit_bar = QHBoxLayout()
        self.audit_filter_edit = QLineEdit()
        self.audit_filter_edit.setPlaceholderText("فیلتر نام رویداد؛ مثلاً tool یا task")
        audit_bar.addWidget(self.audit_filter_edit, 1)
        self.audit_refresh_button = QPushButton("بارگذاری گزارش ممیزی")
        self.audit_refresh_button.clicked.connect(self._refresh_audit_log)
        audit_bar.addWidget(self.audit_refresh_button)
        activity_layout.addLayout(audit_bar)
        self.audit_view = QPlainTextEdit()
        self.audit_view.setReadOnly(True)
        self.audit_view.setPlaceholderText("گزارش رویدادهای ذخیره‌شده در SQLite")
        self.audit_view.setMaximumBlockCount(1000)
        self.audit_view.setMaximumHeight(210)
        activity_layout.addWidget(self.audit_view)
        self.main_tabs.addTab(activity_page, "فعالیت‌ها و وظایف")
        root.addWidget(self.main_tabs, 1)

        composer_box = QFrame()
        composer_box.setObjectName("composer")
        composer_layout = QVBoxLayout(composer_box)
        composer_layout.setContentsMargins(10, 8, 10, 8)
        self.prompt_edit = DropPlainTextEdit()
        self.prompt_edit.files_dropped.connect(self._on_files_dropped)
        self.prompt_edit.send_requested.connect(self._on_enter_send)
        self.prompt_edit.setMinimumHeight(58)
        self.prompt_edit.setMaximumHeight(118)
        self.prompt_edit.setPlaceholderText("پیامت را بنویس یا فایل را اینجا رها کن…  (Enter برای ارسال · Shift+Enter خط جدید · Ctrl+K فرمان‌ها)")
        self.prompt_edit.setObjectName("promptEdit")
        composer_layout.addWidget(self.prompt_edit)

        actions = QHBoxLayout()
        attach = QPushButton("＋")
        attach.setObjectName("round")
        attach.setToolTip("افزودن فایل")
        attach.clicked.connect(self._pick_attachments)
        actions.addWidget(attach)
        self.clear_button = QPushButton("گفتگوی جدید")
        self.clear_button.clicked.connect(self._new_conversation)
        self.clear_button.setObjectName("newConversationButton")
        self.clear_button.setParent(composer_box)
        self.clear_button.hide()
        self.dev_mode_button = QPushButton("توسعهٔ خود")
        self.dev_mode_button.setObjectName("devModeButton")
        self.dev_mode_button.setCheckable(True)
        self.dev_mode_button.setToolTip("درخواست بعدی دربارهٔ تغییر خود برنامه است: Agent روی یک نسخهٔ آزمایشی کار می‌کند، "
                                        "نتیجه را تست می‌کند و تو تغییرات را مرور و اعمال می‌کنی.")
        actions.addWidget(self.dev_mode_button)
        self.desktop_mode_button = QPushButton("کنترل دسکتاپ: خاموش")
        self.desktop_mode_button.setCheckable(True)
        self.desktop_mode_button.setToolTip("به‌صورت پیش‌فرض خاموش است. فقط وقتی روشن شود Agent اجازهٔ کار با پنجره‌ها، اسکرین‌شات، کلیپ‌بورد و کلیک/تایپ دارد.")
        self.desktop_mode_button.clicked.connect(self._toggle_desktop_control)
        actions.addWidget(self.desktop_mode_button)
        self.copy_last_button = QPushButton("📋 کپی پاسخ")
        self.copy_last_button.clicked.connect(self._copy_last_reply)
        self.copy_last_button.setParent(composer_box)
        self.copy_last_button.hide()
        self.edit_last_button = QPushButton("✎ ویرایش پیام قبل")
        self.edit_last_button.clicked.connect(self._edit_last_prompt)
        self.edit_last_button.setParent(composer_box)
        self.edit_last_button.hide()
        more = QPushButton("⋯")
        more.setObjectName("round")
        more.setToolTip("کارهای بیشتر")
        menu = QMenu(more)
        for button in (self.copy_last_button, self.edit_last_button):
            menu.addAction(button.text(), button.click)
        more.setMenu(menu)
        actions.addWidget(more)
        self.quick_model = QComboBox()
        self.quick_model.setObjectName("quick")
        self.quick_model.setModel(self.model_edit.model())
        self.quick_model.setCurrentText(self.model_edit.currentText())
        self.quick_model.setMaximumWidth(230)
        self.quick_model.textActivated.connect(self.model_edit.setCurrentText)
        self.model_edit.currentTextChanged.connect(self.quick_model.setCurrentText)
        self.quick_provider = QComboBox()
        self.quick_provider.setObjectName("quick")
        self.quick_provider.setModel(self.provider_combo.model())
        self.quick_provider.textActivated.connect(self.provider_combo.setCurrentText)
        self.provider_combo.currentTextChanged.connect(self.quick_provider.setCurrentText)
        self.quick_provider.hide()
        self.quick_model.hide()
        composer_hint = QLabel("Enter ارسال · Shift+Enter خط جدید")
        composer_hint.setObjectName("composerHint")
        actions.addStretch(1)
        actions.addWidget(composer_hint)
        self.emergency_stop_button = QPushButton("⛔  توقف اضطراری")
        self.emergency_stop_button.setObjectName("stopButton")
        self.emergency_stop_button.setToolTip("توقف فوری همه‌چیز و خاموش‌کردن کنترل دسکتاپ (Ctrl+Shift+Esc)")
        self.emergency_stop_button.clicked.connect(self._emergency_stop)
        sb_layout.addWidget(self.emergency_stop_button)
        self.stop_button = QPushButton("■")
        self.stop_button.setObjectName("stopButton")
        self.stop_button.clicked.connect(self._stop_agent)
        self.stop_button.setEnabled(False)
        self.stop_button.setToolTip("توقف")
        actions.addWidget(self.stop_button)
        self.stop_button.hide()
        self.stop_button.installEventFilter(self)
        self.run_button = QPushButton("ارسال  ➤")
        self.run_button.setObjectName("runButton")
        self.run_button.setMinimumHeight(36)
        self.run_button.setMinimumWidth(102)
        self.run_button.setToolTip("ارسال پیام (Enter)")
        self.run_button.clicked.connect(self._start_agent)
        actions.addWidget(self.run_button)
        composer_layout.addLayout(actions)
        self.progress = ProgressIndicator()
        chat_layout.addWidget(self.progress)
        chat_layout.addWidget(composer_box)

        # Welcome Hero + 4 Quick-Starter Prompt Cards (shown when chat is empty to eliminate blank-canvas friction)
        self.welcome_hero = QFrame()
        self.welcome_hero.setObjectName("welcomeHero")
        hero_layout = QVBoxLayout(self.welcome_hero)
        hero_layout.setContentsMargins(16, 20, 16, 12)
        hero_layout.setSpacing(6)
        hero_layout.addStretch(1)
        self.greeting = QLabel("امروز روی چه چیزی کار کنیم؟")
        self.greeting.setObjectName("greeting")
        self.greeting.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hero_layout.addWidget(self.greeting)
        greeting_sub = QLabel("یک نمونهٔ آماده را انتخاب کن، فایلت را رها کن یا درخواستت را در کادر پایین بنویس")
        greeting_sub.setObjectName("greetingSub")
        greeting_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        greeting_sub.setWordWrap(True)
        hero_layout.addWidget(greeting_sub)

        cards_grid = QGridLayout()
        cards_grid.setSpacing(10)
        starters = [
            (
                "🌐  وب‌گردی و جست‌وجوی زنده\nمرورگر داخلی، سرچ و بررسی صفحات وب",
                "در مرورگر داخلی سایت duckduckgo.com را باز کن و وضعیت آب و هوای مشهد را جست‌وجو کن",
            ),
            (
                "📂  تحلیل فایل‌ها، اسناد و تصاویر\nخواندن PDF، Word، Excel و متن عکس",
                "فایل‌ها و پوشه‌های موجود در دسکتاپم را لیست کن و دسته‌بندی‌شان را بگو",
            ),
            (
                "💻  کدنویسی و بررسی پروژه\nنقشهٔ کد، ویرایش امن با Diff و تست",
                "نقشهٔ فایل‌ها و ساختار پروژهٔ فعلی Workspace را بررسی کن و توضیح بده",
            ),
            (
                "⚡  اتوماسیون و مدیریت سیستم\nمنابع ویندوز، PowerShell و کار دوره‌ای",
                "وضعیت پردازنده، حافظهٔ رم و فضای دیسک سیستمم را بررسی کن و خلاصه بده",
            ),
        ]
        for idx, (card_label, starter_prompt) in enumerate(starters):
            card_btn = QPushButton(card_label)
            card_btn.setObjectName("starterCard")
            card_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            card_btn.clicked.connect(lambda _=False, p=starter_prompt: self._use_starter_prompt(p))
            cards_grid.addWidget(card_btn, idx // 2, idx % 2)
        hero_layout.addLayout(cards_grid)
        hero_layout.addStretch(1)

        chat_layout.insertWidget(1, self.welcome_hero)
        self._chat_layout = chat_layout
        self._bottom_space = QWidget()
        chat_layout.addWidget(self._bottom_space, 0)
        self.chat_view.textChanged.connect(self._sync_start_screen)

        self.workspace_label = QLabel(f"Workspace: {self._workspace}")
        self.workspace_label.setObjectName("footer")
        self.workspace_label.setWordWrap(True)
        sb_layout.addWidget(self.workspace_label)
        shell.addWidget(self.conversation_sidebar)
        shell.addLayout(root, 1)
        self.setCentralWidget(central)

    def eventFilter(self, watched, event) -> bool:
        if watched is getattr(self, "stop_button", None) and event.type() == event.Type.EnabledChange:
            watched.setVisible(watched.isEnabled())
        return super().eventFilter(watched, event)

    def _use_starter_prompt(self, prompt: str) -> None:
        self.prompt_edit.setPlainText(prompt)
        self.prompt_edit.setFocus()
        cursor = self.prompt_edit.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        self.prompt_edit.setTextCursor(cursor)

    def _on_enter_send(self) -> None:
        if self.run_button.isEnabled() and self.prompt_edit.toPlainText().strip():
            self._start_agent()

    def _sync_start_screen(self) -> None:
        empty = not self.chat_view.toPlainText().strip()
        self.welcome_hero.setVisible(empty)
        self.greeting.setVisible(empty)
        self._bottom_space.setVisible(False)
        self.chat_view.setVisible(not empty)
        self._chat_layout.setStretchFactor(self.welcome_hero, 1 if empty else 0)

    @Slot(str, str, str)
    def _show_route_progress(self, _kind: str, _target: str, text: str) -> None:
        self.progress.set_stage(text[:120])

    @Slot(str)
    def _stop_progress(self, _text: str = "") -> None:
        self.progress.stop()

    def _show_page(self, index: int) -> None:
        self.main_tabs.setCurrentIndex(index)
        self._sync_nav(index)

    def _sync_nav(self, index: int) -> None:
        for i, button in enumerate(self.nav_buttons):
            button.setChecked(i == index)

    def _pick_attachments(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "افزودن فایل", str(self._workspace))
        if paths:
            self._on_files_dropped(paths)

    def _offer_access(self, paths: list[str]) -> None:
        """An attached file outside the allowed folders is unreadable until the user grants access."""
        workspace = self._services.workspace
        folders: list[Path] = []
        for path in paths:
            if not Path(path).exists():
                continue
            try:
                workspace.resolve(path)
            except WorkspaceViolation:
                folder = Path(path) if Path(path).is_dir() else Path(path).parent
                if folder not in folders:
                    folders.append(folder)
        for folder in folders:
            answer = QMessageBox.question(self, "اجازهٔ خواندن",
                                          f"Agent اجازهٔ خواندن همهٔ فایل‌های این پوشه را داشته باشد؟\n{folder}")
            if answer == QMessageBox.StandardButton.Yes:
                workspace.add_folder(folder, FolderAccessMode.READ_ONLY)
                self._save_extra_folders()
                self._refresh_folders_table()

    def _apply_style(self) -> None:
        available = set(QFontDatabase.families())
        preferred = ["Vazirmatn", "Noto Sans Arabic", "Tahoma", "Arial", "Segoe UI"]
        ui_family = next((name for name in preferred if name in available), "Segoe UI")
        self.setFont(QFont(ui_family, 10))
        chat_font = QFont()
        chat_font.setFamilies([name for name in preferred if name in available] or [ui_family])
        chat_font.setPointSize(11)
        self.chat_view.setFont(chat_font)
        self.setStyleSheet(PANEL_STYLE + APP_STYLE)
        self._sync_start_screen()
        circles = [self.stop_button, self.palette_button, self.mini_mode_button,
                   *self.findChildren(QPushButton, "round")]
        for button in circles:
            button.setStyleSheet(
                "QPushButton { min-width: 36px; max-width: 36px; min-height: 36px; "
                "max-height: 36px; border-radius: 18px; padding: 0; background: #1e2433; border: 1px solid #2b3448; }"
                "QPushButton:hover { background: #283146; border-color: #3f4e6e; }"
            )

    def _provider_changed(self, name: str) -> None:
        default_model = {"Groq": GroqProvider.DEFAULT_MODEL, "Gemini": GeminiProvider.DEFAULT_MODEL,
                         "Cerebras": CerebrasProvider.DEFAULT_MODEL,
                         "NVIDIA": NvidiaProvider.DEFAULT_MODEL,
                         "Mistral": MistralProvider.DEFAULT_MODEL,
                         "Vaaya": VaayaProvider.DEFAULT_MODEL,
                         "OpenRouter": OpenRouterProvider.DEFAULT_MODEL,
                         "FreeLLMPool": FreeLLMPoolProvider.DEFAULT_MODEL,
                         "Pollinations": PollinationsProvider.DEFAULT_MODEL,
                         "AI Horde": AiHordeProvider.DEFAULT_MODEL,
                         "Custom": CustomOpenAIProvider.DEFAULT_MODEL,
                         "Ollama": OllamaProvider.DEFAULT_MODEL}.get(name, GroqProvider.DEFAULT_MODEL)
        saved_model = self._settings.value(f"model/{name.casefold()}", default_model, type=str)
        models = list(self._model_cache.get(name, [default_model]))
        # Keep a previously selected model visible across restarts even before
        # the live catalog is refreshed. A successful refresh validates it.
        if saved_model and saved_model not in models:
            models.insert(0, saved_model)
        self.model_edit.blockSignals(True)
        self.model_edit.clear()
        self.model_edit.addItems(models)
        selected = saved_model if saved_model in models else (
            GroqProvider.preferred_chat_model(models) if name == "Groq"
            else CerebrasProvider.preferred_chat_model(models) if name == "Cerebras"
            else NvidiaProvider.preferred_chat_model(models) if name == "NVIDIA"
            else MistralProvider.preferred_chat_model(models) if name == "Mistral"
            else FreeLLMPoolProvider.preferred_chat_model(models) if name == "FreeLLMPool"
            else PollinationsProvider.preferred_chat_model(models) if name == "Pollinations"
            else AiHordeProvider.preferred_chat_model(models) if name == "AI Horde"
            else VaayaProvider.preferred_chat_model(models) if name == "Vaaya"
            else OpenRouterProvider.preferred_chat_model(models) if name == "OpenRouter"
            else CustomOpenAIProvider.preferred_chat_model(models) if name == "Custom"
            else GeminiProvider.preferred_model(models) if name == "Gemini"
            else (OllamaProvider.DEFAULT_MODEL if OllamaProvider.DEFAULT_MODEL in models else (models[0] if models else default_model))
        ) or default_model
        self.model_edit.setCurrentText(selected)
        self.model_edit.blockSignals(False)
        self._settings.setValue("provider", name)
        self._update_model_bar()
        local_mode = name in KEYLESS_PROVIDERS
        self.api_key_edit.setEnabled(not local_mode)
        self.api_key_edit.setPlaceholderText(f"برای {name} کلید API لازم نیست" if local_mode else "کلید API؛ به‌صورت امن در Windows Credential Manager ذخیره می‌شود")
        self.save_key_button.setEnabled(not local_mode)
        self.import_key_button.setEnabled(not local_mode)
        self._load_saved_key()

    def _save_current_model_preference(self, model: str) -> None:
        provider = self.provider_combo.currentText()
        if provider and model.strip():
            self._settings.setValue(f"model/{provider.casefold()}", model.strip())
        self._update_model_bar()

    def _restore_preferences(self) -> None:
        provider = self._settings.value("provider", "Groq", type=str)
        if provider not in {"Groq", "Gemini", "Cerebras", "NVIDIA", "Mistral", "Vaaya", "OpenRouter", "FreeLLMPool", "Pollinations", "AI Horde", "Custom", "Ollama"}:
            provider = "Groq"
        self.provider_combo.setCurrentText(provider)
        # Provider change restores only that provider's own model catalog.
        # A stale legacy preference is intentionally not injected into the picker.
        self._provider_changed(provider)
        self.custom_url_edit.setText(self._settings.value("provider/custom_url", "", type=str))
        saved_autonomy = self._settings.value("autonomy/level", AutonomyLevel.ASK_ALL.value, type=str)
        idx = self.autonomy_combo.findData(saved_autonomy)
        self.autonomy_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self._on_autonomy_changed()
        self.max_steps_spin.setValue(int(self._settings.value("budget/max_steps", 16, type=int)))
        self.max_seconds_spin.setValue(int(self._settings.value("budget/max_seconds", 300, type=int)))
        self.planner_enable_check.setChecked(bool(self._settings.value("planner/enabled", False, type=bool)))
        self.planner_provider_combo.setCurrentText(self._settings.value("planner/provider", "Groq", type=str))
        self.planner_model_edit.setText(self._settings.value("planner/model", "", type=str))
        saved_workspace = self._settings.value("workspace", str(self._workspace), type=str)
        candidate = Path(saved_workspace).expanduser()
        if candidate.exists() and candidate.is_dir():
            self._workspace = candidate
            self._services = build_services(self._workspace)
            self._attach_ui_bridges()
            self._services.permissions.set_autonomy(AutonomyLevel(self.autonomy_combo.currentData()))
            self.workspace_label.setText(f"Workspace: {self._workspace}")
            self.workspace_tab_path.setText(str(self._workspace))
        self._restore_extra_folders()

    def _load_saved_key(self) -> None:
        try:
            self.api_key_edit.setText(self._credentials.get(self.provider_combo.currentText()))
        except CredentialStoreError as exc:
            self.api_key_edit.clear()
            self._log_activity(str(exc))

    def _save_key(self) -> None:
        provider = self.provider_combo.currentText()
        api_key = self.api_key_edit.text().strip()
        if not api_key:
            QMessageBox.information(self, "کلید خالی است", "ابتدا کلید API را وارد کن.")
            return
        try:
            self._credentials.set(provider, api_key)
        except CredentialStoreError as exc:
            QMessageBox.critical(self, "ذخیره کلید ناموفق بود", str(exc))
            return
        self._log_activity(f"کلید {provider} در Windows Credential Manager ذخیره شد.")
        QMessageBox.information(self, "ذخیره شد", "کلید به‌صورت امن در Windows Credential Manager ذخیره شد.")

    def _import_legacy_keys(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "انتخاب فایل .env نسخه قبلی", str(Path.home()), "Environment files (*.env);;All files (*)"
        )
        if not path:
            return
        try:
            values = parse_legacy_env(path)
            if not values:
                QMessageBox.information(self, "کلیدی پیدا نشد", "در فایل انتخاب‌شده کلید پشتیبانی‌شده‌ای پیدا نشد.")
                return
            for display, slug in PROVIDER_USERS.items():
                if slug in values:
                    self._credentials.set(display, values[slug])
            self._load_saved_key()
            self._log_activity("کلیدهای پشتیبانی‌شده از فایل قدیمی به مخزن امن ویندوز منتقل شدند.")
            QMessageBox.information(self, "انتقال انجام شد", "کلیدهای موجود به Windows Credential Manager منتقل شدند. فایل .env را در بسته‌های جدید قرار نده.")
        except (CredentialStoreError, ValueError) as exc:
            QMessageBox.critical(self, "انتقال ناموفق بود", str(exc))

    def _check_connection(self) -> None:
        provider_name = self.provider_combo.currentText()
        api_key = self.api_key_edit.text().strip()
        if not api_key:
            try:
                api_key = self._credentials.get(provider_name)
            except CredentialStoreError:
                api_key = ""
        if provider_name not in KEYLESS_PROVIDERS and provider_name != "Custom" and not api_key:
            QMessageBox.warning(self, "کلید API لازم است", "ابتدا کلید API را وارد یا ذخیره کن.")
            return
        self._set_status("در حال بررسی اتصال…")
        self.check_button.setEnabled(False)
        self.run_button.setEnabled(False)
        self._thread = QThread(self)
        self._worker = AgentWorker(
            provider_name, self.model_edit.currentText().strip(), api_key, [],
            custom_base_url=self.custom_url_edit.text().strip(),
        )
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run_check)
        self._worker.models_discovered.connect(self._on_models_discovered)
        self._worker.diagnostic_ok.connect(self._on_diagnostic_success)
        self._worker.diagnostic_failed.connect(self._on_diagnostic_failure)
        self._worker.diagnostic_ok.connect(self._thread.quit)
        self._worker.diagnostic_failed.connect(self._thread.quit)
        self._thread.finished.connect(self._cleanup_worker)
        self._thread.start()

    @Slot(str, list)
    def _on_models_discovered(self, provider: str, models: list[str]) -> None:
        # A background check can finish after the user has switched providers.
        # Cache the result under its originating provider; never paint it into
        # the currently selected provider's model picker by accident.
        self._model_cache[provider] = list(models)
        if provider != self.provider_combo.currentText():
            self._log_activity(f"فهرست {provider} به‌روزرسانی شد؛ انتخاب‌گر فعلی تغییر نکرد.")
            return

        default_model = {"Groq": GroqProvider.DEFAULT_MODEL, "Gemini": GeminiProvider.DEFAULT_MODEL,
                         "Cerebras": CerebrasProvider.DEFAULT_MODEL,
                         "NVIDIA": NvidiaProvider.DEFAULT_MODEL,
                         "Mistral": MistralProvider.DEFAULT_MODEL,
                         "Vaaya": VaayaProvider.DEFAULT_MODEL,
                         "OpenRouter": OpenRouterProvider.DEFAULT_MODEL,
                         "FreeLLMPool": FreeLLMPoolProvider.DEFAULT_MODEL,
                         "Pollinations": PollinationsProvider.DEFAULT_MODEL,
                         "AI Horde": AiHordeProvider.DEFAULT_MODEL,
                         "Custom": CustomOpenAIProvider.DEFAULT_MODEL,
                         "Ollama": OllamaProvider.DEFAULT_MODEL}.get(provider, GroqProvider.DEFAULT_MODEL)
        saved_model = self._settings.value(f"model/{provider.casefold()}", default_model, type=str)
        current = self.model_edit.currentText().strip()
        if saved_model in models:
            selected = saved_model
        elif current in models:
            selected = current
        elif provider == "Groq":
            selected = GroqProvider.preferred_chat_model(models) or ""
        elif provider == "Cerebras":
            selected = CerebrasProvider.preferred_chat_model(models) or ""
        elif provider == "NVIDIA":
            selected = NvidiaProvider.preferred_chat_model(models) or ""
        elif provider == "Mistral":
            selected = MistralProvider.preferred_chat_model(models) or ""
        elif provider == "FreeLLMPool":
            selected = FreeLLMPoolProvider.preferred_chat_model(models) or ""
        elif provider == "Pollinations":
            selected = PollinationsProvider.preferred_chat_model(models) or ""
        elif provider == "AI Horde":
            selected = AiHordeProvider.preferred_chat_model(models) or ""
        elif provider == "Vaaya":
            selected = VaayaProvider.preferred_chat_model(models) or ""
        elif provider == "OpenRouter":
            selected = OpenRouterProvider.preferred_chat_model(models) or ""
        elif provider == "Custom":
            selected = CustomOpenAIProvider.preferred_chat_model(models) or ""
        elif provider == "Gemini":
            selected = GeminiProvider.preferred_model(models) or ""
        else:
            selected = OllamaProvider.DEFAULT_MODEL if OllamaProvider.DEFAULT_MODEL in models else (models[0] if models else "")

        self.model_edit.blockSignals(True)
        self.model_edit.clear()
        self.model_edit.addItems(models)
        self.model_edit.setCurrentText(selected)
        self.model_edit.blockSignals(False)
        if current and current != selected:
            self._log_activity(f"مدل نامعتبر/قدیمی «{current}» با «{selected or 'بدون مدل معتبر'}» جایگزین شد.")
        if selected:
            self._settings.setValue(f"model/{provider.casefold()}", selected)

    @Slot(str)
    def _on_diagnostic_success(self, message: str) -> None:
        self._append_chat_message("system", f"بررسی اتصال\n{message}")
        self._log_activity("بررسی اتصال با موفقیت انجام شد.")
        self._set_status("اتصال برقرار است")
        self.check_button.setEnabled(True)
        self.run_button.setEnabled(True)

    @Slot(str)
    def _on_diagnostic_failure(self, message: str) -> None:
        self._append_chat_message("system", f"نتیجه بررسی اتصال\n{message}")
        self._log_activity(f"بررسی اتصال ناموفق: {message}")
        self._set_status("بررسی اتصال ناموفق")
        self.check_button.setEnabled(True)
        self.run_button.setEnabled(True)

    @Slot(str, dict)
    def _save_task_checkpoint(self, task_id: str, payload: dict) -> None:
        """Persist Agent progress on the GUI thread after each completed tool batch."""
        try:
            self._services.tasks.checkpoint(task_id, payload)
            self._log_activity(f"نقطهٔ بازیابی وظیفه ذخیره شد: {task_id[:8]}")
        except Exception as exc:
            self._log_activity(f"ذخیرهٔ نقطهٔ بازیابی ناموفق بود: {exc}")

    def _refresh_resumable_tasks(self) -> None:
        if not hasattr(self, "resume_task_combo"):
            return
        self.resume_task_combo.blockSignals(True)
        self.resume_task_combo.clear()
        self.resume_task_combo.addItem("وظیفهٔ متوقف‌شده‌ای برای ادامه وجود ندارد", None)
        try:
            tasks = self._services.tasks.list()
            resumable = [task for task in tasks if task.status == TaskStatus.FAILED
                         and isinstance(task.metadata.get("checkpoint"), dict)]
            for task in reversed(resumable):
                label = f"{task.description[:65]} · {task.updated_at:%Y-%m-%d %H:%M}"
                self.resume_task_combo.addItem(label, task.id)
        except Exception as exc:
            self._log_activity(f"بازیابی فهرست وظایف ناموفق بود: {exc}")
        self.resume_task_combo.blockSignals(False)
        self.resume_task_button.setEnabled(self.resume_task_combo.count() > 1)

    def _resume_selected_task(self) -> None:
        task_id = self.resume_task_combo.currentData()
        if not task_id:
            return
        try:
            task = self._services.tasks.get(str(task_id))
            checkpoint = self._services.tasks.get_checkpoint(str(task_id))
            if not checkpoint or not isinstance(checkpoint.get("messages"), list):
                raise ValueError("نقطهٔ بازیابی معتبر یا تاریخچهٔ پیام‌ها وجود ندارد.")
            metadata = task.metadata
            provider_name = str(metadata.get("provider", "Groq"))
            model = str(metadata.get("model", ""))
            if provider_name not in {"Groq", "Gemini", "Cerebras", "NVIDIA", "Mistral", "Vaaya", "OpenRouter", "FreeLLMPool", "Pollinations", "AI Horde", "Custom", "Ollama"} or not model:
                raise ValueError("اطلاعات سرویس‌دهنده یا مدل این وظیفه ناقص است.")
            try:
                api_key = self._credentials.get(provider_name)
            except CredentialStoreError:
                api_key = ""
            if not api_key and self.provider_combo.currentText() == provider_name:
                api_key = self.api_key_edit.text().strip()
            if provider_name not in KEYLESS_PROVIDERS and provider_name != "Custom" and not api_key:
                raise ValueError(f"کلید API برای {provider_name} در مخزن امن یا کادر فعلی پیدا نشد.")
            answer = QMessageBox.question(
                self, "ادامهٔ وظیفه",
                "وظیفه از آخرین نقطهٔ ذخیره‌شده ادامه پیدا می‌کند. ابزارهایی که پس از آن نقطه اجرا شده‌اند ممکن است نیاز به بررسی مجدد داشته باشند. ادامه می‌دهی؟",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            self._services.tasks.requeue_from_checkpoint(str(task_id))
            self._services.tasks.transition(str(task_id), TaskStatus.RUNNING)
            self._task_id = str(task_id)
            self._conversation_id = metadata.get("conversation_id")
            self._history = list(checkpoint["messages"])
            self.provider_combo.setCurrentText(provider_name)
            self.model_edit.setCurrentText(model)
            if self._conversation_id:
                self._load_conversation(str(self._conversation_id))
                # Preserve tool-call transcript from the checkpoint, not only visible chat messages.
                self._history = list(checkpoint["messages"])
            self._launch_agent_worker(provider_name, model, api_key, self._history, self._task_id)
            self._log_activity(f"ادامهٔ وظیفه از نقطهٔ ذخیره‌شده آغاز شد: {task_id[:8]}")
            self._refresh_resumable_tasks()
        except Exception as exc:
            QMessageBox.critical(self, "ادامهٔ وظیفه ناموفق بود", str(exc))

    def _append_chat_message(self, role: str, content: str) -> None:
        """Render conversation turns with clear visual distinction between user, assistant, system, and error cards."""
        labels = {
            "user": "👤  شما",
            "assistant": "✦  Desk Pilot",
            "system": "ℹ  گزارش سیستم",
            "tool": "🛠  خروجی ابزار",
            "error": "⚠  خطا",
        }
        label = labels.get(role, "✦  Desk Pilot")
        palette = {
            "user": ("#1b2845", "#f1f5f9", "#93c5fd", "86%"),
            "assistant": ("#151a24", "#e6eaf2", "#6ee7b7", "95%"),
            "system": ("#171c28", "#cbd5e1", "#94a3b8", "94%"),
            "tool": ("#161b26", "#cbd5e1", "#93c5fd", "94%"),
            "error": ("#351923", "#ffe4e6", "#fda4af", "94%"),
        }
        background, foreground, header_color, width = palette.get(role, palette["assistant"])
        rendered_content = render_markdown(str(content))
        bubble = (
            f'<table dir="rtl" width="{width}" align="right" cellspacing="0" cellpadding="0">'
            f'<tr><td dir="rtl" align="right" style="padding:6px 4px 4px 4px;color:{header_color};'
            f'font-size:9.5pt;font-weight:700">{label}</td></tr>'
            f'<tr><td dir="rtl" align="right" bgcolor="{background}" style="padding:14px 18px;border-radius:16px;'
            f'color:{foreground};font-size:11pt;line-height:1.75">{rendered_content}</td></tr>'
            f'<tr><td height="10"></td></tr></table><br>'
        )
        cursor = self.chat_view.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertHtml(bubble)
        self.chat_view.setTextCursor(cursor)
        self.chat_view.ensureCursorVisible()

    def _show_tool_result(self, title: str, content: str) -> None:
        self._append_chat_message("tool", f"{title}\n{content}")
        self._log_activity(title)

    def _tool_list_files(self) -> None:
        result = self._services.tool_execution.request("list_files", {"path": "."})
        if result.result:
            self._show_tool_result("فهرست Workspace", result.result.content)

    def _tool_read_file(self) -> None:
        path, ok = QInputDialog.getText(self, "خواندن فایل", "مسیر نسبی داخل Workspace:")
        if not ok or not path.strip():
            return
        result = self._services.tool_execution.request("read_file", {"path": path.strip()})
        if result.result:
            self._show_tool_result(f"محتوای {path}", result.result.content)

    def _tool_search_files(self) -> None:
        query, ok = QInputDialog.getText(self, "جست‌وجو در فایل‌ها", "عبارت مورد جست‌وجو:")
        if not ok or not query.strip():
            return
        result = self._services.tool_execution.request("search_files", {"query": query.strip()})
        if result.result:
            self._show_tool_result("نتایج جست‌وجوی Workspace", result.result.content)

    def _tool_write_file(self) -> None:
        path, ok = QInputDialog.getText(self, "ایجاد / ویرایش فایل", "مسیر نسبی فایل داخل Workspace:")
        if not ok or not path.strip():
            return
        content, ok = QInputDialog.getMultiLineText(self, "محتوای فایل", "محتوای کامل فایل:")
        if not ok:
            return
        pending = self._services.tool_execution.request("write_file", {"path": path.strip(), "content": content})
        if pending.status != "awaiting_approval" or pending.approval is None:
            self._show_tool_result("نتیجه نوشتن فایل", pending.result.content if pending.result else "درخواست اجرا نشد.")
            return
        approval = pending.approval
        answer = QMessageBox.question(
            self, "تأیید تغییر فایل",
            f"Agent می‌خواهد فایل زیر را ایجاد یا جایگزین کند:\n{approval.target}\n\n"
            f"حجم محتوا: {len(content.encode('utf-8'))} بایت\n\nآیا اجازه می‌دهی؟",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            completed = self._services.tool_execution.approve(approval.approval_id)
            self._show_tool_result("نتیجه نوشتن فایل", completed.result.content if completed.result else completed.status)
        else:
            self._services.tool_execution.reject(approval.approval_id)
            self._show_tool_result("تغییر لغو شد", f"نوشتن {path} توسط کاربر رد شد.")

    def _choose_workspace(self) -> None:
        selected = QFileDialog.getExistingDirectory(self, "انتخاب پوشه Workspace", str(self._workspace))
        if not selected:
            return
        try:
            try:
                self._services.mcp_manager.close_all()
                self._services.bg_tasks.stop_all()
                self._services.browser_session.close()
            except Exception:
                pass
            self._workspace = Path(selected)
            self._settings.setValue("workspace", str(self._workspace))
            self._services = build_services(self._workspace)
            self._attach_ui_bridges()
            if hasattr(self, "autonomy_combo") and self.autonomy_combo.currentData():
                self._services.permissions.set_autonomy(AutonomyLevel(self.autonomy_combo.currentData()))
            self._restore_extra_folders()
            self._refresh_folders_table()
            self._refresh_memory_and_skills()
            self._conversation_id = None
            self._history.clear()
            self.chat_view.clear()
            self._refresh_conversations()
            self.workspace_label.setText(f"Workspace: {self._workspace}")
            self.workspace_tab_path.setText(str(self._workspace))
            self._log_activity(f"Workspace تغییر کرد: {self._workspace}")
        except Exception as exc:
            QMessageBox.critical(self, "خطای Workspace", str(exc))

    def _restore_recent_activity(self) -> None:
        try:
            events = list(reversed(self._services.store.recent_events(12)))
            tasks = self._services.store.list_tasks(12)
        except Exception as exc:
            self._log_activity(f"بازیابی سوابق اجرا ناموفق بود: {exc}")
            return
        if events:
            self.activity_view.appendPlainText("── رویدادهای اخیر ──")
            for event in events:
                when = str(event.get("occurred_at", ""))[:19].replace("T", " ")
                self.activity_view.appendPlainText(f"{when}  {event.get('name', 'event')}")
        if tasks:
            self.activity_view.appendPlainText("── وظایف ذخیره‌شده ──")
            for task in tasks:
                description = str(task.get("description", ""))[:70]
                status = str(task.get("status", "unknown"))
                self.activity_view.appendPlainText(f"[{status}] {description}")
        self._refresh_audit_log()

    @Slot()
    def _refresh_audit_log(self) -> None:
        if not hasattr(self, "audit_view"):
            return
        try:
            query = self.audit_filter_edit.text().strip() if hasattr(self, "audit_filter_edit") else ""
            events = self._services.store.recent_events(500, name_contains=query or None)
            lines = []
            for item in events:
                when = str(item.get("occurred_at", ""))[:19].replace("T", " ")
                payload = json.dumps(item.get("payload", {}), ensure_ascii=False, sort_keys=True)
                lines.append(f"{when} | {item.get('name', 'event')} | {payload}")
            self.audit_view.setPlainText("\n".join(lines) if lines else "رویدادی مطابق فیلتر پیدا نشد.")
        except Exception as exc:
            self.audit_view.setPlainText(f"بارگذاری گزارش ممیزی ناموفق بود: {exc}")

    def _refresh_conversations(self, select_id: str | None = None) -> None:
        if not hasattr(self, "conversation_combo"):
            return
        previous = select_id or self._conversation_id
        self.conversation_combo.blockSignals(True)
        self.conversation_combo.clear()
        self.conversation_combo.addItem("+ گفتگوی جدید", None)
        try:
            conversations = self._services.conversations.list(200)
        except Exception as exc:
            self._log_activity(f"بازیابی فهرست گفتگوها ناموفق بود: {exc}")
            conversations = []
        selected_index = 0
        for item in conversations:
            title = str(item.get("title") or "گفتگوی بدون عنوان")
            conversation_id = str(item["id"])
            self.conversation_combo.addItem(title, conversation_id)
            if conversation_id == previous:
                selected_index = self.conversation_combo.count() - 1
        self.conversation_combo.setCurrentIndex(selected_index)
        self.conversation_combo.blockSignals(False)
        self._filter_conversation_sidebar()

    @Slot(int)
    def _on_conversation_selected(self, index: int) -> None:
        conversation_id = self.conversation_combo.itemData(index)
        if not conversation_id:
            self._new_conversation()
            return
        self._load_conversation(str(conversation_id))

    def _load_conversation(self, conversation_id: str) -> None:
        conversation = self._services.conversations.get(conversation_id)
        if conversation is None:
            self._log_activity("گفتگوی انتخاب‌شده دیگر در پایگاه داده وجود ندارد.")
            self._refresh_conversations()
            return
        self._conversation_id = conversation.id
        self._history = [{"role": "system", "content": self._system_prompt()}]
        self.chat_view.clear()
        for message in conversation.messages:
            if message.role in {"user", "assistant"}:
                self._history.append({"role": message.role, "content": message.content})
                self._append_chat_message(message.role, message.content)
        self._log_activity(f"گفتگو بازیابی شد: {conversation.title} ({len(conversation.messages)} پیام)")

    @staticmethod
    def _system_prompt() -> str:
        return ""

    def _new_conversation(self) -> None:
        self._services.tool_execution.clear_user_session_approvals()
        self._history = [{"role": "system", "content": self._system_prompt()}]
        self._conversation_id = None
        self.chat_view.clear()
        self.conversation_combo.blockSignals(True)
        self.conversation_combo.setCurrentIndex(0)
        self.conversation_combo.blockSignals(False)
        self._log_activity("گفتگوی جدید آماده شد؛ با ارسال اولین پیام ذخیره خواهد شد.")

    def _start_agent(self) -> None:
        prompt = self.prompt_edit.toPlainText().strip()
        if not prompt:
            QMessageBox.information(self, "درخواست خالی", "ابتدا کاری را که می‌خواهی انجام شود بنویس.")
            return
        provider_name = self.provider_combo.currentText()
        self._settings.setValue("provider", provider_name)
        self._settings.setValue(f"model/{provider_name.casefold()}", self.model_edit.currentText().strip())
        api_key = self.api_key_edit.text().strip()
        if not api_key:
            try:
                api_key = self._credentials.get(provider_name)
            except CredentialStoreError:
                api_key = ""
        if provider_name not in KEYLESS_PROVIDERS and provider_name != "Custom":
            if not api_key:
                env_name = {
                    "Groq": "GROQ_API_KEY", "Gemini": "GEMINI_API_KEY",
                    "Cerebras": "CEREBRAS_API_KEY", "NVIDIA": "NVIDIA_API_KEY",
                    "Mistral": "MISTRAL_API_KEY", "Vaaya": "VAAYA_API_KEY",
                    "OpenRouter": "OPENROUTER_API_KEY", "Custom": "CUSTOM_OPENAI_API_KEY",
                }.get(provider_name, "")
                api_key = os.getenv(env_name, "").strip() if env_name else ""
            if not api_key:
                QMessageBox.warning(self, "کلید API لازم است", f"کلید {provider_name} را در کادر API Key وارد کن یا متغیر محیطی مربوطه را تنظیم کن.")
                return
        model = self.model_edit.currentText().strip()
        if not model:
            QMessageBox.warning(self, "مدل مشخص نشده", "نام مدل را وارد کن.")
            return

        dev_build: str | None = None
        if self._wants_self_development(prompt):
            dev_build = self._stage_dev_build(prompt)
            if dev_build is None:
                return

        self._last_user_prompt = prompt
        self._last_run_failed = False
        try:
            cp = self._services.checkpoints.create(prompt[:80])
            self._last_checkpoint_id = cp.checkpoint_id
        except Exception:
            self._last_checkpoint_id = None
        self.actions_panel.clear()
        self._action_step_count = 0
        self.actions_toggle_button.setText("⚡ اقدامات")
        self.stream_preview.clear()
        self.stream_preview.setVisible(False)
        self._services.desktop_control.set_preview_callback(self._on_desktop_preview)

        if self._conversation_id is None:
            conversation = self._services.conversations.create()
            self._conversation_id = conversation.id
            self._history = [{"role": "system", "content": self._system_prompt()}]
            self._refresh_conversations(select_id=self._conversation_id)
        task = self._services.tasks.create(prompt, metadata={"provider": provider_name, "model": model, "conversation_id": self._conversation_id})
        self._task_id = task.id
        self._services.tasks.transition(task.id, TaskStatus.RUNNING)
        self._history.append({"role": "user", "content": prompt})
        self._services.conversations.add_message(self._conversation_id, "user", prompt)
        self._refresh_conversations(select_id=self._conversation_id)
        self._append_chat_message("user", prompt)
        self.prompt_edit.clear()
        self.run_button.setEnabled(False)
        self.stop_button.setEnabled(True)
        self.clear_button.setEnabled(False)
        self.save_key_button.setEnabled(False)
        self.import_key_button.setEnabled(False)
        self.check_button.setEnabled(False)
        self.workspace_tab_button.setEnabled(False)
        self.list_files_button.setEnabled(False)
        self.read_file_button.setEnabled(False)
        self.search_files_button.setEnabled(False)
        self.write_file_button.setEnabled(False)
        self.provider_combo.setEnabled(False)
        self.model_edit.setEnabled(False)
        self.api_key_edit.setEnabled(False)
        self._set_status("در حال انجام…")
        self._log_activity(f"درخواست ارسال شد به {provider_name} / {model}")

        messages = list(self._history)
        gate = None
        if dev_build is not None:
            # The model gets the self-development instructions; the stored conversation keeps the user's own words.
            messages[-1] = {"role": "user", "content": build_dev_prompt(prompt, dev_build)}
            self._dev_build_id = dev_build
            self._services.tool_execution.grant_session(SESSION_APPROVABLE)
            manager = self._upgrade_manager()
            gate = lambda: gate_message(manager.progress(dev_build), dev_build)  # noqa: E731
            self._log_activity(f"حالت توسعهٔ خود فعال شد؛ ساخت آزمایشی {dev_build} آماده است.")
        try:
            self._launch_agent_worker(provider_name, model, api_key, messages, self._task_id, finish_gate=gate)
        except Exception as exc:
            logging.getLogger(__name__).exception("Could not start the agent worker")
            self.progress.stop()
            self._on_failure(f"شروع کار ناموفق بود: {type(exc).__name__}: {exc}")

    # ------------------------------------------------------------------ self-development session
    def _wants_self_development(self, prompt: str) -> bool:
        if self.dev_mode_button.isChecked():
            return True
        if not looks_like_self_development(prompt):
            return False
        answer = QMessageBox.question(
            self, "تغییر خود برنامه؟",
            "به نظر می‌رسد این درخواست دربارهٔ تغییر یا ارتقای خود برنامه است.\n\n"
            "در «حالت توسعهٔ خود» یک نسخهٔ آزمایشی ساخته می‌شود، Agent آن را ویرایش و تست می‌کند و تو تغییرات را مرور و اعمال می‌کنی.\n\n"
            "در این حالت اجرا شود؟ (خیر = گفتگوی معمولی)")
        return answer == QMessageBox.StandardButton.Yes

    def _stage_dev_build(self, prompt: str) -> str | None:
        result = PrepareSelfUpgradeTool(Workspace(self._workspace)).execute({"goal": prompt[:500]})
        if not result.ok or not result.metadata:
            QMessageBox.critical(self, "ساخت نسخهٔ آزمایشی ناموفق بود", result.content)
            return None
        build_id = str(result.metadata["build_id"])
        try:
            self._services.events.publish(AppEvent("self_upgrade.staged", payload={"build_id": build_id}))
        except Exception:
            pass
        return build_id

    def _finish_dev_session(self) -> None:
        """Tell the user what REALLY happened, independent of what the model claimed."""
        build_id, self._dev_build_id = self._dev_build_id, None
        self._services.tool_execution.clear_session_grants()
        if hasattr(self, "dev_mode_button"):
            self.dev_mode_button.setChecked(False)
        if not build_id or self._last_run_failed:
            return
        manager = self._upgrade_manager()
        plan = manager.plan(build_id)
        state = manager.progress(build_id)
        if state == "ready":
            names = "\n".join(f"- `{c.path}`" + (" ⚠ حساس" if c.sensitive else "") for c in plan.changes[:12])
            report = (f"**گزارش واقعی برنامه:** ✅ ساخت `{build_id}` آمادهٔ مرور است.\n\n"
                      f"{len(plan.changes)} فایل تغییر کرده و تست‌ها پاس شده‌اند:\n{names}\n\n"
                      "هنوز چیزی در برنامهٔ در حال اجرا تغییر نکرده است؛ مرور و اعمال از تب «توسعهٔ Agent».")
        elif state == "no_changes":
            report = (f"**گزارش واقعی برنامه:** ❌ در ساخت `{build_id}` هیچ فایلی تغییر نکرد؛ هر چیزی که در پاسخ بالا دربارهٔ "
                      "«اعمال تغییرات» آمده، انجام نشده است. دوباره امتحان کن یا مدل قوی‌تری انتخاب کن.")
        elif state == "needs_validation":
            report = (f"**گزارش واقعی برنامه:** ⚠ فایل‌های ساخت `{build_id}` تغییر کرده‌اند اما اعتبارسنجی (تست) انجام نشده یا ناموفق بود؛ "
                      "اعمال مجاز نیست. از Agent بخواه `validate_package_upgrade` را اجرا و خطاها را اصلاح کند.")
        else:
            report = f"**گزارش واقعی برنامه:** ⚠ ساخت `{build_id}` قابل اعمال نیست: {state}"
        self._append_chat_message("system", report)
        self._log_activity(report.replace("**", "").replace("`", ""))
        self._refresh_upgrades()
        if state == "ready":
            self.main_tabs.setCurrentIndex(2)
            self.upgrade_panel.set_status(f"ساخت {build_id} آمادهٔ مرور و اعمال است.")

    def _launch_agent_worker(self, provider_name: str, model: str, api_key: str,
                             messages: list[dict], task_id: str, finish_gate=None) -> None:
        self.run_button.setEnabled(False)
        self.stop_button.setEnabled(True)
        self.clear_button.setEnabled(False)
        self.save_key_button.setEnabled(False)
        self.import_key_button.setEnabled(False)
        self.check_button.setEnabled(False)
        self.workspace_tab_button.setEnabled(False)
        self.list_files_button.setEnabled(False)
        self.read_file_button.setEnabled(False)
        self.search_files_button.setEnabled(False)
        self.write_file_button.setEnabled(False)
        self.provider_combo.setEnabled(False)
        self.model_edit.setEnabled(False)
        self.api_key_edit.setEnabled(False)
        self._set_status("در حال انجام…")
        self._thread = QThread(self)
        budget = AgentBudget(
            max_iterations=self.max_steps_spin.value() if hasattr(self, "max_steps_spin") else 16,
            max_seconds=float(self.max_seconds_spin.value() if hasattr(self, "max_seconds_spin") else 300),
        )
        if self._dev_build_id is not None:  # reading, editing and testing code needs more room than a chat turn
            budget = AgentBudget(max(budget.max_iterations, 40), max(budget.max_seconds, 900.0))
        agent_engine = AgentEngine(
            self._services.tools, self._services.tool_execution,
            max_iterations=budget.max_iterations, workspace_root=self._workspace,
        )
        planner_spec = self._planner_spec()
        latest_user_prompt = next(
            (str(m.get("content", "")) for m in reversed(messages) if m.get("role") == "user" and not m.get("_internal")), ""
        )
        # Keep recent turn context so short confirmations like "بله" / "تایید" retain the right tool group.
        recent_context = "\n".join(
            str(m.get("content", ""))[-600:]
            for m in messages[-5:-1]
            if m.get("role") in {"user", "assistant"}
        )
        included = select_tool_names_for_prompt(
            latest_user_prompt,
            self._services.tools.names(),
            desktop_enabled=self._services.desktop_control.is_enabled(),
            self_dev=(self._dev_build_id is not None),
            recent_context=recent_context,
        )
        excluded: set[str] = set()
        if not self._services.desktop_control.is_enabled():
            excluded |= {"list_windows", "capture_screenshot", "desktop_clipboard", "desktop_input"}
        if self._dev_build_id is None:
            excluded |= {
                "prepare_self_upgrade", "write_upgrade_file", "replace_in_upgrade_file",
                "list_app_source", "search_app_source", "read_app_source", "validate_package_upgrade",
            }
        mode_note = "بدون ابزار (صرفه‌جویی حداکثری توکن)" if not included else f"{len(included)} ابزار مرتبط"
        self._log_activity(f"بهینه‌سازی توکن: ارسال {mode_note}")
        self._worker = AgentWorker(
            provider_name, model, api_key, list(messages), agent_engine, task_id,
            fallbacks=self._fallback_specs(provider_name), routing=self._routing,
            router_state=self._router_state, services=self._services, usage=self._usage,
            ollama_manager=self._ollama, conversation_id=self._conversation_id,
            finish_gate=finish_gate, custom_base_url=self.custom_url_edit.text().strip(),
            budget=budget, planner_spec=planner_spec, include_tools=included, exclude_tools=frozenset(excluded),
            accounts=self._account_specs(),
            parallel=self.parallel_check.isChecked())
        self._worker.route_event.connect(self._on_route_event)
        self._worker.agent_state.connect(self._on_agent_state)
        self._worker.request_finished.connect(self._on_request_finished)
        self._worker.action_event.connect(self._on_action_event)
        self._worker.command_output.connect(self.actions_panel.append_live_output)
        self._worker.stream_chunk.connect(self._on_stream_chunk)
        # worker signals are delivered on the UI thread; connect before the thread starts
        self.progress.start()
        self._worker.agent_state.connect(self.progress.set_stage)
        self._worker.action_event.connect(self.progress.on_action)
        self._worker.route_event.connect(self._show_route_progress)
        self._worker.finished.connect(self._stop_progress)
        self._worker.failed.connect(self._stop_progress)
        trace.event("user_request", task=task_id, provider=provider_name, model=model, messages=messages[-1:])
        self._worker.agent_state.connect(lambda state: trace.event("agent_state", state=state))
        self._worker.action_event.connect(lambda info: trace.event("action", info=info))
        self._worker.route_event.connect(lambda *info: trace.event("route", info=info))
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.finished.connect(self._on_success)
        self._worker.failed.connect(self._on_failure)
        self._worker.approval_requested.connect(self._on_approval_requested)
        self._worker.activity.connect(self._log_activity)
        self._worker.checkpoint_saved.connect(self._save_task_checkpoint)
        self._worker.finished.connect(self._thread.quit)
        self._worker.failed.connect(self._thread.quit)
        self._thread.finished.connect(self._cleanup_worker)
        self._thread.start()

    @Slot()
    def _stop_agent(self) -> None:
        if self._worker is not None:
            self._worker.cancel_event.set()
            self._set_status("درخواست توقف ثبت شد؛ پس از پایان مرحله جاری متوقف می‌شود")
            self._log_activity("درخواست توقف توسط کاربر ثبت شد.")
            self.stop_button.setEnabled(False)

    @Slot(object)
    def _on_approval_requested(self, gate: dict) -> None:
        approval = gate["approval"]
        dialog = ApprovalDialog(approval, self)
        gate["approved"] = dialog.exec() == QDialog.DialogCode.Accepted
        gate["scope"] = dialog.selected_scope()
        gate["event"].set()
        self._log_activity("عملیات تأیید شد." if gate["approved"] else "عملیات رد شد.")
        if gate["approved"] and getattr(approval, "grant_folder", ""):
            QTimer.singleShot(250, self._refresh_folders_table)

    @Slot(str)
    def _on_success(self, content: str) -> None:
        trace.event("reply", content=content)
        self._last_assistant_reply = content
        self.stream_preview.setVisible(False)
        self._history.append({"role": "assistant", "content": content})
        if self._task_id:
            if self._worker is not None and self._worker.cancel_event.is_set():
                self._services.tasks.transition(self._task_id, TaskStatus.CANCELLED, result=content)
            else:
                self._services.tasks.transition(self._task_id, TaskStatus.COMPLETED, result=content)
        if self._conversation_id:
            self._services.conversations.add_message(self._conversation_id, "assistant", content)
        self._append_chat_message("assistant", content)
        self._refresh_conversations(select_id=self._conversation_id)
        self._update_session_diff()
        self._refresh_memory_and_skills()
        self._refresh_folders_table()
        self._notify_tray("کار Agent به پایان رسید", content[:120])
        self._log_activity("پاسخ دریافت شد؛ گفتگو و وضعیت وظیفه ذخیره شد.")
        self._refresh_resumable_tasks()
        self._set_status("آماده به کار")
        self._set_controls_enabled(True)

    @Slot(str)
    def _on_failure(self, message: str) -> None:
        trace.event("failure", logging.ERROR, message=message)
        self._last_run_failed = True
        if self._task_id:
            self._services.tasks.transition(self._task_id, TaskStatus.FAILED, error=message)
        self._append_chat_message("error", message)
        self._log_activity(f"خطا: {message}")
        self._refresh_resumable_tasks()
        self._set_status("خطا در اجرا")
        self._set_controls_enabled(True)

    def _set_controls_enabled(self, enabled: bool) -> None:
        self.run_button.setEnabled(enabled)
        self.stop_button.setEnabled(not enabled)
        self.clear_button.setEnabled(enabled)
        local_mode = self.provider_combo.currentText() in KEYLESS_PROVIDERS
        self.save_key_button.setEnabled(enabled and not local_mode)
        self.import_key_button.setEnabled(enabled and not local_mode)
        self.workspace_tab_button.setEnabled(enabled)
        self.list_files_button.setEnabled(enabled)
        self.read_file_button.setEnabled(enabled)
        self.search_files_button.setEnabled(enabled)
        self.write_file_button.setEnabled(enabled)
        self.check_button.setEnabled(enabled)
        self.provider_combo.setEnabled(enabled)
        self.model_edit.setEnabled(enabled)
        self.api_key_edit.setEnabled(enabled and not local_mode)
        self.conversation_combo.setEnabled(enabled)
        self.refresh_history_button.setEnabled(enabled)

    @Slot()
    def _cleanup_worker(self) -> None:
        self._worker = None
        self._thread = None
        if self._dev_build_id:
            QTimer.singleShot(0, self._finish_dev_session)

    def _set_status(self, text: str) -> None:
        self.status_label.setText(f"● {text}")

    def _log_activity(self, text: str) -> None:
        self.activity_view.appendPlainText(text)

    # ------------------------------------------------------------------ routing / monitoring
    def _account_specs(self) -> dict[str, list[tuple[str, str]]]:
        specs: dict[str, list[tuple[str, str]]] = {}
        for key in ("groq", "gemini", "cerebras", "nvidia", "mistral", "vaaya", "openrouter", "custom"):
            try:
                specs[key] = self._credentials.accounts(display_name(key))
            except (CredentialStoreError, AttributeError):  # vault unavailable: main keys only
                specs[key] = []
        return specs

    def _fallback_specs(self, selected: str) -> list[tuple[str, str, str]]:
        """Backup providers in priority order: (name, model, api_key). Providers without a key are skipped."""
        specs: list[tuple[str, str, str]] = []
        defaults = {"groq": GroqProvider.DEFAULT_MODEL, "gemini": GeminiProvider.DEFAULT_MODEL,
                    "cerebras": CerebrasProvider.DEFAULT_MODEL,
                    "nvidia": NvidiaProvider.DEFAULT_MODEL,
                    "mistral": MistralProvider.DEFAULT_MODEL,
                    "vaaya": VaayaProvider.DEFAULT_MODEL,
                    "openrouter": OpenRouterProvider.DEFAULT_MODEL,
                    "freellmpool": FreeLLMPoolProvider.DEFAULT_MODEL,
                    "pollinations": PollinationsProvider.DEFAULT_MODEL,
                    "aihorde": AiHordeProvider.DEFAULT_MODEL,
                    "custom": CustomOpenAIProvider.DEFAULT_MODEL,
                    "ollama": OllamaProvider.DEFAULT_MODEL}
        for key in self._routing.order_for(selected)[1:]:
            name = display_name(key)
            model = self._settings.value(f"model/{key}", defaults[key], type=str).strip() or defaults[key]
            if key in {"ollama", "freellmpool", "pollinations", "aihorde"}:
                default_key = "0000000000" if key == "aihorde" else ("local" if key == "freellmpool" else "")
                specs.append((name, model, default_key))
                continue
            try:
                api_key = self._credentials.get(name)
            except CredentialStoreError:
                api_key = ""
            if not api_key:
                env_map = {
                    "groq": "GROQ_API_KEY", "gemini": "GEMINI_API_KEY",
                    "cerebras": "CEREBRAS_API_KEY", "nvidia": "NVIDIA_API_KEY",
                    "mistral": "MISTRAL_API_KEY", "vaaya": "VAAYA_API_KEY",
                    "openrouter": "OPENROUTER_API_KEY", "custom": "CUSTOM_OPENAI_API_KEY",
                }
                api_key = os.getenv(env_map.get(key, ""), "").strip()
            if api_key or key == "custom":
                specs.append((name, model, api_key))
            else:
                self._log_activity(f"{name} بدون کلید API است و به‌عنوان مسیر پشتیبان استفاده نمی‌شود.")
        return specs

    def _init_monitoring_ui(self) -> None:
        self._update_model_bar()
        if not self._settings.value("ui/clean_layout", False, type=bool):
            self._settings.setValue("ui/clean_layout", True)
            self._monitor_config.panel_expanded = False
        self._apply_panel_visibility(self._monitor_config.panel_expanded)
        self._refresh_monitor_view()
        self._monitor.start()

    def _update_model_bar(self) -> None:
        if hasattr(self, "model_bar"):
            provider = self.provider_combo.currentText()
            model = self.model_edit.currentText().strip() or "—"
            self.model_bar.set_model(provider, model)
            providers = [self.provider_combo.itemText(i) for i in range(self.provider_combo.count())]
            models = [self.model_edit.itemText(i) for i in range(self.model_edit.count())]
            self.model_bar.sync_choices(providers, provider, models, self.model_edit.currentText())

    def _apply_panel_visibility(self, expanded: bool) -> None:
        self.monitor_panel.setVisible(expanded)
        self.model_bar.set_expanded(expanded)

    def _toggle_monitor_panel(self) -> None:
        expanded = not self.monitor_panel.isVisible()
        if expanded and self.width() < 1520:
            if hasattr(self, "actions_panel") and self.actions_panel.isVisible():
                self.actions_panel.setVisible(False)
                self.actions_toggle_button.setChecked(False)
            if hasattr(self, "browser_panel") and self.browser_panel.isVisible():
                self.browser_panel.setVisible(False)
        self._apply_panel_visibility(expanded)
        self._monitor_config.panel_expanded = expanded
        self._settings.setValue("monitor/config", self._monitor_config.to_json())
        self.routing_settings._panel_expanded = expanded

    @Slot(object)
    def _on_monitor_snapshot(self, snapshot: MonitorSnapshot) -> None:
        self._last_snapshot = snapshot
        online = snapshot.connectivity.online if snapshot.connectivity is not None else None
        self.model_bar.set_network(online)
        if self.monitor_panel.isVisible():
            self._refresh_monitor_view()

    def _refresh_monitor_view(self) -> None:
        provider = self._active_provider or self.provider_combo.currentText()
        values = format_snapshot(
            self._last_snapshot, usage=self._usage.summary(), rate_limit_text=self._usage.rate_limit_text(provider),
            agent_state=self._agent_state, cooldowns=self._router_state.cooldown.snapshot(),
            public_ip_enabled=self._monitor_config.public_ip_lookup)
        if not self._monitor_config.enabled:
            for key in ("internet", "speed", "vpn", "ip_local", "ip_public", "country_isp", "cpu_ram", "gpu"):
                values[key] = "پایش غیرفعال است"
        self.monitor_panel.update_values(values)
        snap = self._last_snapshot
        if snap is not None and self._monitor_config.enabled:
            sysm = snap.system
            gpu = sysm.gpus[0] if sysm is not None and sysm.gpus else None
            vram = (gpu.memory_used_mb / gpu.memory_total_mb * 100
                    if gpu is not None and gpu.memory_used_mb is not None and gpu.memory_total_mb else None)
            self.monitor_panel.update_gauges(
                cpu=sysm.cpu_percent if sysm else None, ram=sysm.ram_percent if sysm else None,
                gpu=gpu.utilization_percent if gpu else None, vram=vram, down_bps=snap.down_bps)

    @Slot(str, str, str)
    def _on_route_event(self, kind: str, target: str, text: str) -> None:
        self._log_activity(text)
        if kind in {"failover", "cooldown_skip"}:
            self.model_bar.set_route_note(f"⚠ پشتیبان فعال: {display_name(target)}")
        elif kind == "triage":
            self.model_bar.set_route_note(f"🧠 انتخاب هوشمند: {display_name(target)}")
        elif kind == "recovered":
            self.model_bar.set_route_note("")
        self._refresh_monitor_view()

    @Slot(str)
    def _on_agent_state(self, text: str) -> None:
        self._agent_state = text
        if self.monitor_panel.isVisible():
            self._refresh_monitor_view()

    @Slot(object)
    def _on_request_finished(self, record: dict) -> None:
        self._active_provider = str(record.get("provider") or "")
        self._log_activity(
            f"زمان‌بندی: کل {record.get('total_ms', 0):.0f}ms | مدل {record.get('model_ms', 0):.0f}ms | "
            f"توکن {record.get('tokens_in', 0)}/{record.get('tokens_out', 0)} | "
            f"Failover {record.get('failover_count', 0)} | {record.get('provider', '')}/{record.get('model', '')}")
        self._refresh_monitor_view()

    def _on_routing_settings_changed(self) -> None:
        self._routing = self.routing_settings.routing_config()
        self._monitor_config = self.routing_settings.monitor_config()
        self._monitor_config.panel_expanded = self.monitor_panel.isVisible()
        self._settings.setValue("routing/config", self._routing.to_json())
        self._settings.setValue("monitor/config", self._monitor_config.to_json())
        self._monitor.update_config(self._monitor_config)
        self._refresh_monitor_view()

    # ------------------------------------------------------------------ self-development
    def _upgrade_manager(self) -> UpgradeManager:
        return UpgradeManager(self._workspace, _project_root())

    def _agent_busy(self) -> bool:
        return bool(self._thread and self._thread.isRunning())

    def _refresh_upgrades(self) -> None:
        manager = self._upgrade_manager()
        self.upgrade_panel.set_candidates(manager.candidates(), __version__,
                                          any(not b.get("rolled_back") for b in manager.backups()))

    def _confirm_started_ok(self) -> None:
        """The updated app reached a running state: disarm the launcher's automatic rollback."""
        if self._upgrade_manager().confirm_pending():
            self._log_activity("به‌روزرسانی اخیر با موفقیت راه‌اندازی شد و نهایی شد.")

    def _request_self_development(self, request: str) -> None:
        if self._agent_busy():
            QMessageBox.information(self, "Agent مشغول است", "تا پایان درخواست جاری صبر کن.")
            return
        self.prompt_edit.setPlainText(
            "می‌خواهم خودت را توسعه بدهی. درخواست من:\n" + request +
            "\n\nطبق روال خودارتقا عمل کن: prepare_self_upgrade، مطالعهٔ کد نسخهٔ مرحله‌بندی‌شده، "
            "ویرایش با replace_in_upgrade_file/write_upgrade_file، افزودن یا به‌روزرسانی تست‌ها و در پایان "
            "validate_package_upgrade. اگر تست‌ها شکست خوردند، علت را اصلاح کن. در آخر بگو چه چیزی تغییر کرد؛ "
            "اعمال نهایی را من از تب «توسعهٔ Agent» انجام می‌دهم.")
        self.main_tabs.setCurrentIndex(0)
        self._start_agent()

    def _review_and_apply_upgrade(self, build_id: str) -> None:
        if self._agent_busy():
            QMessageBox.information(self, "Agent مشغول است", "اعمال تغییرات فقط وقتی ممکن است که Agent در حال کار نباشد.")
            return
        manager = self._upgrade_manager()
        plan = manager.plan(build_id)
        if UpgradeReviewDialog(manager, plan, self).exec() != QDialog.DialogCode.Accepted:
            return
        result = manager.apply(build_id)
        self._log_activity(("به‌روزرسانی اعمال شد: " if result.ok else "اعمال به‌روزرسانی ناموفق: ") + result.message)
        self._refresh_upgrades()
        self.upgrade_panel.set_status(result.message)
        if not result.ok:
            QMessageBox.critical(self, "اعمال نشد", result.message)
            return
        answer = QMessageBox.question(
            self, "راه‌اندازی مجدد", result.message + "\n\nبرنامه الان دوباره راه‌اندازی شود تا نسخهٔ جدید فعال شود؟")
        if answer == QMessageBox.StandardButton.Yes:
            self._restart_application()

    def _rollback_last_update(self) -> None:
        if self._agent_busy():
            QMessageBox.information(self, "Agent مشغول است", "تا پایان درخواست جاری صبر کن.")
            return
        if QMessageBox.question(self, "بازگردانی", "فایل‌ها به حالت پیش از آخرین به‌روزرسانی برمی‌گردند. ادامه می‌دهی؟") \
                != QMessageBox.StandardButton.Yes:
            return
        result = self._upgrade_manager().rollback()
        self._log_activity("بازگردانی: " + result.message)
        self._refresh_upgrades()
        self.upgrade_panel.set_status(result.message)
        if result.ok and QMessageBox.question(self, "راه‌اندازی مجدد", result.message + "\nالان راه‌اندازی مجدد شود؟") \
                == QMessageBox.StandardButton.Yes:
            self._restart_application()

    def _restart_application(self) -> None:
        project = _project_root()
        exe = Path(sys.executable)
        windowless = exe.with_name("pythonw.exe")
        interpreter = windowless if os.name == "nt" and windowless.is_file() else exe
        QProcess.startDetached(str(interpreter), [str(project / "launch.py")], str(project))
        self.close()

    def _show_request_history(self) -> None:
        rows = self._services.store.list_request_metrics(200)
        RequestHistoryDialog(rows, self).exec()

    # ------------------------------------------------------------------ 0.26.0 Codex-style features
    def _setup_shortcuts(self) -> None:
        QShortcut(QKeySequence("Ctrl+K"), self, activated=self._open_command_palette)
        QShortcut(QKeySequence("Ctrl+Shift+Esc"), self, activated=self._emergency_stop)
        QShortcut(QKeySequence("Ctrl+N"), self, activated=self._new_conversation)

    def _setup_tray(self) -> None:
        try:
            if QSystemTrayIcon.isSystemTrayAvailable():
                self._tray_icon = QSystemTrayIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_ComputerIcon), self)
                self._tray_icon.setToolTip(f"Desk Pilot {__version__}")
                self._tray_icon.show()
        except Exception:
            self._tray_icon = None

    def _notify_tray(self, title: str, message: str) -> None:
        if self._tray_icon is not None:
            try:
                self._tray_icon.showMessage(title, message, QSystemTrayIcon.MessageIcon.Information, 4000)
            except Exception:
                pass

    def _open_command_palette(self) -> None:
        commands = [
            ("گفتگوی جدید", "Ctrl+N", self._new_conversation),
            ("توقف اضطراری همه‌چیز", "Ctrl+Shift+Esc", self._emergency_stop),
            ("نمایش / پنهان پنل مرورگر وب", "", self._toggle_browser_panel),
            ("نمایش / پنهان پنل اقدامات و تغییرات", "", self._toggle_actions_panel),
            ("نمایش / پنهان نوار پایش زنده", "", self._toggle_monitor_panel),
            ("تغییر حالت کنترل دسکتاپ", "", self._toggle_desktop_control),
            ("تغییر حالت کوچک شناور (Mini Mode)", "", self._toggle_mini_mode),
            ("باز کردن تنظیمات", "", lambda: self.main_tabs.setCurrentIndex(1)),
            ("باز کردن تب توسعهٔ Agent", "", lambda: self.main_tabs.setCurrentIndex(2)),
            ("باز کردن تب فایل‌ها و Workspace", "", lambda: self.main_tabs.setCurrentIndex(3)),
            ("بررسی اتصال و تازه‌سازی مدل‌ها", "", self._check_connection),
            ("کپی آخرین پاسخ", "", self._copy_last_reply),
            ("بازگردانی همهٔ تغییرات آخرین کار", "", self._rollback_all_checkpoint),
        ]
        dialog = CommandPaletteDialog(commands, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            dialog.execute_selected()

    def _attach_ui_bridges(self) -> None:
        if hasattr(self, "browser_panel"):
            self._services.browser_session.ui_bridge = self.browser_panel.bridge

    def _toggle_browser_panel(self) -> None:
        visible = not self.browser_panel.isVisible()
        self.browser_panel.setVisible(visible)

    def _on_browser_panel_visibility(self, visible: bool) -> None:
        if hasattr(self, "browser_toggle_button"):
            self.browser_toggle_button.setChecked(visible)
        if visible:
            if self.width() < 1520:
                if hasattr(self, "monitor_panel") and self.monitor_panel.isVisible():
                    self._apply_panel_visibility(False)
                if hasattr(self, "actions_panel") and self.actions_panel.isVisible():
                    self.actions_panel.setVisible(False)
                    self.actions_toggle_button.setChecked(False)
            if not self.isMaximized() and self.width() < 1260:
                self.resize(max(self.width(), 1260), self.height())

    def _toggle_actions_panel(self) -> None:
        visible = not self.actions_panel.isVisible()
        if visible and self.width() < 1520:
            if hasattr(self, "browser_panel") and self.browser_panel.isVisible():
                self.browser_panel.setVisible(False)
            if hasattr(self, "monitor_panel") and self.monitor_panel.isVisible():
                self._apply_panel_visibility(False)
        self.actions_panel.setVisible(visible)
        self.actions_toggle_button.setChecked(visible)

    def _toggle_desktop_control(self) -> None:
        turning_on = not self._services.desktop_control.is_enabled()
        if turning_on:
            answer = QMessageBox.warning(
                self, "روشن‌کردن حالت کنترل دسکتاپ",
                "با روشن‌کردن این حالت، Agent اجازهٔ خواندن فهرست پنجره‌ها، گرفتن اسکرین‌شات، "
                "خواندن/نوشتن کلیپ‌بورد و ارسال کلیک/تایپ (با تأیید شما) را خواهد داشت.\n\n"
                "در هر لحظه با Ctrl+Shift+Esc یا دکمهٔ «توقف اضطراری» می‌توانید همه‌چیز را متوقف کنید.\n\n"
                "روشن شود؟",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                self.desktop_mode_button.setChecked(False)
                return
        self._services.desktop_control.set_enabled(turning_on)
        self.desktop_mode_button.setChecked(turning_on)
        self.desktop_mode_button.setText("کنترل دسکتاپ: روشن" if turning_on else "کنترل دسکتاپ: خاموش")
        self._log_activity("حالت کنترل دسکتاپ روشن شد." if turning_on else "حالت کنترل دسکتاپ خاموش شد.")

    def _emergency_stop(self) -> None:
        self._services.desktop_control.trigger_emergency_stop()
        self.desktop_mode_button.setChecked(False)
        self.desktop_mode_button.setText("کنترل دسکتاپ: خاموش")
        if self._worker is not None:
            self._worker.cancel_event.set()
        self._set_status("توقف اضطراری فعال شد")
        self._log_activity("توقف اضطراری (Ctrl+Shift+Esc): کنترل دسکتاپ خاموش و اجرای فعال متوقف شد.")

    def _on_desktop_preview(self, description: str) -> None:
        self._log_activity("پیش‌نمایش اقدام دسکتاپ: " + description)

    def _toggle_mini_mode(self) -> None:
        self._mini_mode = not self._mini_mode
        self.mini_mode_button.setChecked(self._mini_mode)
        if self._mini_mode:
            self._saved_geometry = self.saveGeometry()
            self.conversation_sidebar.setVisible(False)
            self.monitor_panel.setVisible(False)
            self.actions_panel.setVisible(False)
            self.browser_panel.setVisible(False)
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
            self.setMinimumSize(420, 360)
            self.resize(480, 520)
            self.show()
        else:
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, False)
            self.setMinimumSize(900, 640)
            self.conversation_sidebar.setVisible(True)
            if self._saved_geometry is not None:
                self.restoreGeometry(self._saved_geometry)
            self.show()

    def _on_files_dropped(self, paths: list[str]) -> None:
        self._offer_access(paths)
        joined = "\n".join(f"`{p}`" for p in paths)
        current = self.prompt_edit.toPlainText().strip()
        self.prompt_edit.setPlainText((current + "\n" + joined).strip() if current else joined)

    def _copy_last_reply(self) -> None:
        if not self._last_assistant_reply:
            return
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(self._last_assistant_reply)
            self._set_status("پاسخ آخر کپی شد")

    def _edit_last_prompt(self) -> None:
        if self._last_user_prompt:
            self.prompt_edit.setPlainText(self._last_user_prompt)
            self.prompt_edit.setFocus()

    @Slot(object)
    def _on_action_event(self, payload: dict) -> None:
        kind = payload.get("kind")
        tool = str(payload.get("tool", ""))
        if kind == "tool_start":
            self._action_step_count += 1
            self.actions_toggle_button.setText(f"⚡ اقدامات ({self._action_step_count})")
            args = payload.get("arguments") or {}
            summary = str(
                args.get("path") or args.get("output_path") or args.get("url")
                or args.get("query") or args.get("target") or args.get("command")
                or args.get("pattern") or args.get("server") or args.get("action") or ""
            )
            self.actions_panel.start_action(tool, summary)
        elif kind == "tool_done":
            self.actions_panel.finish_action(
                tool, bool(payload.get("ok")), str(payload.get("status", "")),
                float(payload.get("duration_ms", 0.0)), str(payload.get("output", "")),
                str(payload.get("diff", "")),
            )
            if payload.get("steps"):
                self.actions_panel.set_plan(payload["steps"])

    @Slot(str)
    def _on_stream_chunk(self, chunk: str) -> None:
        self.stream_preview.setVisible(True)
        self.stream_preview.setText((self.stream_preview.text() + chunk)[-2000:])

    def _update_session_diff(self) -> None:
        if not self._last_checkpoint_id:
            return
        try:
            diff_text = self._services.checkpoints.diff_since(self._last_checkpoint_id)
            self.actions_panel.set_session_diff(diff_text, can_rollback=bool(diff_text.strip()))
        except Exception:
            pass

    def _rollback_all_checkpoint(self) -> None:
        if not self._last_checkpoint_id:
            QMessageBox.information(self, "نقطهٔ بازگشت", "نقطهٔ بازگشتی برای این نشست وجود ندارد.")
            return
        answer = QMessageBox.question(
            self, "بازگردانی همهٔ تغییرات",
            "همهٔ تغییرات انجام‌شده از شروع آخرین کار به حالت قبل برمی‌گردند. ادامه می‌دهی؟",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        ok, msg = self._services.checkpoints.rollback_all(self._last_checkpoint_id)
        self._log_activity("بازگردانی همه: " + msg)
        if ok:
            self.actions_panel.set_session_diff("", can_rollback=False)
            QMessageBox.information(self, "بازگردانی انجام شد", msg)
        else:
            QMessageBox.warning(self, "بازگردانی ناموفق", msg)

    def _on_autonomy_changed(self) -> None:
        val = self.autonomy_combo.currentData()
        if val:
            level = AutonomyLevel(str(val))
            self._services.permissions.set_autonomy(level)
            self._settings.setValue("autonomy/level", level.value)

    def _planner_spec(self) -> tuple[str, str, str] | None:
        if not hasattr(self, "planner_enable_check") or not self.planner_enable_check.isChecked():
            return None
        p_name = self.planner_provider_combo.currentText()
        p_model = self.planner_model_edit.text().strip()
        if not p_model:
            return None
        try:
            p_key = self._credentials.get(p_name)
        except CredentialStoreError:
            p_key = ""
        if p_name not in KEYLESS_PROVIDERS and p_name != "Custom" and not p_key:
            return None
        return (p_name, p_model, p_key)

    def _filter_conversation_sidebar(self, _text: str = "") -> None:
        if not hasattr(self, "conversation_list"):
            return
        needle = self.history_search_edit.text().strip().casefold() if hasattr(self, "history_search_edit") else ""
        self.conversation_list.clear()
        for i in range(1, self.conversation_combo.count()):
            title = self.conversation_combo.itemText(i)
            cid = self.conversation_combo.itemData(i)
            if needle and needle not in title.casefold():
                continue
            item = QListWidgetItem(title)
            item.setData(Qt.ItemDataRole.UserRole, cid)
            self.conversation_list.addItem(item)

    def _on_sidebar_conversation_clicked(self, item: QListWidgetItem) -> None:
        cid = item.data(Qt.ItemDataRole.UserRole)
        if cid:
            self._load_conversation(str(cid))

    def _restore_extra_folders(self) -> None:
        raw = self._settings.value("folders/extra", "", type=str)
        folders: list[AllowedFolder] = []
        if raw:
            try:
                items = json.loads(raw)
            except ValueError:
                items = []
            if isinstance(items, list):
                for entry in items:
                    if isinstance(entry, dict):
                        parsed = AllowedFolder.from_dict(entry)
                        if parsed is not None:
                            folders.append(parsed)
        if not self._settings.value("folders/default_user_read_seeded", False, type=bool):
            existing = {f.path.resolve() for f in folders}
            for sub in ("Desktop", "Documents", "Downloads", "Pictures"):
                candidate = Path.home() / sub
                if candidate.is_dir() and candidate.resolve() not in existing:
                    folders.append(AllowedFolder(candidate.resolve(), FolderAccessMode.READ_ONLY, sub))
                    existing.add(candidate.resolve())
            self._settings.setValue("folders/default_user_read_seeded", True)
        self._services.workspace.set_extra_folders(folders)
        self._save_extra_folders()

    def _save_extra_folders(self) -> None:
        extras = [f.to_dict() for f in self._services.workspace.allowed_folders()[1:]]
        self._settings.setValue("folders/extra", json.dumps(extras, ensure_ascii=False))

    def _refresh_folders_table(self) -> None:
        if not hasattr(self, "folders_table"):
            return
        folders = self._services.workspace.allowed_folders()
        self.folders_table.setRowCount(len(folders))
        for r, folder in enumerate(folders):
            mode_fa = "خواندن و نوشتن" if folder.mode == FolderAccessMode.READ_WRITE else "فقط‌خواندن"
            self.folders_table.setItem(r, 0, QTableWidgetItem(str(folder.path)))
            self.folders_table.setItem(r, 1, QTableWidgetItem(mode_fa))
            self.folders_table.setItem(r, 2, QTableWidgetItem(folder.label))

    def _add_allowed_folder(self, mode: FolderAccessMode) -> None:
        selected = QFileDialog.getExistingDirectory(self, "انتخاب پوشهٔ مجاز", str(self._workspace))
        if not selected:
            return
        try:
            self._services.workspace.add_folder(selected, mode)
            self._save_extra_folders()
            self._refresh_folders_table()
        except Exception as exc:
            QMessageBox.critical(self, "خطا در افزودن پوشه", str(exc))

    def _refresh_memory_and_skills(self) -> None:
        if hasattr(self, "actions_panel") and hasattr(self._services, "memory_store"):
            self.actions_panel.set_memory_and_skills(
                self._services.memory_store.list_all(),
                self._services.skill_library.list_skills(),
            )

    def _delete_memory_item(self, key: str) -> None:
        if self._services.memory_store.delete(key):
            self._refresh_memory_and_skills()

    def _delete_skill_item(self, slug: str) -> None:
        if self._services.skill_library.delete_skill(slug):
            self._refresh_memory_and_skills()

    def _remove_selected_folder(self) -> None:
        row = self.folders_table.currentRow()
        if row <= 0:  # row 0 is primary workspace
            return
        item = self.folders_table.item(row, 0)
        if item and self._services.workspace.remove_folder(item.text()):
            self._save_extra_folders()
            self._refresh_folders_table()

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._thread and self._thread.isRunning():
            QMessageBox.warning(self, "در حال اجرا", "تا پایان درخواست جاری صبر کن و سپس برنامه را ببند.")
            event.ignore()
            return
        self._monitor.stop()
        if hasattr(self, "_automation_timer"):
            self._automation_timer.stop()
        try:
            self._services.mcp_manager.close_all()
            self._services.bg_tasks.stop_all()
            self._services.browser_session.close()
        except Exception:
            pass
        if self._tray_icon is not None:
            self._tray_icon.hide()
        event.accept()

    def _revert_single_file(self, rel_path: str) -> None:
        if not self._last_checkpoint_id:
            QMessageBox.information(self, "نقطهٔ بازگشت", "نقطهٔ بازگشتی برای این نشست وجود ندارد.")
            return
        try:
            ok, msg = self._services.checkpoints.revert_file(self._last_checkpoint_id, rel_path)
            if ok:
                self._log_activity(msg)
                diff_text = self._services.checkpoints.diff_since(self._last_checkpoint_id)
                self.actions_panel.set_session_diff(diff_text, can_rollback=bool(diff_text.strip()))
            else:
                QMessageBox.warning(self, "بازگردانی ناموفق", msg)
        except Exception as exc:
            QMessageBox.warning(self, "بازگردانی ناموفق", str(exc))

    def _check_due_automations(self) -> None:
        if self._thread and self._thread.isRunning():
            return
        try:
            due = self._services.automations.due_jobs()
        except Exception:
            return
        if not due:
            return
        job = due[0]
        self._services.automations.mark_ran(job.job_id, "triggered")
        self._log_activity(f"⏰ اجرای اتوماسیون زمان‌بندی‌شده: {job.name}")
        self._notify_tray("اتوماسیون Desk Pilot", f"اجرای خودکار: {job.name}")
        self.prompt_edit.setPlainText(job.prompt)
        self._start_agent()


def main() -> int:
    log_path = configure_logging()
    trace.install()
    trace.event("app_start", version=__version__, python=sys.version, platform=sys.platform, log=str(log_path))
    app = QApplication(sys.argv)
    app.setApplicationName("Desk Pilot")
    window = MainWindow()
    window.show()
    return app.exec()
