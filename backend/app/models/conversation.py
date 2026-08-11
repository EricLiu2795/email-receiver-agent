"""Provider-neutral internal conversation identity and views."""

from dataclasses import dataclass
from datetime import datetime, timezone

from models.normalized_email import NormalizedEmail


def _utc_datetime(value, field_name):
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware.")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True)
class Conversation:
    conversation_id: str
    created_at: datetime
    updated_at: datetime
    messages: tuple[NormalizedEmail, ...] = ()

    def __post_init__(self):
        if not isinstance(self.conversation_id, str) or not self.conversation_id.strip():
            raise ValueError("conversation_id must be a non-empty string.")
        object.__setattr__(self, "conversation_id", self.conversation_id.strip())
        object.__setattr__(self, "created_at", _utc_datetime(self.created_at, "created_at"))
        object.__setattr__(self, "updated_at", _utc_datetime(self.updated_at, "updated_at"))
        if not isinstance(self.messages, tuple) or not all(
            isinstance(message, NormalizedEmail) for message in self.messages
        ):
            raise ValueError("Conversation messages must be a tuple of NormalizedEmail values.")
