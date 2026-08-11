from dataclasses import replace
from datetime import date, datetime, timezone
from pathlib import Path
import sys
import tempfile
import unittest


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from models.action import (
    Action,
    ActionEvent,
    ActionEventType,
    ActionLifecycleState,
    ActionOrigin,
    ActionProvenance,
    DueDateOperation,
    DueDateUpdate,
    EvidenceReference,
    EvidenceReferenceKind,
    HydrationCompletenessInput,
)
from storage.action_repository import (
    ActionNotFoundError,
    ActionPersistenceError,
    ActionRepository,
)
from storage.sqlite_store import SQLiteStore


UTC = timezone.utc
CREATED = datetime(2026, 1, 1, tzinfo=UTC)


def insert_conversation(store, conversation_id="conversation-1"):
    store.connection.execute(
        "INSERT INTO conversations(conversation_id, created_at, updated_at) VALUES (?, ?, ?)",
        (conversation_id, CREATED.isoformat(), CREATED.isoformat()),
    )
    store.connection.commit()


def make_action(
    action_id="action-1",
    conversation_id="conversation-1",
    state=ActionLifecycleState.NEEDS_USER_ACTION,
    due_at=None,
):
    return Action(
        action_id=action_id,
        conversation_id=conversation_id,
        lifecycle_state=state,
        goal="Reach a confirmed outcome.",
        resolution_description="The requested process is resolved.",
        due_at=due_at,
        created_at=CREATED,
        updated_at=CREATED,
        supporting_evidence=(
            EvidenceReference(
                "message-1",
                EvidenceReferenceKind.MESSAGE,
                conversation_id,
            ),
        ),
    )


def make_event(
    event_id="event-1",
    action_id="action-1",
    conversation_id="conversation-1",
    event_type=ActionEventType.CREATED,
    previous_state=None,
    resulting_state=None,
    due_date_update=None,
):
    return ActionEvent(
        event_id=event_id,
        action_id=action_id,
        conversation_id=conversation_id,
        event_type=event_type,
        occurred_at=CREATED,
        origin=ActionOrigin.MODEL_PLUS_APPLICATION_POLICY,
        provenance=ActionProvenance(
            reason="The message established a continuing process.",
            reason_code="ongoing_process",
            metadata={"source": "test"},
        ),
        previous_state=previous_state,
        resulting_state=resulting_state,
        supporting_evidence=(
            EvidenceReference("message-1", EvidenceReferenceKind.MESSAGE, conversation_id),
        ),
        due_date_update=due_date_update,
    )


