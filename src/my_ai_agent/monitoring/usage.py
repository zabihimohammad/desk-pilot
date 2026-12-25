"""Session token counters and the latest provider-reported rate-limit information."""
from __future__ import annotations

from threading import RLock
from typing import Any

from my_ai_agent.core.telemetry import RequestRecord


def summarize_rate_limit(headers: dict[str, str] | None) -> str | None:
    """Human-readable summary of x-ratelimit-* headers, or None when the provider sent none."""
    if not headers:
        return None
    parts: list[str] = []
    req_left, req_max = headers.get("x-ratelimit-remaining-requests"), headers.get("x-ratelimit-limit-requests")
    tok_left, tok_max = headers.get("x-ratelimit-remaining-tokens"), headers.get("x-ratelimit-limit-tokens")
    if req_left is not None:
        parts.append(f"درخواست: {req_left}" + (f"/{req_max}" if req_max else "") + " باقی‌مانده")
    if tok_left is not None:
        parts.append(f"توکن: {tok_left}" + (f"/{tok_max}" if tok_max else "") + " باقی‌مانده")
    reset = headers.get("x-ratelimit-reset-tokens") or headers.get("x-ratelimit-reset-requests")
    if reset:
        parts.append(f"بازنشانی: {reset}")
    if headers.get("retry-after"):
        parts.append(f"تلاش مجدد پس از {headers['retry-after']} ثانیه")
    return " · ".join(parts) or None


class UsageTracker:
    def __init__(self) -> None:
        self._lock = RLock()
        self.requests = 0
        self.tokens_in = 0
        self.tokens_out = 0
        self.last: dict[str, Any] = {}
        self._rate_limits: dict[str, dict[str, str]] = {}

    def add_request(self, record: RequestRecord) -> None:
        with self._lock:
            self.requests += 1
            self.tokens_in += record.tokens_in
            self.tokens_out += record.tokens_out
            self.last = {
                "provider": record.provider, "model": record.model, "tokens_in": record.tokens_in,
                "tokens_out": record.tokens_out, "total_ms": record.total_ms, "model_ms": record.model_ms,
                "failovers": record.failover_count, "status": record.status,
            }

    def set_rate_limit(self, provider: str, headers: dict[str, str] | None) -> None:
        if headers:
            with self._lock:
                self._rate_limits[provider.casefold()] = dict(headers)

    def rate_limit_text(self, provider: str) -> str | None:
        with self._lock:
            return summarize_rate_limit(self._rate_limits.get(provider.casefold()))

    def summary(self) -> dict[str, Any]:
        with self._lock:
            return {"requests": self.requests, "tokens_in": self.tokens_in,
                    "tokens_out": self.tokens_out, "last": dict(self.last)}
