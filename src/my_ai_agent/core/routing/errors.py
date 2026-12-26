"""Classify provider failures so that only transient problems trigger a provider switch."""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class FailureKind(StrEnum):
    TIMEOUT = "timeout"
    NETWORK = "network"
    RATE_LIMIT = "rate_limit"
    SERVER = "server_error"
    UNAVAILABLE = "unavailable"      # local service (Ollama) is not running
    AUTH = "auth"
    MODEL = "model"                  # unknown / not installed / not permitted model name
    BAD_REQUEST = "bad_request"
    UNKNOWN = "unknown"


# Only these justify trying another provider. AUTH/MODEL/BAD_REQUEST are configuration or
# request problems that another provider would not fix, so they surface to the user instead.
FAILOVER_KINDS = frozenset({
    FailureKind.TIMEOUT, FailureKind.NETWORK, FailureKind.RATE_LIMIT,
    FailureKind.SERVER, FailureKind.UNAVAILABLE,
})

_LABELS = {
    FailureKind.TIMEOUT: "پایان مهلت پاسخ (Timeout)",
    FailureKind.NETWORK: "خطای شبکه",
    FailureKind.RATE_LIMIT: "محدودیت نرخ (HTTP 429)",
    FailureKind.SERVER: "خطای سرور",
    FailureKind.UNAVAILABLE: "سرویس در دسترس نیست",
    FailureKind.AUTH: "خطای احراز هویت / کلید API",
    FailureKind.MODEL: "مدل نامعتبر یا نصب‌نشده",
    FailureKind.BAD_REQUEST: "درخواست نامعتبر",
    FailureKind.UNKNOWN: "خطای ناشناخته",
}
_MODEL_CODES = {"model_not_found", "not_found", "model_not_available", "invalid_model"}


@dataclass(frozen=True, slots=True)
class Classification:
    kind: FailureKind
    retry_after: float | None
    status_code: int | None
    label: str

    @property
    def should_failover(self) -> bool:
        return self.kind in FAILOVER_KINDS


class PreflightFailure(RuntimeError):
    """Raised by a candidate's availability check before any network call is made."""

    def __init__(self, kind: FailureKind, message: str) -> None:
        super().__init__(message)
        self.failure_kind = kind


def _as_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def classify_error(exc: BaseException) -> Classification:
    """Map an exception to a FailureKind using duck-typed attributes (no provider imports)."""
    retry_after = _as_float(getattr(exc, "retry_after", None))
    status = getattr(exc, "status_code", None)
    status = status if isinstance(status, int) else None

    def done(kind: FailureKind) -> Classification:
        return Classification(kind, retry_after, status, _LABELS[kind])

    preflight = getattr(exc, "failure_kind", None)
    if isinstance(preflight, FailureKind):
        return done(preflight)

    hint = str(getattr(exc, "kind", "") or "").casefold()
    code = str(getattr(exc, "error_code", "") or "").casefold()
    if status is not None:
        if status == 429 or (status == 402 and ("limit" in code or "limit" in str(exc).casefold())):
            return done(FailureKind.RATE_LIMIT)
        if status == 408:
            return done(FailureKind.TIMEOUT)
        if status >= 500:
            return done(FailureKind.SERVER)
        if status == 403 and not code:
            # A bare "Forbidden" with no API error code does not come from the provider's API (those carry
            # a code such as permission_denied): it is typically a CDN/WAF/network-path block, which is
            # transient and worth a failover. Real permission problems keep their code and stay AUTH.
            return Classification(FailureKind.NETWORK, retry_after, status,
                                  "HTTP 403 بدون کد خطای API (احتمالاً مسدودسازی شبکه/CDN)")
        if status in (401, 403):
            return done(FailureKind.AUTH)
        if status == 404 or code in _MODEL_CODES:
            return done(FailureKind.MODEL)
        if 400 <= status < 500:
            return done(FailureKind.BAD_REQUEST)
    if code in _MODEL_CODES or hint in {"model_not_found", "model"}:
        return done(FailureKind.MODEL)
    if hint == "timeout" or isinstance(exc, TimeoutError):
        return done(FailureKind.TIMEOUT)
    if hint in {"unreachable", "unavailable"}:
        return done(FailureKind.UNAVAILABLE)
    if hint == "network" or isinstance(exc, (ConnectionError, OSError)):
        return done(FailureKind.NETWORK)
    if hint in {"bad_response", "server"}:
        return done(FailureKind.SERVER)
    if hint in {"tools_unsupported", "bad_request"}:
        return done(FailureKind.BAD_REQUEST)
    return done(FailureKind.UNKNOWN)
