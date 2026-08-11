"""Initial SQLite schema for the local Inbox Agent database.

This module defines the schema that was already used by the application before
versioned migrations were introduced.  It is deliberately kept separate from
upgrade migrations: future schema changes belong in ``storage.migrations``.
"""

from __future__ import annotations

import sqlite3


INITIAL_SCHEMA_VERSION = 1


def create_initial_schema(connection: sqlite3.Connection) -> None:
    """Create the known v1 schema in a new, empty database.

    The statement set mirrors the pre-migration runtime schema.  It is only
    called after the migration runner has established that the database has no
    application tables, so it never overwrites an existing database.
    """

    connection.executescript(
        """
        CREATE TABLE schema_meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        INSERT INTO schema_meta(key, value) VALUES ('schema_version', '1');

        CREATE TABLE emails (
            email_key TEXT PRIMARY KEY,
            id TEXT NOT NULL,
            account TEXT NOT NULL,
            provider TEXT NOT NULL,
            from_name TEXT NOT NULL,
            from_email TEXT NOT NULL,
            recipients_json TEXT NOT NULL,
            subject TEXT NOT NULL,
            received_at TEXT NOT NULL,
            body TEXT NOT NULL,
            labels_json TEXT NOT NULL,
            has_attachments INTEGER NOT NULL,
            thread_id TEXT,
            first_seen_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE classifications (
            email_key TEXT PRIMARY KEY REFERENCES emails(email_key) ON DELETE CASCADE,
            priority TEXT NOT NULL,
            requires_action INTEGER NOT NULL,
            reason TEXT NOT NULL,
            matched_rule TEXT,
            suggested_action TEXT,
            provider TEXT NOT NULL,
            model_id TEXT NOT NULL,
            classified_at TEXT NOT NULL
        );

        CREATE TABLE action_state (
            email_key TEXT PRIMARY KEY REFERENCES emails(email_key) ON DELETE CASCADE,
            status TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE digest_runs (
            run_id TEXT PRIMARY KEY,
            generated_at TEXT NOT NULL,
            total_count INTEGER NOT NULL,
            action_required_count INTEGER NOT NULL,
            rendered_text TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE delivery_attempts (
            delivery_id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id TEXT NOT NULL REFERENCES digest_runs(run_id) ON DELETE CASCADE,
            channel TEXT NOT NULL,
            status TEXT NOT NULL,
            attempted_at TEXT NOT NULL,
            delivered_at TEXT,
            error_category TEXT
        );

        CREATE TABLE chat_messages (
            message_id TEXT PRIMARY KEY,
            conversation_id TEXT NOT NULL,
            direction TEXT NOT NULL,
            sender_id TEXT NOT NULL,
            role TEXT NOT NULL,
            text TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            provider TEXT NOT NULL
        );
        """
    )
