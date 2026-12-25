from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from my_ai_agent.core.security.permissions import ActionRisk


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    description: str
    risk: ActionRisk


@dataclass(frozen=True, slots=True)
class ToolResult:
    ok: bool
    content: str
    metadata: dict[str, Any] | None = None


class Tool(Protocol):
    @property
    def spec(self) -> ToolSpec: ...

    def execute(self, arguments: dict[str, Any]) -> ToolResult: ...
