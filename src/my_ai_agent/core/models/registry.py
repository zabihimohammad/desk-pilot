from __future__ import annotations

from my_ai_agent.core.models.base import ModelProvider


class ProviderRegistry:
    def __init__(self) -> None:
        self._providers: dict[str, ModelProvider] = {}

    def register(self, provider: ModelProvider) -> None:
        key = provider.name.casefold()
        if key in self._providers:
            raise ValueError(f"Provider already registered: {provider.name}")
        self._providers[key] = provider

    def get(self, name: str) -> ModelProvider:
        try:
            return self._providers[name.casefold()]
        except KeyError as exc:
            raise KeyError(f"Unknown provider: {name}") from exc

    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._providers))
