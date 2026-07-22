import base64
from pathlib import Path
import sys
import unittest


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from connectors.gmail_parser import (
    GmailMessageNormalizationError,
    convert_gmail_message_to_email,
    decode_gmail_body,
    extract_preferred_body,
    has_attachment,
)


def encoded(value, strip_padding=False):
    result = base64.urlsafe_b64encode(value.encode("utf-8")).decode("ascii")
    return result.rstrip("=") if strip_padding else result


def text_part(mime_type, value, strip_padding=False):
    return {"mimeType": mime_type, "body": {"data": encoded(value, strip_padding)}}


class GmailParserTests(unittest.TestCase):
    def test_root_plain_text_body(self):
        self.assertEqual(extract_preferred_body(text_part("text/plain", "plain")), "plain")

    def test_root_html_body(self):
        self.assertEqual(extract_preferred_body(text_part("text/html", "<p>html</p>")), "<p>html</p>")

    def test_alternative_prefers_plain_text(self):
        payload = {"mimeType": "multipart/alternative", "parts": [text_part("text/html", "<p>html</p>"), text_part("text/plain", "plain")]}
        self.assertEqual(extract_preferred_body(payload), "plain")

    def test_nested_mixed_alternative_prefers_plain_text(self):
        payload = {"mimeType": "multipart/mixed", "parts": [{"mimeType": "multipart/alternative", "parts": [text_part("text/html", "<p>html</p>"), text_part("text/plain", "nested plain")]}]}
        self.assertEqual(extract_preferred_body(payload), "nested plain")

    def test_plain_text_nested_more_than_two_levels(self):
        payload = {"parts": [{"parts": [{"parts": [text_part("text/plain", "deep plain")]}]}]}
        self.assertEqual(extract_preferred_body(payload), "deep plain")

    def test_html_only_nested_message(self):
        payload = {"parts": [{"parts": [text_part("text/html", "<strong>only html</strong>")]}]}
        self.assertEqual(extract_preferred_body(payload), "<strong>only html</strong>")

    def test_padded_and_unpadded_base64url(self):
        self.assertEqual(decode_gmail_body(encoded("padded")), "padded")
        self.assertEqual(decode_gmail_body(encoded("unpadded", strip_padding=True)), "unpadded")

    def test_malformed_base64url_returns_empty_text(self):
        self.assertEqual(decode_gmail_body("%%%not-base64%%%"), "")

    def test_empty_body_uses_snippet_fallback_during_conversion(self):
        email = convert_gmail_message_to_email(
            {"id": "1", "internalDate": "0", "payload": {"headers": [{"name": "From", "value": "sender@example.com"}]}, "snippet": "snippet"},
            "account",
        )
        self.assertEqual(email.body, "snippet")

    def test_text_attachment_is_not_selected_as_the_message_body(self):
        payload = {
            "parts": [
                {"mimeType": "text/plain", "filename": "notes.txt", "body": {"data": encoded("attachment text")}},
                text_part("text/html", "<p>body html</p>"),
            ]
        }
        self.assertEqual(extract_preferred_body(payload), "<p>body html</p>")

    def test_root_and_nested_attachments_are_detected(self):
        root_attachment = {"mimeType": "text/plain", "filename": "notes.txt"}
        nested_attachment = {"parts": [{"parts": [{"headers": [{"name": "Content-Disposition", "value": "attachment; filename=report.pdf"}]}]}]}
        self.assertTrue(has_attachment(root_attachment))
        self.assertTrue(has_attachment(nested_attachment))

    def test_named_inline_image_counts_but_html_body_does_not(self):
        inline_image = {"mimeType": "image/png", "filename": "logo.png", "headers": [{"name": "Content-Disposition", "value": "inline"}]}
        self.assertTrue(has_attachment(inline_image))
        self.assertFalse(has_attachment(text_part("text/html", "<img src='cid:logo'>")))

    def test_missing_optional_fields_are_safe(self):
        email = convert_gmail_message_to_email(
            {"id": "1", "internalDate": "0", "payload": {"headers": [{"name": "From", "value": "sender@example.com"}]}, "labelIds": "bad"},
            "account",
        )
        self.assertEqual(email.from_email, "sender@example.com")
        self.assertEqual(email.body, "")
        self.assertEqual(email.labels, [])
        self.assertFalse(email.has_attachments)

    def test_malformed_child_does_not_block_valid_sibling(self):
        payload = {"parts": ["not a part", {"mimeType": "text/plain", "body": {"data": "%%%"}}, text_part("text/plain", "valid sibling")]}
        self.assertEqual(extract_preferred_body(payload), "valid sibling")

    def test_missing_message_id_has_a_clear_error(self):
        with self.assertRaisesRegex(GmailMessageNormalizationError, "missing a valid id"):
            convert_gmail_message_to_email({"payload": {}}, "account")


if __name__ == "__main__":
    unittest.main()
