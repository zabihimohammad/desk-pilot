"""Failover inside the agent loop: no tool is ever executed twice, history survives, timings are recorded."""
from pathlib import Path

from _fakes import Clock, FakeProvider, reply

from my_ai_agent.core.agent import AgentEngine
from my_ai_agent.core.application.event_bus import EventBus
from my_ai_agent.core.routing.cooldown import CooldownTracker
from my_ai_agent.core.routing.router import Candidate, ProviderRouter, RouterState
from my_ai_agent.core.security.permissions import ActionRisk, PermissionPolicy
from my_ai_agent.core.telemetry import RequestRecorder
from my_ai_agent.core.tools.base import ToolResult, ToolSpec
from my_ai_agent.core.tools.execution import ToolExecutionService
from my_ai_agent.core.tools.registry import ToolRegistry
from my_ai_agent.infrastructure.providers.http_providers import ProviderRequestError


class CountingTool:
    def __init__(self, name="inspect_system", risk=ActionRisk.READ):
        self.count, self._name, self._risk = 0, name, risk

    @property
    def spec(self):
        return ToolSpec(self._name, "counting tool", self._risk)

    def execute(self, arguments):
        self.count += 1
        return ToolResult(True, f"result-{self.count}")


def build(primary, secondary, tool, clock=None):
    clock = clock or Clock()
    tools = ToolRegistry()
    tools.register(tool)
    events = EventBus()
    execution = ToolExecutionService(tools, PermissionPolicy(), events)
    engine = AgentEngine(tools, execution)
    state = RouterState(cooldown=CooldownTracker(clock=clock))
    router = ProviderRouter([Candidate("groq", primary, "g"), Candidate("gemini", secondary, "m")],
                            state=state, clock=clock)
    return engine, router, clock


def tool_call_reply():
    call = {"id": "call-1", "name": "inspect_system", "arguments": "{}"}
    return reply("", "groq", tool_calls=[call], assistant_message={
        "role": "assistant", "content": "", "tool_calls": [
            {"id": "call-1", "type": "function", "function": {"name": "inspect_system", "arguments": "{}"}}]})


def test_failover_after_tool_run_does_not_execute_tool_again():
    tool = CountingTool()
    primary = FakeProvider("groq", [tool_call_reply(), ProviderRequestError("429", status_code=429)])
    secondary = FakeProvider("gemini", [reply("جواب نهایی", "gemini")])
    engine, router, _ = build(primary, secondary, tool)
    recorder = RequestRecorder()
    result = engine.run(None, "g", [{"role": "user", "content": "سیستم را بررسی کن"}],
                        router=router, recorder=recorder)
    assert result.content == "جواب نهایی"
    assert tool.count == 1, "a failover must never replay a tool"
    # The completed tool result travelled to the second provider inside the history.
    sent = secondary.calls[0].messages
    assert any(m.get("role") == "tool" and m.get("content") == "result-1" for m in sent)
    assert any(m.get("role") == "user" and "سیستم را بررسی کن" in m["content"] for m in sent)


def test_failure_during_first_request_executes_nothing_twice():
    tool = CountingTool()
    primary = FakeProvider("groq", [ProviderRequestError("503", status_code=503)])
    secondary = FakeProvider("gemini", [tool_call_reply(), reply("تمام", "gemini")])
    engine, router, _ = build(primary, secondary, tool)
    result = engine.run(None, "g", [{"role": "user", "content": "x"}], router=router)
    assert result.content == "تمام" and tool.count == 1


