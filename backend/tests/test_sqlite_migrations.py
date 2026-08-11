from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from storage import migrations as migration_api
from storage import schema as schema_definition
from storage.migrations import runner
from storage.sqlite_store import SQLiteStore


class SQLiteMigrationTests(unittest.TestCase):
    def _path(self, temp):
        return Path(temp) / "inbox.sqlite3"

    def test_new_database_is_created_and_migrated_to_current_schema(self):
        with tempfile.TemporaryDirectory() as temp:
            path = self._path(temp)
            with SQLiteStore(path):
                pass
            connection = sqlite3.connect(path)
            version = connection.execute(
                "SELECT value FROM schema_meta WHERE key = 'schema_version'"
            ).fetchone()[0]
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            indexes = {
                row[1]
                for row in connection.execute("PRAGMA index_list('emails')")
            }
            connection.close()
            self.assertEqual(int(version), migration_api.CURRENT_SCHEMA_VERSION)
            self.assertTrue(
                {
                    "schema_meta", "emails", "classifications", "action_state",
                    "digest_runs", "delivery_attempts", "chat_messages",
                    "conversations", "conversation_memberships",
                    "tracked_conversations",
                }.issubset(tables)
            )
            self.assertIn("idx_emails_received_at", indexes)

    def test_current_database_can_be_initialized_repeatedly(self):
        with tempfile.TemporaryDirectory() as temp:
            path = self._path(temp)
            with SQLiteStore(path):
                pass
            with SQLiteStore(path):
                pass
            connection = sqlite3.connect(path)
            self.assertEqual(
                connection.execute(
                    "SELECT value FROM schema_meta WHERE key = 'schema_version'"
                ).fetchone()[0],
                str(migration_api.CURRENT_SCHEMA_VERSION),
            )
            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM sqlite_master "
                    "WHERE type = 'index' AND name = 'idx_emails_received_at'"
                ).fetchone()[0],
                1,
            )
            connection.close()

    def test_known_v1_database_is_upgraded_without_losing_rows(self):
        with tempfile.TemporaryDirectory() as temp:
            path = self._path(temp)
            connection = sqlite3.connect(path)
            schema_definition.create_initial_schema(connection)
            connection.execute(
                """
                INSERT INTO emails(
                    email_key, id, account, provider, from_name, from_email,
                    recipients_json, subject, received_at, body, labels_json,
                    has_attachments, thread_id, first_seen_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "sample:acct:msg-1", "msg-1", "acct", "sample", "Sender",
                    "sender@example.test", "[\"me@example.test\"]", "Subject",
                    "2026-01-01T00:00:00+00:00", "Body", "[]", 0, None,
                    "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00",
                ),
            )
            connection.execute(
                """
                INSERT INTO classifications(
                    email_key, priority, requires_action, reason, matched_rule,
                    suggested_action, provider, model_id, classified_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "sample:acct:msg-1", "medium", 0, "update", None, None,
                    "rule", "test", "2026-01-01T00:00:00+00:00",
                ),
            )
            connection.execute(
                "INSERT INTO action_state(email_key, status, updated_at) VALUES (?, ?, ?)",
                ("sample:acct:msg-1", "closed", "2026-01-01T00:00:00+00:00"),
            )
            connection.commit()
            connection.close()

            with SQLiteStore(path):
                pass

            connection = sqlite3.connect(path)
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM emails").fetchone()[0], 1
            )
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM classifications").fetchone()[0], 1
            )
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM action_state").fetchone()[0], 1
            )
            tracking_columns = {
                row[1] for row in connection.execute("PRAGMA table_info(classifications)")
            }
            self.assertTrue(
                {"should_track_conversation", "tracking_reason", "tracking_goal"}
                .issubset(tracking_columns)
            )
            row = connection.execute(
                "SELECT should_track_conversation, tracking_reason, tracking_goal "
                "FROM classifications WHERE email_key = ?",
                ("sample:acct:msg-1",),
            ).fetchone()
            self.assertEqual(tuple(row), (0, None, None))
            self.assertEqual(
                connection.execute(
                    "SELECT value FROM schema_meta WHERE key = 'schema_version'"
                ).fetchone()[0],
                str(migration_api.CURRENT_SCHEMA_VERSION),
            )
            connection.close()

    def test_failed_migration_rolls_back_and_does_not_advance_version(self):
        with tempfile.TemporaryDirectory() as temp:
            path = self._path(temp)
            connection = sqlite3.connect(path)
            schema_definition.create_initial_schema(connection)
            connection.commit()
            connection.close()

            original = runner.MIGRATIONS[1]

            def failing_migration(connection):
                connection.execute("CREATE TABLE transient_migration_table (value TEXT)")
                raise RuntimeError("controlled migration failure")

            runner.MIGRATIONS[1] = failing_migration
            try:
                with self.assertRaises(migration_api.MigrationError):
                    with SQLiteStore(path):
                        pass
            finally:
                runner.MIGRATIONS[1] = original

            connection = sqlite3.connect(path)
            self.assertEqual(
                connection.execute(
                    "SELECT value FROM schema_meta WHERE key = 'schema_version'"
                ).fetchone()[0],
                "1",
            )
            self.assertIsNone(
                connection.execute(
                    "SELECT name FROM sqlite_master WHERE name = 'transient_migration_table'"
                ).fetchone()
            )
            connection.close()

    def test_newer_database_fails_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            path = self._path(temp)
            connection = sqlite3.connect(path)
            schema_definition.create_initial_schema(connection)
            connection.execute(
                "UPDATE schema_meta SET value = '99' WHERE key = 'schema_version'"
            )
            connection.commit()
            connection.close()

            with self.assertRaises(migration_api.DatabaseTooNewError):
                with SQLiteStore(path):
                    pass

    def test_existing_tables_without_metadata_fail_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            path = self._path(temp)
            connection = sqlite3.connect(path)
            connection.execute("CREATE TABLE emails (email_key TEXT PRIMARY KEY)")
            connection.commit()
            connection.close()

            with self.assertRaises(migration_api.SchemaMetadataError):
                with SQLiteStore(path):
                    pass

    def test_missing_or_invalid_schema_version_fails_closed(self):
        for value, expected in ((None, migration_api.SchemaMetadataError), ("not-a-number", migration_api.SchemaMetadataError)):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as temp:
                path = self._path(temp)
                connection = sqlite3.connect(path)
                connection.execute("CREATE TABLE schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
                if value is not None:
                    connection.execute("INSERT INTO schema_meta(key, value) VALUES ('schema_version', ?)", (value,))
                connection.commit()
                connection.close()
                with self.assertRaises(expected):
                    with SQLiteStore(path):
                        pass


if __name__ == "__main__":
    unittest.main()
