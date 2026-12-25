"""Shared test doubles (imported as `_fakes`; tests/unit is on sys.path in pytest's default mode)."""
from __future__ import annotations

from typing import Any

from my_ai_agent.core.models.base import ModelRequest, ModelResponse


class Clock:
    def __init__(self, start: float = 1000.0) -> None:
        self.t = start

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class FakeProvider:
    """Plays back a script: a ModelResponse is returned, an Exception is raised. The last item repeats."""

    def __init__(self, name: str, script: list[Any], clock: Clock | None = None, step: float = 0.0) -> None:
        self.name = name
        self.script = list(script)
        self.calls: list[ModelRequest] = []
        self.clock, self.step = clock, step
        self.last_rate_limit: dict[str, str] = {}

    def generate(self, request: ModelRequest) -> ModelResponse:
        self.calls.append(request)
        if self.clock is not None:
            self.clock.advance(self.step)
        item = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(item, BaseException):
            raise item
        return item


def reply(text: str, provider: str = "fake", *, tool_calls: list[dict] | None = None,
          assistant_message: dict | None = None, usage: dict | None = None) -> ModelResponse:
    return ModelResponse(content=text, provider=provider, model="m", tool_calls=tool_calls or [],
                         usage=usage or {"prompt_tokens": 10, "completion_tokens": 5},
                         assistant_message=assistant_message)
