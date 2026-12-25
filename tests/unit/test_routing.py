import pytest
from _fakes import Clock, FakeProvider, reply

from my_ai_agent.core.routing.config import RoutingConfig
from my_ai_agent.core.routing.cooldown import CooldownTracker
from my_ai_agent.core.routing.errors import FailureKind, PreflightFailure, classify_error
from my_ai_agent.core.routing.router import Candidate, ProviderRouter, RouterExhausted, RouterState
from my_ai_agent.infrastructure.providers.http_providers import ProviderRequestError
from my_ai_agent.infrastructure.providers.ollama_provider import OllamaProviderError

MSGS = [{"role": "system", "content": "s"}, {"role": "user", "content": "سلام"}]


def make_router(primary, secondary=None, *, clock=None, auto=True, events=None):
    clock = clock or Clock()
    state = RouterState(cooldown=CooldownTracker(clock=clock))
    cands = [Candidate("groq", primary, "g-model")]
    if secondary is not None:
        cands.append(Candidate("gemini", secondary, "gem-model"))
    return ProviderRouter(cands, state=state, auto_failover=auto, clock=clock,
                          on_event=(events.append if events is not None else None)), state, clock


# ------------------------------------------------------------- classification
@pytest.mark.parametrize("exc,kind", [
    (ProviderRequestError("x", status_code=429), FailureKind.RATE_LIMIT),
    (ProviderRequestError("x", status_code=500), FailureKind.SERVER),
    (ProviderRequestError("x", status_code=503), FailureKind.SERVER),
    (ProviderRequestError("x", status_code=401), FailureKind.AUTH),
    (ProviderRequestError("x", status_code=403, error_code="permission_denied"), FailureKind.AUTH),
    (ProviderRequestError("Forbidden", status_code=403), FailureKind.NETWORK),   # bare 403 = CDN/WAF block
    (ProviderRequestError("x", status_code=404), FailureKind.MODEL),
    (ProviderRequestError("x", status_code=400, error_code="model_not_found"), FailureKind.MODEL),
    (ProviderRequestError("x", status_code=400), FailureKind.BAD_REQUEST),
    (ProviderRequestError("x", kind="timeout"), FailureKind.TIMEOUT),
    (ProviderRequestError("x", kind="network"), FailureKind.NETWORK),
    (ProviderRequestError("x", kind="bad_response"), FailureKind.SERVER),
    (OllamaProviderError("x", kind="unreachable"), FailureKind.UNAVAILABLE),
    (OllamaProviderError("x", kind="model_not_found"), FailureKind.MODEL),
    (TimeoutError(), FailureKind.TIMEOUT),
    (ValueError("boom"), FailureKind.UNKNOWN),
])
def test_error_classification(exc, kind):
    assert classify_error(exc).kind is kind


def test_only_transient_failures_trigger_failover():
    transient = {FailureKind.TIMEOUT, FailureKind.NETWORK, FailureKind.RATE_LIMIT,
                 FailureKind.SERVER, FailureKind.UNAVAILABLE}
    for kind in FailureKind:
        exc = PreflightFailure(kind, "x")
        assert classify_error(exc).should_failover == (kind in transient)


# ------------------------------------------------------------- failover scenarios
@pytest.mark.parametrize("error", [
    ProviderRequestError("Could not reach provider: timed out", kind="timeout"),
    ProviderRequestError("HTTP 429", status_code=429, retry_after=7),
    ProviderRequestError("HTTP 500", status_code=500),
    ProviderRequestError("HTTP 503", status_code=503),
    ProviderRequestError("Could not reach provider: refused", kind="network"),
])
def test_transient_errors_fail_over_and_record_reason(error):
    events = []
    router, state, _ = make_router(FakeProvider("groq", [error]), FakeProvider("gemini", [reply("از Gemini")]), events=events)
    routed = router.generate(MSGS)
    assert routed.response.content == "از Gemini"
    assert routed.candidate.key == "gemini"
    assert routed.failover_count == 1
    assert events[0].type == "failover" and events[0].from_key == "groq" and events[0].to_key == "gemini"
    assert "Groq" in events[0].describe() and "Gemini" in events[0].describe()
    assert state.cooldown.is_cooling("groq")


def test_429_uses_retry_after_for_cooldown():
    router, state, _ = make_router(
        FakeProvider("groq", [ProviderRequestError("429", status_code=429, retry_after=7)]),
        FakeProvider("gemini", [reply("ok")]))
    router.generate(MSGS)
    assert 6.5 < state.cooldown.remaining("groq") <= 7.0


