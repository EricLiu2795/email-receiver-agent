"""Compatibility adapter for the unchanged dictionary-backed seen-email state."""

from models.normalized_email import NormalizedEmail


def to_state_email_dict(email: NormalizedEmail):
    return {"id": email.id, "account": email.account, "provider": email.provider}
