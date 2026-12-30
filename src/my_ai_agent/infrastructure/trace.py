"""Full activity trace: every model request/response, tool call, approval and agent run goes to the log.

Secrets are removed by the log formatter (RedactingFormatter); prompts and file contents are NOT removed.
"""
from __future__ import annotations

import functools
import importlib
import json
import logging
import sys
import threading
import time
from dataclasses import fields, is_dataclass

log = logging.getLogger("my_ai_agent.trace")
MAX_FIELD = 200_000  # one huge value (e.g. an image) must not flood the file
_depth = threading.local()

# (module, class, methods). Only methods defined on that class are wrapped.
_PROVIDERS = "my_ai_agent.infrastructure.providers."
TARGETS = [
    *((_PROVIDERS + "http_providers", name, ("generate", "generate_stream", "list_models"))
      for name in ("_JsonHttpProvider", "GroqProvider", "VaayaProvider", "CerebrasProvider",
                   "NvidiaProvider", "MistralProvider", "FreeLLMPoolProvider",
                   "PollinationsProvider", "AiHordeProvider", "OpenRouterProvider",
                   "CustomOpenAIProvider", "GeminiProvider")),
    (_PROVIDERS + "ollama_provider", "OllamaProvider", ("generate", "generate_stream", "list_models")),
    ("my_ai_agent.core.routing.router", "ProviderRouter", ("generate",)),
    ("my_ai_agent.core.agent", "AgentEngine", ("run",)),
    ("my_ai_agent.core.tools.execution", "ToolExecutionService", ("request", "approve", "reject")),
    ("my_ai_agent.core.upgrade.manager", "UpgradeManager", None),  # None: all public methods
]


def _plain(value, depth: int = 0):
    if isinstance(value, str):
        if value.startswith("data:image/") and ";base64," in value:
            head, b64 = value.split(";base64,", 1)
            return f"{head};base64,[{len(b64)} chars omitted]"
        return value if len(value) <= MAX_FIELD else value[:MAX_FIELD] + f"…[+{len(value) - MAX_FIELD} chars]"
    if value is None or isinstance(value, (int, float, bool)):
        return value
    if depth > 8:
        return "…"
    if isinstance(value, dict):
        return {str(k): _plain(v, depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_plain(v, depth + 1) for v in value]
    if is_dataclass(value) and not isinstance(value, type):
        return {f.name: _plain(getattr(value, f.name), depth + 1) for f in fields(value)}
    if callable(value):
        return "<callback>"
    return _plain(str(value), depth + 1)


def event(kind: str, level: int = logging.INFO, **data) -> None:
    """Write one event as a single JSON line. Never raises."""
    try:
        data = {"thread": threading.current_thread().name, **data}
        log.log(level, "%s %s", kind, json.dumps(_plain(data), ensure_ascii=False))
    except Exception:
        log.exception("Could not record event %s", kind)


def _wrap(label: str, func):
    @functools.wraps(func)
    def wrapper(self, *args, **kwargs):
        active = getattr(_depth, "active", None)
        if active is None:
            active = _depth.active = set()
        key = (id(self), func.__name__)
        if key in active:  # super().generate(): already being recorded
            return func(self, *args, **kwargs)
        active.add(key)
        name = f"{type(self).__name__}.{func.__name__}"
        if threading.current_thread().name in {"monitor-slow", "monitor-fast"}:
            return func(self, *args, **kwargs)
        started = time.monotonic()
        event("start " + name, args=args, kwargs=kwargs)
        try:
            result = func(self, *args, **kwargs)
        except BaseException as exc:
            if name == "OllamaProvider.list_models" and threading.current_thread().name == "monitor-slow":
                event("offline " + name, logging.DEBUG, seconds=round(time.monotonic() - started, 2))
                raise
            event("error " + name, logging.ERROR, seconds=round(time.monotonic() - started, 2),
                  error=f"{type(exc).__name__}: {exc}")
            log.debug("Traceback of %s", label, exc_info=True)
            raise
        else:
            event("end " + name, seconds=round(time.monotonic() - started, 2), result=result)
            return result
        finally:
            active.discard(key)

    wrapper._traced = True
    return wrapper


def install() -> None:
    """Wrap the targets and catch everything that would otherwise vanish. Safe to call twice."""
    for module_name, class_name, methods in TARGETS:
        try:
            cls = getattr(importlib.import_module(module_name), class_name)
        except (ImportError, AttributeError):
            log.warning("Trace target missing: %s.%s", module_name, class_name)
            continue
        for name in methods or [n for n in vars(cls) if not n.startswith("_")]:
            func = vars(cls).get(name)
            if callable(func) and not isinstance(func, (type, staticmethod, classmethod)) \
                    and not getattr(func, "_traced", False):
                setattr(cls, name, _wrap(f"{class_name}.{name}", func))

    previous, previous_thread = sys.excepthook, threading.excepthook

    def on_crash(kind, value, trace):
        log.critical("Uncaught exception", exc_info=(kind, value, trace))
        previous(kind, value, trace)

    def on_thread_crash(args):
        log.critical("Uncaught thread exception", exc_info=(args.exc_type, args.exc_value, args.exc_traceback))
        previous_thread(args)

    if not getattr(sys.excepthook, "_traced", False):
        on_crash._traced = True
        sys.excepthook, threading.excepthook = on_crash, on_thread_crash
    try:
        from PySide6.QtCore import qInstallMessageHandler

        qInstallMessageHandler(lambda _type, _context, message: log.warning("Qt: %s", message))
    except ImportError:
        pass
