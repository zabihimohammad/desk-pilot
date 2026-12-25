"""Unit tests for local-first difficulty triage routing."""
from __future__ import annotations

from _fakes import FakeProvider, reply

from my_ai_agent.core.routing.config import RoutingConfig
from my_ai_agent.core.routing.router import Candidate
from my_ai_agent.core.routing.triage import LocalTriageRouter, TaskTier, heuristic_triage


class _FakeOllamaStatus:
    running = True
    models = ("qwen3-local",)


class _FakeOllamaManager:
    def __init__(self, responses):
        self.provider = FakeProvider("ollama", responses)

    def status(self):
        return _FakeOllamaStatus()

    def has_model(self, model, status=None):
        return True


def test_heuristic_triage_classifies_simple_medium_complex():
    assert heuristic_triage("سلام خوبی؟").tier == TaskTier.SIMPLE
    assert heuristic_triage("این فایل پایتون را دیباگ کن و با pytest تست بنویس").tier == TaskTier.COMPLEX
    assert heuristic_triage("سلام", is_self_dev=True).tier == TaskTier.COMPLEX


def test_local_triage_uses_ollama_and_reorders_candidates():
    mgr = _FakeOllamaManager([reply('<think>easy</think>{"tier": "simple", "reason": "سلام و احوالپرسی"}')])
    triage = LocalTriageRouter(mgr)
    decision = triage.classify("سلام چه خبر؟")
    assert decision.tier == TaskTier.SIMPLE and decision.used_local_model is True

    candidates = [
        Candidate("gemini", object(), "gemini-3.8-flash"),
        Candidate("groq", object(), "openai/gpt-oss-120b"),
        Candidate("ollama", object(), "qwen3-local"),
    ]
    ordered_simple = triage.reorder_candidates(candidates, TaskTier.SIMPLE)
    assert [c.key for c in ordered_simple] == ["ollama", "groq", "gemini"]

    ordered_complex = triage.reorder_candidates(candidates, TaskTier.COMPLEX)
    assert [c.key for c in ordered_complex] == ["gemini", "groq", "ollama"]


def test_local_triage_falls_back_to_heuristic_on_invalid_json():
    mgr = _FakeOllamaManager([reply("not json at all")])
    triage = LocalTriageRouter(mgr)
    decision = triage.classify("این کد پایتون را ریفاکتور کن و تست بنویس")
    assert decision.tier == TaskTier.COMPLEX and decision.used_local_model is False


def test_routing_config_persists_smart_triage_flag():
    cfg = RoutingConfig(auto_failover=True, smart_triage=True)
    loaded = RoutingConfig.from_json(cfg.to_json())
    assert loaded.smart_triage is True


def test_gemini_rotates_to_next_model_on_503_and_stops_on_401(monkeypatch):
    from my_ai_agent.core.models.base import ModelRequest
    from my_ai_agent.infrastructure.providers.http_providers import GeminiProvider, ProviderRequestError

    p = GeminiProvider(api_key="test-key")
    tried: list[str] = []

    def fake_post(url, payload, headers):
        model = url.split("/models/", 1)[1].split(":", 1)[0]
        tried.append(model)
        if model == "gemini-3.8-flash":
            raise ProviderRequestError("HTTP 503: high demand", status_code=503)
        return {"candidates": [{"content": {"parts": [{"text": "recovered"}]}}]}

    monkeypatch.setattr(p, "_post", fake_post)
    resp = p.generate(ModelRequest(model="gemini-3.8-flash", messages=[{"role": "user", "content": "hi"}]))
    assert resp.content == "recovered"
    assert resp.model == "gemini-4-hydrogen"
    assert tried == ["gemini-3.8-flash", "gemini-4-hydrogen"]

    # Auth errors (401) must NEVER rotate.
    tried.clear()

    def fake_auth_fail(url, payload, headers):
        tried.append(url)
        raise ProviderRequestError("HTTP 401: invalid key", status_code=401)

    monkeypatch.setattr(p, "_post", fake_auth_fail)
    try:
        p.generate(ModelRequest(model="gemini-3.8-flash", messages=[{"role": "user", "content": "hi"}]))
    except ProviderRequestError as exc:
        assert exc.status_code == 401 and len(tried) == 1
    else:
        raise AssertionError("Expected 401 to raise immediately without rotating")
