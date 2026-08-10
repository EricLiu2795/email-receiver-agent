"""Small SQLite persistence layer for the local Inbox Operations MVP."""

from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3

from models.classification import ClassificationBuckets, ClassifiedEmail, ClassificationResult
from models.digest import Digest
from models.normalized_email import NormalizedEmail


SCHEMA_VERSION = "1"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def email_key(email: NormalizedEmail) -> str:
    return f"{email.provider}:{email.account}:{email.id}"


class SQLiteStore:
    """SQLite store with idempotent upserts for one local user."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.connection = None

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(self.path)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys = ON")
        self.connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS schema_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            INSERT INTO schema_meta(key, value) VALUES ('schema_version', '1')
                ON CONFLICT(key) DO UPDATE SET value=excluded.value;

            CREATE TABLE IF NOT EXISTS emails (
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

            CREATE TABLE IF NOT EXISTS classifications (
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

            CREATE TABLE IF NOT EXISTS action_state (
                email_key TEXT PRIMARY KEY REFERENCES emails(email_key) ON DELETE CASCADE,
                status TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS digest_runs (
                run_id TEXT PRIMARY KEY,
                generated_at TEXT NOT NULL,
                total_count INTEGER NOT NULL,
                action_required_count INTEGER NOT NULL,
                rendered_text TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS delivery_attempts (
                delivery_id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL REFERENCES digest_runs(run_id) ON DELETE CASCADE,
                channel TEXT NOT NULL,
                status TEXT NOT NULL,
                attempted_at TEXT NOT NULL,
                delivered_at TEXT,
                error_category TEXT
            );
            """
        )
        self.connection.commit()
        return self

    def close(self):
        if self.connection is not None:
            self.connection.close()
            self.connection = None

    def __enter__(self):
        return self.initialize()

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()

    def _require_connection(self):
        if self.connection is None:
            raise RuntimeError("SQLiteStore must be initialized before use.")
        return self.connection

    def upsert_email(self, email: NormalizedEmail):
        connection = self._require_connection()
        key = email_key(email)
        now = _utc_now()
        connection.execute(
            """
            INSERT INTO emails(
                email_key, id, account, provider, from_name, from_email,
                recipients_json, subject, received_at, body, labels_json,
                has_attachments, thread_id, first_seen_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(email_key) DO UPDATE SET
                from_name=excluded.from_name,
                from_email=excluded.from_email,
                recipients_json=excluded.recipients_json,
                subject=excluded.subject,
                received_at=excluded.received_at,
                body=excluded.body,
                labels_json=excluded.labels_json,
                has_attachments=excluded.has_attachments,
                thread_id=excluded.thread_id,
                updated_at=excluded.updated_at
            """,
            (
                key, email.id, email.account, email.provider, email.from_name,
                email.from_email, json.dumps(email.to), email.subject,
                email.received_at.isoformat(), email.body, json.dumps(email.labels),
                int(email.has_attachments), email.thread_id, now, now,
            ),
        )
        connection.commit()
        return key

    def email_exists(self, email: NormalizedEmail) -> bool:
        connection = self._require_connection()
        return connection.execute(
            "SELECT 1 FROM emails WHERE email_key = ?", (email_key(email),)
        ).fetchone() is not None

    def classification_exists(self, email: NormalizedEmail) -> bool:
        connection = self._require_connection()
        return connection.execute(
            "SELECT 1 FROM classifications WHERE email_key = ?", (email_key(email),)
        ).fetchone() is not None

    def upsert_classification(self, email: NormalizedEmail, classification: ClassificationResult, provider: str, model_id: str):
        connection = self._require_connection()
        key = email_key(email)
        if not connection.execute("SELECT 1 FROM emails WHERE email_key = ?", (key,)).fetchone():
            self.upsert_email(email)
        connection.execute(
            """
            INSERT INTO classifications(
                email_key, priority, requires_action, reason, matched_rule,
                suggested_action, provider, model_id, classified_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(email_key) DO UPDATE SET
                priority=excluded.priority,
                requires_action=excluded.requires_action,
                reason=excluded.reason,
                matched_rule=excluded.matched_rule,
                suggested_action=excluded.suggested_action,
                provider=excluded.provider,
                model_id=excluded.model_id,
                classified_at=excluded.classified_at
            """,
            (
                key, classification.priority, int(classification.requires_action),
                classification.reason, classification.matched_rule,
                classification.suggested_action, provider, model_id, _utc_now(),
            ),
        )
        connection.execute(
            """
            INSERT INTO action_state(email_key, status, updated_at) VALUES (?, ?, ?)
            ON CONFLICT(email_key) DO UPDATE SET status=excluded.status, updated_at=excluded.updated_at
            """,
            (key, "open" if classification.requires_action else "closed", _utc_now()),
        )
        connection.commit()

    def load_classified_buckets(self) -> ClassificationBuckets:
        connection = self._require_connection()
        rows = connection.execute(
            """
            SELECT e.*, c.priority, c.requires_action, c.reason, c.matched_rule,
                   c.suggested_action
            FROM emails e JOIN classifications c ON c.email_key = e.email_key
            ORDER BY e.received_at ASC, e.email_key ASC
            """
        ).fetchall()
        buckets = ClassificationBuckets()
        for row in rows:
            email = NormalizedEmail(
                id=row["id"], account=row["account"], provider=row["provider"],
                from_name=row["from_name"], from_email=row["from_email"],
                to=json.loads(row["recipients_json"]), subject=row["subject"],
                received_at=datetime.fromisoformat(row["received_at"].replace("Z", "+00:00")),
                body=row["body"], labels=json.loads(row["labels_json"]),
                has_attachments=bool(row["has_attachments"]), thread_id=row["thread_id"],
            )
            classification = ClassificationResult(
                priority=row["priority"], requires_action=bool(row["requires_action"]),
                reason=row["reason"], matched_rule=row["matched_rule"],
                suggested_action=row["suggested_action"],
            )
            classified = ClassifiedEmail(email=email, classification=classification)
            getattr(buckets, classification.priority).append(classified)
        return buckets

    def record_digest(self, run_id: str, digest: Digest, rendered_text: str):
        connection = self._require_connection()
        connection.execute(
            """
            INSERT INTO digest_runs(run_id, generated_at, total_count, action_required_count, rendered_text, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                run_id, digest.generated_at.isoformat(), digest.total_count,
                digest.action_required_count, rendered_text, _utc_now(),
            ),
        )
        connection.commit()

    def record_delivery(self, run_id: str, channel: str, status: str, error_category: str | None = None):
        connection = self._require_connection()
        attempted_at = _utc_now()
        delivered_at = attempted_at if status == "delivered" else None
        cursor = connection.execute(
            """
            INSERT INTO delivery_attempts(run_id, channel, status, attempted_at, delivered_at, error_category)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (run_id, channel, status, attempted_at, delivered_at, error_category),
        )
        connection.commit()
        return cursor.lastrowid

    def table_counts(self) -> dict[str, int]:
        connection = self._require_connection()
        return {
            table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("emails", "classifications", "action_state", "digest_runs", "delivery_attempts")
        }
