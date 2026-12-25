"""Per-request timing and usage records (time, provider, tokens, tool durations, failovers)."""
from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime
from threading import RLock
from typing import Any
from uuid import uuid4


@dataclass(slots=True)
class ToolTiming:
    name: str
    duration_ms: float
    ok: bool
    status: str = "completed"       # completed | failed | denied


@dataclass(slots=True)
class GenerationTiming:
    provider: str
    model: str
    duration_ms: float
    ok: bool
    tokens_in: int = 0
    tokens_out: int = 0
    failure_kind: str | None = None
    detail: str = ""


@dataclass(slots=True)
class RequestRecord:
    request_id: str
    started_at: str                  # local time with UTC offset, ISO-8601
    provider: str = ""               # provider that produced the final answer (or last attempted)
    model: str = ""
    model_ms: float = 0.0            # time spent inside successful model calls
    tokens_in: int = 0
    tokens_out: int = 0
    total_ms: float = 0.0
    failover_count: int = 0
    failover_reasons: list[str] = field(default_factory=list)
    tool_timings: list[ToolTiming] = field(default_factory=list)
    generations: list[GenerationTiming] = field(default_factory=list)
    status: str = "running"          # completed | failed | cancelled
    error: str = ""
    task_id: str | None = None
    conversation_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def tool_ms(self) -> float:
        return sum(item.duration_ms for item in self.tool_timings)


def _tokens(usage: dict[str, Any] | None) -> tuple[int, int]:
    usage = usage or {}

    def get(*names: str) -> int:
        for name in names:
            value = usage.get(name)
            if isinstance(value, (int, float)) and value >= 0:
                return int(value)
        return 0

    return get("prompt_tokens", "input_tokens"), get("completion_tokens", "output_tokens")


class RequestRecorder:
    """Collects timings for exactly one user request. Safe to call from worker threads."""

    def __init__(self, *, clock: Callable[[], float] = time.perf_counter,
                 now: Callable[[], datetime] | None = None) -> None:
        self._clock = clock
        self._now = now or (lambda: datetime.now().astimezone())
        self._lock = RLock()
        self._t0 = self._clock()
        self.record = RequestRecord(request_id=uuid4().hex, started_at=self._now().isoformat(timespec="seconds"))

    def bind(self, *, task_id: str | None = None, conversation_id: str | None = None,
             provider: str = "", model: str = "") -> "RequestRecorder":
        with self._lock:
            self.record.task_id = task_id
            self.record.conversation_id = conversation_id
            self.record.provider = provider or self.record.provider
            self.record.model = model or self.record.model
        return self

    # -- generation -----------------------------------------------------------------------
    def record_generation(self, provider: str, model: str, duration_ms: float, usage: dict[str, Any] | None) -> None:
        tin, tout = _tokens(usage)
        with self._lock:
            self.record.generations.append(GenerationTiming(provider, model, duration_ms, True, tin, tout))
            self.record.provider, self.record.model = provider, model
            self.record.model_ms += duration_ms
            self.record.tokens_in += tin
            self.record.tokens_out += tout

    def record_routed(self, routed: Any) -> None:
        """Record every attempt of a router call (failed ones too) and its failover events."""
        with self._lock:
            for attempt in routed.attempts:
                if not attempt.ok:
                    self.record.generations.append(GenerationTiming(
                        attempt.key, attempt.model, attempt.latency_ms, False,
                        failure_kind=attempt.failure_kind, detail=attempt.reason[:300]))
            self._add_events(routed.events)
        response = routed.response
        self.record_generation(routed.candidate.key, response.model, routed.latency_ms, response.usage)

    def record_failure(self, exc: BaseException) -> None:
        """Keep the attempts of a router call that ended without any response."""
        with self._lock:
            for attempt in getattr(exc, "route_attempts", None) or []:
                self.record.generations.append(GenerationTiming(
                    attempt.key, attempt.model, attempt.latency_ms, False,
                    failure_kind=attempt.failure_kind, detail=attempt.reason[:300]))
                self.record.provider, self.record.model = attempt.key, attempt.model
            self._add_events(getattr(exc, "route_events", None) or [])

    def _add_events(self, events: Any) -> None:
        for event in events:
            if event.type in {"failover", "cooldown_skip"}:
                self.record.failover_count += 1
                self.record.failover_reasons.append(event.describe())

    def record_failover(self, reason: str) -> None:
        with self._lock:
            self.record.failover_count += 1
            self.record.failover_reasons.append(reason)

    # -- tools ----------------------------------------------------------------------------
    def record_tool(self, name: str, duration_ms: float, ok: bool, status: str = "completed") -> None:
        with self._lock:
            self.record.tool_timings.append(ToolTiming(name, duration_ms, ok, status))

    # -- completion -----------------------------------------------------------------------
    def finish(self, status: str, error: str = "") -> RequestRecord:
        with self._lock:
            self.record.status = status
            self.record.error = error[:500]
            self.record.total_ms = (self._clock() - self._t0) * 1000
            return self.record
