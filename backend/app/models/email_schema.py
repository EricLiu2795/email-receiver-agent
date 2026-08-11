"""Compatibility validation adapter for legacy pipeline dictionaries."""

from models.email_timestamps import parse_sample_received_at
from models.normalized_email import NormalizedEmail, NormalizedEmailValidationError


def validate_email(email):
    """Validate through the authoritative NormalizedEmail contract."""
    try:
        if isinstance(email, NormalizedEmail):
            return []
        if not isinstance(email, dict):
            raise NormalizedEmailValidationError("Normalized email must be an object.")
        NormalizedEmail(
            id=email.get("id"), account=email.get("account"), provider=email.get("provider"),
            from_name=email.get("from_name", ""), from_email=email.get("from_email", ""),
            to=email.get("to"), subject=email.get("subject", ""),
            received_at=parse_sample_received_at(email.get("received_at")), body=email.get("body", ""),
            labels=email.get("labels", []), has_attachments=email.get("has_attachments", False),
            thread_id=email.get("thread_id"),
            direction=email.get("direction", "unknown"),
            rfc_message_id=email.get("rfc_message_id"),
            in_reply_to=email.get("in_reply_to"),
            references=email.get("references", []),
            provider_conversation_id=email.get("provider_conversation_id"),
        )
    except (NormalizedEmailValidationError, ValueError) as exc:
        return [str(exc)]
    return []
