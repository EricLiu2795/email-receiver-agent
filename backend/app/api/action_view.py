"""Map backend Action / ActionEvent / Evidence facts into the frontend ActionView
contract (thin JSON API projection).

This module is the explicit adapter between the rich internal H4 model and the
simple external UI contract.  It never weakens the H4 boundary: the LLM is not
consulted, no state is mutated, and private message bodies are only exposed as
short bounded excerpts for the UI's progressive disclosure.  Recommended is a
deterministic near-deadline projection (there is no backend attention engine
yet); it is not a lifecycle state.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import date, datetime, timezone

from models.action import (
    Action,
    ActionEvent,
    ActionEventType,
    ActionLifecycleState,
    EvidenceReference,
)


# --------------------------------------------------------------------------- contract


RECOMMENDATION_DEADLINE_DAYS = 3


def _iso(value: date | datetime | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return value.isoformat()


def _lifecycle_rationale(state: ActionLifecycleState) -> str:
    """Deterministic, user-facing reason derived from the H4 lifecycle semantics."""
    return {
        ActionLifecycleState.NEEDS_USER_ACTION:
            "A necessary next step is owned by you; the resolution condition is not yet met.",
        ActionLifecycleState.WAITING_FOR_OTHER_PARTY:
            "Your necessary step is complete; progression depends on another party or external event.",
        ActionLifecycleState.COMPLETED:
            "The resolution condition has been satisfied.",
        ActionLifecycleState.CANCELLED:
            "The process was explicitly terminated or withdrawn.",
    }[state]


def _waiting_since(action: Action, events: tuple[ActionEvent, ...]) -> str | None:
    """ISO-8601 datetime since the Action entered the waiting lifecycle.

    Derived from the append-only event history: the latest transition into
    WAITING_FOR_OTHER_PARTY, or the creation time when the Action was created
    already waiting (a valid D3 outcome).  Never fabricated.
    """
    if action.lifecycle_state is not ActionLifecycleState.WAITING_FOR_OTHER_PARTY:
        return None
    transitions = [
        event for event in events
        if event.event_type is ActionEventType.STATE_TRANSITIONED
        and event.resulting_state is ActionLifecycleState.WAITING_FOR_OTHER_PARTY
    ]
    if transitions:
        return _iso(max(transitions, key=lambda event: event.occurred_at).occurred_at)
    created = [event for event in events if event.event_type is ActionEventType.CREATED]
    if created:
        return _iso(max(created, key=lambda event: event.occurred_at).occurred_at)
    return _iso(action.created_at)


def _due_at_precision(action: Action) -> str | None:
    """'date' or 'datetime', mirroring the persisted due_at_precision column."""
    if action.due_at is None:
        return None
    return "datetime" if isinstance(action.due_at, datetime) else "date"


def _lifecycle_history(events: tuple[ActionEvent, ...]) -> list[dict]:
    """Ordered history derived from the append-only ActionEvents already loaded.

    Bounded projection only: raw provenance metadata and message bodies are
    never exposed; evidence appears only as a count.
    """
    history = []
    for event in events:
        entry = {
            "eventType": event.event_type.value,
            "occurredAt": _iso(event.occurred_at),
            "origin": event.origin.value,
            "evidenceCount": len(event.supporting_evidence),
        }
        if event.previous_state is not None:
            entry["previousState"] = event.previous_state.value
        if event.resulting_state is not None:
            entry["resultingState"] = event.resulting_state.value
        if event.provenance.reason:
            entry["reason"] = event.provenance.reason
        if event.provenance.reason_code is not None:
            entry["reasonCode"] = event.provenance.reason_code
        if event.due_date_update is not None:
            entry["dueDateUpdate"] = {
                "operation": event.due_date_update.operation.value,
                "value": _iso(event.due_date_update.due_at),
            }
        history.append(entry)
    return history


def _is_near_deadline(action: Action, days: int = RECOMMENDATION_DEADLINE_DAYS) -> bool:
    if action.due_at is None:
        return False
    now = datetime.now(timezone.utc)
    if isinstance(action.due_at, datetime):
        due = action.due_at
        if due.tzinfo is None or due.utcoffset() is None:
            due = due.replace(tzinfo=timezone.utc)
        delta = (due - now).total_seconds()
    else:
        due_midnight = datetime.combine(action.due_at, datetime.min.time(), tzinfo=timezone.utc)
        delta = (due_midnight - now).total_seconds()
    return 0 <= delta <= days * 86400


# --------------------------------------------------------------------------- evidence


def _map_evidence(reference: EvidenceReference, meta: Mapping | None, fallback_ts: str | None) -> dict:
    """One compact EvidenceView entry; never includes a raw message body."""
    if meta is not None:
        direction = meta.get("direction") or "inbound"
        party = meta.get("sender_label") or "Unknown sender"
        subject = meta.get("subject") or "Message evidence"
        timestamp = meta.get("received_at") or fallback_ts
        excerpt = meta.get("excerpt") or ""
    else:
        direction = "inbound"
        party = "Unknown sender"
        subject = "Message evidence"
        timestamp = fallback_ts
        excerpt = ""
    return {
        "id": reference.reference_id,
        "direction": direction,
        "party": party,
        "subject": subject,
        "timestamp": timestamp,
        "excerpt": excerpt,
    }


# --------------------------------------------------------------------------- mapper


class ActionViewMapper:
    """Map one Action (+ events + optional message metadata) into the JSON view."""

    def __init__(self, message_lookup: Callable[[str], Mapping | None]):
        self._message_lookup = message_lookup

    def map(self, action: Action, events: tuple[ActionEvent, ...]) -> dict:
        fallback_ts = _iso(action.created_at)
        evidence = [
            _map_evidence(reference, self._message_lookup(reference.reference_id), fallback_ts)
            for reference in action.supporting_evidence
        ]
        status = action.lifecycle_state.value
        recommended = (
            action.lifecycle_state
            in (ActionLifecycleState.NEEDS_USER_ACTION, ActionLifecycleState.WAITING_FOR_OTHER_PARTY)
            and _is_near_deadline(action)
        )
        return {
            "id": action.action_id,
            "goal": action.goal,
            "resolutionCondition": action.resolution_description or "",
            "status": status,
            "deadline": _iso(action.due_at),
            "dueAtPrecision": _due_at_precision(action),
            "createdAt": _iso(action.created_at),
            "updatedAt": _iso(action.updated_at),
            "waitingSince": _waiting_since(action, events),
            "rationale": _lifecycle_rationale(action.lifecycle_state),
            "evidence": evidence,
            "recommended": recommended,
            "recommendationReason": "Approaching deadline" if recommended else None,
            "lifecycleHistory": _lifecycle_history(events),
        }
