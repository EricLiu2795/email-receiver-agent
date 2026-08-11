"""Dependency-free helpers for normalizing Gmail API message payloads."""

import base64
import binascii
from email.utils import parseaddr

from models.email_timestamps import EmailTimestampError, parse_gmail_received_at
from models.normalized_email import (
    MessageDirection,
    NormalizedEmail,
    NormalizedEmailValidationError,
    normalize_recipients,
    normalize_references,
)

class GmailMessageNormalizationError(ValueError):
    """Raised when a Gmail message lacks data required by the shared schema."""


def decode_gmail_body(data):
    """Decode Gmail base64url text, replacing invalid UTF-8 and rejecting bad data."""
    if not isinstance(data, str) or not data:
        return ""

    try:
        encoded_data = data.encode("ascii")
        padded_data = encoded_data + (b"=" * (-len(encoded_data) % 4))
        decoded_bytes = base64.b64decode(padded_data, altchars=b"-_", validate=True)
        return decoded_bytes.decode("utf-8", errors="replace")
    except (UnicodeEncodeError, ValueError, binascii.Error):
        return ""


def _get_part_headers(part):
    headers = part.get("headers", []) if isinstance(part, dict) else []
    return headers if isinstance(headers, list) else []


def is_attachment_part(part):
    """Return whether a MIME part has explicit attachment evidence.

    Named inline files count as attachments for the current Boolean field. Unnamed
    inline body parts, including normal HTML bodies, do not.
    """
    if not isinstance(part, dict):
        return False

    filename = part.get("filename", "")
    if isinstance(filename, str) and filename.strip():
        return True

    for header in _get_part_headers(part):
        if not isinstance(header, dict):
            continue
        name = header.get("name", "")
        value = header.get("value", "")
        if (
            isinstance(name, str)
            and isinstance(value, str)
            and name.lower() == "content-disposition"
            and "attachment" in value.lower()
        ):
            return True

    return False


def _walk_parts(part, parent_is_attachment=False):
    if not isinstance(part, dict):
        return

    part_is_attachment = parent_is_attachment or is_attachment_part(part)
    yield part, part_is_attachment

    parts = part.get("parts", [])
    if not isinstance(parts, list):
        return
    for child in parts:
        yield from _walk_parts(child, part_is_attachment)


def extract_preferred_body(payload):
    """Return the first non-attachment plain body, otherwise HTML, otherwise empty."""
    plain_text_body = ""
    html_body = ""

    for part, is_attachment in _walk_parts(payload):
        if is_attachment:
            continue

        mime_type = part.get("mimeType", "")
        if not isinstance(mime_type, str) or mime_type.lower() not in {
            "text/plain",
            "text/html",
        }:
            continue

        body = part.get("body", {})
        body_data = body.get("data") if isinstance(body, dict) else None
        decoded_body = decode_gmail_body(body_data)
        if not decoded_body:
            continue

        if mime_type.lower() == "text/plain" and not plain_text_body:
            plain_text_body = decoded_body
        elif mime_type.lower() == "text/html" and not html_body:
            html_body = decoded_body

    return plain_text_body or html_body


def has_attachment(payload):
    """Detect attachment evidence anywhere in an arbitrary Gmail MIME tree."""
    return any(is_attachment for _part, is_attachment in _walk_parts(payload))


def get_header(headers, name):
    if not isinstance(headers, list):
        return ""

    for header in headers:
        if not isinstance(header, dict):
            continue
        header_name = header.get("name", "")
        header_value = header.get("value", "")
        if (
            isinstance(header_name, str)
            and isinstance(header_value, str)
            and header_name.lower() == name.lower()
        ):
            return header_value
    return ""


def derive_gmail_direction(label_ids, from_email, account_name):
    """Map Gmail evidence to the provider-neutral direction enum.

    ``SENT`` and ``INBOX`` are interpreted only at this provider boundary.
    If labels do not establish direction, an account configured as an email
    address can provide a conservative sender comparison; otherwise direction
    remains unknown rather than being guessed.
    """
    labels = {label.upper() for label in label_ids if isinstance(label, str)}
    if "SENT" in labels:
        return MessageDirection.OUTBOUND
    if "INBOX" in labels:
        return MessageDirection.INBOUND
    if isinstance(account_name, str) and "@" in account_name and isinstance(from_email, str):
        if from_email.strip().lower() == account_name.strip().lower():
            return MessageDirection.OUTBOUND
    return MessageDirection.UNKNOWN


def convert_gmail_message_to_email(message, account_name):
    """Normalize one Gmail API message without allowing optional MIME data to abort it."""
    if not isinstance(message, dict):
        raise GmailMessageNormalizationError("Gmail message must be an object.")

    message_id = message.get("id")
    if not isinstance(message_id, str) or not message_id:
        raise GmailMessageNormalizationError("Gmail message is missing a valid id.")

    payload = message.get("payload", {})
    if not isinstance(payload, dict):
        payload = {}
    headers = payload.get("headers", [])

    from_header = get_header(headers, "From")
    from_name, from_email = parseaddr(from_header)
    if not from_email:
        raise GmailMessageNormalizationError("Gmail message is missing a valid sender address.")

    body = extract_preferred_body(payload)
    if not body:
        snippet = message.get("snippet", "")
        body = snippet if isinstance(snippet, str) else ""

    labels = message.get("labelIds", [])
    if not isinstance(labels, list) or not all(isinstance(label, str) for label in labels):
        labels = []

    thread_id = message.get("threadId")
    if not isinstance(thread_id, str) or not thread_id.strip():
        thread_id = None

    direction = derive_gmail_direction(labels, from_email, account_name)
    rfc_message_id = get_header(headers, "Message-ID") or None
    in_reply_to = get_header(headers, "In-Reply-To") or None
    references = normalize_references(get_header(headers, "References"))

    try:
        return NormalizedEmail(
            id=message_id, account=account_name, provider="gmail",
            from_name=from_name, from_email=from_email,
            to=normalize_recipients(get_header(headers, "To")),
            subject=get_header(headers, "Subject"),
            received_at=parse_gmail_received_at(
                message.get("internalDate"), get_header(headers, "Date")
            ),
            body=body, labels=labels, has_attachments=has_attachment(payload),
            thread_id=thread_id,
            direction=direction,
            rfc_message_id=rfc_message_id,
            in_reply_to=in_reply_to,
            references=references,
            provider_conversation_id=thread_id,
        )
    except (EmailTimestampError, NormalizedEmailValidationError) as exc:
        raise GmailMessageNormalizationError("Gmail message could not be normalized.") from exc
