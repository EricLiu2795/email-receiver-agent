from datetime import datetime, timezone
from pathlib import Path
import sys
import unittest


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from connectors.gmail_parser import GmailMessageNormalizationError, convert_gmail_message_to_email
from connectors.sample_connector import load_emails as load_sample_emails
from models.email_timestamps import EmailTimestampError, parse_gmail_received_at
from models.normalized_email import NormalizedEmail, NormalizedEmailValidationError


def make_email(**overrides):
    values = {
        "id": "message-1", "account": "account", "provider": "gmail",
        "from_name": "Sender", "from_email": "sender@example.com",
        "to": ["recipient@example.com"], "subject": "Subject",
        "received_at": datetime(2026, 1, 1, tzinfo=timezone.utc), "body": "Body",
        "has_attachments": False,
    }
    values.update(overrides)
    return NormalizedEmail(**values)


def gmail_message(**overrides):
    values = {
        "id": "gmail-1", "internalDate": "1000", "threadId": "thread-1",
        "payload": {"headers": [
            {"name": "From", "value": "Jane Sender <jane@example.com>"},
            {"name": "To", "value": "recipient@example.com"},
            {"name": "Subject", "value": "Hello"},
            {"name": "Date", "value": "Tue, 21 Jun 2026 09:12:00 -0400"},
        ]},
    }
    values.update(overrides)
    return values


class NormalizedEmailTests(unittest.TestCase):
    def test_valid_model_creation_and_utc_serialization(self):
        email = make_email(received_at=datetime(2026, 1, 1, 8, tzinfo=timezone.utc))
        self.assertEqual(email.to_pipeline_dict()["received_at"], "2026-01-01T08:00:00+00:00")

    def test_empty_identity_fields_and_naive_timestamp_are_rejected(self):
        for field_name in ("id", "account", "provider"):
            with self.subTest(field_name=field_name):
                with self.assertRaises(NormalizedEmailValidationError):
                    make_email(**{field_name: " "})
        with self.assertRaisesRegex(NormalizedEmailValidationError, "timezone-aware"):
            make_email(received_at=datetime(2026, 1, 1))

    def test_gmail_internal_date_precedence_and_rfc_fallback(self):
        preferred = convert_gmail_message_to_email(gmail_message(internalDate="1000"), "account")
        self.assertEqual(preferred.received_at, datetime(1970, 1, 1, 0, 0, 1, tzinfo=timezone.utc))
        fallback = convert_gmail_message_to_email(gmail_message(internalDate="bad"), "account")
        self.assertEqual(fallback.received_at.utcoffset().total_seconds(), 0)
        self.assertEqual(fallback.received_at.hour, 13)

    def test_invalid_gmail_timestamp_raises_clear_normalization_error(self):
        message = gmail_message(internalDate="bad", payload={"headers": [{"name": "From", "value": "sender@example.com"}]})
        with self.assertRaisesRegex(GmailMessageNormalizationError, "could not be normalized"):
            convert_gmail_message_to_email(message, "account")
        with self.assertRaises(EmailTimestampError):
            parse_gmail_received_at(None, None)

    def test_gmail_address_parsing_and_thread_id(self):
        single_recipient = convert_gmail_message_to_email(gmail_message(), "account")
        self.assertEqual(single_recipient.to, ["recipient@example.com"])
        email = convert_gmail_message_to_email(
            gmail_message(payload={"headers": [
                {"name": "From", "value": "Jane Sender <jane@example.com>"},
                {"name": "To", "value": '"Doe, Jane" <jane@example.com>, Other <other@example.com>'},
            ]}),
            "account",
        )
        self.assertEqual(email.from_name, "Jane Sender")
        self.assertEqual(email.from_email, "jane@example.com")
        self.assertEqual(email.to, ["jane@example.com", "other@example.com"])
        self.assertEqual(email.thread_id, "thread-1")

    def test_missing_sender_is_rejected(self):
        message = gmail_message(payload={"headers": [{"name": "To", "value": "recipient@example.com"}]})
        with self.assertRaisesRegex(GmailMessageNormalizationError, "valid sender address"):
            convert_gmail_message_to_email(message, "account")

    def test_sample_fixture_normalizes_to_models(self):
        emails = load_sample_emails()
        self.assertEqual(len(emails), 10)
        self.assertTrue(all(isinstance(email, NormalizedEmail) for email in emails))
        self.assertTrue(all(email.received_at.tzinfo == timezone.utc for email in emails))

    def test_compatibility_dictionary_preserves_required_keys_and_copies_labels(self):
        email = make_email(labels=["inbox"])
        pipeline_email = email.to_pipeline_dict()
        self.assertTrue({"id", "account", "provider", "from_name", "from_email", "subject", "body"}.issubset(pipeline_email))
        self.assertIn("thread_id", pipeline_email)
        pipeline_email["labels"].append("mutated")
        self.assertEqual(email.labels, ["inbox"])


if __name__ == "__main__":
    unittest.main()
