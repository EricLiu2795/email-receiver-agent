"""Versioned SQLite schema bootstrap and migration runner.

The runner owns schema compatibility decisions.  Runtime stores call
``ensure_current_schema`` during initialization; no manual migration command
is required for normal application operation.
"""

from __future__ import annotations

from collections.abc import Callable
import sqlite3

from storage.schema import create_initial_schema


CURRENT_SCHEMA_VERSION = 5


class DatabaseSchemaError(RuntimeError):
    """Base error for an unrecognized or incompatible database schema."""


class SchemaMetadataError(DatabaseSchemaError):
    """The existing database has missing or invalid schema metadata."""


class DatabaseTooNewError(DatabaseSchemaError):
    """The database was created by an application newer than this code."""


class UnsupportedSchemaVersionError(DatabaseSchemaError):
    """No known forward migration exists for an older database version."""


class MigrationError(DatabaseSchemaError):
    """A forward migration failed and was rolled back."""


Migration = Callable[[sqlite3.Connection], None]


def _migrate_v1_to_v2(connection: sqlite3.Connection) -> None:
    """Apply infrastructure-only v2 changes.

    The current application already uses ``chat_messages``.  Ensuring that
    table exists keeps older v1 databases created before the personal-agent
    table was initialized compatible.  The index only improves existing
    timestamp-ordered reads; no application data or semantics change.
    """

    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS chat_messages (
            message_id TEXT PRIMARY KEY,
            conversation_id TEXT NOT NULL,
            direction TEXT NOT NULL,
            sender_id TEXT NOT NULL,
            role TEXT NOT NULL,
            text TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            provider TEXT NOT NULL
        )
        """
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_emails_received_at ON emails(received_at)"
    )


def _migrate_v2_to_v3(connection: sqlite3.Connection) -> None:
    """Add provider-neutral evidence and conversation membership structures."""
    connection.execute(
        "ALTER TABLE emails ADD COLUMN direction TEXT NOT NULL DEFAULT 'unknown'"
    )
    connection.execute("ALTER TABLE emails ADD COLUMN rfc_message_id TEXT")
    connection.execute("ALTER TABLE emails ADD COLUMN in_reply_to TEXT")
    connection.execute(
        "ALTER TABLE emails ADD COLUMN references_json TEXT NOT NULL DEFAULT '[]'"
    )
    connection.execute("ALTER TABLE emails ADD COLUMN provider_conversation_id TEXT")
    # A previously persisted thread_id is already provider conversation
    # evidence.  Copy it; do not invent grouping or direction.
    connection.execute(
        "UPDATE emails SET provider_conversation_id = thread_id "
        "WHERE provider_conversation_id IS NULL AND thread_id IS NOT NULL"
    )
    connection.execute(
        """
        CREATE TABLE conversations (
            conversation_id TEXT PRIMARY KEY,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    connection.execute(
        """
        CREATE TABLE conversation_memberships (
            email_key TEXT PRIMARY KEY REFERENCES emails(email_key) ON DELETE CASCADE,
            conversation_id TEXT NOT NULL REFERENCES conversations(conversation_id) ON DELETE CASCADE,
            assignment_method TEXT NOT NULL,
            assigned_at TEXT NOT NULL
        )
        """
    )
    connection.execute(
        "CREATE INDEX idx_emails_rfc_message_id ON emails(provider, account, rfc_message_id)"
    )
    connection.execute(
        "CREATE INDEX idx_emails_provider_conversation ON emails(provider, account, provider_conversation_id)"
    )
    connection.execute(
        "CREATE INDEX idx_conversation_memberships_conversation "
        "ON conversation_memberships(conversation_id)"
    )


def _migrate_v3_to_v4(connection: sqlite3.Connection) -> None:
    """Persist tracking recommendations and application-owned tracking state."""
    connection.execute(
        "ALTER TABLE classifications ADD COLUMN should_track_conversation "
        "INTEGER NOT NULL DEFAULT 0"
    )
    connection.execute(
        "ALTER TABLE classifications ADD COLUMN tracking_reason TEXT"
    )
    connection.execute(
        "ALTER TABLE classifications ADD COLUMN tracking_goal TEXT"
    )
    connection.execute(
        """
        CREATE TABLE tracked_conversations (
            conversation_id TEXT PRIMARY KEY
                REFERENCES conversations(conversation_id) ON DELETE CASCADE,
            tracked_at TEXT NOT NULL,
            tracking_reason TEXT,
            tracking_goal TEXT
        )
        """
    )
    connection.execute(
        "CREATE INDEX idx_tracked_conversations_tracked_at "
        "ON tracked_conversations(tracked_at)"
    )


def _migrate_v4_to_v5(connection: sqlite3.Connection) -> None:
    """Add the durable H4 Action and hydration-completeness substrate.

    This migration intentionally creates storage only.  Repository methods,
    transition policy, and runtime dual-writing are deferred to later H4
    tasks.  Evidence/provenance references remain JSON documents because the
    frozen domain contract treats them as stable references, not copied email
    payloads.
    """

    connection.execute(
        """
        CREATE TABLE actions (
            action_id TEXT PRIMARY KEY,
            conversation_id TEXT NOT NULL
                REFERENCES conversations(conversation_id) ON DELETE CASCADE,
            lifecycle_state TEXT NOT NULL CHECK (
                lifecycle_state IN (
                    'needs_user_action',
                    'waiting_for_other_party',
                    'completed',
                    'cancelled'
                )
            ),
            goal TEXT NOT NULL,
            resolution_description TEXT,
            due_at TEXT,
            due_at_precision TEXT CHECK (
                due_at_precision IS NULL OR due_at_precision IN ('date', 'datetime')
            ),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            supporting_evidence_json TEXT NOT NULL DEFAULT '[]',
            UNIQUE (action_id, conversation_id),
            CHECK (
                (due_at IS NULL AND due_at_precision IS NULL)
                OR (due_at IS NOT NULL AND due_at_precision IS NOT NULL)
            )
        )
        """
    )
    connection.execute(
        """
        CREATE TABLE action_events (
            event_id TEXT PRIMARY KEY,
            action_id TEXT NOT NULL
                REFERENCES actions(action_id) ON DELETE CASCADE,
            conversation_id TEXT NOT NULL
                REFERENCES conversations(conversation_id) ON DELETE CASCADE,
            event_type TEXT NOT NULL CHECK (
                event_type IN (
                    'created',
                    'state_transitioned',
                    'due_date_updated',
                    'user_override',
                    'recommendation_recorded'
                )
            ),
            occurred_at TEXT NOT NULL,
            origin TEXT NOT NULL CHECK (
                origin IN ('user', 'model_plus_application_policy', 'system_or_migration')
            ),
            provenance_reason TEXT NOT NULL,
            provenance_reason_code TEXT,
            provenance_metadata_json TEXT NOT NULL DEFAULT '{}',
            previous_state TEXT CHECK (
                previous_state IS NULL OR previous_state IN (
                    'needs_user_action',
                    'waiting_for_other_party',
                    'completed',
                    'cancelled'
                )
            ),
            resulting_state TEXT CHECK (
                resulting_state IS NULL OR resulting_state IN (
                    'needs_user_action',
                    'waiting_for_other_party',
                    'completed',
                    'cancelled'
                )
            ),
            supporting_evidence_json TEXT NOT NULL DEFAULT '[]',
            due_date_operation TEXT CHECK (
                due_date_operation IS NULL OR due_date_operation IN ('set', 'clear')
            ),
            due_at TEXT,
            due_at_precision TEXT CHECK (
                due_at_precision IS NULL OR due_at_precision IN ('date', 'datetime')
            ),
            FOREIGN KEY (action_id, conversation_id)
                REFERENCES actions(action_id, conversation_id) ON DELETE CASCADE,
            CHECK (
                event_type <> 'state_transitioned'
                OR (previous_state IS NOT NULL AND resulting_state IS NOT NULL)
            ),
            CHECK (
                (due_date_operation IS NULL AND due_at IS NULL AND due_at_precision IS NULL)
                OR (due_date_operation = 'clear' AND due_at IS NULL AND due_at_precision IS NULL)
                OR (due_date_operation = 'set' AND due_at IS NOT NULL AND due_at_precision IS NOT NULL)
            ),
            CHECK (
                (due_at IS NULL AND due_at_precision IS NULL)
                OR (due_at IS NOT NULL AND due_at_precision IS NOT NULL)
            )
        )
        """
    )
    connection.execute(
        """
        CREATE TABLE conversation_hydration_status (
            conversation_id TEXT PRIMARY KEY
                REFERENCES conversations(conversation_id) ON DELETE CASCADE,
            observed_at TEXT NOT NULL,
            status TEXT NOT NULL CHECK (
                status IN (
                    'complete',
                    'incomplete',
                    'unknown',
                    'failed',
                    'unsupported',
                    'missing_reference'
                )
            ),
            complete INTEGER CHECK (complete IS NULL OR complete IN (0, 1)),
            chronology_complete INTEGER CHECK (
                chronology_complete IS NULL OR chronology_complete IN (0, 1)
            ),
            skipped_evidence_count INTEGER CHECK (
                skipped_evidence_count IS NULL OR skipped_evidence_count >= 0
            ),
            CHECK (
                (status = 'complete' AND complete = 1)
                OR (status = 'incomplete' AND complete = 0)
                OR status IN ('unknown', 'failed', 'unsupported', 'missing_reference')
            )
        )
        """
    )
    connection.execute(
        "CREATE INDEX idx_actions_conversation ON actions(conversation_id)"
    )
    connection.execute(
        "CREATE INDEX idx_actions_lifecycle_state ON actions(lifecycle_state)"
    )
    connection.execute(
        "CREATE INDEX idx_action_events_action_occurred "
        "ON action_events(action_id, occurred_at, event_id)"
    )
    connection.execute(
        "CREATE INDEX idx_action_events_conversation_occurred "
        "ON action_events(conversation_id, occurred_at, event_id)"
    )
    connection.execute(
        "CREATE INDEX idx_conversation_hydration_status_status "
        "ON conversation_hydration_status(status)"
    )


# The key is the version being upgraded from.  Keeping this registry explicit
# makes the next migration a small addition rather than a runtime ALTER TABLE
# scattered through store methods.
MIGRATIONS: dict[int, Migration] = {
    1: _migrate_v1_to_v2,
    2: _migrate_v2_to_v3,
    3: _migrate_v3_to_v4,
    4: _migrate_v4_to_v5,
}


def _application_tables(connection: sqlite3.Connection) -> set[str]:
    rows = connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    ).fetchall()
    return {row[0] for row in rows}


