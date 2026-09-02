"""Offline coverage for bounded Assistant retrieval primitives."""

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import sys
import tempfile
import unittest


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from assistant.retrieval import (  # noqa: E402
    AssistantRetrievalService,
    InvalidDateRangeError,
    InvalidLifecycleStateError,
    InvalidQueryError,
    InvalidRetrievalLimitError,
    MAX_ACTION_RESULTS,
    MAX_CONTEXT_EXCERPT_CHARS,
    MAX_SEARCH_RESULTS,
    MAX_TIMELINE_MESSAGES,
    ProvenanceSourceType,
    UnknownActionError,
    UnknownConversationError,
)
from models.action import (  # noqa: E402
    Action,
    ActionEvent,
    ActionEventType,
    ActionLifecycleState,
    ActionOrigin,
    ActionProvenance,
    EvidenceReference,
    EvidenceReferenceKind,
)
from models.normalized_email import MessageDirection, NormalizedEmail  # noqa: E402
from storage.action_repository import ActionRepository  # noqa: E402
from storage.sqlite_store import SQLiteStore  # noqa: E402


UTC = timezone.utc
NOW = datetime(2026, 9, 1, 12, 0, tzinfo=UTC)


def _email(message_id, thread, sender, subject, body, received_at, direction):
    return NormalizedEmail(
        id=message_id,
        account="assistant-test",
        provider="test-mail",
        from_name=sender,
        from_email=sender.lower().replace(" ", ".") + "@example.test",
        to=["user@example.test"] if direction is MessageDirection.INBOUND else ["recipient@example.test"],
        subject=subject,
        received_at=received_at,
        body=body,
        has_attachments=False,
        direction=direction,
        provider_conversation_id=thread,
        thread_id=thread,
    )


def _event(action, event_id, event_type, occurred_at, previous=None, resulting=None):
    return ActionEvent(
        event_id=event_id,
        action_id=action.action_id,
        conversation_id=action.conversation_id,
        event_type=event_type,
        occurred_at=occurred_at,
        origin=ActionOrigin.SYSTEM_OR_MIGRATION,
        provenance=ActionProvenance("Retrieval test fixture", "test_fixture"),
        previous_state=previous,
        resulting_state=resulting or action.lifecycle_state,
        supporting_evidence=action.supporting_evidence,
    )


class AssistantRetrievalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / "assistant.sqlite3"
        with SQLiteStore(self.db) as store:
            messages = [
                _email(
                    "m-professor-in",
                    "thread-professor",
                    "Professor Li",
                    "Bloomberg interview availability",
                    "Please send your availability for the Bloomberg interview.",
                    NOW - timedelta(days=2),
                    MessageDirection.INBOUND,
                ),
                _email(
                    "m-professor-out",
                    "thread-professor",
                    "User",
                    "Re: Bloomberg interview availability",
                    "Tuesday at 2 PM works for me.",
                    NOW - timedelta(days=1),
                    MessageDirection.OUTBOUND,
                ),
                _email(
                    "m-maintenance",
                    "thread-maintenance",
                    "Maintenance",
                    "First-floor light repair",
                    "The maintenance request is queued for repair.",
                    NOW - timedelta(hours=12),
                    MessageDirection.INBOUND,
                ),
                _email(
                    "m-unrelated",
                    "thread-unrelated",
                    "Bank",
                    "Monthly statement",
                    "Your account statement is ready.",
                    NOW - timedelta(hours=6),
                    MessageDirection.INBOUND,
                ),
            ]
            for message in messages:
                store.upsert_email(message)
            self.conversations = {
                message.id: store.conversation_id_for_email(message)
                for message in messages
            }

            repo = ActionRepository(store)
            self._create_action(
                repo,
                "act-needs",
                self.conversations["m-professor-in"],
                ActionLifecycleState.NEEDS_USER_ACTION,
                "Confirm interview availability",
                NOW.date() + timedelta(days=2),
                ("m-professor-in", "m-professor-out"),
            )
            self._create_action(
                repo,
                "act-waiting",
                self.conversations["m-maintenance"],
                ActionLifecycleState.WAITING_FOR_OTHER_PARTY,
                "Wait for light repair",
                None,
                ("m-maintenance",),
            )
            self._create_action(
                repo,
                "act-completed",
                self.conversations["m-unrelated"],
                ActionLifecycleState.COMPLETED,
                "Review monthly statement",
                NOW.date() - timedelta(days=1),
                ("m-unrelated",),
            )
        self.service = AssistantRetrievalService(self.db)

    def tearDown(self):
        self.temp.cleanup()

    def _create_action(self, repo, action_id, conversation_id, state, goal, due_at, evidence_ids):
        action = Action(
            action_id=action_id,
            conversation_id=conversation_id,
            lifecycle_state=state,
            goal=goal,
            resolution_description="The process reaches its stated outcome.",
            due_at=due_at,
            created_at=NOW - timedelta(days=3),
            updated_at=NOW - timedelta(days=3),
            supporting_evidence=tuple(
                EvidenceReference(item, EvidenceReferenceKind.MESSAGE, conversation_id)
                for item in evidence_ids
            ),
        )
        repo.create_action_with_event(
            action,
            _event(action, action_id + "-created", ActionEventType.CREATED, action.created_at),
        )

    def test_list_actions_supports_all_states_and_bounded_deterministic_order(self):
        self.assertEqual(
            [item.action.action_id for item in self.service.list_actions(ActionLifecycleState.NEEDS_USER_ACTION)],
            ["act-needs"],
        )
        self.assertEqual(
            [item.action.action_id for item in self.service.list_actions("waiting_for_other_party")],
            ["act-waiting"],
        )
        self.assertEqual(
            [item.action.action_id for item in self.service.list_actions("completed")],
            ["act-completed"],
        )
        self.assertEqual(
            [item.action.action_id for item in self.service.list_actions("cancelled")],
            [],
        )
        self.assertLessEqual(len(self.service.list_actions(limit=1)), 1)

    def test_due_before_and_after_filters(self):
        before = self.service.list_actions(due_before=NOW.date())
        after = self.service.list_actions(due_after=NOW.date())
        self.assertEqual([item.action.action_id for item in before], ["act-completed"])
        self.assertEqual([item.action.action_id for item in after], ["act-needs"])

    def test_get_action_contains_current_domain_fields_and_provenance(self):
        result = self.service.get_action("act-needs")
        self.assertEqual(result.action.goal, "Confirm interview availability")
        self.assertEqual(result.action.lifecycle_state, ActionLifecycleState.NEEDS_USER_ACTION)
        self.assertEqual(result.action.conversation_id, self.conversations["m-professor-in"])
        self.assertEqual(result.action.supporting_evidence[0].reference_id, "m-professor-in")
        self.assertEqual(result.provenance[0].source_type, ProvenanceSourceType.ACTION)
        self.assertEqual(result.provenance[0].source_id, "act-needs")

    def test_unknown_action_and_invalid_arguments_are_stable(self):
        with self.assertRaises(UnknownActionError):
            self.service.get_action("missing")
        with self.assertRaises(InvalidLifecycleStateError):
            self.service.list_actions("not-a-state")
        with self.assertRaises(InvalidDateRangeError):
            self.service.list_actions(due_before=NOW.date(), due_after=NOW.date() + timedelta(days=1))
        with self.assertRaises(InvalidRetrievalLimitError):
            self.service.list_actions(limit=MAX_ACTION_RESULTS + 1)
        with self.assertRaises(InvalidRetrievalLimitError):
            self.service.get_conversation_timeline(self.conversations["m-professor-in"], MAX_TIMELINE_MESSAGES + 1)

    def test_action_history_is_ordered_and_preserves_event_provenance(self):
        with SQLiteStore(self.db) as store:
            repo = ActionRepository(store)
            current = repo.get_action("act-needs")
            updated = replace(
                current,
                lifecycle_state=ActionLifecycleState.WAITING_FOR_OTHER_PARTY,
                updated_at=NOW,
            )
            repo.update_action_with_event(
                updated,
                _event(
                    updated,
                    "act-needs-waiting",
                    ActionEventType.STATE_TRANSITIONED,
                    NOW,
                    previous=ActionLifecycleState.NEEDS_USER_ACTION,
                    resulting=ActionLifecycleState.WAITING_FOR_OTHER_PARTY,
                ),
            )
        history = self.service.get_action_history("act-needs")
        self.assertEqual([event.event_id for event in history.events], ["act-needs-created", "act-needs-waiting"])
        self.assertEqual(history.events[1].previous_state, ActionLifecycleState.NEEDS_USER_ACTION)
        self.assertEqual(history.events[1].resulting_state, ActionLifecycleState.WAITING_FOR_OTHER_PARTY)
        self.assertEqual(history.provenance[1].source_type, ProvenanceSourceType.ACTION_EVENT)
        self.assertEqual(history.provenance[1].action_event_id, "act-needs-waiting")

    def test_conversation_timeline_is_chronological_and_preserves_direction(self):
        result = self.service.get_conversation_timeline(self.conversations["m-professor-in"])
        self.assertEqual([message.message_id for message in result.messages], ["m-professor-in", "m-professor-out"])
        self.assertEqual(result.messages[0].direction, MessageDirection.INBOUND)
        self.assertEqual(result.messages[1].direction, MessageDirection.OUTBOUND)
        self.assertEqual(result.messages[1].recipients, ("recipient@example.test",))
        self.assertEqual(result.messages[0].conversation_id, self.conversations["m-professor-in"])
        self.assertEqual(result.provenance[0].source_type, ProvenanceSourceType.EMAIL)

    def test_unknown_conversation_is_stable(self):
        with self.assertRaises(UnknownConversationError):
            self.service.get_conversation_timeline("missing-conversation")

    def test_lexical_search_covers_subject_body_sender_and_excludes_unrelated_evidence(self):
        sender = self.service.search_evidence("Professor Li")
        self.assertEqual([hit.message_id for hit in sender.hits], ["m-professor-in"])
        self.assertIn("sender", sender.hits[0].matched_fields)
        self.assertEqual(sender.hits[0].provenance.source_id, "m-professor-in")

        body = self.service.search_evidence("Tuesday")
        self.assertEqual([hit.message_id for hit in body.hits], ["m-professor-out"])
        self.assertIn("body", body.hits[0].matched_fields)

        subject = self.service.search_evidence("light")
        self.assertEqual([hit.message_id for hit in subject.hits], ["m-maintenance"])
        self.assertIn("subject", subject.hits[0].matched_fields)

        unrelated = self.service.search_evidence("Professor")
        self.assertNotIn("m-maintenance", [hit.message_id for hit in unrelated.hits])

    def test_search_is_empty_safe_bounded_and_excerpt_limited(self):
        self.assertEqual(self.service.search_evidence("   ").hits, ())
        self.assertEqual(self.service.search_evidence("nothing-matches").hits, ())
        self.assertLessEqual(
            len(self.service.search_evidence("a", limit=1).hits),
            1,
        )
        self.assertLessEqual(
            len(self.service.search_evidence("a", limit=MAX_SEARCH_RESULTS).hits),
            MAX_SEARCH_RESULTS,
        )
        with self.assertRaises(InvalidQueryError):
            self.service.search_evidence("x" * 201)
        with self.assertRaises(InvalidRetrievalLimitError):
            self.service.search_evidence("a", limit=MAX_SEARCH_RESULTS + 1)
        for hit in self.service.search_evidence("a").hits:
            self.assertLessEqual(len(hit.excerpt), MAX_CONTEXT_EXCERPT_CHARS)

    def test_retrieval_does_not_mutate_action_or_event_state(self):
        before = self.service.get_action("act-needs")
        with SQLiteStore(self.db) as store:
            before_events = store.connection.execute("SELECT COUNT(*) FROM action_events").fetchone()[0]
        self.service.list_actions()
        self.service.get_action_history("act-needs")
        self.service.get_conversation_timeline(self.conversations["m-professor-in"])
        self.service.search_evidence("Professor")
        after = self.service.get_action("act-needs")
        with SQLiteStore(self.db) as store:
            after_events = store.connection.execute("SELECT COUNT(*) FROM action_events").fetchone()[0]
        self.assertEqual(before.action, after.action)
        self.assertEqual(before_events, after_events)


if __name__ == "__main__":
    unittest.main()
