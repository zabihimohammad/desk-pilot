from my_ai_agent.core.application.event_bus import EventBus
from my_ai_agent.core.application.models import AppEvent


def test_subscribe_unsubscribe_and_wildcard() -> None:
    bus = EventBus()
    seen: list[str] = []
    remove = bus.subscribe("sample", lambda event: seen.append("specific"))
    bus.subscribe("*", lambda event: seen.append("wildcard"))
    bus.publish(AppEvent(name="sample"))
    remove()
    bus.publish(AppEvent(name="sample"))
    assert seen == ["specific", "wildcard", "wildcard"]


def test_handler_failure_does_not_block_other_handlers() -> None:
    bus = EventBus()
    seen: list[str] = []
    def broken(event: AppEvent) -> None:
        raise RuntimeError("observer error")
    bus.subscribe("sample", broken)
    bus.subscribe("sample", lambda event: seen.append("ok"))
    bus.publish(AppEvent(name="sample"))
    assert seen == ["ok"]