def _read_schema_version(connection: sqlite3.Connection) -> int:
    tables = _application_tables(connection)
    if not tables:
        create_initial_schema(connection)
        connection.commit()
        return 1

    if "schema_meta" not in tables:
        raise SchemaMetadataError(
            "Existing database has application tables but no schema_meta/schema_version. "
            "Refusing to modify an unrecognized database."
        )

    try:
        row = connection.execute(
            "SELECT value FROM schema_meta WHERE key = 'schema_version'"
        ).fetchone()
    except sqlite3.DatabaseError as exc:
        raise SchemaMetadataError(
            "Unable to read schema_meta from the existing database."
        ) from exc
    if row is None:
        raise SchemaMetadataError(
            "Existing database schema_meta is missing the schema_version value."
        )
    try:
        version = int(row[0])
    except (TypeError, ValueError) as exc:
        raise SchemaMetadataError(
            "Existing database schema_version is not a valid integer."
        ) from exc
    if version < 1:
        raise UnsupportedSchemaVersionError(
            f"Unsupported database schema version {version}; no migration is available."
        )
    return version


def _record_schema_version(connection: sqlite3.Connection, version: int) -> None:
    connection.execute(
        """
        INSERT INTO schema_meta(key, value) VALUES ('schema_version', ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (str(version),),
    )


def _apply_migration(
    connection: sqlite3.Connection,
    from_version: int,
    to_version: int,
    migration: Migration,
) -> None:
    try:
        connection.execute("BEGIN")
        migration(connection)
        _record_schema_version(connection, to_version)
        connection.commit()
    except Exception as exc:
        connection.rollback()
        raise MigrationError(
            f"SQLite schema migration {from_version} -> {to_version} failed; "
            "the database version was not advanced."
        ) from exc


def ensure_current_schema(connection: sqlite3.Connection) -> int:
    """Create or upgrade ``connection`` to ``CURRENT_SCHEMA_VERSION``.

    This function performs only forward migrations.  A database newer than the
    running code, or one without recognizable metadata, fails closed.
    """

    version = _read_schema_version(connection)
    if version > CURRENT_SCHEMA_VERSION:
        raise DatabaseTooNewError(
            f"Database schema version {version} is newer than this application "
            f"(supports {CURRENT_SCHEMA_VERSION}); upgrade the application first."
        )

    while version < CURRENT_SCHEMA_VERSION:
        migration = MIGRATIONS.get(version)
        if migration is None:
            raise UnsupportedSchemaVersionError(
                f"No SQLite migration is registered for schema version {version}."
            )
        next_version = version + 1
        _apply_migration(connection, version, next_version, migration)
        version = next_version
    return version
