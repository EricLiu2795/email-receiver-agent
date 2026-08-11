"""Authoritative typed representation for provider-normalized emails."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import getaddresses
from enum import Enum
import re


class NormalizedEmailValidationError(ValueError):
    """Raised when data cannot satisfy the normalized email contract."""


class MessageDirection(str, Enum):
    """Provider-neutral direction of a message relative to the user."""

    INBOUND = "inbound"
    OUTBOUND = "outbound"
    UNKNOWN = "unknown"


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


def normalize_references(value):
    """Normalize RFC References into an ordered, de-duplicated list."""
    if value is None:
        return []
    if isinstance(value, str):
        tokens = re.findall(r"<[^>]+>", value) or value.split()
    elif isinstance(value, (list, tuple)) and all(isinstance(item, str) for item in value):
        tokens = list(value)
    else:
        raise NormalizedEmailValidationError("Email references must be text headers.")
    normalized = []
    for token in tokens:
        token = token.strip()
        if token and token not in normalized:
            normalized.append(token)
    return normalized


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
    direction: MessageDirection = MessageDirection.UNKNOWN
    rfc_message_id: str | None = None
    in_reply_to: str | None = None
    references: list[str] = field(default_factory=list)
    provider_conversation_id: str | None = None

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
        if self.provider_conversation_id is not None:
            if not isinstance(self.provider_conversation_id, str):
                raise NormalizedEmailValidationError(
                    "Normalized email provider_conversation_id must be a string or None."
                )
            self.provider_conversation_id = self.provider_conversation_id.strip() or None
        # ``thread_id`` is retained as a compatibility field for the existing
        # digest/state boundary.  It is an alias for a provider conversation
        # hint, never the application's internal conversation identity.
        if self.provider_conversation_id is None:
            self.provider_conversation_id = self.thread_id
        elif self.thread_id is None:
            self.thread_id = self.provider_conversation_id
        if not isinstance(self.direction, MessageDirection):
            try:
                self.direction = MessageDirection(str(self.direction).strip().lower())
            except (TypeError, ValueError) as exc:
                raise NormalizedEmailValidationError(
                    "Normalized email direction must be inbound, outbound, or unknown."
                ) from exc
        self.rfc_message_id = self._normalize_optional_evidence(
            self.rfc_message_id, "rfc_message_id"
        )
        self.in_reply_to = self._normalize_optional_evidence(
            self.in_reply_to, "in_reply_to"
        )
        self.references = normalize_references(self.references)
        if not isinstance(self.labels, list) or not all(isinstance(label, str) for label in self.labels):
            raise NormalizedEmailValidationError("Normalized email labels must be a list of strings.")
        self.labels = list(self.labels)

    @staticmethod
    def _normalize_optional_evidence(value, field_name):
        if value is None:
            return None
        if not isinstance(value, str):
            raise NormalizedEmailValidationError(
                f"Normalized email {field_name} must be a string or None."
            )
        return value.strip() or None

    def to_pipeline_dict(self):
        """Temporary adapter while downstream services remain dictionary-based."""
        return {
            "id": self.id, "account": self.account, "provider": self.provider,
            "from_name": self.from_name, "from_email": self.from_email,
            "to": ", ".join(self.to), "subject": self.subject,
            "received_at": self.received_at.isoformat(), "body": self.body,
            "labels": list(self.labels), "has_attachments": self.has_attachments,
            "thread_id": self.thread_id,
            "direction": self.direction.value,
            "rfc_message_id": self.rfc_message_id,
            "in_reply_to": self.in_reply_to,
            "references": list(self.references),
            "provider_conversation_id": self.provider_conversation_id,
        }
