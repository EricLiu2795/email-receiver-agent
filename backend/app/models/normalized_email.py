"""Authoritative typed representation for provider-normalized emails."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import getaddresses


class NormalizedEmailValidationError(ValueError):
    """Raised when data cannot satisfy the normalized email contract."""


def normalize_recipients(value):
    """Parse one or more RFC address headers into a stable list of addresses."""
    if value is None:
        return []
    if isinstance(value, str):
        headers = [value]
    elif isinstance(value, (list, tuple)) and all(isinstance(item, str) for item in value):
        headers = list(value)
    else:
        raise NormalizedEmailValidationError("Email recipients must be text headers.")
    return [address.strip() for _name, address in getaddresses(headers) if address.strip()]


@dataclass
class NormalizedEmail:
    id: str
    account: str
    provider: str
    from_name: str
    from_email: str
    to: list[str]
    subject: str
    received_at: datetime
    body: str
    has_attachments: bool
    thread_id: str | None = None
    labels: list[str] = field(default_factory=list)

    def __post_init__(self):
        for field_name in ("id", "account", "provider"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise NormalizedEmailValidationError(f"Normalized email {field_name} must be a non-empty string.")
            setattr(self, field_name, value.strip())
        for field_name in ("from_name", "from_email", "subject", "body"):
            if not isinstance(getattr(self, field_name), str):
                raise NormalizedEmailValidationError(f"Normalized email {field_name} must be a string.")
        self.from_name = self.from_name.strip()
        self.from_email = self.from_email.strip()
        if not self.from_email or "@" not in self.from_email:
            raise NormalizedEmailValidationError("Normalized email must include a valid sender address.")
        self.to = normalize_recipients(self.to)
        if not isinstance(self.received_at, datetime) or self.received_at.tzinfo is None or self.received_at.utcoffset() is None:
            raise NormalizedEmailValidationError("Normalized email received_at must be timezone-aware.")
        self.received_at = self.received_at.astimezone(timezone.utc)
        if not isinstance(self.has_attachments, bool):
            raise NormalizedEmailValidationError("Normalized email has_attachments must be Boolean.")
        if self.thread_id is not None:
            if not isinstance(self.thread_id, str):
                raise NormalizedEmailValidationError("Normalized email thread_id must be a string or None.")
            self.thread_id = self.thread_id.strip() or None
        if not isinstance(self.labels, list) or not all(isinstance(label, str) for label in self.labels):
            raise NormalizedEmailValidationError("Normalized email labels must be a list of strings.")
        self.labels = list(self.labels)

    def to_pipeline_dict(self):
        """Temporary adapter while downstream services remain dictionary-based."""
        return {
            "id": self.id, "account": self.account, "provider": self.provider,
            "from_name": self.from_name, "from_email": self.from_email,
            "to": ", ".join(self.to), "subject": self.subject,
            "received_at": self.received_at.isoformat(), "body": self.body,
            "labels": list(self.labels), "has_attachments": self.has_attachments,
            "thread_id": self.thread_id,
        }
