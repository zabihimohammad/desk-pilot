"""Conversation history is provider-neutral; this strips provider-private fields on the way out."""
from __future__ import annotations

from typing import Any


def normalize_history(messages: list[dict[str, Any]], provider_key: str) -> list[dict[str, Any]]:
    """Return a copy of ``messages`` that is safe to send to ``provider_key``.

    Gemini stores opaque thought-signature parts under ``_gemini_parts``. They are only
    meaningful to Gemini and make OpenAI-compatible APIs (Groq) reject the request, so every
    other provider receives the neutral OpenAI-style fields only. The content, the tool calls
    and the tool results themselves are preserved, so the conversation continues seamlessly.
    """
    keep_private = provider_key.casefold() == "gemini"
    result: list[dict[str, Any]] = []
    for message in messages:
        item = dict(message)
        if not keep_private:
            for key in [key for key in item if key.startswith("_")]:
                del item[key]
        result.append(item)
    return result
