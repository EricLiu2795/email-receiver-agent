from pathlib import Path
import sys
import unittest


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from connectors.gmail_connector import (
    GmailConversationHydrationError,
    GmailConversationHydrationProvider,
)
from connectors.hydration import (
    ConversationHydrationConfigurationError,
    ConversationHydrationProvider,
    ConversationHydrationUnsupportedError,
    require_conversation_hydration,
)
from models.normalized_email import MessageDirection


class FakeRequest:
    def __init__(self, response):
        self.response = response

    def execute(self):
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class FakeThreadsResource:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def get(self, **kwargs):
        self.calls.append(kwargs)
        return FakeRequest(self.response)


class FakeService:
    def __init__(self, response):
        self.threads_resource = FakeThreadsResource(response)

    def users(self):
        return self

    def threads(self):
        return self.threads_resource


def gmail_message(
    message_id,
    timestamp,
    from_value,
    to_value,
    label_ids,
    message_id_header,
    in_reply_to=None,
    references=None,
    thread_id="thread-1",
):
    headers = [
        {"name": "From", "value": from_value},
        {"name": "To", "value": to_value},
        {"name": "Subject", "value": "Conversation"},
        {"name": "Message-ID", "value": message_id_header},
    ]
    if in_reply_to is not None:
        headers.append({"name": "In-Reply-To", "value": in_reply_to})
    if references is not None:
        headers.append({"name": "References", "value": references})
    return {
        "id": message_id,
        "threadId": thread_id,
        "internalDate": str(timestamp),
        "labelIds": label_ids,
        "payload": {"headers": headers},
    }


