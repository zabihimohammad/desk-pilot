from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Callable
from threading import RLock

from my_ai_agent.core.application.models import AppEvent

logger = logging.getLogger(__name__)
EventHandler = Callable[[AppEvent], None]


class EventBus:
    """Small in-process event bus. Handlers run synchronously in registration order."""

    def __init__(self) -> None:
        self._handlers: dict[str, list[EventHandler]] = defaultdict(list)
        self._lock = RLock()

    def subscribe(self, event_name: str, handler: EventHandler) -> Callable[[], None]:
        if not event_name:
            raise ValueError("event_name cannot be empty")
        with self._lock:
            self._handlers[event_name].append(handler)

        def unsubscribe() -> None:
            with self._lock:
                handlers = self._handlers.get(event_name, [])
                if handler in handlers:
                    handlers.remove(handler)

        return unsubscribe

    def publish(self, event: AppEvent) -> None:
        with self._lock:
            handlers = tuple(self._handlers.get(event.name, ())) + tuple(
                self._handlers.get("*", ())
            )
        for handler in handlers:
            try:
                handler(event)
            except Exception:
                # A UI/logging observer must not crash the application use-case.
                logger.exception("Event handler failed for %s", event.name)
