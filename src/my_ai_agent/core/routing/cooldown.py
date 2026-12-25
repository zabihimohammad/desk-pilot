"""Per-provider cooldowns with exponential back-off."""
from __future__ import annotations

import time
from collections.abc import Callable
from threading import RLock

from my_ai_agent.core.routing.errors import FailureKind


class CooldownTracker:
    """Remember which providers recently failed so that they are skipped for a while.

    The clock is injectable so behaviour is deterministic in tests.
    """

    def __init__(self, *, clock: Callable[[], float] = time.monotonic, base_seconds: float = 20.0,
                 max_seconds: float = 300.0, rate_limit_seconds: float = 60.0) -> None:
        self._clock = clock
        self._base = base_seconds
        self._max = max_seconds
        self._rate_limit = rate_limit_seconds
        self._until: dict[str, float] = {}
        self._streak: dict[str, int] = {}
        self._reason: dict[str, str] = {}
        self._lock = RLock()

    def mark_failure(self, key: str, kind: FailureKind, retry_after: float | None = None) -> float:
        """Start (or extend) a cooldown and return its length in seconds."""
        with self._lock:
            streak = self._streak.get(key, 0) + 1
            self._streak[key] = streak
            if kind is FailureKind.RATE_LIMIT and retry_after:
                seconds = min(max(retry_after, 1.0), 600.0)
            elif kind is FailureKind.RATE_LIMIT:
                seconds = min(self._rate_limit * (2 ** (streak - 1)), self._max)
            else:
                seconds = min(self._base * (2 ** (streak - 1)), self._max)
            self._until[key] = self._clock() + seconds
            self._reason[key] = kind.value
            return seconds

    def mark_success(self, key: str) -> None:
        with self._lock:
            self._until.pop(key, None)
            self._streak.pop(key, None)
            self._reason.pop(key, None)

    def remaining(self, key: str) -> float:
        with self._lock:
            until = self._until.get(key)
            if until is None:
                return 0.0
            left = until - self._clock()
            if left <= 0:
                self._until.pop(key, None)  # expired; streak is kept until a success resets it
                return 0.0
            return left

    def is_cooling(self, key: str) -> bool:
        return self.remaining(key) > 0

    def snapshot(self) -> dict[str, dict[str, object]]:
        with self._lock:
            keys = list(self._until)
        result: dict[str, dict[str, object]] = {}
        for key in keys:
            left = self.remaining(key)
            if left > 0:
                result[key] = {"remaining_seconds": round(left, 1), "reason": self._reason.get(key, "")}
        return result
