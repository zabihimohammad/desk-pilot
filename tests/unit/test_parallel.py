import json
import threading

import pytest

from my_ai_agent.app.bootstrap import build_services
from my_ai_agent.core.agent import AgentEngine
from my_ai_agent.core.models.base import ModelResponse
from my_ai_agent.core.routing.router import Candidate, ProviderRouter


class Model:
    """Main model delegates once; workers answer, attempt a write, or crash, depending on their task."""

    def __init__(self):
        self.lock, self.requests = threading.Lock(), []
        self.barrier = threading.Barrier(2, timeout=10)

    def generate(self, request):
        with self.lock:
            self.requests.append(request)
        task = next(m["content"] for m in request.messages if m["role"] == "user")
        done = any(m["role"] == "tool" or "[Automatic note]" in str(m["content"]) for m in request.messages)

        def reply(name=None, args=None, text=""):
            calls = [{"id": "c", "name": name, "arguments": args}] if name else []
            return ModelResponse(content=text, provider="x", model="m", tool_calls=calls)

        if task == "main":
            return reply(text="final") if done else reply(
                "delegate_tasks", json.dumps({"tasks": ["writer", "crash"]}))
        self.barrier.wait()  # fails unless both workers are running at the same time
        if task.startswith("crash"):
            raise RuntimeError("boom")
        if done:
            return reply(text="writer finished")
        self.barrier = threading.Barrier(1)
        return reply("write_file", json.dumps({"path": "x.txt", "content": "no"}))


def test_workers_run_in_parallel_read_only_and_isolate_failures(tmp_path):
    services = build_services(tmp_path)
    engine = AgentEngine(services.tools, services.tool_execution, workspace_root=tmp_path)
    model = Model()

    def router():
        return ProviderRouter([Candidate("groq", model, "m")])

    result = engine.run(None, "m", [{"role": "user", "content": "main"}], router=router(), worker_router=router)
    assert result.content == "final"
    report = next(s for s in result.steps if s.tool_name == "delegate_tasks")
    assert report.ok and "writer finished" in report.detail and "FAILED" in report.detail
    assert not (tmp_path / "x.txt").exists()
    for request in model.requests[1:-1]:
        names = {t["function"]["name"] for t in request.tools}
        assert "write_file" not in names and "delegate_tasks" not in names


@pytest.mark.parametrize("enabled", [True, False])
def test_delegation_is_offered_only_when_enabled(tmp_path, enabled):
    services = build_services(tmp_path)
    seen = []

    class Plain:
        def generate(self, request):
            seen.extend(t["function"]["name"] for t in request.tools)
            return ModelResponse(content="ok", provider="x", model="m")

    def router():
        return ProviderRouter([Candidate("groq", Plain(), "m")])

    AgentEngine(services.tools, services.tool_execution).run(
        None, "m", [{"role": "user", "content": "x"}], router=router(),
        worker_router=router if enabled else None)
    assert ("delegate_tasks" in seen) is enabled


def test_worker_that_hits_a_limit_is_reported_as_failed():
    from my_ai_agent.core.parallel import run_workers

    def run_one(task):
        if task.startswith("bad"):
            raise RuntimeError("step limit reached")
        return "fine"

    ok, report = run_workers(["good", "bad"], run_one)
    assert ok and "Worker 1 (ok)" in report and "Worker 2 (FAILED)" in report
    assert run_workers(["only one"], run_one)[0] is False


def test_invalid_call_limit_marks_the_run_incomplete(tmp_path):
    services = build_services(tmp_path)

    class Broken:
        def generate(self, request):
            return ModelResponse(content="", provider="x", model="m",
                                 tool_calls=[{"id": "c", "name": "nope", "arguments": "{}"}])

    result = AgentEngine(services.tools, services.tool_execution).run(
        Broken(), "m", [{"role": "user", "content": "x"}])
    assert result.complete is False
