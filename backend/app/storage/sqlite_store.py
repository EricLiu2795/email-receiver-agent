"""Small SQLite persistence layer for the local Inbox Operations MVP."""

from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3

from models.classification import ClassificationBuckets, ClassifiedEmail, ClassificationResult
from models.conversation import Conversation
from models.digest import Digest
from models.normalized_email import MessageDirection, NormalizedEmail
from storage.conversation_resolver import resolve_email_conversation
from storage.migrations.runner import CURRENT_SCHEMA_VERSION, ensure_current_schema


# Compatibility alias for callers that imported the old string constant.  The
# integer in migrations.runner is the single canonical schema version.
SCHEMA_VERSION = str(CURRENT_SCHEMA_VERSION)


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
        try:
            ensure_current_schema(self.connection)
        except Exception:
            self.close()
            raise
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
                has_attachments, thread_id, first_seen_at, updated_at,
                direction, rfc_message_id, in_reply_to, references_json,
                provider_conversation_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                updated_at=excluded.updated_at,
                direction=CASE WHEN emails.direction = 'unknown' THEN excluded.direction ELSE emails.direction END,
                rfc_message_id=COALESCE(emails.rfc_message_id, excluded.rfc_message_id),
                in_reply_to=COALESCE(emails.in_reply_to, excluded.in_reply_to),
                references_json=CASE WHEN emails.references_json = '[]' THEN excluded.references_json ELSE emails.references_json END,
                provider_conversation_id=COALESCE(emails.provider_conversation_id, excluded.provider_conversation_id)
            """,
            (
                key, email.id, email.account, email.provider, email.from_name,
                email.from_email, json.dumps(email.to), email.subject,
                email.received_at.isoformat(), email.body, json.dumps(email.labels),
                int(email.has_attachments), email.thread_id, now, now,
                email.direction.value, email.rfc_message_id, email.in_reply_to,
                json.dumps(email.references), email.provider_conversation_id,
            ),
        )
        resolve_email_conversation(connection, key, email)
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

    def upsert_classification(
        self,
        email: NormalizedEmail,
        classification: ClassificationResult,
        provider: str,
        model_id: str,
        *,
        write_legacy_action_state: bool = True,
    ):
        connection = self._require_connection()
        key = email_key(email)
        if email.direction is MessageDirection.OUTBOUND:
            # Outbound mail is conversation evidence, not an inbound work
            # request.  Keep it out of the legacy action/digest tables until
            # the future action lifecycle explicitly models replies.
            return
        if not connection.execute("SELECT 1 FROM emails WHERE email_key = ?", (key,)).fetchone():
            self.upsert_email(email)
        connection.execute(
            """
            INSERT INTO classifications(
                email_key, priority, requires_action, reason, matched_rule,
                suggested_action, should_track_conversation, tracking_reason,
                tracking_goal, provider, model_id, classified_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(email_key) DO UPDATE SET
                priority=excluded.priority,
                requires_action=excluded.requires_action,
                reason=excluded.reason,
                matched_rule=excluded.matched_rule,
                suggested_action=excluded.suggested_action,
                should_track_conversation=excluded.should_track_conversation,
                tracking_reason=excluded.tracking_reason,
                tracking_goal=excluded.tracking_goal,
                provider=excluded.provider,
                model_id=excluded.model_id,
                classified_at=excluded.classified_at
            """,
            (
                key, classification.priority, int(classification.requires_action),
                classification.reason, classification.matched_rule,
                classification.suggested_action,
                int(classification.should_track_conversation),
                classification.tracking_reason, classification.tracking_goal,
                provider, model_id, _utc_now(),
            ),
        )
        if write_legacy_action_state:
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
                   c.suggested_action, c.should_track_conversation,
                   c.tracking_reason, c.tracking_goal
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
                direction=row["direction"] if "direction" in row.keys() else MessageDirection.UNKNOWN,
                rfc_message_id=row["rfc_message_id"] if "rfc_message_id" in row.keys() else None,
                in_reply_to=row["in_reply_to"] if "in_reply_to" in row.keys() else None,
                references=json.loads(row["references_json"] or "[]") if "references_json" in row.keys() else [],
                provider_conversation_id=(
                    row["provider_conversation_id"]
                    if "provider_conversation_id" in row.keys()
                    else row["thread_id"]
                ),
            )
            classification = ClassificationResult(
                priority=row["priority"], requires_action=bool(row["requires_action"]),
                reason=row["reason"], matched_rule=row["matched_rule"],
                suggested_action=row["suggested_action"],
                should_track_conversation=(
                    bool(row["should_track_conversation"])
                    if "should_track_conversation" in row.keys() else False
                ),
                tracking_reason=(
                    row["tracking_reason"]
                    if "tracking_reason" in row.keys() else None
                ),
                tracking_goal=(
                    row["tracking_goal"]
                    if "tracking_goal" in row.keys() else None
                ),
            )
            classified = ClassifiedEmail(email=email, classification=classification)
            getattr(buckets, classification.priority).append(classified)
        return buckets

    def get_conversation(self, conversation_id: str) -> Conversation | None:
        """Return one internal conversation with messages in chronology order."""
        connection = self._require_connection()
        conversation_row = connection.execute(
            "SELECT conversation_id, created_at, updated_at FROM conversations "
            "WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone()
        if conversation_row is None:
            return None
        rows = connection.execute(
            """
            SELECT e.*
            FROM conversation_memberships m
            JOIN emails e ON e.email_key = m.email_key
            WHERE m.conversation_id = ?
            ORDER BY e.received_at ASC, e.email_key ASC
            """,
            (conversation_id,),
        ).fetchall()
        messages = tuple(self._email_from_row(row) for row in rows)
        return Conversation(
            conversation_id=conversation_row["conversation_id"],
            created_at=self._parse_timestamp(conversation_row["created_at"]),
            updated_at=self._parse_timestamp(conversation_row["updated_at"]),
            messages=messages,
        )

    def list_conversation_messages(
        self,
        conversation_id: str,
        *,
        limit: int,
    ) -> list[NormalizedEmail] | None:
        """Return a bounded chronological message slice, or ``None`` if unknown."""
        connection = self._require_connection()
        if connection.execute(
            "SELECT 1 FROM conversations WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone() is None:
            return None
        rows = connection.execute(
            """
            SELECT e.*
            FROM conversation_memberships m
            JOIN emails e ON e.email_key = m.email_key
            WHERE m.conversation_id = ?
            ORDER BY e.received_at ASC, e.email_key ASC
            LIMIT ?
            """,
            (conversation_id, limit),
        ).fetchall()
        return [self._email_from_row(row) for row in rows]

    def search_emails(
        self,
        query: str,
        *,
        limit: int,
    ) -> list[tuple[NormalizedEmail, str | None]]:
        """Search persisted normalized email fields and return bounded matches.

        The query is treated as a literal substring.  Conversation membership
        is returned alongside each message so higher layers never need raw SQL.
        """
        connection = self._require_connection()
        if not isinstance(query, str) or not query.strip():
            return []
        escaped = query.casefold().strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        rows = connection.execute(
            """
            SELECT e.*, m.conversation_id
            FROM emails e
            LEFT JOIN conversation_memberships m ON m.email_key = e.email_key
            WHERE LOWER(COALESCE(e.subject, '')) LIKE ? ESCAPE '\\'
               OR LOWER(COALESCE(e.body, '')) LIKE ? ESCAPE '\\'
               OR LOWER(COALESCE(e.from_name, '')) LIKE ? ESCAPE '\\'
               OR LOWER(COALESCE(e.from_email, '')) LIKE ? ESCAPE '\\'
               OR LOWER(COALESCE(e.recipients_json, '')) LIKE ? ESCAPE '\\'
               OR LOWER(COALESCE(e.direction, '')) LIKE ? ESCAPE '\\'
            ORDER BY e.received_at ASC, e.email_key ASC
            LIMIT ?
            """,
            (pattern, pattern, pattern, pattern, pattern, pattern, limit),
        ).fetchall()
        return [(self._email_from_row(row), row["conversation_id"]) for row in rows]

    def conversation_id_for_email(self, email: NormalizedEmail) -> str | None:
        connection = self._require_connection()
        row = connection.execute(
            "SELECT conversation_id FROM conversation_memberships WHERE email_key = ?",
            (email_key(email),),
        ).fetchone()
        return row[0] if row is not None else None

    def track_conversation(
        self,
        conversation_id: str,
        tracking_reason: str | None = None,
        tracking_goal: str | None = None,
    ) -> None:
        """Ensure one conversation is tracked without resetting tracked_at."""
        connection = self._require_connection()
        if connection.execute(
            "SELECT 1 FROM conversations WHERE conversation_id = ?", (conversation_id,)
        ).fetchone() is None:
            raise ValueError("Cannot track an unknown conversation.")
        connection.execute(
            """
            INSERT INTO tracked_conversations(
                conversation_id, tracked_at, tracking_reason, tracking_goal
            ) VALUES (?, ?, ?, ?)
            ON CONFLICT(conversation_id) DO UPDATE SET
                tracking_reason=COALESCE(excluded.tracking_reason,
                                        tracked_conversations.tracking_reason),
                tracking_goal=COALESCE(excluded.tracking_goal,
                                       tracked_conversations.tracking_goal)
            """,
            (conversation_id, _utc_now(), tracking_reason, tracking_goal),
        )
        connection.commit()

    def is_tracked_conversation(self, conversation_id: str) -> bool:
        connection = self._require_connection()
        return connection.execute(
            "SELECT 1 FROM tracked_conversations WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone() is not None

    def list_tracked_conversation_ids(self) -> list[str]:
        connection = self._require_connection()
        rows = connection.execute(
            "SELECT conversation_id FROM tracked_conversations "
            "ORDER BY tracked_at ASC, conversation_id ASC"
        ).fetchall()
        return [row[0] for row in rows]

    @staticmethod
    def _parse_timestamp(value):
        return datetime.fromisoformat(value.replace("Z", "+00:00"))

    @staticmethod
    def _email_from_row(row):
        keys = row.keys()
        return NormalizedEmail(
            id=row["id"], account=row["account"], provider=row["provider"],
            from_name=row["from_name"], from_email=row["from_email"],
            to=json.loads(row["recipients_json"]), subject=row["subject"],
            received_at=SQLiteStore._parse_timestamp(row["received_at"]),
            body=row["body"], labels=json.loads(row["labels_json"]),
            has_attachments=bool(row["has_attachments"]), thread_id=row["thread_id"],
            direction=row["direction"] if "direction" in keys else MessageDirection.UNKNOWN,
            rfc_message_id=row["rfc_message_id"] if "rfc_message_id" in keys else None,
            in_reply_to=row["in_reply_to"] if "in_reply_to" in keys else None,
            references=json.loads(row["references_json"] or "[]") if "references_json" in keys else [],
            provider_conversation_id=(
                row["provider_conversation_id"]
                if "provider_conversation_id" in keys
                else row["thread_id"]
            ),
        )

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
            for table in (
                "emails", "classifications", "action_state", "digest_runs",
                "delivery_attempts", "tracked_conversations",
            )
        }
