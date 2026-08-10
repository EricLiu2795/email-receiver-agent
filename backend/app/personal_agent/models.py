"""Provider-neutral personal messaging models."""

from dataclasses import dataclass
from datetime import datetime, timezone


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Personal message timestamp must be timezone-aware.")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True)
class IncomingMessage:
    message_id: str
    conversation_id: str
    sender_id: str
    text: str
    timestamp: datetime
    provider: str

    def __post_init__(self):
        for field_name in ("message_id", "conversation_id", "sender_id", "provider"):
            if not isinstance(getattr(self, field_name), str) or not getattr(self, field_name).strip():
                raise ValueError(f"Personal message {field_name} must be non-empty.")
        if not isinstance(self.text, str):
            raise ValueError("Personal message text must be a string.")
        object.__setattr__(self, "timestamp", _utc(self.timestamp))


@dataclass(frozen=True)
class OutgoingMessage:
    conversation_id: str
    recipient_id: str
    text: str
    timestamp: datetime
    provider: str

    def __post_init__(self):
        for field_name in ("conversation_id", "recipient_id", "provider"):
            if not isinstance(getattr(self, field_name), str) or not getattr(self, field_name).strip():
                raise ValueError(f"Outgoing message {field_name} must be non-empty.")
        if not isinstance(self.text, str) or not self.text.strip():
            raise ValueError("Outgoing message text must be non-empty.")
        object.__setattr__(self, "timestamp", _utc(self.timestamp))

