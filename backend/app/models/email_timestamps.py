"""Timestamp parsing rules for normalized provider messages."""

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime


class EmailTimestampError(ValueError):
    """Raised when a provider message has no trustworthy received timestamp."""


def parse_gmail_received_at(internal_date, date_header):
    """Prefer Gmail epoch milliseconds, then a timezone-aware RFC 2822 Date header."""
    if isinstance(internal_date, (str, int)) and not isinstance(internal_date, bool):
        try:
            milliseconds = int(str(internal_date).strip())
            if milliseconds < 0:
                raise ValueError
            return datetime.fromtimestamp(milliseconds / 1000, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            pass
    if isinstance(date_header, str) and date_header.strip():
        try:
            parsed_date = parsedate_to_datetime(date_header)
            if parsed_date.tzinfo is None or parsed_date.utcoffset() is None:
                raise ValueError
            return parsed_date.astimezone(timezone.utc)
        except (TypeError, ValueError, IndexError, OverflowError):
            pass
    raise EmailTimestampError("Gmail message has no valid received timestamp.")


def parse_sample_received_at(value):
    """Parse fixture timestamps; naive fixture timestamps are explicitly UTC."""
    if not isinstance(value, str) or not value.strip():
        raise EmailTimestampError("Sample email has no valid received timestamp.")
    try:
        parsed_date = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise EmailTimestampError("Sample email has no valid received timestamp.") from exc
    if parsed_date.tzinfo is None or parsed_date.utcoffset() is None:
        return parsed_date.replace(tzinfo=timezone.utc)
    return parsed_date.astimezone(timezone.utc)
