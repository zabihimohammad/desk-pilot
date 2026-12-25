from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True, slots=True)
class ModelCapabilities:
    streaming: bool = False
    tool_calling: bool = False
    vision: bool = False
    context_window: int | None = None


@dataclass(frozen=True, slots=True)
class ModelRequest:
    model: str
    messages: list[dict[str, Any]]
    temperature: float = 0.2
    tools: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ModelResponse:
    content: str
    provider: str
    model: str
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=dict)
    assistant_message: dict[str, Any] | None = None


class ModelProvider(Protocol):
    name: str

    def capabilities(self, model: str) -> ModelCapabilities: ...

    def generate(self, request: ModelRequest) -> ModelResponse: ...
