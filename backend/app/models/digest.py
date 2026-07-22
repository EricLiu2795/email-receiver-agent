"""Channel-independent typed representation of an inbox digest."""

from dataclasses import dataclass
from datetime import datetime, timezone


def _require_utc_datetime(value, field_name):
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware.")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True)
class DigestItem:
    email_id: str
    thread_id: str | None
    sender_name: str
    sender_email: str
    subject: str
    received_at: datetime
    priority: str
    requires_action: bool
    reason: str
    matched_rule: str | None
    suggested_action: str | None
    has_attachments: bool

    def __post_init__(self):
        if self.priority not in {"high", "medium", "low"}:
            raise ValueError("Digest item priority must be high, medium, or low.")
        if not isinstance(self.requires_action, bool) or not isinstance(self.has_attachments, bool):
            raise ValueError("Digest item Boolean fields must be Boolean.")
        object.__setattr__(self, "received_at", _require_utc_datetime(self.received_at, "received_at"))


@dataclass(frozen=True)
class DigestSection:
    name: str
    items: tuple[DigestItem, ...]


@dataclass(frozen=True)
class Digest:
    generated_at: datetime
    total_count: int
    action_required_count: int
    sections: tuple[DigestSection, ...]

    def __post_init__(self):
        object.__setattr__(self, "generated_at", _require_utc_datetime(self.generated_at, "generated_at"))
