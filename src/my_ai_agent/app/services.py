from __future__ import annotations

from my_ai_agent.core.application.event_bus import EventBus
from my_ai_agent.core.application.models import Conversation, ConversationMessage
from my_ai_agent.core.application.task_manager import TaskManager
from my_ai_agent.infrastructure.persistence.sqlite_store import SQLiteStore


class ConversationService:
    def __init__(self, store: SQLiteStore, events: EventBus) -> None:
        self._store = store
        self._events = events

    def create(self, title: str = "New conversation") -> Conversation:
        conversation = Conversation(title=title)
        self._store.save_conversation(conversation)
        return conversation

    def add_message(self, conversation_id: str, role: str, content: str) -> ConversationMessage:
        conversation = self._store.load_conversation(conversation_id)
        if conversation is None:
            raise KeyError(f"Conversation not found: {conversation_id}")
        message = ConversationMessage(role=role, content=content)
        conversation.add_message(message)
        self._store.save_conversation(conversation)
        from my_ai_agent.core.application.models import AppEvent
        self._events.publish(AppEvent(
            name="conversation.message_added", conversation_id=conversation_id,
            payload={"message_id": message.id, "role": message.role},
        ))
        return message

    def get(self, conversation_id: str) -> Conversation | None:
        return self._store.load_conversation(conversation_id)

    def list(self, limit: int = 100) -> list[dict]:
        return self._store.list_conversations(limit)
