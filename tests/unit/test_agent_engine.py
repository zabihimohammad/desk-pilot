from pathlib import Path

from my_ai_agent.app.bootstrap import build_services
from my_ai_agent.core.agent import AgentEngine
from my_ai_agent.core.models.base import ModelResponse


class FakeProvider:
    name = "fake"

    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def generate(self, request):
        self.requests.append(request)
        return self.responses.pop(0)


def test_agent_automatically_runs_read_tool_and_returns_final_answer(tmp_path: Path):
    (tmp_path / "readme.txt").write_text("RF workspace", encoding="utf-8")
    services = build_services(tmp_path)
    provider = FakeProvider([
        ModelResponse("", "fake", "test", tool_calls=[{
            "id": "call-1", "name": "read_file", "arguments": {"path": "readme.txt"},
        }], assistant_message={"role": "assistant", "content": "", "tool_calls": []}),
        ModelResponse("The file says RF workspace.", "fake", "test"),
    ])
    engine = AgentEngine(services.tools, services.tool_execution)
    result = engine.run(provider, "test", [{"role": "user", "content": "Read the file"}])
    assert result.content == "The file says RF workspace."
    assert result.iterations == 2
    assert result.steps[0].tool_name == "read_file"
    assert result.steps[0].ok is True
    assert provider.requests[0].tools
    assert provider.requests[1].messages[-1]["role"] == "tool"


def test_agent_requires_user_approval_before_writing(tmp_path: Path):
    services = build_services(tmp_path)
    provider = FakeProvider([
        ModelResponse("", "fake", "test", tool_calls=[{
            "id": "call-write", "name": "write_file",
            "arguments": {"path": "new.txt", "content": "approved content"},
        }], assistant_message={"role": "assistant", "content": "", "tool_calls": []}),
        ModelResponse("The file was created.", "fake", "test"),
    ])
    engine = AgentEngine(services.tools, services.tool_execution)
    result = engine.run(provider, "test", [{"role": "user", "content": "Create a file"}],
                        approval_handler=lambda approval: True)
    assert result.content == "The file was created."
    assert (tmp_path / "new.txt").read_text(encoding="utf-8") == "approved content"
    assert any(step.kind == "approval" for step in result.steps)


def test_agent_does_not_write_when_approval_is_denied(tmp_path: Path):
    services = build_services(tmp_path)
    provider = FakeProvider([
        ModelResponse("", "fake", "test", tool_calls=[{
            "id": "call-write", "name": "write_file",
            "arguments": {"path": "blocked.txt", "content": "no"},
        }], assistant_message={"role": "assistant", "content": "", "tool_calls": []}),
        ModelResponse("I did not create the file because permission was denied.", "fake", "test"),
    ])
    result = AgentEngine(services.tools, services.tool_execution).run(
        provider, "test", [{"role": "user", "content": "Create a file"}],
        approval_handler=lambda approval: False,
    )
    assert not (tmp_path / "blocked.txt").exists()
    assert "did not create" in result.content


def test_agent_exposes_new_file_management_tools_to_models(tmp_path: Path):
    services = build_services(tmp_path)
    schemas = AgentEngine(services.tools, services.tool_execution).tool_schemas()
    names = {item["function"]["name"] for item in schemas}
    assert {"file_info", "create_directory"}.issubset(names)


def test_agent_emits_checkpoint_after_tool_batch(tmp_path: Path):
    services = build_services(tmp_path)
    (tmp_path / "note.txt").write_text("checkpoint data", encoding="utf-8")
    provider = FakeProvider([
        ModelResponse("", "fake", "test", tool_calls=[{
            "id": "call-checkpoint", "name": "read_file", "arguments": {"path": "note.txt"},
        }], assistant_message={"role": "assistant", "content": "", "tool_calls": []}),
        ModelResponse("Done", "fake", "test"),
    ])
    saved = []
    result = AgentEngine(services.tools, services.tool_execution).run(
        provider, "test", [{"role": "user", "content": "Read it"}],
        checkpoint_handler=saved.append,
    )
    assert result.content == "Done"
    assert len(saved) == 2  # before the tool runs, then after the batch
    assert saved[-1]["version"] == 1
    assert saved[-1]["iteration"] == 1
    assert saved[-1]["messages"][-1]["role"] == "tool"


def test_agent_checkpoint_can_be_persisted_on_its_task(tmp_path: Path):
    (tmp_path / "persist.txt").write_text("durable", encoding="utf-8")
    services = build_services(tmp_path)
    task = services.tasks.create("Persist agent progress", metadata={"provider": "Groq", "model": "test-model"})
    from my_ai_agent.core.application.models import TaskStatus
    services.tasks.transition(task.id, TaskStatus.RUNNING)
    provider = FakeProvider([
        ModelResponse("", "fake", "test", tool_calls=[{
            "id": "call-persist", "name": "read_file", "arguments": {"path": "persist.txt"},
        }], assistant_message={"role": "assistant", "content": "", "tool_calls": []}),
        ModelResponse("Finished", "fake", "test"),
    ])
    engine = AgentEngine(services.tools, services.tool_execution)
    result = engine.run(
        provider, "test-model", [{"role": "user", "content": "Read persist.txt"}],
        checkpoint_handler=lambda payload: services.tasks.checkpoint(task.id, payload),
    )
    assert result.content == "Finished"
    saved = services.tasks.get_checkpoint(task.id)
    assert saved is not None
    assert saved["messages"][-1]["role"] == "tool"


class FailingProvider:
    name = "cloud"

    def __init__(self, first):
        self.first = first
        self.calls = 0

    def generate(self, request):
        self.calls += 1
        if self.calls == 1:
            return self.first
        raise RuntimeError("cloud disconnected")


def test_fallback_uses_local_text_only_after_tool_result_without_replaying_tool(tmp_path: Path):
    (tmp_path / "once.txt").write_text("read exactly once", encoding="utf-8")
    services = build_services(tmp_path)
    cloud = FailingProvider(ModelResponse("", "cloud", "cloud-model", tool_calls=[{
        "id": "call-once", "name": "read_file", "arguments": {"path": "once.txt"},
    }], assistant_message={"role": "assistant", "content": "", "tool_calls": []}))
    local = FakeProvider([ModelResponse("Local fallback answer", "ollama", "qwen3-local")])
    result = AgentEngine(services.tools, services.tool_execution).run(
        cloud, "cloud-model", [{"role": "user", "content": "Read once.txt"}],
        fallback_provider=local, fallback_model="qwen3-local",
    )
    assert result.content == "Local fallback answer"
    assert cloud.calls == 2
    assert len(local.requests) == 1
    assert local.requests[0].tools == []
    assert local.requests[0].messages[-1]["role"] == "tool"
    assert (tmp_path / "once.txt").read_text(encoding="utf-8") == "read exactly once"
    assert any(step.kind == "fallback" for step in result.steps)
