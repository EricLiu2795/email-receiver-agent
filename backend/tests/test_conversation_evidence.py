from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from connectors.gmail_parser import convert_gmail_message_to_email
from models.conversation import Conversation
from models.normalized_email import MessageDirection, NormalizedEmail
from storage import schema as schema_definition
from storage.migrations import runner
from storage.sqlite_store import SQLiteStore, email_key


def make_email(**overrides):
    values = {
        "id": "message-1",
        "account": "account-a",
        "provider": "test",
        "from_name": "Sender",
        "from_email": "sender@example.test",
        "to": ["user@example.test"],
        "subject": "Subject",
        "received_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
        "body": "Body",
        "has_attachments": False,
    }
    values.update(overrides)
    return NormalizedEmail(**values)


class ConversationEvidenceTests(unittest.TestCase):
    def test_synthetic_conversation_fixture_covers_recruiter_and_branching_shapes(self):
        fixture_path = Path(__file__).resolve().parents[1] / "data" / "sample_conversation_evidence.json"
        fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
        self.assertEqual(len(fixture["recruiter_scheduling"]), 4)
        self.assertEqual(len(fixture["branching_replies"]), 3)
        self.assertEqual(
            {record["direction"] for records in fixture.values() for record in records},
            {"inbound", "outbound"},
        )

    def test_gmail_evidence_and_direction_are_provider_neutral(self):
        email = convert_gmail_message_to_email(
            {
                "id": "sent-1",
                "internalDate": "1000",
                "threadId": "gmail-thread-1",
                "labelIds": ["SENT"],
                "payload": {
                    "headers": [
                        {"name": "From", "value": "User <user@example.com>"},
                        {"name": "To", "value": "Recruiter <recruiter@example.com>"},
                        {"name": "Message-ID", "value": "<sent-1@example.com>"},
                        {"name": "In-Reply-To", "value": "<in-1@example.com>"},
                        {"name": "References", "value": "<root@example.com> <in-1@example.com>"},
                    ]
                },
            },
            "user@example.com",
        )
        self.assertEqual(email.direction, MessageDirection.OUTBOUND)
        self.assertEqual(email.provider_conversation_id, "gmail-thread-1")
        self.assertEqual(email.thread_id, "gmail-thread-1")
        self.assertEqual(email.rfc_message_id, "<sent-1@example.com>")
        self.assertEqual(email.in_reply_to, "<in-1@example.com>")
        self.assertEqual(email.references, ["<root@example.com>", "<in-1@example.com>"])

    def test_gmail_inbox_direction_and_unknown_direction(self):
        base = {
            "id": "in-1",
            "internalDate": "1000",
            "payload": {"headers": [{"name": "From", "value": "sender@example.com"}]},
        }
        inbox = convert_gmail_message_to_email({**base, "labelIds": ["INBOX"]}, "account")
        unknown = convert_gmail_message_to_email({**base, "id": "other", "labelIds": []}, "account")
        self.assertEqual(inbox.direction, MessageDirection.INBOUND)
        self.assertEqual(unknown.direction, MessageDirection.UNKNOWN)

    def test_v2_rows_migrate_with_conservative_evidence_defaults(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "v2.sqlite3"
            connection = sqlite3.connect(path)
            schema_definition.create_initial_schema(connection)
            runner.MIGRATIONS[1](connection)
            connection.execute(
                "UPDATE schema_meta SET value = '2' WHERE key = 'schema_version'"
            )
            connection.execute(
                """
                INSERT INTO emails(
                    email_key, id, account, provider, from_name, from_email,
                    recipients_json, subject, received_at, body, labels_json,
                    has_attachments, thread_id, first_seen_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "gmail:acct:old", "old", "acct", "gmail", "Sender", "sender@example.test",
                    "[\"user@example.test\"]", "Old", "2026-01-01T00:00:00+00:00", "Body",
                    "[]", 0, "gmail-thread-old", "2026-01-01T00:00:00+00:00",
                    "2026-01-01T00:00:00+00:00",
                ),
            )
            connection.commit()
            connection.close()

            with SQLiteStore(path) as store:
                row = store.connection.execute(
                    "SELECT direction, rfc_message_id, in_reply_to, references_json, "
                    "provider_conversation_id FROM emails WHERE email_key = ?",
                    ("gmail:acct:old",),
                ).fetchone()
                self.assertEqual(row["direction"], "unknown")
                self.assertIsNone(row["rfc_message_id"])
                self.assertIsNone(row["in_reply_to"])
                self.assertEqual(row["references_json"], "[]")
                self.assertEqual(row["provider_conversation_id"], "gmail-thread-old")
                self.assertEqual(
                    store.connection.execute(
                        "SELECT COUNT(*) FROM conversation_memberships"
                    ).fetchone()[0],
                    0,
                )

    def test_provider_hint_groups_only_same_provider_and_account(self):
        with tempfile.TemporaryDirectory() as temp, SQLiteStore(Path(temp) / "db.sqlite3") as store:
            first = make_email(id="a", provider="gmail", account="one", provider_conversation_id="G1")
            second = make_email(id="b", provider="gmail", account="one", provider_conversation_id="G1", received_at=first.received_at + timedelta(minutes=1))
            other_account = make_email(id="c", provider="gmail", account="two", provider_conversation_id="G1", received_at=first.received_at + timedelta(minutes=2))
            store.upsert_email(first)
            store.upsert_email(second)
            store.upsert_email(other_account)
            rows = store.connection.execute(
                "SELECT email_key, conversation_id FROM conversation_memberships ORDER BY email_key"
            ).fetchall()
            by_key = {row["email_key"]: row["conversation_id"] for row in rows}
            self.assertEqual(by_key[email_key(first)], by_key[email_key(second)])
            self.assertNotEqual(by_key[email_key(first)], by_key[email_key(other_account)])
            self.assertNotEqual(by_key[email_key(first)], "G1")

    def test_rfc_reply_and_branching_group_into_one_conversation(self):
        with tempfile.TemporaryDirectory() as temp, SQLiteStore(Path(temp) / "db.sqlite3") as store:
            root = make_email(id="root", rfc_message_id="<root@test>", received_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
            branch_b = make_email(id="b", rfc_message_id="<b@test>", in_reply_to="<root@test>", received_at=datetime(2026, 1, 1, 0, 1, tzinfo=timezone.utc))
            branch_c = make_email(id="c", rfc_message_id="<c@test>", in_reply_to="<root@test>", received_at=datetime(2026, 1, 1, 0, 2, tzinfo=timezone.utc))
            store.upsert_email(root)
            store.upsert_email(branch_b)
            store.upsert_email(branch_c)
            membership_rows = store.connection.execute(
                "SELECT email_key, conversation_id FROM conversation_memberships ORDER BY email_key"
            ).fetchall()
            self.assertEqual(len({row["conversation_id"] for row in membership_rows}), 1)
            conversation = store.get_conversation(membership_rows[0]["conversation_id"])
            self.assertIsInstance(conversation, Conversation)
            self.assertEqual([message.id for message in conversation.messages], ["root", "b", "c"])

    def test_reingesting_message_is_idempotent_for_membership(self):
        with tempfile.TemporaryDirectory() as temp, SQLiteStore(Path(temp) / "db.sqlite3") as store:
            email = make_email(provider_conversation_id="G1")
            store.upsert_email(email)
            first = store.connection.execute(
                "SELECT conversation_id FROM conversation_memberships WHERE email_key = ?",
                (email_key(email),),
            ).fetchone()[0]
            store.upsert_email(email)
            self.assertEqual(
                store.connection.execute(
                    "SELECT COUNT(*) FROM conversation_memberships WHERE email_key = ?",
                    (email_key(email),),
                ).fetchone()[0],
                1,
            )
            self.assertEqual(
                store.connection.execute("SELECT COUNT(*) FROM conversations").fetchone()[0],
                1,
            )
            self.assertEqual(
                store.connection.execute(
                    "SELECT conversation_id FROM conversation_memberships WHERE email_key = ?",
                    (email_key(email),),
                ).fetchone()[0],
                first,
            )

    def test_outbound_evidence_does_not_create_legacy_action_state(self):
        with tempfile.TemporaryDirectory() as temp, SQLiteStore(Path(temp) / "db.sqlite3") as store:
            outbound = make_email(
                direction=MessageDirection.OUTBOUND,
                from_email="user@example.test",
                to=["recipient@example.test"],
            )
            store.upsert_email(outbound)
            from models.classification import ClassificationResult

            store.upsert_classification(
                outbound,
                ClassificationResult(
                    priority="high", requires_action=True, reason="test", matched_rule="test",
                    suggested_action="test",
                ),
                "rule",
                "test",
            )
            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM classifications").fetchone()[0], 0)
            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM action_state").fetchone()[0], 0)
            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM conversations").fetchone()[0], 1)

            from classifiers.rule_classifier import bucket_emails
            buckets = bucket_emails([outbound])
            self.assertEqual(buckets.high + buckets.medium + buckets.low, [])


if __name__ == "__main__":
    unittest.main()
