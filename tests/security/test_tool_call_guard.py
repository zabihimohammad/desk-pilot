import json

import pytest

from my_ai_agent.app.bootstrap import build_services
from my_ai_agent.core.agent import AgentEngine, summarize_history_if_needed
from my_ai_agent.core.models.base import ModelResponse
from my_ai_agent.core.routing.router import Candidate, ProviderRouter


class Scripted:
    """Returns the scripted tool calls (one batch per turn), then plain text."""

    def __init__(self, *batches):
        self.batches = list(batches)
        self.seen = []

    def generate(self, request):
        self.seen.append([dict(m) for m in request.messages])
        if self.batches:
            calls = [{"id": f"c{len(self.seen)}-{i}", "name": n, "arguments": a}
                     for i, (n, a) in enumerate(self.batches.pop(0))]
            return ModelResponse(content="", provider="x", model="m", tool_calls=calls)
        return ModelResponse(content="done", provider="x", model="m")


@pytest.fixture
def engine(tmp_path):
    (tmp_path / "a.txt").write_text("SECRET-MARKER", encoding="utf-8")
    services = build_services(tmp_path)
    return AgentEngine(services.tools, services.tool_execution, workspace_root=tmp_path)


def run(engine, provider, **kwargs):
    return engine.run(provider, "m", [{"role": "user", "content": "hi"}], **kwargs)


def tool_steps(result):
    return [s for s in result.steps if s.kind == "tool"]


def history_names(messages):
    return [c.get("function", c)["name"] for m in messages for c in m.get("tool_calls") or []]


def test_channel_suffix_is_repaired_when_base_tool_was_offered(engine):
    provider = Scripted([("read_file<|channel|>commentary", '{"path":"a.txt"}')])
    result = run(engine, provider)
    assert tool_steps(result)[0].ok and "SECRET-MARKER" in tool_steps(result)[0].detail
    assert history_names(provider.seen[1]) == ["read_file"]


@pytest.mark.parametrize("name", ["read_file", "read_file<|channel|>commentary"])
def test_tool_that_was_not_offered_never_runs(engine, name):
    provider = Scripted([(name, '{"path":"a.txt"}')])
    result = run(engine, provider, include_tools=frozenset())
    assert [s.ok for s in tool_steps(result)] == [False]
    assert "SECRET-MARKER" not in json.dumps(provider.seen, ensure_ascii=False)
    assert history_names(provider.seen[1]) == []
    assert not any(m["role"] == "tool" for m in provider.seen[1])


@pytest.mark.parametrize("name, args", [
    ("list_files", '{"path": "sub'), ("list_files", "[1]"), ("read_file", "{}"), ("read_file", ""),
])
def test_broken_arguments_never_execute(engine, monkeypatch, name, args):
    monkeypatch.setattr(engine.execution, "request", lambda *a: pytest.fail("must not execute"))
    provider = Scripted([(name, args)])
    result = run(engine, provider)
    assert [s.ok for s in tool_steps(result)] == [False]
    sent = provider.seen[1]
    assert sent[-1]["role"] == "tool"
    assert sent[-2]["tool_calls"][0]["function"]["arguments"] == "{}"


def test_empty_arguments_are_fine_for_tools_without_required_fields(engine):
    assert tool_steps(run(engine, Scripted([("list_files", "")])))[0].ok


def test_mixed_batch_keeps_only_the_valid_call_in_history(engine):
    provider = Scripted([("brave_search", "{}"), ("list_files", "{}")])
    result = run(engine, provider)
    assert [s.ok for s in tool_steps(result)] == [False, True]
    assert history_names(provider.seen[1]) == ["list_files"]


def test_repeated_invalid_calls_stop_the_run(engine):
    provider = Scripted(*[[("nope", "{}")]] * 10)
    result = run(engine, provider)
    assert result.iterations == 3 and len(provider.seen) == 3


def test_correction_note_is_not_treated_as_the_user_request():
    history = [{"role": "system", "content": "s"}, {"role": "user", "content": "REAL REQUEST"},
               {"role": "user", "content": "fix your call", "_internal": True}]
    history += [{"role": "assistant", "content": "x" * 3000} for _ in range(10)]
    assert summarize_history_if_needed(history)[1]["content"] == "REAL REQUEST"


class ToolUseFailed(RuntimeError):
    status_code = 400
    error_code = "tool_use_failed"


class Flaky(Scripted):
    def __init__(self, failures):
        super().__init__()
        self.failures = failures

    def generate(self, request):
        response = super().generate(request)
        if len(self.seen) <= self.failures:
            raise ToolUseFailed("attempted to call tool 'x' which was not in request.tools")
        return response


TOOLS = [{"type": "function", "function": {"name": "list_files", "parameters": {}}}]


def test_provider_side_tool_rejection_is_retried_once():
    provider = Flaky(1)
    routed = ProviderRouter([Candidate("groq", provider, "m")]).generate(
        [{"role": "user", "content": "hi"}], TOOLS)
    assert routed.response.content == "done" and len(provider.seen) == 2
    assert "list_files" in provider.seen[1][-1]["content"]


def test_provider_side_tool_rejection_does_not_loop():
    provider = Flaky(99)
    with pytest.raises(ToolUseFailed):
        ProviderRouter([Candidate("groq", provider, "m")]).generate(
            [{"role": "user", "content": "hi"}], TOOLS)
    assert len(provider.seen) == 2
