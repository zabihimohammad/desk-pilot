import pytest

from my_ai_agent.core.tools.base import ToolResult, ToolSpec
from my_ai_agent.core.tools.registry import ToolRegistry
from my_ai_agent.core.security.permissions import ActionRisk


class DummyTool:
    spec = ToolSpec("dummy", "test tool", ActionRisk.READ)

    def execute(self, arguments: dict) -> ToolResult:
        return ToolResult(True, "ok")


def test_register_and_get_tool() -> None:
    registry = ToolRegistry()
    tool = DummyTool()
    registry.register(tool)
    assert registry.get("dummy") is tool


def test_duplicate_tool_is_rejected() -> None:
    registry = ToolRegistry()
    registry.register(DummyTool())
    with pytest.raises(ValueError):
        registry.register(DummyTool())
