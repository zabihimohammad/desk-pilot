"""Failover-aware model routing.

A failover can only happen *inside* one model request. Tools are executed by the agent loop
after a response has been received, so a switch can never re-run a tool or repeat an operation
that has side effects; completed tool results simply travel along in the conversation history.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from threading import Event, RLock, Thread
from typing import Any

from my_ai_agent.core.models.base import ModelRequest, ModelResponse
from my_ai_agent.core.routing.config import display_name
from my_ai_agent.core.routing.cooldown import CooldownTracker
from my_ai_agent.core.routing.errors import FailureKind, PreflightFailure, classify_error
from my_ai_agent.core.routing.history import normalize_history

logger = logging.getLogger("my_ai_agent.routing")

Preflight = Callable[[], "tuple[FailureKind, str] | None"]


@dataclass(slots=True)
class Candidate:
    key: str
    provider: Any
    model: str
    supports_tools: Callable[[], bool] | bool = True
    preflight: Preflight | None = None
    account: str = ""  # extra account/project of the same provider; "" is the main key

    @property
    def cooldown_id(self) -> str:
        return f"{self.key}:{self.account}" if self.account else self.key

    def tools_allowed(self) -> bool:
        try:
            return bool(self.supports_tools() if callable(self.supports_tools) else self.supports_tools)
        except Exception:  # capability probing must never break a request
            logger.exception("Capability check failed for %s", self.key)
            return False


@dataclass(frozen=True, slots=True)
class RouteEvent:
    type: str                      # failover | cooldown_skip | recovered | no_tools
    from_key: str | None
    to_key: str | None
    to_model: str | None
    failure_kind: str
    reason: str
    cooldown_seconds: float = 0.0

    def describe(self) -> str:
        src = display_name(self.from_key) if self.from_key else "—"
        dst = display_name(self.to_key) if self.to_key else "—"
        if self.type == "failover":
            tail = f" | استراحت {src}: {self.cooldown_seconds:.0f} ثانیه" if self.cooldown_seconds else ""
            return f"سوییچ Provider: {src} → {dst} | دلیل: {self.reason}{tail}"
        if self.type == "cooldown_skip":
            return f"{src} در حالت استراحت است ({self.reason})؛ این درخواست با {dst} ادامه می‌یابد."
        if self.type == "recovered":
            return f"بازگشت به Provider اصلی: {dst} دوباره در دسترس است."
        return self.reason


@dataclass(frozen=True, slots=True)
class AttemptRecord:
    key: str
    model: str
    ok: bool
    failure_kind: str | None
    reason: str
    latency_ms: float


@dataclass(slots=True)
class RoutedResponse:
    response: ModelResponse
    candidate: Candidate
    attempts: list[AttemptRecord]
    events: list[RouteEvent]
    latency_ms: float
    tools_disabled: bool
    served_by_primary: bool

    @property
    def failover_count(self) -> int:
        return sum(1 for event in self.events if event.type in {"failover", "cooldown_skip"})


MAX_RATE_WAIT = 30.0  # seconds


class RouterCancelled(RuntimeError):
    pass


class RouterExhausted(RuntimeError):
    """Every eligible provider failed; ``attempts`` lists what happened to each of them."""

    def __init__(self, attempts: list[AttemptRecord]) -> None:
        details = "؛ ".join(f"{display_name(a.key)}: {a.reason}" for a in attempts if not a.ok)
        super().__init__("همهٔ مسیرهای ممکن شکست خوردند. " + details)
        self.attempts = attempts


@dataclass(slots=True)
class RouterState:
    """State shared by successive requests: cooldowns and who served the last response."""

    cooldown: CooldownTracker = field(default_factory=CooldownTracker)
    last_served: str | None = None
    _lock: RLock = field(default_factory=RLock, repr=False)


def _annotate(exc: BaseException, attempts: list[AttemptRecord], events: list[RouteEvent]) -> None:
    """Attach routing details to an exception so telemetry can still record them."""
    try:
        exc.route_attempts = list(attempts)  # type: ignore[attr-defined]
        exc.route_events = list(events)      # type: ignore[attr-defined]
    except Exception:  # exotic exception types without a __dict__
        pass


def _short(exc: BaseException, limit: int = 220) -> str:
    text = " ".join(str(exc).split())
    return text[:limit] + ("…" if len(text) > limit else "")


def _call(provider, request: ModelRequest, cancelled: Event | None) -> ModelResponse:
    """provider.generate that returns control as soon as the user presses Stop.

    The HTTP request cannot be aborted, so it finishes on a background thread and its result is discarded.
    No tool runs from a discarded response.
    """
    if cancelled is None:
        return provider.generate(request)
    done: Event = Event()
    box: dict = {}

    def work() -> None:
        try:
            box["result"] = provider.generate(request)
        except BaseException as exc:  # re-raised on the caller's thread
            box["error"] = exc
        finally:
            done.set()

    Thread(target=work, name="model-request", daemon=True).start()
    while not done.wait(0.1):
        if cancelled.is_set():
            raise RouterCancelled("cancelled")
    if "error" in box:
        raise box["error"]
    return box["result"]


def _generate_with_tool_retry(cand: Candidate, request: ModelRequest, cancelled: Event | None) -> ModelResponse:
    """Retry once when the provider itself rejects the model's tool call (Groq: ``tool_use_failed``).

    No response reached the agent, so nothing has been executed and repeating the call is safe.
    """
    try:
        return _call(cand.provider, request, cancelled)
    except RouterCancelled:
        raise
    except Exception as exc:
        if str(getattr(exc, "error_code", "")) != "tool_use_failed" or (cancelled and cancelled.is_set()):
            raise
        logger.warning("%s rejected a tool call; retrying once", cand.key)
        names = ", ".join(t["function"]["name"] for t in request.tools) or "none"
        note = {"role": "user", "content": (
            "[Automatic note] Your previous tool call was rejected as invalid. "
            f"Use only these exact tool names, with valid JSON arguments: {names}.")}
        return _call(cand.provider, ModelRequest(
            model=request.model, messages=[*request.messages, note],
            tools=request.tools, temperature=request.temperature), cancelled)


class ProviderRouter:
    def __init__(self, candidates: list[Candidate], *, state: RouterState | None = None,
                 auto_failover: bool = True, on_event: Callable[[RouteEvent], None] | None = None,
                 clock: Callable[[], float] = time.perf_counter) -> None:
        if not candidates:
            raise ValueError("At least one candidate provider is required.")
        self.candidates = list(candidates)
        self.state = state or RouterState()
        self.auto_failover = auto_failover
        self._on_event = on_event
        self._clock = clock
        self._announced: set[str] = set()

    @property
    def primary(self) -> Candidate:
        return self.candidates[0]

    def _emit(self, event: RouteEvent, bucket: list[RouteEvent]) -> None:
        bucket.append(event)
        logger.info(event.describe())
        if self._on_event is not None:
            try:
                self._on_event(event)
            except Exception:
                logger.exception("Route event observer failed")

    def _ready(self, events: list[RouteEvent]) -> list[Candidate]:
        if not self.auto_failover:
            # An explicit choice of provider and model is never replaced; its other accounts may serve it.
            pool = [c for c in self.candidates
                    if c.key == self.primary.key and c.model == self.primary.model]
        else:
            pool = self.candidates
        cooldown = self.state.cooldown
        ready = [c for c in pool if not cooldown.is_cooling(c.cooldown_id)]
        for cand in pool:
            if cand in ready or cand.cooldown_id in self._announced:
                continue
            self._announced.add(cand.cooldown_id)
            left = cooldown.remaining(cand.cooldown_id)
            target = ready[0] if ready else None
            if cand is self.primary and target is not None:
                self._emit(RouteEvent(
                    "cooldown_skip", cand.key, target.key, target.model, "cooldown",
                    f"{left:.0f} ثانیه باقی‌مانده"), events)
        if not ready:
            # Everything is cooling down: still try the one that recovers first instead of failing blind.
            ready = [min(pool, key=lambda c: cooldown.remaining(c.cooldown_id))]
        return ready

    def generate(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None,
                 temperature: float = 0.2, *, cancelled: Event | None = None) -> RoutedResponse:
        tools = list(tools or [])
        events: list[RouteEvent] = []
        attempts: list[AttemptRecord] = []
        ready = self._ready(events)
        last_exc: BaseException | None = None

        skipped: set[str] = set()
        for index, cand in enumerate(ready):
            if cand.key in skipped:
                continue
            if cancelled is not None and cancelled.is_set():
                raise RouterCancelled("cancelled")
            started = self._clock()
            tools_for: list[dict[str, Any]] = []
            try:
                failure = cand.preflight() if cand.preflight else None
                if failure is not None:
                    raise PreflightFailure(failure[0], failure[1])
                tools_for = tools if tools and cand.tools_allowed() else []
                request = ModelRequest(model=cand.model, messages=normalize_history(messages, cand.key),
                                       tools=tools_for, temperature=temperature)
                try:
                    response = _generate_with_tool_retry(cand, request, cancelled)
                except Exception as exc:
                    # A per-minute limit that clears in seconds: waiting beats a slow fallback.
                    limit = classify_error(exc)
                    wait = limit.retry_after
                    mid_task = any(m.get("role") == "tool" for m in messages)
                    # Another account of this provider is better than waiting: switch to it at once.
                    spare = any(c.key == cand.key for c in ready[index + 1:])
                    if spare or not mid_task or limit.kind is not FailureKind.RATE_LIMIT or not wait or wait > MAX_RATE_WAIT:
                        raise
                    self._emit(RouteEvent("waiting", cand.key, cand.key, cand.model, limit.kind.value,
                                          f"محدودیت نرخ؛ {wait:.0f} ثانیه صبر و تلاش دوباره…", wait), events)
                    if (cancelled or Event()).wait(wait + 0.5):
                        raise RouterCancelled("cancelled") from exc
                    response = _generate_with_tool_retry(cand, request, cancelled)
            except RouterCancelled:
                raise
            except Exception as exc:
                latency = (self._clock() - started) * 1000
                info = classify_error(exc)
                reason = f"{info.label}" + (f" (HTTP {info.status_code})" if info.status_code else "")
                attempts.append(AttemptRecord(cand.key, cand.model, False, info.kind.value,
                                              (f"[حساب {cand.account}] " if cand.account else "")
                                              + reason + " — " + _short(exc, 160), latency))
                logger.warning("Provider %s/%s failed: %s", cand.key, cand.model, reason)
                if not info.should_failover:
                    if len(attempts) == 1:
                        _annotate(exc, attempts, events)
                        raise  # configuration/request problem on the first choice: tell the user
                    last_exc = exc
                    continue  # a *fallback* with its own configuration problem is just skipped
                seconds = self.state.cooldown.mark_failure(cand.cooldown_id, info.kind, info.retry_after)
                last_exc = exc
                if info.kind is not FailureKind.RATE_LIMIT:
                    skipped.add(cand.key)  # outage or network: another account of this provider will not help
                nxt = next((c for c in ready[index + 1:] if c.key not in skipped), None)
                if nxt is not None:
                    self._emit(RouteEvent("failover", cand.key, nxt.key, nxt.model,
                                          info.kind.value,
                                          reason + (f" | حساب بعدی: {nxt.account or 'اصلی'}" if nxt.key == cand.key else ""),
                                          seconds), events)
                continue

            latency = (self._clock() - started) * 1000
            self.state.cooldown.mark_success(cand.cooldown_id)
            attempts.append(AttemptRecord(cand.key, cand.model, True, None, "ok", latency))
            with self.state._lock:
                previous = self.state.last_served
                self.state.last_served = cand.key
            if cand is self.primary and previous not in (None, cand.key):
                self._emit(RouteEvent("recovered", previous, cand.key, cand.model, "", "recovered"), events)
            disabled = bool(tools) and not tools_for
            if disabled:
                self._emit(RouteEvent(
                    "no_tools", None, cand.key, cand.model, "tools_unsupported",
                    f"مدل {cand.model} از فراخوانی ابزار پشتیبانی نمی‌کند؛ پاسخ بدون ابزار تولید شد."), events)
            return RoutedResponse(response, cand, attempts, events, latency, disabled,
                                  cand is self.primary)

        failed = [a for a in attempts if not a.ok]
        if len(failed) <= 1 and last_exc is not None:
            _annotate(last_exc, attempts, events)
            raise last_exc
        exhausted = RouterExhausted(attempts)
        _annotate(exhausted, attempts, events)
        raise exhausted from last_exc
