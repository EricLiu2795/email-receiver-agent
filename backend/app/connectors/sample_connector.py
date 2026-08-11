import json
from config import SAMPLE_EMAILS_PATH
from models.email_timestamps import parse_sample_received_at
from models.normalized_email import NormalizedEmail, normalize_recipients


def load_emails():
    with open(SAMPLE_EMAILS_PATH, "r", encoding="utf-8") as file:
        sample_emails = json.load(file)
    return [
        NormalizedEmail(
            id=email["id"], account=email["account"], provider=email["provider"],
            from_name=email.get("from_name", ""), from_email=email.get("from_email", ""),
            to=normalize_recipients(email.get("to")), subject=email.get("subject", ""),
            received_at=parse_sample_received_at(email.get("received_at")), body=email.get("body", ""),
            labels=email.get("labels", []), has_attachments=email.get("has_attachments", False),
            thread_id=email.get("thread_id"),
            direction=email.get("direction", "unknown"),
            rfc_message_id=email.get("rfc_message_id"),
            in_reply_to=email.get("in_reply_to"),
            references=email.get("references", []),
            provider_conversation_id=email.get("provider_conversation_id"),
        )
        for email in sample_emails
    ]
