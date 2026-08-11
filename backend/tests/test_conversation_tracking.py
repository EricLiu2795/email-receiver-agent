from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import tempfile
import unittest


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from connectors.hydration import ConversationHydrationResult
from llm.structured_classifier import StructuredLLMClassifier
from models.classification import ClassificationResult
from models.normalized_email import MessageDirection, NormalizedEmail
from services.conversation_hydration import ConversationHydrationService
from storage.sqlite_store import SQLiteStore
from storage.tracking_policy import apply_tracking_recommendation


def make_email(**overrides):
    values = {
        "id": "m1",
        "account": "acct",
        "provider": "fake",
        "from_name": "Recruiter",
        "from_email": "recruiter@example.test",
        "to": ["user@example.test"],
        "subject": "Interview availability",
        "received_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
        "body": "Please send your availability.",
        "has_attachments": False,
        "provider_conversation_id": "conv-provider-1",
        "rfc_message_id": "<m1@example.test>",
        "direction": MessageDirection.INBOUND,
    }
    values.update(overrides)
    return NormalizedEmail(**values)


class FakeHydrationProvider:
    provider_name = "fake"

    def __init__(self, messages):
        self.messages = messages
        self.calls = []

    def fetch_conversation(self, account, provider_conversation_id):
        self.calls.append((account, provider_conversation_id))
        return ConversationHydrationResult(self.messages)


class FailingHydrationProvider(FakeHydrationProvider):
    def fetch_conversation(self, account, provider_conversation_id):
        self.calls.append((account, provider_conversation_id))
        raise RuntimeError("provider details are intentionally hidden")


class FakeLLMClient:
    def __init__(self):
        self.calls = 0

    def generate_classification(self, request, timeout_seconds=None):
        self.calls += 1
        return {
            "priority": "high",
            "requires_action": True,
            "reason": "Availability is requested.",
            "suggested_action": "Reply with availability.",
            "matched_rule": "llm",
            "should_track_conversation": True,
            "tracking_reason": "Future replies may change interview scheduling.",
            "tracking_goal": "Reach a confirmed interview time.",
        }