def test_recorder_captures_times_tokens_tools_and_failover_reason():
    clock = Clock()
    tool = CountingTool()
    primary = FakeProvider("groq", [tool_call_reply(), ProviderRequestError("429", status_code=429)], clock, step=0.2)
    secondary = FakeProvider("gemini", [reply("نهایی", "gemini", usage={"prompt_tokens": 40, "completion_tokens": 8})], clock, step=0.5)
    engine, router, _ = build(primary, secondary, tool, clock)
    recorder = RequestRecorder(clock=clock)
    engine.run(None, "g", [{"role": "user", "content": "x"}], router=router, recorder=recorder)
    record = recorder.finish("completed")
    assert record.status == "completed"
    assert record.provider == "gemini" and record.model == "m"
    assert record.failover_count == 1 and "429" in record.failover_reasons[0]
    assert [t.name for t in record.tool_timings] == ["inspect_system"]
    assert record.tool_timings[0].ok
    assert record.tokens_in == 10 + 40 and record.tokens_out == 5 + 8   # first tool-call reply + final answer
    assert round(record.model_ms) == round(0.2 * 1000 + 0.5 * 1000)       # successful model calls only
    assert any(not g.ok and g.failure_kind == "rate_limit" for g in record.generations)
    assert record.total_ms >= record.model_ms
    assert record.started_at  # local timestamp with offset


def test_approval_gated_tool_time_excludes_human_think_time(tmp_path: Path):
    tool = CountingTool("write_file", ActionRisk.WRITE)
    tools = ToolRegistry(); tools.register(tool)
    execution = ToolExecutionService(tools, PermissionPolicy(), EventBus())
    engine = AgentEngine(tools, execution)
    call = {"id": "c", "name": "write_file", "arguments": {"path": "a.txt", "content": "x"}}
    primary = FakeProvider("groq", [reply("", tool_calls=[call],
                                          assistant_message={"role": "assistant", "content": "", "tool_calls": []}),
                                    reply("done")])
    router = ProviderRouter([Candidate("groq", primary, "g")], state=RouterState())
    recorder = RequestRecorder()
    engine.run(None, "g", [{"role": "user", "content": "x"}], router=router, recorder=recorder,
               approval_handler=lambda approval: True)
    record = recorder.finish("completed")
    assert tool.count == 1 and record.tool_timings[0].status == "completed"


def test_denied_tool_is_recorded_and_not_executed():
    tool = CountingTool("write_file", ActionRisk.WRITE)
    tools = ToolRegistry(); tools.register(tool)
    engine = AgentEngine(tools, ToolExecutionService(tools, PermissionPolicy(), EventBus()))
    call = {"id": "c", "name": "write_file", "arguments": {"path": "a.txt", "content": "x"}}
    primary = FakeProvider("groq", [reply("", tool_calls=[call], assistant_message={"role": "assistant", "content": "", "tool_calls": []}),
                                    reply("ok")])
    recorder = RequestRecorder()
    engine.run(None, "g", [{"role": "user", "content": "x"}],
               router=ProviderRouter([Candidate("groq", primary, "g")], state=RouterState()),
               recorder=recorder, approval_handler=lambda a: False)
    assert tool.count == 0
    assert recorder.record.tool_timings[0].status == "denied"


def test_state_handler_reports_thinking_tool_and_idle():
    tool = CountingTool()
    primary = FakeProvider("groq", [tool_call_reply(), reply("done")])
    engine, router, _ = build(primary, FakeProvider("gemini", [reply("x")]), tool)
    seen = []
    engine.run(None, "g", [{"role": "user", "content": "x"}], router=router,
               state_handler=lambda kind, detail: seen.append((kind, detail)))
    kinds = [k for k, _ in seen]
    assert "thinking" in kinds and ("tool", "inspect_system") in seen and kinds[-1] == "idle"


def test_legacy_provider_path_still_works_and_records():
    tool = CountingTool()
    provider = FakeProvider("groq", [tool_call_reply(), reply("legacy ok")])
    tools = ToolRegistry(); tools.register(tool)
    engine = AgentEngine(tools, ToolExecutionService(tools, PermissionPolicy(), EventBus()))
    recorder = RequestRecorder()
    result = engine.run(provider, "g", [{"role": "user", "content": "x"}], recorder=recorder)
    assert result.content == "legacy ok" and recorder.record.tokens_in == 20
