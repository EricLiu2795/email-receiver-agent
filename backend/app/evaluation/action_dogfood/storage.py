"""Read-only local SQLite views used by the H4 dogfood collection tools."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
import json
from pathlib import Path
import sqlite3

from models.action import (
    Action,
    ActionLifecycleState,
    EvidenceReference,
    EvidenceReferenceKind,
    HydrationCompletenessInput,
)
from models.normalized_email import MessageDirection, NormalizedEmail


@dataclass(frozen=True)
class ConversationCandidateSummary:
    conversation_id: str
    message_count: int
    inbound_count: int
    outbound_count: int
    unknown_count: int
    first_activity: datetime | None
    last_activity: datetime | None
    representative_subject: str | None
    participants: tuple[str, ...]
    hydration_status: str | None
    hydration_complete: bool | None
    active_action_count: int
    requires_action_count: int


def _timestamp(value: str | None) -> datetime | None:
    if value is None:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _read_only_connection(path: str | Path) -> sqlite3.Connection:
    resolved = Path(path).expanduser().resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"SQLite database does not exist: {resolved}")
    connection = sqlite3.connect(f"{resolved.as_uri()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    return connection


class DogfoodSQLiteReader:
    """A deliberately read-only, provider-neutral view over persisted evidence."""

    def __init__(self, path: str | Path):
        self.path = Path(path).expanduser().resolve()
        self.connection = _read_only_connection(self.path)

    def close(self) -> None:
        self.connection.close()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()

    def _message_rows(self, conversation_id: str):
        return self.connection.execute(
            """
            SELECT e.*
            FROM conversation_memberships m
            JOIN emails e ON e.email_key = m.email_key
            WHERE m.conversation_id = ?
            ORDER BY e.received_at ASC, e.email_key ASC
            """,
            (conversation_id,),
        ).fetchall()

    @staticmethod
    def _email(row) -> NormalizedEmail:
        keys = row.keys()
        return NormalizedEmail(
            id=row["id"], account=row["account"], provider=row["provider"],
            from_name=row["from_name"], from_email=row["from_email"],
            to=json.loads(row["recipients_json"]), subject=row["subject"],
            received_at=_timestamp(row["received_at"]), body=row["body"],
            labels=json.loads(row["labels_json"]),
            has_attachments=bool(row["has_attachments"]), thread_id=row["thread_id"],
            direction=(row["direction"] if "direction" in keys else MessageDirection.UNKNOWN),
            rfc_message_id=row["rfc_message_id"] if "rfc_message_id" in keys else None,
            in_reply_to=row["in_reply_to"] if "in_reply_to" in keys else None,
            references=json.loads(row["references_json"] or "[]") if "references_json" in keys else [],
            provider_conversation_id=(
                row["provider_conversation_id"] if "provider_conversation_id" in keys else row["thread_id"]
            ),
        )

    def conversation_messages(self, conversation_id: str) -> tuple[NormalizedEmail, ...]:
        return tuple(self._email(row) for row in self._message_rows(conversation_id))

    def classification_context(self, conversation_id: str) -> dict[str, bool]:
        rows = self.connection.execute(
            """
            SELECT e.id, c.requires_action
            FROM conversation_memberships m
            JOIN emails e ON e.email_key = m.email_key
            LEFT JOIN classifications c ON c.email_key = e.email_key
            WHERE m.conversation_id = ? AND c.email_key IS NOT NULL
            """,
            (conversation_id,),
        ).fetchall()
        return {row["id"]: bool(row["requires_action"]) for row in rows}

    def hydration(self, conversation_id: str) -> tuple[str, HydrationCompletenessInput] | None:
        row = self.connection.execute(
            "SELECT * FROM conversation_hydration_status WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone()
        if row is None:
            return None
        completeness = HydrationCompletenessInput(
            complete=None if row["complete"] is None else bool(row["complete"]),
            chronology_complete=(None if row["chronology_complete"] is None else bool(row["chronology_complete"])),
            skipped_evidence_count=row["skipped_evidence_count"],
            observed_at=_timestamp(row["observed_at"]),
        )
        return row["status"], completeness

    @staticmethod
    def _due(value, precision):
        if value is None and precision is None:
            return None
        if precision == "date":
            return date.fromisoformat(value)
        if precision == "datetime":
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None or parsed.utcoffset() is None:
                raise ValueError("Persisted Action deadline must be timezone-aware.")
            return parsed
        raise ValueError("Persisted Action has invalid deadline precision.")

    @staticmethod
    def _evidence(value: str, conversation_id: str) -> tuple[EvidenceReference, ...]:
        items = json.loads(value)
        return tuple(
            EvidenceReference(
                reference_id=item["reference_id"],
                kind=EvidenceReferenceKind(item["kind"]),
                conversation_id=item.get("conversation_id") or conversation_id,
            )
            for item in items
        )

    def actions(self, conversation_id: str) -> tuple[Action, ...]:
        rows = self.connection.execute(
            "SELECT * FROM actions WHERE conversation_id = ? ORDER BY created_at ASC, action_id ASC",
            (conversation_id,),
        ).fetchall()
        return tuple(
            Action(
                action_id=row["action_id"], conversation_id=row["conversation_id"],
                lifecycle_state=ActionLifecycleState(row["lifecycle_state"]),
                goal=row["goal"], resolution_description=row["resolution_description"],
                due_at=self._due(row["due_at"], row["due_at_precision"]),
                created_at=_timestamp(row["created_at"]), updated_at=_timestamp(row["updated_at"]),
                supporting_evidence=self._evidence(row["supporting_evidence_json"], conversation_id),
            )
            for row in rows
        )

    def summaries(self, *, min_messages: int | None = None, max_messages: int | None = None,
                  has_inbound: bool | None = None, has_outbound: bool | None = None,
                  hydration_status: str | None = None, since: datetime | None = None,
                  until: datetime | None = None, limit: int | None = None) -> tuple[ConversationCandidateSummary, ...]:
        rows = self.connection.execute(
            """
            SELECT c.conversation_id, COUNT(e.email_key) AS message_count,
                   SUM(CASE WHEN e.direction = 'inbound' THEN 1 ELSE 0 END) AS inbound_count,
                   SUM(CASE WHEN e.direction = 'outbound' THEN 1 ELSE 0 END) AS outbound_count,
                   SUM(CASE WHEN e.direction = 'unknown' THEN 1 ELSE 0 END) AS unknown_count,
                   MIN(e.received_at) AS first_activity, MAX(e.received_at) AS last_activity
            FROM conversations c
            JOIN conversation_memberships m ON m.conversation_id = c.conversation_id
            JOIN emails e ON e.email_key = m.email_key
            GROUP BY c.conversation_id
            """
        ).fetchall()
        results = []
        for row in rows:
            first = _timestamp(row["first_activity"])
            last = _timestamp(row["last_activity"])
            inbound = int(row["inbound_count"] or 0)
            outbound = int(row["outbound_count"] or 0)
            count = int(row["message_count"])
            if min_messages is not None and count < min_messages or max_messages is not None and count > max_messages:
                continue
            if has_inbound is True and inbound == 0 or has_inbound is False and inbound > 0:
                continue
            if has_outbound is True and outbound == 0 or has_outbound is False and outbound > 0:
                continue
            if since is not None and (last is None or last < since):
                continue
            if until is not None and (first is None or first > until):
                continue
            hydration = self.hydration(row["conversation_id"])
            if hydration_status is not None and (hydration is None or hydration[0] != hydration_status):
                continue
            messages = self.conversation_messages(row["conversation_id"])
            subject = next((item.subject for item in reversed(messages) if item.subject), None)
            participants = tuple(sorted({item.from_email for item in messages} | {recipient for item in messages for recipient in item.to}))
            active_count = self.connection.execute(
                "SELECT COUNT(*) FROM actions WHERE conversation_id = ? AND lifecycle_state IN ('needs_user_action','waiting_for_other_party')",
                (row["conversation_id"],),
            ).fetchone()[0]
            requires_count = self.connection.execute(
                "SELECT COUNT(*) FROM classifications c JOIN conversation_memberships m ON m.email_key = c.email_key WHERE m.conversation_id = ? AND c.requires_action = 1",
                (row["conversation_id"],),
            ).fetchone()[0]
            results.append(ConversationCandidateSummary(
                conversation_id=row["conversation_id"], message_count=count,
                inbound_count=inbound, outbound_count=outbound,
                unknown_count=int(row["unknown_count"] or 0), first_activity=first,
                last_activity=last, representative_subject=subject, participants=participants,
                hydration_status=hydration[0] if hydration else None,
                hydration_complete=hydration[1].complete if hydration else None,
                active_action_count=int(active_count), requires_action_count=int(requires_count),
            ))
        results.sort(key=lambda item: (item.last_activity or datetime.min.replace(tzinfo=timezone.utc), item.conversation_id), reverse=True)
        return tuple(results[:limit] if limit is not None else results)