class ActionRepositoryTests(unittest.TestCase):
    def database(self):
        temp = tempfile.TemporaryDirectory()
        path = Path(temp.name) / "actions.sqlite3"
        store = SQLiteStore(path)
        store.initialize()
        return temp, store

    def test_action_round_trip_and_conversation_isolation(self):
        temp, store = self.database()
        try:
            insert_conversation(store)
            insert_conversation(store, "conversation-2")
            repository = ActionRepository(store)
            first = make_action()
            second = make_action(
                action_id="action-2",
                conversation_id="conversation-1",
                state=ActionLifecycleState.WAITING_FOR_OTHER_PARTY,
            )
            other = make_action(action_id="action-3", conversation_id="conversation-2")
            repository.create_action(first)
            repository.create_action(second)
            repository.create_action(other)

            self.assertEqual(repository.get_action(first.action_id), first)
            self.assertEqual(repository.list_actions_for_conversation("conversation-1"), [first, second])
            self.assertEqual(repository.list_actions_for_conversation("conversation-2"), [other])
            self.assertEqual(repository.list_active_actions_for_conversation("conversation-1"), [first, second])
        finally:
            store.close()
            temp.cleanup()

    def test_explicit_projection_update_does_not_infer_policy(self):
        temp, store = self.database()
        try:
            insert_conversation(store)
            repository = ActionRepository(store)
            original = make_action()
            repository.create_action(original)
            updated = replace(
                original,
                lifecycle_state=ActionLifecycleState.COMPLETED,
                resolution_description="User supplied completion evidence.",
                updated_at=datetime(2026, 1, 2, tzinfo=UTC),
            )
            repository.update_action(updated)
            self.assertEqual(repository.get_action("action-1"), updated)
            with self.assertRaises(ActionNotFoundError):
                repository.update_action(replace(updated, action_id="missing"))
        finally:
            store.close()
            temp.cleanup()

    def test_deadline_none_date_and_timezone_aware_datetime_round_trip(self):
        temp, store = self.database()
        try:
            insert_conversation(store)
            repository = ActionRepository(store)
            no_deadline = make_action("none", due_at=None)
            date_deadline = make_action("date", due_at=date(2026, 3, 20))
            datetime_deadline = make_action(
                "datetime",
                due_at=datetime(2026, 3, 20, 14, 30, tzinfo=timezone.utc),
            )
            for action in (no_deadline, date_deadline, datetime_deadline):
                repository.create_action(action)
            self.assertIsNone(repository.get_action("none").due_at)
            self.assertEqual(repository.get_action("date").due_at, date(2026, 3, 20))
            self.assertEqual(
                repository.get_action("datetime").due_at,
                datetime(2026, 3, 20, 14, 30, tzinfo=UTC),
            )
            with self.assertRaises(ValueError):
                Action(
                    action_id="naive",
                    conversation_id="conversation-1",
                    lifecycle_state=ActionLifecycleState.NEEDS_USER_ACTION,
                    goal="Reject naive deadline.",
                    due_at=datetime(2026, 3, 20, 14, 30),
                    created_at=CREATED,
                    updated_at=CREATED,
                )
        finally:
            store.close()
            temp.cleanup()

    def test_action_event_round_trip_ordering_and_duplicate_safety(self):
        temp, store = self.database()
        try:
            insert_conversation(store)
            repository = ActionRepository(store)
            repository.create_action(make_action())
            created = make_event()
            transitioned = make_event(
                event_id="event-2",
                event_type=ActionEventType.STATE_TRANSITIONED,
                previous_state=ActionLifecycleState.NEEDS_USER_ACTION,
                resulting_state=ActionLifecycleState.WAITING_FOR_OTHER_PARTY,
                due_date_update=DueDateUpdate(DueDateOperation.SET, date(2026, 3, 20)),
            )
            repository.append_action_event(created)
            repository.append_action_event(transitioned)
            self.assertEqual(repository.list_action_events("action-1"), [created, transitioned])
            with self.assertRaises(ActionPersistenceError):
                repository.append_action_event(
                    replace(created, provenance=ActionProvenance("Conflicting evidence"))
                )
            self.assertEqual(len(repository.list_action_events("action-1")), 2)
        finally:
            store.close()
            temp.cleanup()

    def test_atomic_create_and_update_with_event_roll_back_together(self):
        temp, store = self.database()
        try:
            insert_conversation(store)
            repository = ActionRepository(store)
            action = make_action()
            repository.create_action_with_event(action, make_event())
            self.assertEqual(len(repository.list_action_events("action-1")), 1)

            updated = replace(
                action,
                lifecycle_state=ActionLifecycleState.WAITING_FOR_OTHER_PARTY,
                updated_at=datetime(2026, 1, 2, tzinfo=UTC),
            )
            duplicate_event = make_event(
                event_type=ActionEventType.STATE_TRANSITIONED,
                previous_state=ActionLifecycleState.NEEDS_USER_ACTION,
                resulting_state=ActionLifecycleState.WAITING_FOR_OTHER_PARTY,
            )
            with self.assertRaises(ActionPersistenceError):
                repository.update_action_with_event(updated, duplicate_event)
            self.assertEqual(repository.get_action("action-1"), action)
            self.assertEqual(len(repository.list_action_events("action-1")), 1)

            missing = make_action("missing")
            with self.assertRaises(ActionNotFoundError):
                repository.update_action_with_event(missing, make_event("missing-event", "missing"))
        finally:
            store.close()
            temp.cleanup()

    def test_malformed_json_fails_explicitly(self):
        temp, store = self.database()
        try:
            insert_conversation(store)
            repository = ActionRepository(store)
            repository.create_action(make_action())
            store.connection.execute(
                "UPDATE actions SET supporting_evidence_json = ? WHERE action_id = ?",
                ("not-json", "action-1"),
            )
            store.connection.commit()
            with self.assertRaises(ActionPersistenceError):
                repository.get_action("action-1")
        finally:
            store.close()
            temp.cleanup()

    def test_hydration_status_round_trip_update_and_absence_semantics(self):
        temp, store = self.database()
        try:
            insert_conversation(store)
            repository = ActionRepository(store)
            self.assertIsNone(repository.get_hydration_status("conversation-1"))
            incomplete = HydrationCompletenessInput(
                complete=False,
                chronology_complete=False,
                skipped_evidence_count=2,
                observed_at=CREATED,
            )
            repository.upsert_hydration_status("conversation-1", incomplete)
            record = repository.get_hydration_status("conversation-1")
            self.assertEqual(record.status, "incomplete")
            self.assertEqual(record.completeness, incomplete)

            failed = HydrationCompletenessInput(
                complete=None,
                chronology_complete=None,
                skipped_evidence_count=None,
                observed_at=datetime(2026, 1, 2, tzinfo=UTC),
            )
            repository.upsert_hydration_status("conversation-1", failed, status="failed")
            record = repository.get_hydration_status("conversation-1")
            self.assertEqual(record.status, "failed")
            self.assertIsNone(record.completeness.complete)
            self.assertEqual(record.completeness.observed_at, datetime(2026, 1, 2, tzinfo=UTC))
            with self.assertRaises(ActionPersistenceError):
                repository.upsert_hydration_status(
                    "conversation-1",
                    HydrationCompletenessInput(complete=True, observed_at=CREATED),
                    status="not-a-status",
                )
        finally:
            store.close()
            temp.cleanup()

    def test_repository_never_reads_or_writes_legacy_action_state(self):
        temp, store = self.database()
        try:
            insert_conversation(store)
            store.connection.execute(
                "INSERT INTO emails(email_key, id, account, provider, from_name, from_email, recipients_json, subject, received_at, body, labels_json, has_attachments, first_seen_at, updated_at, direction, references_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    "sample:acct:legacy", "legacy", "acct", "sample", "Sender", "sender@example.test",
                    "[]", "Legacy", CREATED.isoformat(), "Body", "[]", 0,
                    CREATED.isoformat(), CREATED.isoformat(), "unknown", "[]",
                ),
            )
            store.connection.execute(
                "INSERT INTO action_state(email_key, status, updated_at) VALUES (?, ?, ?)",
                ("sample:acct:legacy", "open", CREATED.isoformat()),
            )
            store.connection.commit()
            repository = ActionRepository(store)
            repository.create_action(make_action())
            self.assertEqual(
                store.connection.execute("SELECT COUNT(*) FROM action_state").fetchone()[0],
                1,
            )
            self.assertEqual(
                store.connection.execute("SELECT COUNT(*) FROM actions").fetchone()[0],
                1,
            )
        finally:
            store.close()
            temp.cleanup()


if __name__ == "__main__":
    unittest.main()