class GmailHydrationTests(unittest.TestCase):
    def test_full_thread_returns_normalized_messages_in_chronological_order(self):
        response = {
            "id": "thread-1",
            "messages": [
                gmail_message("m4", 4000, "User <user@example.com>", "r@example.com", ["SENT"], "<m4@test>", "<m3@test>", "<m1@test> <m3@test>"),
                gmail_message("m2", 2000, "User <user@example.com>", "r@example.com", ["SENT"], "<m2@test>", "<m1@test>", "<m1@test>"),
                gmail_message("m1", 1000, "Recruiter <r@example.com>", "user@example.com", ["INBOX"], "<m1@test>"),
                gmail_message("m3", 3000, "Recruiter <r@example.com>", "user@example.com", ["INBOX"], "<m3@test>", "<m2@test>", "<m1@test> <m2@test>"),
            ],
        }
        service = FakeService(response)
        provider = GmailConversationHydrationProvider("account-a", service=service)
        messages = provider.fetch_conversation("account-a", "thread-1")
        self.assertEqual([message.id for message in messages], ["m1", "m2", "m3", "m4"])
        self.assertEqual([message.direction for message in messages], [
            MessageDirection.INBOUND, MessageDirection.OUTBOUND,
            MessageDirection.INBOUND, MessageDirection.OUTBOUND,
        ])
        self.assertTrue(all(message.account == "account-a" for message in messages))
        self.assertTrue(all(message.provider_conversation_id == "thread-1" for message in messages))
        self.assertEqual(messages[3].in_reply_to, "<m3@test>")
        self.assertEqual(messages[2].references, ["<m1@test>", "<m2@test>"])
        self.assertEqual(
            service.threads_resource.calls,
            [{"userId": "me", "id": "thread-1", "format": "full"}],
        )

    def test_branching_reply_headers_are_preserved_without_graph_logic(self):
        response = {
            "messages": [
                gmail_message("a", 1000, "Sender <s@example.com>", "u@example.com", ["INBOX"], "<a@test>"),
                gmail_message("b", 2000, "User <u@example.com>", "s@example.com", ["SENT"], "<b@test>", "<a@test>", "<a@test>"),
                gmail_message("c", 3000, "User <u@example.com>", "s@example.com", ["SENT"], "<c@test>", "<a@test>", "<a@test>"),
            ]
        }
        messages = GmailConversationHydrationProvider("account-a", service=FakeService(response)).fetch_conversation("account-a", "thread-1")
        self.assertEqual(messages[1].in_reply_to, messages[2].in_reply_to)
        self.assertEqual(messages[1].references, ["<a@test>"])
        self.assertEqual(messages[2].references, ["<a@test>"])

    def test_missing_thread_id_on_message_uses_requested_provider_hint(self):
        raw = gmail_message("m1", 1000, "Sender <s@example.com>", "u@example.com", ["INBOX"], "<m1@test>", thread_id=None)
        raw.pop("threadId")
        messages = GmailConversationHydrationProvider("account-a", service=FakeService({"messages": [raw]})).fetch_conversation("account-a", "thread-1")
        self.assertEqual(messages[0].provider_conversation_id, "thread-1")

    def test_malformed_message_is_skipped_when_sibling_is_valid(self):
        valid = gmail_message("good", 1000, "Sender <s@example.com>", "u@example.com", ["INBOX"], "<good@test>")
        malformed = {"id": "bad", "payload": {"headers": []}}
        with self.assertLogs("connectors.gmail_connector", level="WARNING") as logs:
            messages = GmailConversationHydrationProvider(
                "account-a", service=FakeService({"messages": [malformed, valid]})
            ).fetch_conversation("account-a", "thread-1")
        self.assertEqual([message.id for message in messages], ["good"])
        self.assertIn("conversation_message_normalization_failed", "\n".join(logs.output))

    def test_empty_or_all_malformed_thread_is_an_error(self):
        with self.assertLogs("connectors.gmail_connector", level="WARNING"):
            for response in ({"messages": []}, {"messages": [{"id": "bad", "payload": {}}]}):
                with self.subTest(response=response), self.assertRaises(GmailConversationHydrationError):
                    GmailConversationHydrationProvider(
                        "account-a", service=FakeService(response)
                    ).fetch_conversation("account-a", "thread-1")

    def test_account_context_is_scoped_and_uses_the_provider_instance(self):
        service_a = FakeService({"messages": [gmail_message("a", 1000, "s@example.com", "u@example.com", ["INBOX"], "<a@test>")]})
        service_b = FakeService({"messages": [gmail_message("b", 1000, "s@example.com", "u@example.com", ["INBOX"], "<b@test>")]})
        provider_a = GmailConversationHydrationProvider("account-a", service=service_a)
        provider_b = GmailConversationHydrationProvider("account-b", service=service_b)
        self.assertEqual(provider_a.fetch_conversation("account-a", "thread-1")[0].account, "account-a")
        self.assertEqual(provider_b.fetch_conversation("account-b", "thread-1")[0].account, "account-b")
        with self.assertRaises(ConversationHydrationConfigurationError):
            provider_a.fetch_conversation("account-b", "thread-1")
        self.assertEqual(len(service_a.threads_resource.calls), 1)
        self.assertEqual(len(service_b.threads_resource.calls), 1)

    def test_api_failure_is_wrapped_and_chained(self):
        underlying = RuntimeError("network")
        with self.assertRaises(GmailConversationHydrationError) as raised:
            GmailConversationHydrationProvider(
                "account-a", service=FakeService(underlying)
            ).fetch_conversation("account-a", "thread-1")
        self.assertIs(raised.exception.__cause__, underlying)

    def test_provider_neutral_capability_has_no_gmail_payload_requirement(self):
        class FakeProvider:
            provider_name = "other"

            def fetch_conversation(self, account, provider_conversation_id):
                return []

        provider = FakeProvider()
        self.assertIs(require_conversation_hydration(provider), provider)
        self.assertIsInstance(provider, ConversationHydrationProvider)
        with self.assertRaises(ConversationHydrationUnsupportedError):
            require_conversation_hydration(object())

    def test_missing_identifier_fails_without_api_call(self):
        service = FakeService({"messages": []})
        provider = GmailConversationHydrationProvider("account-a", service=service)
        with self.assertRaises(ConversationHydrationConfigurationError):
            provider.fetch_conversation("account-a", "")
        self.assertEqual(service.threads_resource.calls, [])


if __name__ == "__main__":
    unittest.main()
