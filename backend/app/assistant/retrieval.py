"""Bounded, read-only retrieval primitives for future Assistant runtimes.

This module is deliberately independent of natural-language routing.  A future
Assistant runtime, including typed LangGraph tools, can call these operations
without receiving a SQLite handle, raw SQL access, or provider-specific payloads.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from enum import Enum

from models.action import (
    Action,
    ActionEvent,
    ActionLifecycleState,
)
from models.normalized_email import MessageDirection, NormalizedEmail
from storage.action_repository import ActionRepository
from storage.sqlite_store import SQLiteStore


MAX_ACTION_RESULTS = 50
MAX_HISTORY_EVENTS = 100
MAX_SEARCH_RESULTS = 50
MAX_TIMELINE_MESSAGES = 100
MAX_CONTEXT_EXCERPT_CHARS = 300
MAX_QUERY_CHARS = 200


class AssistantRetrievalError(RuntimeError):
    """Base class for stable, read-only Assistant retrieval failures."""


class UnknownActionError(AssistantRetrievalError):
    """An explicit Action identifier does not exist."""


class UnknownConversationError(AssistantRetrievalError):
    """An explicit Conversation identifier does not exist."""


class InvalidLifecycleStateError(AssistantRetrievalError):
    """A lifecycle filter is not part of the closed Action vocabulary."""


class InvalidDateRangeError(AssistantRetrievalError):
    """A due-date bound is malformed or the range is inverted."""


class InvalidQueryError(AssistantRetrievalError):
    """A lexical query is malformed or exceeds the bounded context size."""


class InvalidRetrievalLimitError(AssistantRetrievalError):
    """A requested result limit is outside the supported bounded range."""


class ProvenanceSourceType(str, Enum):
    ACTION = "action"
    ACTION_EVENT = "action_event"
    EMAIL = "email"


@dataclass(frozen=True)
class ProvenanceReference:
    """Provider-neutral pointer kept separate from presentation text."""

    source_type: ProvenanceSourceType
    source_id: str
    timestamp: datetime
    action_id: str | None = None
    conversation_id: str | None = None
    action_event_id: str | None = None


@dataclass(frozen=True)
class RetrievedAction:
    """A durable Action plus a source pointer for Assistant tools."""

    action: Action
    provenance: tuple[ProvenanceReference, ...]


@dataclass(frozen=True)
class RetrievedActionHistory:
    """Bounded ordered ActionEvents plus their source pointers."""

    action: RetrievedAction
    events: tuple[ActionEvent, ...]
    provenance: tuple[ProvenanceReference, ...]


@dataclass(frozen=True)
class RetrievedMessage:
    """Provider-neutral bounded message context."""

    message_id: str
    conversation_id: str | None
    timestamp: datetime
    direction: MessageDirection
    sender_name: str
    sender_email: str
    recipients: tuple[str, ...]
    subject: str
    excerpt: str
    provenance: ProvenanceReference


@dataclass(frozen=True)
class EvidenceSearchHit(RetrievedMessage):
    """One lexical evidence match with the fields that matched."""

    matched_fields: tuple[str, ...]


@dataclass(frozen=True)
class EvidenceSearchResult:
    query: str
    hits: tuple[EvidenceSearchHit, ...]
    provenance: tuple[ProvenanceReference, ...]


@dataclass(frozen=True)
class ConversationTimelineResult:
    conversation_id: str
    messages: tuple[RetrievedMessage, ...]
    provenance: tuple[ProvenanceReference, ...]


def _normalize_state(value: ActionLifecycleState | str | None) -> ActionLifecycleState | None:
    if value is None:
        return None
    try:
        return value if isinstance(value, ActionLifecycleState) else ActionLifecycleState(str(value))
    except (TypeError, ValueError) as exc:
        raise InvalidLifecycleStateError(f"Unknown Action lifecycle state: {value!r}.") from exc


def _validate_limit(value: int | None, default: int, maximum: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0 or value > maximum:
        raise InvalidRetrievalLimitError(
            f"Retrieval limit must be a positive integer no greater than {maximum}."
        )
    return value


def _validate_bound(value: date | datetime | None, name: str) -> date | datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise InvalidDateRangeError(f"{name} must be timezone-aware.")
        return value.astimezone(timezone.utc)
    if isinstance(value, date):
        return value
    raise InvalidDateRangeError(f"{name} must be an ISO date or timezone-aware datetime.")


def _bound_key(value: date | datetime) -> datetime:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc)
    return datetime.combine(value, datetime.min.time(), tzinfo=timezone.utc)


def _validate_date_range(
    due_before: date | datetime | None,
    due_after: date | datetime | None,
) -> tuple[date | datetime | None, date | datetime | None]:
    before = _validate_bound(due_before, "due_before")
    after = _validate_bound(due_after, "due_after")
    if before is not None and after is not None and _bound_key(before) < _bound_key(after):
        raise InvalidDateRangeError("due_before must be on or after due_after.")
    return before, after


def _validate_query(query: str) -> str:
    if not isinstance(query, str):
        raise InvalidQueryError("Evidence query must be text.")
    value = query.strip()
    if len(value) > MAX_QUERY_CHARS:
        raise InvalidQueryError(
            f"Evidence query must be no longer than {MAX_QUERY_CHARS} characters."
        )
    return value


def _action_provenance(action: Action) -> tuple[ProvenanceReference, ...]:
    return (
        ProvenanceReference(
            ProvenanceSourceType.ACTION,
            action.action_id,
            action.updated_at,
            action_id=action.action_id,
            conversation_id=action.conversation_id,
        ),
    )


def _message_result(message: NormalizedEmail, conversation_id: str | None) -> RetrievedMessage:
    reference = ProvenanceReference(
        ProvenanceSourceType.EMAIL,
        message.id,
        message.received_at,
        conversation_id=conversation_id,
    )
    return RetrievedMessage(
        message_id=message.id,
        conversation_id=conversation_id,
        timestamp=message.received_at,
        direction=message.direction,
        sender_name=message.from_name,
        sender_email=message.from_email,
        recipients=tuple(message.to),
        subject=message.subject,
        excerpt=message.body[:MAX_CONTEXT_EXCERPT_CHARS],
        provenance=reference,
    )


def _message_fields(message: NormalizedEmail) -> dict[str, str]:
    return {
        "subject": message.subject,
        "body": message.body,
        "sender": " ".join(item for item in (message.from_name, message.from_email) if item),
        "recipients": " ".join(message.to),
        "direction": message.direction.value,
    }


class AssistantRetrievalService:
    """Read-only, bounded application service for future typed Assistant tools."""

    def __init__(self, db_path: str):
        self.db_path = db_path

    def list_actions(
        self,
        state: ActionLifecycleState | str | None = None,
        due_before: date | datetime | None = None,
        due_after: date | datetime | None = None,
        limit: int | None = None,
    ) -> tuple[RetrievedAction, ...]:
        """List durable Actions with optional state/deadline filters."""
        normalized_state = _normalize_state(state)
        before, after = _validate_date_range(due_before, due_after)
        bounded_limit = _validate_limit(limit, MAX_ACTION_RESULTS, MAX_ACTION_RESULTS)
        try:
            with SQLiteStore(self.db_path) as store:
                actions = ActionRepository(store).list_actions(
                    state=normalized_state,
                    due_before=before,
                    due_after=after,
                    limit=bounded_limit,
                )
        except AssistantRetrievalError:
            raise
        except Exception as exc:
            raise AssistantRetrievalError("Unable to retrieve Actions.") from exc
        return tuple(RetrievedAction(action, _action_provenance(action)) for action in actions)

    def get_action(self, action_id: str) -> RetrievedAction:
        """Return one durable Action or a stable unknown-Action error."""
        if not isinstance(action_id, str) or not action_id.strip():
            raise UnknownActionError("Action was not found.")
        try:
            with SQLiteStore(self.db_path) as store:
                action = ActionRepository(store).get_action(action_id.strip())
        except Exception as exc:
            raise AssistantRetrievalError("Unable to retrieve the Action.") from exc
        if action is None:
            raise UnknownActionError(f"Action {action_id!r} was not found.")
        return RetrievedAction(action, _action_provenance(action))

    def get_action_history(self, action_id: str) -> RetrievedActionHistory:
        """Return ordered, bounded ActionEvents for one durable Action."""
        action = self.get_action(action_id)
        bounded_limit = MAX_HISTORY_EVENTS
        try:
            with SQLiteStore(self.db_path) as store:
                events = tuple(
                    ActionRepository(store).list_action_events(
                        action.action.action_id,
                        limit=bounded_limit,
                    )
                )
        except AssistantRetrievalError:
            raise
        except Exception as exc:
            raise AssistantRetrievalError("Unable to retrieve Action history.") from exc
        provenance = tuple(
            ProvenanceReference(
                ProvenanceSourceType.ACTION_EVENT,
                event.event_id,
                event.occurred_at,
                action_id=event.action_id,
                conversation_id=event.conversation_id,
                action_event_id=event.event_id,
            )
            for event in events
        )
        return RetrievedActionHistory(action, events, provenance)

    def get_conversation_timeline(
        self,
        conversation_id: str,
        limit: int | None = None,
    ) -> ConversationTimelineResult:
        """Return bounded chronological normalized messages for a Conversation."""
        if not isinstance(conversation_id, str) or not conversation_id.strip():
            raise UnknownConversationError("Conversation was not found.")
        bounded_limit = _validate_limit(limit, MAX_TIMELINE_MESSAGES, MAX_TIMELINE_MESSAGES)
        conversation_id = conversation_id.strip()
        try:
            with SQLiteStore(self.db_path) as store:
                messages = store.list_conversation_messages(
                    conversation_id,
                    limit=bounded_limit,
                )
        except Exception as exc:
            raise AssistantRetrievalError("Unable to retrieve the Conversation timeline.") from exc
        if messages is None:
            raise UnknownConversationError(f"Conversation {conversation_id!r} was not found.")
        retrieved = tuple(_message_result(message, conversation_id) for message in messages)
        return ConversationTimelineResult(
            conversation_id,
            retrieved,
            tuple(message.provenance for message in retrieved),
        )

    def search_evidence(
        self,
        query: str,
        limit: int | None = None,
    ) -> EvidenceSearchResult:
        """Search persisted normalized message fields with bounded lexical matching."""
        normalized_query = _validate_query(query)
        bounded_limit = _validate_limit(limit, MAX_SEARCH_RESULTS, MAX_SEARCH_RESULTS)
        if not normalized_query:
            return EvidenceSearchResult("", (), ())
        try:
            with SQLiteStore(self.db_path) as store:
                rows = store.search_emails(normalized_query, limit=bounded_limit)
        except Exception as exc:
            raise AssistantRetrievalError("Unable to search communication evidence.") from exc

        needle = normalized_query.casefold()
        hits = []
        for message, conversation_id in rows:
            base = _message_result(message, conversation_id)
            matched_fields = tuple(
                name for name, value in _message_fields(message).items()
                if needle in value.casefold()
            )
            hits.append(EvidenceSearchHit(**base.__dict__, matched_fields=matched_fields))
        return EvidenceSearchResult(
            normalized_query,
            tuple(hits),
            tuple(hit.provenance for hit in hits),
        )


__all__ = [
    "AssistantRetrievalError",
    "AssistantRetrievalService",
    "ConversationTimelineResult",
    "EvidenceSearchHit",
    "EvidenceSearchResult",
    "InvalidDateRangeError",
    "InvalidLifecycleStateError",
    "InvalidQueryError",
    "InvalidRetrievalLimitError",
    "MAX_ACTION_RESULTS",
    "MAX_CONTEXT_EXCERPT_CHARS",
    "MAX_HISTORY_EVENTS",
    "MAX_SEARCH_RESULTS",
    "MAX_TIMELINE_MESSAGES",
    "ProvenanceReference",
    "ProvenanceSourceType",
    "RetrievedAction",
    "RetrievedActionHistory",
    "RetrievedMessage",
    "UnknownActionError",
    "UnknownConversationError",
]
