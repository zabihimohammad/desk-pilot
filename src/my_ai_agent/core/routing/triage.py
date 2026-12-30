"""Local-first difficulty triage: uses local Ollama (with fast heuristic fallback) to route each request to the best provider tier."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from my_ai_agent.core.models.base import ModelRequest


class TaskTier(StrEnum):
    SIMPLE = "simple"      # کوتاه، محاوره‌ای، پرسش عمومی -> مدل محلی Ollama (رایگان و سریع)
    MEDIUM = "medium"      # کار روزمره، ترجمه/خلاصه متوسط، ابزارهای سبک -> Groq / Vaaya / Gemini
    COMPLEX = "complex"    # کدنویسی، دیباگ، چندمرحله‌ای، تحلیل عمیق، خودارتقا -> قوی‌ترین مدل ابری با Failover کامل
    VISION = "vision"      # تحلیل و خواندن تصویر و اسکرین‌شات -> مدل‌های بینا (Gemini / Pollinations / OpenRouter)


TIER_LABELS_FA: dict[TaskTier, str] = {
    TaskTier.SIMPLE: "ساده (مدل محلی)",
    TaskTier.MEDIUM: "متوسط (سریع ابری)",
    TaskTier.COMPLEX: "پیچیده (قوی‌ترین مدل)",
    TaskTier.VISION: "تصویر و بینایی (Vision)",
}

TIER_PROVIDER_ORDER: dict[TaskTier, tuple[str, ...]] = {
    TaskTier.SIMPLE: ("ollama", "pollinations", "freellmpool", "cerebras", "groq", "mistral", "vaaya", "gemini", "nvidia", "openrouter", "aihorde", "custom"),
    TaskTier.MEDIUM: ("cerebras", "groq", "freellmpool", "mistral", "vaaya", "gemini", "pollinations", "nvidia", "openrouter", "aihorde", "custom", "ollama"),
    TaskTier.COMPLEX: ("gemini", "nvidia", "cerebras", "groq", "freellmpool", "mistral", "openrouter", "vaaya", "pollinations", "aihorde", "custom", "ollama"),
    TaskTier.VISION: ("gemini", "pollinations", "openrouter", "freellmpool", "nvidia", "groq", "cerebras", "mistral", "vaaya", "custom", "aihorde", "ollama"),
}

_VISION_RE = re.compile(
    r"(\.(?:png|jpe?g|webp|gif|bmp)\b|عکس|تصویر|اسکرین|screenshot|image|photo|picture)",
    re.I,
)

_COMPLEX_RE = re.compile(
    r"(کد|برنامه|اسکریپت|پایتون|دیباگ|خطا|باگ|تست|معماری|ریفاکتور|الگوریتم|ریاضی|اثبات|تحلیل\s*عمیق|"
    r"ارتقا|فایل|پوشه|دستور|powershell|git|pytest|python|debug|refactor|implement|architecture|patch)",
    re.I,
)
_MEDIUM_TOOL_RE = re.compile(
    r"(مرورگر|وب‌سایت|وبسایت|سایت|سرچ|جستجو|جست‌وجو|گوگل|لینک|کلیک|صفحه\s*وب|در\s*وب|اینترنت|"
    r"اتوماسیون|زمان‌بندی|زمانبندی|حافظه|مهارت|پردازنده|پروسه|اکسپلورر|سند|\.pdf|\.docx|\.xlsx|"
    r"https?://|browser|search|website|fetch|mcp|automation|schedule|memory|skill)",
    re.I,
)
_SIMPLE_RE = re.compile(
    r"^(سلام|درود|خوبی|چطوری|چه\s*خبر|ممنون|مرسی|خداحافظ|hi|hello|hey|thanks|ok|باشه|چه\s*توانایی|"
    r"خودت\s*را\s*معرفی|کی\s*هستی|ساعت|امروز)",
    re.I,
)

_TRIAGE_PROMPT = (
    "You are a fast request complexity classifier. Classify the user's request into ONE tier:\n"
    "- simple: greetings, short casual chat, basic factual questions, simple single-step answers.\n"
    "- medium: everyday writing, translation, summarizing text, light file inspection.\n"
    "- complex: coding, debugging, multi-step tasks, math/deep analysis, editing files, running commands.\n"
    "Reply ONLY with valid JSON: {\"tier\": \"simple\"|\"medium\"|\"complex\", \"reason\": \"short Persian reason\"}"
)


@dataclass(frozen=True, slots=True)
class TriageDecision:
    tier: TaskTier
    reason: str
    used_local_model: bool = False

    def describe(self) -> str:
        src = "مدل محلی Ollama" if self.used_local_model else "تحلیل سریع"
        return f"🧠 مسیریابی هوشمند ({src}): سطح {TIER_LABELS_FA[self.tier]} — {self.reason}"


def heuristic_triage(prompt: str, *, is_self_dev: bool = False) -> TriageDecision:
    """Zero-latency deterministic fallback classifier."""
    text = str(prompt or "").strip()
    if is_self_dev:
        return TriageDecision(TaskTier.COMPLEX, "حالت توسعهٔ خود فعال است.", False)
    if _VISION_RE.search(text):
        return TriageDecision(TaskTier.VISION, "درخواست شامل بررسی یا تحلیل تصویر است.", False)
    if len(text) <= 70 and _SIMPLE_RE.search(text) and not _COMPLEX_RE.search(text) and not _MEDIUM_TOOL_RE.search(text):
        return TriageDecision(TaskTier.SIMPLE, "پرسش کوتاه و محاوره‌ای است.", False)
    if _COMPLEX_RE.search(text) or len(text) >= 350 or text.count("\n") >= 4 or "```" in text:
        return TriageDecision(TaskTier.COMPLEX, "درخواست شامل کدنویسی، ابزار یا جزئیات چندمرحله‌ای است.", False)
    if _MEDIUM_TOOL_RE.search(text):
        return TriageDecision(TaskTier.MEDIUM, "درخواست نیازمند ابزار وب، مرورگر یا عملیات سیستمی است.", False)
    if len(text) <= 120:
        return TriageDecision(TaskTier.SIMPLE, "درخواست کوتاه و سبک است.", False)
    return TriageDecision(TaskTier.MEDIUM, "درخواست با پیچیدگی متوسط است.", False)


def _parse_triage_json(raw: str) -> tuple[TaskTier, str] | None:
    cleaned = re.sub(r"<think>.*?</think>", "", str(raw or ""), flags=re.I | re.S).strip()
    match = re.search(r"\{.*?\}", cleaned, re.S)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    tier_raw = str(data.get("tier", "")).strip().lower()
    if tier_raw not in {t.value for t in TaskTier}:
        return None
    reason = " ".join(str(data.get("reason", "")).split())[:140] or "تشخیص مدل محلی"
    return TaskTier(tier_raw), reason


class LocalTriageRouter:
    """Uses local Ollama (when available) to classify request difficulty, falling back cleanly to heuristics."""

    def __init__(self, ollama_manager: Any | None = None, *, model: str | None = None, timeout: float = 6.0) -> None:
        self._ollama = ollama_manager
        self._model = model
        self._timeout = timeout

    def classify(self, prompt: str, *, is_self_dev: bool = False) -> TriageDecision:
        if is_self_dev:
            return TriageDecision(TaskTier.COMPLEX, "حالت توسعهٔ خود فعال است.", False)
        if _VISION_RE.search(str(prompt or "")):
            return TriageDecision(TaskTier.VISION, "درخواست شامل بررسی یا تحلیل تصویر است.", False)
        if self._ollama is not None:
            try:
                status = self._ollama.status()
                if status.running and status.models:
                    chosen = self._model if (self._model and self._ollama.has_model(self._model, status)) else status.models[0]
                    provider = self._ollama.provider
                    old_timeout = getattr(provider, "timeout", 240.0)
                    try:
                        provider.timeout = self._timeout
                        resp = provider.generate(ModelRequest(
                            model=chosen,
                            messages=[
                                {"role": "system", "content": _TRIAGE_PROMPT},
                                {"role": "user", "content": str(prompt or "")[:1200]},
                            ],
                            temperature=0.0,
                            tools=[],
                        ))
                    finally:
                        provider.timeout = old_timeout
                    parsed = _parse_triage_json(resp.content)
                    if parsed is not None:
                        return TriageDecision(parsed[0], parsed[1], used_local_model=True)
            except Exception:
                pass  # triage must never block or fail a user request
        return heuristic_triage(prompt, is_self_dev=is_self_dev)

    @staticmethod
    def reorder_candidates(candidates: list[Any], tier: TaskTier) -> list[Any]:
        """Reorder already-built Candidate objects according to the chosen difficulty tier."""
        preferred = TIER_PROVIDER_ORDER.get(tier, ())
        rank = {key: idx for idx, key in enumerate(preferred)}
        return sorted(candidates, key=lambda c: rank.get(str(getattr(c, "key", "")).casefold(), 99))