@pytest.mark.parametrize("error", [
    ProviderRequestError("bad key", status_code=401),
    ProviderRequestError("model blocked for project", status_code=403, error_code="model_permission_blocked_project"),
    ProviderRequestError("no such model", status_code=404),
    ProviderRequestError("bad model", status_code=400, error_code="model_not_found"),
])
def test_auth_and_model_errors_never_switch_provider(error):
    secondary = FakeProvider("gemini", [reply("نباید استفاده شود")])
    router, state, _ = make_router(FakeProvider("groq", [error]), secondary)
    with pytest.raises(ProviderRequestError):
        router.generate(MSGS)
    assert secondary.calls == []
    assert not state.cooldown.is_cooling("groq")


def test_failover_disabled_keeps_user_choice():
    secondary = FakeProvider("gemini", [reply("x")])
    router, _, _ = make_router(FakeProvider("groq", [ProviderRequestError("429", status_code=429)]), secondary, auto=False)
    with pytest.raises(ProviderRequestError):
        router.generate(MSGS)
    assert secondary.calls == []


def test_all_providers_failing_reports_every_attempt():
    router, _, _ = make_router(FakeProvider("groq", [ProviderRequestError("a", status_code=503)]),
                               FakeProvider("gemini", [ProviderRequestError("b", kind="timeout")]))
    with pytest.raises(RouterExhausted) as info:
        router.generate(MSGS)
    assert [a.key for a in info.value.attempts] == ["groq", "gemini"]
    assert "Groq" in str(info.value) and "Gemini" in str(info.value)


def test_fallback_with_bad_key_is_skipped_not_fatal_to_diagnosis():
    router, _, _ = make_router(FakeProvider("groq", [ProviderRequestError("a", status_code=429)]),
                               FakeProvider("gemini", [ProviderRequestError("bad key", status_code=401)]))
    with pytest.raises(RouterExhausted):
        router.generate(MSGS)


# ------------------------------------------------------------- cooldown & recovery
def test_cooldown_skips_primary_then_returns_automatically():
    clock = Clock()
    primary = FakeProvider("groq", [ProviderRequestError("429", status_code=429, retry_after=30), reply("اصلی")])
    secondary = FakeProvider("gemini", [reply("پشتیبان")])
    events = []
    router, state, _ = make_router(primary, secondary, clock=clock, events=events)
    assert router.generate(MSGS).response.content == "پشتیبان"

    # A new request while the primary is cooling does not even try it.
    router2 = ProviderRouter(router.candidates, state=state, clock=clock, on_event=events.append)
    routed = router2.generate(MSGS)
    assert routed.response.content == "پشتیبان" and len(primary.calls) == 1
    assert any(e.type == "cooldown_skip" for e in events)

    clock.advance(31)  # cooldown over -> the primary is tried first again
    router3 = ProviderRouter(router.candidates, state=state, clock=clock, on_event=events.append)
    back = router3.generate(MSGS)
    assert back.response.content == "اصلی" and back.served_by_primary
    assert any(e.type == "recovered" for e in events)
    assert not state.cooldown.is_cooling("groq")


def test_cooldown_backoff_grows_and_resets_on_success():
    clock = Clock()
    tracker = CooldownTracker(clock=clock, base_seconds=10, max_seconds=100)
    assert tracker.mark_failure("p", FailureKind.SERVER) == 10
    assert tracker.mark_failure("p", FailureKind.SERVER) == 20
    assert tracker.mark_failure("p", FailureKind.TIMEOUT) == 40
    tracker.mark_success("p")
    assert tracker.mark_failure("p", FailureKind.SERVER) == 10
    for _ in range(10):
        seconds = tracker.mark_failure("p", FailureKind.SERVER)
    assert seconds == 100


def test_everything_cooling_still_tries_the_one_that_recovers_first():
    clock = Clock()
    state = RouterState(cooldown=CooldownTracker(clock=clock))
    state.cooldown.mark_failure("groq", FailureKind.SERVER)
    state.cooldown.mark_failure("gemini", FailureKind.SERVER)
    state.cooldown.mark_failure("gemini", FailureKind.SERVER)
    primary, secondary = FakeProvider("groq", [reply("g")]), FakeProvider("gemini", [reply("m")])
    router = ProviderRouter([Candidate("groq", primary, "a"), Candidate("gemini", secondary, "b")], state=state, clock=clock)
    assert router.generate(MSGS).response.content == "g"


