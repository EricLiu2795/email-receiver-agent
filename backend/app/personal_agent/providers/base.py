"""Transport boundary for two-way personal messaging."""

from typing import Protocol

from personal_agent.models import IncomingMessage, OutgoingMessage


class PersonalMessagingError(RuntimeError):
    """Sanitized personal messaging transport error."""


class PersonalMessagingProvider(Protocol):
    provider_name: str

    def receive(self) -> list[IncomingMessage]:
        """Return currently available messages without provider-specific types."""

    def send(self, message: OutgoingMessage) -> None:
        """Send one message to one explicitly selected conversation."""

