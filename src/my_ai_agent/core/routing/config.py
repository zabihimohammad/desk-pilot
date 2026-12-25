"""User-editable routing preferences (provider priority, enabled providers, failover switch)."""
from __future__ import annotations

import json
from dataclasses import dataclass, field

KNOWN_PROVIDERS = (
    "groq", "gemini", "cerebras", "nvidia", "mistral", "vaaya", "openrouter",
    "freellmpool", "pollinations", "aihorde", "custom", "ollama",
)
DEFAULT_ENABLED_PROVIDERS = frozenset({"groq", "gemini", "ollama"})
DISPLAY_NAMES = {
    "groq": "Groq",
    "gemini": "Gemini",
    "cerebras": "Cerebras",
    "nvidia": "NVIDIA",
    "mistral": "Mistral",
    "vaaya": "Vaaya",
    "openrouter": "OpenRouter",
    "freellmpool": "FreeLLMPool",
    "pollinations": "Pollinations",
    "aihorde": "AI Horde",
    "custom": "Custom",
    "ollama": "Ollama",
}


def display_name(key: str) -> str:
    return DISPLAY_NAMES.get(key.casefold(), key)


@dataclass(slots=True)
class RoutingConfig:
    auto_failover: bool = True
    priority: list[str] = field(default_factory=lambda: list(KNOWN_PROVIDERS))
    enabled: dict[str, bool] = field(
        default_factory=lambda: {key: (key in DEFAULT_ENABLED_PROVIDERS) for key in KNOWN_PROVIDERS}
    )
    smart_triage: bool = False

    def normalized(self) -> "RoutingConfig":
        seen: list[str] = []
        for key in self.priority:
            key = str(key).casefold()
            if key in KNOWN_PROVIDERS and key not in seen:
                seen.append(key)
        for key in KNOWN_PROVIDERS:
            if key not in seen:
                seen.append(key)
        enabled = {
            key: bool(self.enabled.get(key, key in DEFAULT_ENABLED_PROVIDERS))
            for key in KNOWN_PROVIDERS
        }
        return RoutingConfig(bool(self.auto_failover), seen, enabled, bool(self.smart_triage))

    def order_for(self, selected: str) -> list[str]:
        """The manually selected provider always goes first; enabled others follow by priority."""
        cfg = self.normalized()
        selected = selected.casefold()
        order = [selected] if selected in KNOWN_PROVIDERS else []
        if cfg.auto_failover:
            order += [key for key in cfg.priority if cfg.enabled.get(key, False) and key != selected]
        return order

    def to_json(self) -> str:
        cfg = self.normalized()
        return json.dumps({"auto_failover": cfg.auto_failover, "priority": cfg.priority,
                           "enabled": cfg.enabled, "smart_triage": cfg.smart_triage}, ensure_ascii=False)

    @classmethod
    def from_json(cls, text: str | None) -> "RoutingConfig":
        """Tolerant loader: invalid or missing settings fall back to safe defaults."""
        if not text:
            return cls().normalized()
        try:
            data = json.loads(text)
            if not isinstance(data, dict):
                raise ValueError
            enabled = data.get("enabled", {})
            return cls(
                auto_failover=bool(data.get("auto_failover", True)),
                priority=[str(item) for item in data.get("priority", []) if isinstance(item, str)],
                enabled={str(k).casefold(): bool(v) for k, v in enabled.items()} if isinstance(enabled, dict) else {},
                smart_triage=bool(data.get("smart_triage", False)),
            ).normalized()
        except (ValueError, TypeError):
            return cls().normalized()