class ConversationTrackingTests(unittest.TestCase):
    def test_tracking_and_action_are_independent_contract_fields(self):
        combinations = (
            (True, True),
            (False, True),
            (True, False),
            (False, False),
        )
        for requires_action, should_track in combinations:
            with self.subTest(requires_action=requires_action, should_track=should_track):
                result = ClassificationResult(
                    "high" if requires_action else "medium",
                    requires_action,
                    "synthetic policy case",
                    "test",
                    "do it" if requires_action else None,
                    should_track,
                    "future updates matter" if should_track else None,
                    "reach outcome" if should_track else None,
                )
                self.assertEqual(result.requires_action, requires_action)
                self.assertEqual(result.should_track_conversation, should_track)

    def test_one_classifier_call_returns_independent_tracking_fields(self):
        client = FakeLLMClient()
        result = StructuredLLMClassifier(client, "kimi-k2.6").classify_email(make_email())
        self.assertEqual(client.calls, 1)
        self.assertTrue(result.requires_action)
        self.assertTrue(result.should_track_conversation)
        self.assertEqual(result.tracking_goal, "Reach a confirmed interview time.")

    def test_tracking_policy_is_monotonic_and_idempotent(self):
        with tempfile.TemporaryDirectory() as temp, SQLiteStore(Path(temp) / "db.sqlite3") as store:
            email = make_email()
            store.upsert_email(email)
            conversation_id = store.conversation_id_for_email(email)
            positive = ClassificationResult(
                "high", True, "request", "llm", "reply",
                True, "ongoing process", "confirmed outcome",
            )
            negative = ClassificationResult("low", False, "thanks", "llm", None)
            self.assertTrue(apply_tracking_recommendation(store, conversation_id, positive))
            tracked_at = store.connection.execute(
                "SELECT tracked_at FROM tracked_conversations WHERE conversation_id = ?",
                (conversation_id,),
            ).fetchone()[0]
            self.assertTrue(apply_tracking_recommendation(store, conversation_id, negative))
            self.assertEqual(
                store.connection.execute(
                    "SELECT COUNT(*) FROM tracked_conversations WHERE conversation_id = ?",
                    (conversation_id,),
                ).fetchone()[0],
                1,
            )
            self.assertEqual(
                store.connection.execute(
                    "SELECT tracked_at FROM tracked_conversations WHERE conversation_id = ?",
                    (conversation_id,),
                ).fetchone()[0],
                tracked_at,
            )

    def test_immediate_hydration_persists_history_as_evidence_only(self):
        with tempfile.TemporaryDirectory() as temp, SQLiteStore(Path(temp) / "db.sqlite3") as store:
            trigger = make_email()
            historical = make_email(
                id="m0", rfc_message_id="<m0@example.test>",
                received_at=trigger.received_at - timedelta(minutes=2),
            )
            reply = make_email(
                id="m2", from_name="User", from_email="user@example.test",
                to=["recruiter@example.test"], direction=MessageDirection.OUTBOUND,
                rfc_message_id="<m2@example.test>", in_reply_to="<m1@example.test>",
                received_at=trigger.received_at + timedelta(minutes=2),
            )
            provider = FakeHydrationProvider([historical, trigger, reply])
            store.upsert_email(trigger)
            conversation_id = store.conversation_id_for_email(trigger)
            classification = ClassificationResult(
                "high", True, "request", "llm", "reply",
                True, "scheduling process", "confirmed interview time",
            )
            store.upsert_classification(trigger, classification, "kimi", "kimi-k2.6")
            stored_tracking = store.connection.execute(
                "SELECT should_track_conversation, tracking_reason, tracking_goal "
                "FROM classifications WHERE email_key = ?",
                ("fake:acct:m1",),
            ).fetchone()
            self.assertEqual(tuple(stored_tracking), (1, "scheduling process", "confirmed interview time"))
            self.assertTrue(apply_tracking_recommendation(store, conversation_id, classification))
            outcome = ConversationHydrationService(store, {"fake": provider}).hydrate_conversation(conversation_id)
            self.assertEqual(outcome.status, "hydrated")
            self.assertEqual(len(provider.calls), 1)
            self.assertEqual(
                [row[0] for row in store.connection.execute(
                    "SELECT id FROM emails ORDER BY received_at"
                ).fetchall()],
                ["m0", "m1", "m2"],
            )
            self.assertEqual(
                store.connection.execute("SELECT COUNT(*) FROM classifications").fetchone()[0],
                1,
            )
            self.assertEqual(
                store.connection.execute("SELECT COUNT(*) FROM action_state").fetchone()[0],
                1,
            )
            conversation = store.get_conversation(conversation_id)
            self.assertEqual(
                [message.direction for message in conversation.messages],
                [MessageDirection.INBOUND, MessageDirection.INBOUND, MessageDirection.OUTBOUND],
            )

    def test_requires_action_false_can_still_track(self):
        with tempfile.TemporaryDirectory() as temp, SQLiteStore(Path(temp) / "db.sqlite3") as store:
            email = make_email(subject="Project planning update", body="No action needed today.")
            store.upsert_email(email)
            conversation_id = store.conversation_id_for_email(email)
            classification = ClassificationResult(
                "medium", False, "state update", "llm", None,
                True, "future planning decisions matter", "track planning decisions",
            )
            self.assertTrue(apply_tracking_recommendation(store, conversation_id, classification))

    def test_actionable_one_shot_can_remain_untracked(self):
        with tempfile.TemporaryDirectory() as temp, SQLiteStore(Path(temp) / "db.sqlite3") as store:
            email = make_email(subject="Submit one-time form", body="Submit it tonight.")
            store.upsert_email(email)
            conversation_id = store.conversation_id_for_email(email)
            classification = ClassificationResult("high", True, "one-time task", "llm", "submit", False)
            self.assertFalse(apply_tracking_recommendation(store, conversation_id, classification))
            self.assertFalse(store.is_tracked_conversation(conversation_id))

    def test_missing_hint_and_unsupported_provider_keep_tracking(self):
        with tempfile.TemporaryDirectory() as temp, SQLiteStore(Path(temp) / "db.sqlite3") as store:
            email = make_email(provider_conversation_id=None, thread_id=None)
            store.upsert_email(email)
            conversation_id = store.conversation_id_for_email(email)
            classification = ClassificationResult("medium", False, "state", "llm", None, True)
            apply_tracking_recommendation(store, conversation_id, classification)
            missing = ConversationHydrationService(store, {}).hydrate_conversation(conversation_id)
            self.assertEqual(missing.status, "missing_provider_conversation_id")
            self.assertTrue(store.is_tracked_conversation(conversation_id))

    def test_unsupported_provider_and_failure_are_isolated(self):
        with tempfile.TemporaryDirectory() as temp, SQLiteStore(Path(temp) / "db.sqlite3") as store:
            email = make_email(provider="no-hydration-provider")
            store.upsert_email(email)
            conversation_id = store.conversation_id_for_email(email)
            apply_tracking_recommendation(
                store, conversation_id,
                ClassificationResult("medium", False, "ongoing", "llm", None, True),
            )
            unsupported = ConversationHydrationService(store, {}).hydrate_conversation(conversation_id)
            self.assertEqual(unsupported.status, "unsupported")
            provider = FailingHydrationProvider([])
            failed = ConversationHydrationService(
                store, {"no-hydration-provider": provider}
            ).hydrate_conversation(conversation_id)
            self.assertEqual(failed.status, "failed")
            self.assertTrue(store.is_tracked_conversation(conversation_id))

    def test_tracked_refresh_is_deduplicated_within_run(self):
        with tempfile.TemporaryDirectory() as temp, SQLiteStore(Path(temp) / "db.sqlite3") as store:
            email = make_email()
            store.upsert_email(email)
            conversation_id = store.conversation_id_for_email(email)
            apply_tracking_recommendation(
                store, conversation_id,
                ClassificationResult("high", True, "request", "llm", "reply", True),
            )
            provider = FakeHydrationProvider([email])
            service = ConversationHydrationService(store, {"fake": provider})
            first = service.hydrate_conversation(conversation_id)
            second = service.refresh_tracked_conversations()[0]
            self.assertEqual(first.status, "hydrated")
            self.assertEqual(second.status, "already_attempted")
            self.assertEqual(len(provider.calls), 1)


if __name__ == "__main__":
    unittest.main()
