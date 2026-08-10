"""In-memory personal messaging provider for offline tests and demos."""

from collections import deque
from datetime import datetime, timezone

from personal_agent.models import IncomingMessage, OutgoingMessage


class MockPersonalMessagingProvider:
    provider_name = "mock_personal_wechat"

    def __init__(self, incoming=None):
        self._incoming = deque(incoming or [])
        self.sent: list[OutgoingMessage] = []

    def push_incoming(self, message: IncomingMessage):
        self._incoming.append(message)

    def receive(self) -> list[IncomingMessage]:
        messages = list(self._incoming)
        self._incoming.clear()
        return messages

    def send(self, message: OutgoingMessage) -> None:
        self.sent.append(message)

    def make_incoming(self, text: str, sender_id: str, conversation_id: str | None = None, message_id: str | None = None):
        return IncomingMessage(
            message_id=message_id or f"mock-{len(self._incoming) + len(self.sent) + 1}",
            conversation_id=conversation_id or sender_id,
            sender_id=sender_id,
            text=text,
            timestamp=datetime.now(timezone.utc),
            provider=self.provider_name,
        )

