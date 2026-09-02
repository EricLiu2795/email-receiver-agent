"""Typed persistence mapping for the H4 Action schema.

This module deliberately contains no transition or matching policy.  Callers
provide already-authorized domain projections/events; the repository only
maps them to schema v5 and preserves transaction/provenance invariants.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
import json
import sqlite3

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
from storage.sqlite_store import SQLiteStore


_HYDRATION_STATUSES = frozenset({
    "complete",
    "incomplete",
    "unknown",
    "failed",
    "unsupported",
    "missing_reference",
})


class ActionPersistenceError(RuntimeError):
    """Raised when persisted Action-domain data cannot be mapped safely."""


class ActionNotFoundError(ActionPersistenceError):
    """Raised when an explicit projection update targets no Action."""


@dataclass(frozen=True)
class HydrationStatusRecord:
    """Current provider-neutral hydration state for one Conversation."""

    conversation_id: str
    status: str
    completeness: HydrationCompletenessInput


def _serialize_datetime(value: datetime, field_name: str) -> str:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ActionPersistenceError(f"{field_name} must be timezone-aware.")
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _deserialize_datetime(value: str, field_name: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ActionPersistenceError(f"Persisted {field_name} must be non-empty text.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ActionPersistenceError(f"Persisted {field_name} is not a valid datetime.") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ActionPersistenceError(f"Persisted {field_name} must be timezone-aware.")
    return parsed


def _serialize_due(value, field_name: str) -> tuple[str | None, str | None]:
    if value is None:
        return None, None
    if isinstance(value, datetime):
        return _serialize_datetime(value, field_name), "datetime"
    if isinstance(value, date):
        return value.isoformat(), "date"
    raise ActionPersistenceError(
        f"{field_name} must be a date, timezone-aware datetime, or None."
    )


def _deserialize_due(value, precision: str | None, field_name: str):
    if value is None and precision is None:
        return None
    if value is None or precision is None:
        raise ActionPersistenceError(
            f"Persisted {field_name} has incomplete deadline precision metadata."
        )
    if precision == "date":
        try:
            return date.fromisoformat(value)
        except (TypeError, ValueError) as exc:
            raise ActionPersistenceError(f"Persisted {field_name} is not a valid date.") from exc
    if precision == "datetime":
        return _deserialize_datetime(value, field_name)
    raise ActionPersistenceError(f"Persisted {field_name} has unknown precision {precision!r}.")


def _encode_evidence(evidence: tuple[EvidenceReference, ...]) -> str:
    values = []
    for item in evidence:
        if not isinstance(item, EvidenceReference):
            raise ActionPersistenceError("Supporting evidence contains an invalid reference.")
        values.append({
            "reference_id": item.reference_id,
            "kind": item.kind.value,
            "conversation_id": item.conversation_id,
        })
    return json.dumps(values, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _decode_json(value: str, field_name: str):
    if not isinstance(value, str):
        raise ActionPersistenceError(f"Persisted {field_name} must be JSON text.")
    try:
        return json.loads(value)
    except json.JSONDecodeError as exc:
        raise ActionPersistenceError(f"Persisted {field_name} contains malformed JSON.") from exc


def _decode_evidence(value: str, field_name: str) -> tuple[EvidenceReference, ...]:
    raw = _decode_json(value, field_name)
    if not isinstance(raw, list):
        raise ActionPersistenceError(f"Persisted {field_name} must be a JSON array.")
    decoded = []
    for item in raw:
        if not isinstance(item, dict):
            raise ActionPersistenceError(f"Persisted {field_name} contains a non-object reference.")
        required = {"reference_id", "kind", "conversation_id"}
        if set(item) != required:
            raise ActionPersistenceError(f"Persisted {field_name} contains an invalid reference shape.")
        try:
            decoded.append(
                EvidenceReference(
                    reference_id=item["reference_id"],
                    kind=EvidenceReferenceKind(item["kind"]),
                    conversation_id=item["conversation_id"],
                )
            )
        except (TypeError, ValueError) as exc:
            raise ActionPersistenceError(f"Persisted {field_name} contains an invalid reference.") from exc
    return tuple(decoded)


def _encode_metadata(metadata: dict[str, str]) -> str:
    return json.dumps(dict(metadata), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _decode_metadata(value: str, field_name: str) -> dict[str, str]:
    raw = _decode_json(value, field_name)
    if not isinstance(raw, dict) or not all(
        isinstance(key, str) and isinstance(item, str) for key, item in raw.items()
    ):
        raise ActionPersistenceError(f"Persisted {field_name} must be a string mapping.")
    return dict(raw)


def _connection_for(store: SQLiteStore) -> sqlite3.Connection:
    connection = getattr(store, "connection", None)
    if connection is None:
        raise RuntimeError("SQLiteStore must be initialized before using ActionRepository.")
    return connection


class ActionRepository:
    """Provider-neutral Action persistence backed by an initialized SQLiteStore."""

    def __init__(self, store: SQLiteStore):
        self.store = store
        self.connection = _connection_for(store)

    def _insert_action(self, action: Action) -> None:
        due_at, due_precision = _serialize_due(action.due_at, "Action due_at")
        self.connection.execute(
            """
            INSERT INTO actions(
                action_id, conversation_id, lifecycle_state, goal,
                resolution_description, due_at, due_at_precision,
                created_at, updated_at, supporting_evidence_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                action.action_id,
                action.conversation_id,
                action.lifecycle_state.value,
                action.goal,
                action.resolution_description,
                due_at,
                due_precision,
                _serialize_datetime(action.created_at, "Action created_at"),
                _serialize_datetime(action.updated_at, "Action updated_at"),
                _encode_evidence(action.supporting_evidence),
            ),
        )

    def create_action(self, action: Action) -> None:
        try:
            self._insert_action(action)
            self.connection.commit()
        except sqlite3.IntegrityError as exc:
            self.connection.rollback()
            raise ActionPersistenceError("Unable to create Action due to a persistence constraint.") from exc

    def _row_to_action(self, row) -> Action:
        try:
            return Action(
                action_id=row["action_id"],
                conversation_id=row["conversation_id"],
                lifecycle_state=ActionLifecycleState(row["lifecycle_state"]),
                goal=row["goal"],
                resolution_description=row["resolution_description"],
                due_at=_deserialize_due(row["due_at"], row["due_at_precision"], "Action due_at"),
                created_at=_deserialize_datetime(row["created_at"], "Action created_at"),
                updated_at=_deserialize_datetime(row["updated_at"], "Action updated_at"),
                supporting_evidence=_decode_evidence(
                    row["supporting_evidence_json"], "Action supporting_evidence_json"
                ),
            )
        except ActionPersistenceError:
            raise
        except (TypeError, ValueError) as exc:
            raise ActionPersistenceError("Persisted Action contains invalid domain data.") from exc

    def get_action(self, action_id: str) -> Action | None:
        row = self.connection.execute(
            "SELECT * FROM actions WHERE action_id = ?", (str(action_id),)
        ).fetchone()
        return None if row is None else self._row_to_action(row)

    def list_actions_for_conversation(self, conversation_id: str) -> list[Action]:
        rows = self.connection.execute(
            "SELECT * FROM actions WHERE conversation_id = ? ORDER BY created_at, action_id",
            (str(conversation_id),),
        ).fetchall()
        return [self._row_to_action(row) for row in rows]

    def list_active_actions_for_conversation(self, conversation_id: str) -> list[Action]:
        rows = self.connection.execute(
            """
            SELECT * FROM actions
            WHERE conversation_id = ?
              AND lifecycle_state IN ('needs_user_action', 'waiting_for_other_party')
            ORDER BY created_at, action_id
            """,
            (str(conversation_id),),
        ).fetchall()
        return [self._row_to_action(row) for row in rows]

    def list_active_actions(self) -> list[Action]:
        """Return all active Actions for provider-neutral projections."""
        rows = self.connection.execute(
            """
            SELECT * FROM actions
            WHERE lifecycle_state IN ('needs_user_action', 'waiting_for_other_party')
            ORDER BY created_at, action_id
            """
        ).fetchall()
        return [self._row_to_action(row) for row in rows]

    def list_all_actions(self) -> list[Action]:
        """Return every persisted Action (active and terminal) for projections."""
        rows = self.connection.execute(
            """
            SELECT * FROM actions
            ORDER BY created_at, action_id
            """
        ).fetchall()
        return [self._row_to_action(row) for row in rows]

    def list_actions(
        self,
        *,
        state: ActionLifecycleState | None = None,
        due_before: date | datetime | None = None,
        due_after: date | datetime | None = None,
        limit: int | None = None,
    ) -> list[Action]:
        """Read Actions with explicit lifecycle/deadline filters.

        This is a read-only query seam for application services.  Callers are
        responsible for validating user-facing limits and lifecycle values.
        """
        clauses = []
        parameters: list[object] = []
        if state is not None:
            clauses.append("lifecycle_state = ?")
            parameters.append(state.value if isinstance(state, ActionLifecycleState) else str(state))
        if due_before is not None:
            value, _precision = _serialize_due(due_before, "Action due_before")
            clauses.append("due_at IS NOT NULL AND due_at <= ?")
            parameters.append(value)
        if due_after is not None:
            value, _precision = _serialize_due(due_after, "Action due_after")
            clauses.append("due_at IS NOT NULL AND due_at >= ?")
            parameters.append(value)

        statement = "SELECT * FROM actions"
        if clauses:
            statement += " WHERE " + " AND ".join(clauses)
        statement += " ORDER BY (due_at IS NULL), due_at ASC, created_at ASC, action_id ASC"
        if limit is not None:
            statement += " LIMIT ?"
            parameters.append(limit)
        rows = self.connection.execute(statement, parameters).fetchall()
        return [self._row_to_action(row) for row in rows]

    def update_action(self, action: Action) -> None:
        try:
            due_at, due_precision = _serialize_due(action.due_at, "Action due_at")
            cursor = self.connection.execute(
                """
                UPDATE actions SET
                    conversation_id = ?, lifecycle_state = ?, goal = ?,
                    resolution_description = ?, due_at = ?, due_at_precision = ?,
                    created_at = ?, updated_at = ?, supporting_evidence_json = ?
                WHERE action_id = ?
                """,
                (
                    action.conversation_id,
                    action.lifecycle_state.value,
                    action.goal,
                    action.resolution_description,
                    due_at,
                    due_precision,
                    _serialize_datetime(action.created_at, "Action created_at"),
                    _serialize_datetime(action.updated_at, "Action updated_at"),
                    _encode_evidence(action.supporting_evidence),
                    action.action_id,
                ),
            )
            if cursor.rowcount != 1:
                self.connection.rollback()
                raise ActionNotFoundError(f"Action {action.action_id!r} does not exist.")
            self.connection.commit()
        except sqlite3.IntegrityError as exc:
            self.connection.rollback()
            raise ActionPersistenceError("Unable to update Action due to a persistence constraint.") from exc

    def _insert_event(self, event: ActionEvent) -> None:
        due_operation = event.due_date_update.operation.value if event.due_date_update else None
        due_at, due_precision = _serialize_due(
            event.due_date_update.due_at if event.due_date_update else None,
            "ActionEvent due_date_update.due_at",
        )
        self.connection.execute(
            """
            INSERT INTO action_events(
                event_id, action_id, conversation_id, event_type, occurred_at,
                origin, provenance_reason, provenance_reason_code,
                provenance_metadata_json, previous_state, resulting_state,
                supporting_evidence_json, due_date_operation, due_at, due_at_precision
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event.event_id,
                event.action_id,
                event.conversation_id,
                event.event_type.value,
                _serialize_datetime(event.occurred_at, "ActionEvent occurred_at"),
                event.origin.value,
                event.provenance.reason,
                event.provenance.reason_code,
                _encode_metadata(event.provenance.metadata),
                event.previous_state.value if event.previous_state else None,
                event.resulting_state.value if event.resulting_state else None,
                _encode_evidence(event.supporting_evidence),
                due_operation,
                due_at,
                due_precision,
            ),
        )

    def append_action_event(self, event: ActionEvent) -> None:
        try:
            self._insert_event(event)
            self.connection.commit()
        except sqlite3.IntegrityError as exc:
            self.connection.rollback()
            raise ActionPersistenceError(
                "Unable to append ActionEvent; event identity or relationship already conflicts."
            ) from exc

    def _row_to_event(self, row) -> ActionEvent:
        try:
            due_operation = row["due_date_operation"]
            if due_operation is None:
                due_update = None
            elif due_operation == DueDateOperation.CLEAR.value:
                due_update = DueDateUpdate(DueDateOperation.CLEAR)
            elif due_operation == DueDateOperation.SET.value:
                due_update = DueDateUpdate(
                    DueDateOperation.SET,
                    _deserialize_due(row["due_at"], row["due_at_precision"], "ActionEvent due_at"),
                )
            else:
                raise ActionPersistenceError("Persisted ActionEvent has an invalid due-date operation.")
            previous = row["previous_state"]
            resulting = row["resulting_state"]
            return ActionEvent(
                event_id=row["event_id"],
                action_id=row["action_id"],
                conversation_id=row["conversation_id"],
                event_type=ActionEventType(row["event_type"]),
                occurred_at=_deserialize_datetime(row["occurred_at"], "ActionEvent occurred_at"),
                origin=ActionOrigin(row["origin"]),
                provenance=ActionProvenance(
                    reason=row["provenance_reason"],
                    reason_code=row["provenance_reason_code"],
                    metadata=_decode_metadata(
                        row["provenance_metadata_json"], "ActionEvent provenance_metadata_json"
                    ),
                ),
                previous_state=ActionLifecycleState(previous) if previous is not None else None,
                resulting_state=ActionLifecycleState(resulting) if resulting is not None else None,
                supporting_evidence=_decode_evidence(
                    row["supporting_evidence_json"], "ActionEvent supporting_evidence_json"
                ),
                due_date_update=due_update,
            )
        except ActionPersistenceError:
            raise
        except (TypeError, ValueError) as exc:
            raise ActionPersistenceError("Persisted ActionEvent contains invalid domain data.") from exc

    def list_action_events(self, action_id: str, *, limit: int | None = None) -> list[ActionEvent]:
        statement = (
            "SELECT * FROM action_events "
            "WHERE action_id = ? "
            "ORDER BY occurred_at, event_id"
        )
        parameters: list[object] = [str(action_id)]
        if limit is not None:
            statement += " LIMIT ?"
            parameters.append(limit)
        rows = self.connection.execute(statement, parameters).fetchall()
        return [self._row_to_event(row) for row in rows]

    def create_action_with_event(self, action: Action, event: ActionEvent) -> None:
        self._assert_event_matches_action(action, event)
        try:
            self.connection.execute("BEGIN")
            self._insert_action(action)
            self._insert_event(event)
            self.connection.commit()
        except sqlite3.IntegrityError as exc:
            self.connection.rollback()
            raise ActionPersistenceError(
                "Unable to create Action and ActionEvent due to a persistence constraint."
            ) from exc
        except Exception:
            self.connection.rollback()
            raise

    def update_action_with_event(self, action: Action, event: ActionEvent) -> None:
        self._assert_event_matches_action(action, event)
        try:
            self.connection.execute("BEGIN")
            due_at, due_precision = _serialize_due(action.due_at, "Action due_at")
            cursor = self.connection.execute(
                """
                UPDATE actions SET
                    conversation_id = ?, lifecycle_state = ?, goal = ?,
                    resolution_description = ?, due_at = ?, due_at_precision = ?,
                    created_at = ?, updated_at = ?, supporting_evidence_json = ?
                WHERE action_id = ?
                """,
                (
                    action.conversation_id,
                    action.lifecycle_state.value,
                    action.goal,
                    action.resolution_description,
                    due_at,
                    due_precision,
                    _serialize_datetime(action.created_at, "Action created_at"),
                    _serialize_datetime(action.updated_at, "Action updated_at"),
                    _encode_evidence(action.supporting_evidence),
                    action.action_id,
                ),
            )
            if cursor.rowcount != 1:
                raise ActionNotFoundError(f"Action {action.action_id!r} does not exist.")
            self._insert_event(event)
            self.connection.commit()
        except sqlite3.IntegrityError as exc:
            self.connection.rollback()
            raise ActionPersistenceError(
                "Unable to update Action and append ActionEvent due to a persistence constraint."
            ) from exc
        except Exception:
            self.connection.rollback()
            raise

    @staticmethod
    def _assert_event_matches_action(action: Action, event: ActionEvent) -> None:
        if event.action_id != action.action_id or event.conversation_id != action.conversation_id:
            raise ActionPersistenceError(
                "ActionEvent must reference the Action projection's action and conversation IDs."
            )

    def upsert_hydration_status(
        self,
        conversation_id: str,
        completeness: HydrationCompletenessInput,
        status: str | None = None,
    ) -> None:
        if not isinstance(completeness, HydrationCompletenessInput):
            raise ActionPersistenceError("Hydration completeness must be HydrationCompletenessInput.")
        if completeness.observed_at is None:
            raise ActionPersistenceError("Hydration completeness observed_at is required for persistence.")
        if status is None:
            status = (
                "complete" if completeness.complete is True
                else "incomplete" if completeness.complete is False
                else "unknown"
            )
        if status not in _HYDRATION_STATUSES:
            raise ActionPersistenceError(f"Unknown hydration status {status!r}.")
        self.connection.execute(
            """
            INSERT INTO conversation_hydration_status(
                conversation_id, observed_at, status, complete,
                chronology_complete, skipped_evidence_count
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(conversation_id) DO UPDATE SET
                observed_at = excluded.observed_at,
                status = excluded.status,
                complete = excluded.complete,
                chronology_complete = excluded.chronology_complete,
                skipped_evidence_count = excluded.skipped_evidence_count
            """,
            (
                str(conversation_id),
                _serialize_datetime(completeness.observed_at, "Hydration observed_at"),
                status,
                None if completeness.complete is None else int(completeness.complete),
                None if completeness.chronology_complete is None else int(completeness.chronology_complete),
                completeness.skipped_evidence_count,
            ),
        )
        self.connection.commit()

    def get_hydration_status(self, conversation_id: str) -> HydrationStatusRecord | None:
        row = self.connection.execute(
            "SELECT * FROM conversation_hydration_status WHERE conversation_id = ?",
            (str(conversation_id),),
        ).fetchone()
        if row is None:
            return None
        try:
            completeness = HydrationCompletenessInput(
                complete=None if row["complete"] is None else bool(row["complete"]),
                chronology_complete=(
                    None if row["chronology_complete"] is None
                    else bool(row["chronology_complete"])
                ),
                skipped_evidence_count=row["skipped_evidence_count"],
                observed_at=_deserialize_datetime(row["observed_at"], "Hydration observed_at"),
            )
        except (TypeError, ValueError) as exc:
            raise ActionPersistenceError("Persisted hydration status is invalid.") from exc
        status = row["status"]
        if status not in _HYDRATION_STATUSES:
            raise ActionPersistenceError(f"Persisted hydration status {status!r} is invalid.")
        return HydrationStatusRecord(str(row["conversation_id"]), status, completeness)


__all__ = [
    "ActionNotFoundError",
    "ActionPersistenceError",
    "ActionRepository",
    "HydrationStatusRecord",
]