# ------------------------------------------------------------- history & capabilities
def test_conversation_history_is_preserved_across_failover():
    history = [{"role": "system", "content": "s"}, {"role": "user", "content": "سؤال اول"},
               {"role": "assistant", "content": "پاسخ اول"}, {"role": "user", "content": "سؤال دوم"}]
    secondary = FakeProvider("gemini", [reply("ادامه")])
    router, _, _ = make_router(FakeProvider("groq", [ProviderRequestError("x", status_code=503)]), secondary)
    router.generate(history)
    assert [m["content"] for m in secondary.calls[0].messages] == [m["content"] for m in history]


def test_provider_private_fields_are_stripped_for_non_gemini():
    history = MSGS + [{"role": "assistant", "content": "", "_gemini_parts": [{"text": "x"}],
                       "tool_calls": [{"id": "gemini-call-0", "type": "function",
                                       "function": {"name": "t", "arguments": "{}"}}]},
                      {"role": "tool", "tool_call_id": "gemini-call-0", "name": "t", "content": "نتیجه"}]
    groq = FakeProvider("groq", [reply("ok")])
    router, _, _ = make_router(groq)
    router.generate(history)
    sent = groq.calls[0].messages
    assert all("_gemini_parts" not in m for m in sent)
    assert sent[-1]["content"] == "نتیجه" and sent[-2]["tool_calls"]
    assert "_gemini_parts" in history[2]  # the stored history itself is untouched


def test_candidate_without_tool_support_gets_no_tools_and_is_reported():
    local = FakeProvider("ollama", [reply("متن ساده")])
    events = []
    router = ProviderRouter([Candidate("ollama", local, "m", supports_tools=False)],
                            state=RouterState(), on_event=events.append)
    routed = router.generate(MSGS, [{"type": "function", "function": {"name": "t"}}])
    assert local.calls[0].tools == [] and routed.tools_disabled
    assert any(e.type == "no_tools" for e in events)


def test_preflight_unavailable_primary_fails_over_without_calling_it():
    local = FakeProvider("ollama", [reply("x")])
    cloud = FakeProvider("groq", [reply("cloud")])
    router = ProviderRouter([
        Candidate("ollama", local, "m", preflight=lambda: (FailureKind.UNAVAILABLE, "Ollama خاموش است")),
        Candidate("groq", cloud, "g")], state=RouterState())
    assert router.generate(MSGS).response.content == "cloud"
    assert local.calls == []


def test_preflight_missing_model_on_primary_is_reported_not_switched():
    cloud = FakeProvider("groq", [reply("cloud")])
    router = ProviderRouter([
        Candidate("ollama", FakeProvider("ollama", [reply("x")]), "m",
                  preflight=lambda: (FailureKind.MODEL, "مدل نصب نشده")),
        Candidate("groq", cloud, "g")], state=RouterState())
    with pytest.raises(PreflightFailure):
        router.generate(MSGS)
    assert cloud.calls == []


def test_routing_config_priority_and_selection():
    cfg = RoutingConfig(True, ["gemini", "ollama", "groq"], {"ollama": False})
    assert cfg.order_for("groq") == ["groq", "gemini"]
    assert cfg.order_for("ollama") == ["ollama", "gemini", "groq"]
    assert RoutingConfig(False).order_for("gemini") == ["gemini"]
    assert RoutingConfig.from_json("{broken").auto_failover is True
    assert RoutingConfig.from_json(cfg.to_json()).order_for("groq") == ["groq", "gemini"]


def test_bare_403_without_api_error_code_fails_over_but_real_permission_errors_do_not():
    """Observed in the field: Groq answered a bare 'Forbidden' twice, then worked again."""
    backup = FakeProvider("gemini", [reply("از پشتیبان")])
    router, state, _ = make_router(FakeProvider("groq", [ProviderRequestError("Forbidden", status_code=403)]), backup)
    assert router.generate(MSGS).response.content == "از پشتیبان"
    denied = FakeProvider("gemini", [reply("نباید")])
    router2, _, _ = make_router(FakeProvider("groq", [ProviderRequestError("denied", status_code=403, error_code="permission_denied")]), denied)
    with pytest.raises(ProviderRequestError):
        router2.generate(MSGS)
    assert denied.calls == []
