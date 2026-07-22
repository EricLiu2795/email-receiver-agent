from pathlib import Path
import sys
import unittest
from unittest.mock import patch


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from connectors import gmail_connector
from connectors.gmail_parser import convert_gmail_message_to_email as parser_convert


class FakeRequest:
    def __init__(self, response):
        self.response = response

    def execute(self):
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class FakeMessagesResource:
    def __init__(self, list_responses, message_responses):
        self.list_responses = list_responses
        self.message_responses = message_responses
        self.list_calls = []
        self.get_calls = []

    def list(self, **kwargs):
        self.list_calls.append(kwargs)
        return FakeRequest(self.list_responses.get(kwargs.get("pageToken"), {}))

    def get(self, **kwargs):
        self.get_calls.append(kwargs)
        return FakeRequest(self.message_responses.get(kwargs["id"], RuntimeError("not found")))


class FakeService:
    def __init__(self, list_responses, message_responses):
        self.messages_resource = FakeMessagesResource(list_responses, message_responses)

    def users(self):
        return self

    def messages(self):
        return self.messages_resource


def full_message(message_id):
    return {
        "id": message_id,
        "internalDate": "0",
        "payload": {"headers": [{"name": "From", "value": "Sender <sender@example.com>"}]},
        "snippet": f"snippet-{message_id}",
    }


class GmailConnectorTests(unittest.TestCase):
    def load(self, list_responses, message_responses, max_results):
        service = FakeService(list_responses, message_responses)
        with patch.object(gmail_connector, "GMAIL_QUERY", "in:inbox"), patch.object(
            gmail_connector, "GMAIL_ACCOUNT_NAME", "test-account"
        ):
            emails = gmail_connector.load_gmail_emails(max_results, service=service)
        return emails, service.messages_resource

    def test_single_page_without_next_token(self):
        emails, resource = self.load(
            {None: {"messages": [{"id": "a"}]}}, {"a": full_message("a")}, 3
        )
        self.assertEqual([email.id for email in emails], ["a"])
        self.assertEqual(len(resource.list_calls), 1)

    def test_multiple_pages_preserve_list_order(self):
        emails, resource = self.load(
            {
                None: {"messages": [{"id": "a"}], "nextPageToken": "page-2"},
                "page-2": {"messages": [{"id": "b"}, {"id": "c"}]},
            },
            {message_id: full_message(message_id) for message_id in ("a", "b", "c")},
            3,
        )
        self.assertEqual([email.id for email in emails], ["a", "b", "c"])
        self.assertEqual([call.get("pageToken") for call in resource.list_calls], [None, "page-2"])

    def test_total_limit_stops_mid_page_without_extra_detail_requests(self):
        emails, resource = self.load(
            {None: {"messages": [{"id": "a"}, {"id": "b"}, {"id": "c"}], "nextPageToken": "unused"}},
            {message_id: full_message(message_id) for message_id in ("a", "b", "c")},
            2,
        )
        self.assertEqual([email.id for email in emails], ["a", "b"])
        self.assertEqual([call["id"] for call in resource.get_calls], ["a", "b"])
        self.assertEqual(len(resource.list_calls), 1)

    def test_later_page_requests_only_remaining_count(self):
        _emails, resource = self.load(
            {
                None: {"messages": [{"id": "a"}, {"id": "b"}], "nextPageToken": "page-2"},
                "page-2": {"messages": [{"id": "c"}]},
            },
            {message_id: full_message(message_id) for message_id in ("a", "b", "c")},
            3,
        )
        self.assertEqual([call["maxResults"] for call in resource.list_calls], [3, 1])

    def test_empty_and_missing_messages_are_safe(self):
        for response in ({"messages": []}, {}):
            with self.subTest(response=response):
                emails, resource = self.load({None: response}, {}, 2)
                self.assertEqual(emails, [])
                self.assertEqual(resource.get_calls, [])

    def test_repeated_page_token_stops_pagination(self):
        with self.assertLogs("connectors.gmail_connector", level="WARNING") as logs:
            emails, resource = self.load(
                {
                    None: {"messages": [{"id": "a"}], "nextPageToken": "repeat"},
                    "repeat": {"messages": [{"id": "b"}], "nextPageToken": "repeat"},
                },
                {"a": full_message("a"), "b": full_message("b")},
                3,
            )
        self.assertEqual([email.id for email in emails], ["a", "b"])
        self.assertEqual(len(resource.list_calls), 2)
        self.assertIn("provider=gmail category=repeated_page_token", "\n".join(logs.output))

    def test_missing_id_isolated_from_valid_sibling(self):
        with self.assertLogs("connectors.gmail_connector", level="WARNING") as logs:
            emails, resource = self.load(
                {None: {"messages": [{}, {"id": "good"}]}},
                {"good": full_message("good")},
                2,
            )
        self.assertEqual([email.id for email in emails], ["good"])
        self.assertEqual([call["id"] for call in resource.get_calls], ["good"])
        self.assertIn("provider=gmail category=missing_message_id", "\n".join(logs.output))

    def test_get_failure_isolated_from_valid_sibling(self):
        with self.assertLogs("connectors.gmail_connector", level="WARNING") as logs:
            emails, _resource = self.load(
                {None: {"messages": [{"id": "bad"}, {"id": "good"}]}},
                {"bad": RuntimeError("denied"), "good": full_message("good")},
                2,
            )
        self.assertEqual([email.id for email in emails], ["good"])
        self.assertIn("message_id=bad category=message_fetch_failed", "\n".join(logs.output))

    def test_normalization_failure_isolated_from_valid_sibling(self):
        def normalize(message):
            if message["id"] == "bad":
                raise ValueError("invalid message")
            return parser_convert(message, "test-account")

        with patch.object(gmail_connector, "convert_gmail_message_to_email", side_effect=normalize):
            with self.assertLogs("connectors.gmail_connector", level="WARNING") as logs:
                emails, _resource = self.load(
                    {None: {"messages": [{"id": "bad"}, {"id": "good"}]}},
                    {"bad": full_message("bad"), "good": full_message("good")},
                    2,
                )
        self.assertEqual([email.id for email in emails], ["good"])
        self.assertIn("message_id=bad category=message_normalization_failed", "\n".join(logs.output))

    def test_invalid_timestamp_isolated_from_valid_sibling(self):
        bad_message = full_message("bad")
        bad_message["internalDate"] = "invalid"
        with self.assertLogs("connectors.gmail_connector", level="WARNING") as logs:
            emails, _resource = self.load(
                {None: {"messages": [{"id": "bad"}, {"id": "good"}]}},
                {"bad": bad_message, "good": full_message("good")},
                2,
            )
        self.assertEqual([email.id for email in emails], ["good"])
        self.assertIn("message_id=bad category=message_normalization_failed", "\n".join(logs.output))

    def test_list_failure_is_fatal(self):
        service = FakeService({None: RuntimeError("network unavailable")}, {})
        with self.assertRaisesRegex(gmail_connector.GmailConnectorError, "Gmail list request failed"):
            gmail_connector.load_gmail_emails(1, service=service)


if __name__ == "__main__":
    unittest.main()
