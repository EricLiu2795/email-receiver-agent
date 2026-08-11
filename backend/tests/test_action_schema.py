from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from storage import schema as schema_definition
from storage.migrations import runner
from storage.sqlite_store import SQLiteStore


BASE_TIMESTAMP = "2026-01-01T00:00:00+00:00"


def _create_v4_database(path: Path) -> None:
    connection = sqlite3.connect(path)
    schema_definition.create_initial_schema(connection)
    for version in (1, 2, 3):
        runner.MIGRATIONS[version](connection)
        runner._record_schema_version(connection, version + 1)
    connection.commit()
    connection.close()


def _insert_conversation(connection, conversation_id="conversation-1"):
    connection.execute(
        "INSERT INTO conversations(conversation_id, created_at, updated_at) VALUES (?, ?, ?)",
        (conversation_id, BASE_TIMESTAMP, BASE_TIMESTAMP),
    )


def _insert_email_and_legacy_state(connection):
    connection.execute(
        """
        INSERT INTO emails(
            email_key, id, account, provider, from_name, from_email,
            recipients_json, subject, received_at, body, labels_json,
            has_attachments, thread_id, first_seen_at, updated_at,
            direction, rfc_message_id, in_reply_to, references_json,
            provider_conversation_id
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "sample:acct:message-1", "message-1", "acct", "sample", "Sender",
            "sender@example.test", '["user@example.test"]', "Subject",
            BASE_TIMESTAMP, "Body", "[]", 0, None, BASE_TIMESTAMP,
            BASE_TIMESTAMP, "unknown", None, None, "[]", None,
        ),
    )
    connection.execute(
        "INSERT INTO action_state(email_key, status, updated_at) VALUES (?, ?, ?)",
        ("sample:acct:message-1", "open", BASE_TIMESTAMP),
    )


class ActionSchemaTests(unittest.TestCase):
    def test_v4_to_v5_preserves_existing_rows_and_legacy_action_state(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "v4.sqlite3"
            _create_v4_database(path)
            connection = sqlite3.connect(path)
            _insert_email_and_legacy_state(connection)
            connection.commit()
            connection.close()

            with SQLiteStore(path):
                pass

            connection = sqlite3.connect(path)
            self.assertEqual(
                connection.execute("SELECT value FROM schema_meta WHERE key = 'schema_version'").fetchone()[0],
                "5",
            )
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM emails").fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM action_state").fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM actions").fetchone()[0], 0)
            connection.close()

    def test_fresh_database_reaches_v5_with_required_tables_and_indexes(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "fresh.sqlite3"
            with SQLiteStore(path):
                pass
            connection = sqlite3.connect(path)
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            self.assertTrue(
                {
                    "actions", "action_events", "conversation_hydration_status",
                    "action_state",
                }.issubset(tables)
            )
            indexes = {
                row[1]
                for row in connection.execute("PRAGMA index_list('actions')")
            }
            self.assertTrue(
                {"idx_actions_conversation", "idx_actions_lifecycle_state"}.issubset(indexes)
            )
            self.assertEqual(
                connection.execute(
                    "SELECT value FROM schema_meta WHERE key = 'schema_version'"
                ).fetchone()[0],
                "5",
            )
            connection.close()

    def test_one_conversation_supports_multiple_opaque_actions_and_constraints(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "actions.sqlite3"
            with SQLiteStore(path):
                pass
            connection = sqlite3.connect(path)
            connection.execute("PRAGMA foreign_keys = ON")
            _insert_conversation(connection)
            action = (
                "action-1", "conversation-1", "needs_user_action", "Send availability",
                None, None, None, BASE_TIMESTAMP, BASE_TIMESTAMP, "[]",
            )
            second = (
                "action-2", "conversation-1", "waiting_for_other_party", "Receive confirmation",
                None, None, None, BASE_TIMESTAMP, BASE_TIMESTAMP, "[]",
            )
            connection.execute(
                """
                INSERT INTO actions(
                    action_id, conversation_id, lifecycle_state, goal,
                    resolution_description, due_at, due_at_precision,
                    created_at, updated_at, supporting_evidence_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                action,
            )
            connection.execute(
                """
                INSERT INTO actions(
                    action_id, conversation_id, lifecycle_state, goal,
                    resolution_description, due_at, due_at_precision,
                    created_at, updated_at, supporting_evidence_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                second,
            )
            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM actions WHERE conversation_id = 'conversation-1'"
                ).fetchone()[0],
                2,
            )
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    "INSERT INTO actions(action_id, conversation_id, lifecycle_state, goal, created_at, updated_at) "
                    "VALUES ('action-1', 'conversation-1', 'completed', 'Duplicate', ?, ?)",
                    (BASE_TIMESTAMP, BASE_TIMESTAMP),
                )
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    "INSERT INTO actions(action_id, conversation_id, lifecycle_state, goal, created_at, updated_at) "
                    "VALUES ('bad-state', 'conversation-1', 'invalid', 'Bad', ?, ?)",
                    (BASE_TIMESTAMP, BASE_TIMESTAMP),
                )
            connection.close()

    def test_deadline_storage_preserves_date_and_timezone_aware_datetime_precision(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "deadlines.sqlite3"
            with SQLiteStore(path):
                pass
            connection = sqlite3.connect(path)
            _insert_conversation(connection)
            connection.execute(
                """
                INSERT INTO actions(
                    action_id, conversation_id, lifecycle_state, goal,
                    due_at, due_at_precision, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "date-action", "conversation-1", "needs_user_action", "Submit by Friday",
                    "2026-03-20", "date", BASE_TIMESTAMP, BASE_TIMESTAMP,
                ),
            )
            connection.execute(
                """
                INSERT INTO actions(
                    action_id, conversation_id, lifecycle_state, goal,
                    due_at, due_at_precision, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "datetime-action", "conversation-1", "needs_user_action", "Attend appointment",
                    "2026-03-20T14:30:00+08:00", "datetime", BASE_TIMESTAMP, BASE_TIMESTAMP,
                ),
            )
            rows = connection.execute(
                "SELECT action_id, due_at, due_at_precision FROM actions ORDER BY action_id"
            ).fetchall()
            self.assertEqual(tuple(rows[0]), ("date-action", "2026-03-20", "date"))
            self.assertEqual(
                tuple(rows[1]),
                ("datetime-action", "2026-03-20T14:30:00+08:00", "datetime"),
            )
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    "INSERT INTO actions(action_id, conversation_id, lifecycle_state, goal, due_at, created_at, updated_at) "
                    "VALUES ('partial-deadline', 'conversation-1', 'needs_user_action', 'Invalid', ?, ?, ?)",
                    ("2026-03-20", BASE_TIMESTAMP, BASE_TIMESTAMP),
                )
            connection.close()

    def test_action_events_support_provenance_evidence_and_chronological_lookup(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "events.sqlite3"
            with SQLiteStore(path):
                pass
            connection = sqlite3.connect(path)
            connection.execute("PRAGMA foreign_keys = ON")
            _insert_conversation(connection)
            connection.execute(
                "INSERT INTO actions(action_id, conversation_id, lifecycle_state, goal, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                ("action-1", "conversation-1", "needs_user_action", "Reply", BASE_TIMESTAMP, BASE_TIMESTAMP),
            )
            _insert_conversation(connection, "conversation-2")
            connection.execute(
                """
                INSERT INTO action_events(
                    event_id, action_id, conversation_id, event_type, occurred_at,
                    origin, provenance_reason, provenance_reason_code,
                    provenance_metadata_json, supporting_evidence_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "event-2", "action-1", "conversation-1", "recommendation_recorded",
                    "2026-01-02T00:00:00+00:00", "model_plus_application_policy",
                    "A pending reply remains", "pending_reply", '{"source":"test"}',
                    '[{"reference_id":"message-1","kind":"message"}]',
                ),
            )
            connection.execute(
                """
                INSERT INTO action_events(
                    event_id, action_id, conversation_id, event_type, occurred_at,
                    origin, provenance_reason, previous_state, resulting_state
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "event-1", "action-1", "conversation-1", "state_transitioned",
                    "2026-01-01T00:00:00+00:00", "user", "User confirmed the reply was sent",
                    "needs_user_action", "waiting_for_other_party",
                ),
            )
            ordered = connection.execute(
                "SELECT event_id FROM action_events WHERE action_id = ? ORDER BY occurred_at, event_id",
                ("action-1",),
            ).fetchall()
            self.assertEqual([row[0] for row in ordered], ["event-1", "event-2"])
            indexes = {
                row[1]
                for row in connection.execute("PRAGMA index_list('action_events')")
            }
            self.assertIn("idx_action_events_action_occurred", indexes)
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    "INSERT INTO action_events(event_id, action_id, conversation_id, event_type, occurred_at, origin, provenance_reason) "
                    "VALUES ('bad-event', 'action-1', 'conversation-1', 'created', ?, 'invalid-origin', 'bad')",
                    (BASE_TIMESTAMP,),
                )
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    "INSERT INTO action_events(event_id, action_id, conversation_id, event_type, occurred_at, origin, provenance_reason) "
                    "VALUES ('bad-transition', 'action-1', 'conversation-1', 'state_transitioned', ?, 'user', 'missing states')",
                    (BASE_TIMESTAMP,),
                )
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    "INSERT INTO action_events(event_id, action_id, conversation_id, event_type, occurred_at, origin, provenance_reason) "
                    "VALUES ('bad-conversation', 'action-1', 'conversation-2', 'created', ?, 'user', 'mismatched conversation')",
                    (BASE_TIMESTAMP,),
                )
            connection.close()

    def test_hydration_completeness_is_durable_and_current_state_updates(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "hydration.sqlite3"
            with SQLiteStore(path):
                pass
            connection = sqlite3.connect(path)
            _insert_conversation(connection)
            connection.execute(
                """
                INSERT INTO conversation_hydration_status(
                    conversation_id, observed_at, status, complete,
                    chronology_complete, skipped_evidence_count
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                ("conversation-1", BASE_TIMESTAMP, "incomplete", 0, 0, 2),
            )
            connection.execute(
                """
                UPDATE conversation_hydration_status
                SET observed_at = ?, status = ?, complete = ?,
                    chronology_complete = ?, skipped_evidence_count = ?
                WHERE conversation_id = ?
                """,
                (
                    "2026-01-02T00:00:00+00:00", "complete", 1, 1, 0,
                    "conversation-1",
                ),
            )
            row = connection.execute(
                "SELECT status, complete, chronology_complete, skipped_evidence_count "
                "FROM conversation_hydration_status WHERE conversation_id = ?",
                ("conversation-1",),
            ).fetchone()
            self.assertEqual(tuple(row), ("complete", 1, 1, 0))
            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM conversation_hydration_status"
                ).fetchone()[0],
                1,
            )
            connection.close()


if __name__ == "__main__":
    unittest.main()
