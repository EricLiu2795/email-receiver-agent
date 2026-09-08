"""LangChain tool wrappers for the read-only Assistant retrieval contract.

The wrappers deliberately depend on :class:`AssistantRetrievalService`, not on
SQLite or provider objects. They return bounded JSON strings so provenance and
structured fields survive the LangGraph ToolMessage boundary unchanged.
"""

from __future__ import annotations

from datetime import date, datetime
import json
from pathlib import Path
from typing import Any

from langchain_core.tools import BaseTool, tool

from assistant.retrieval import (
    AssistantRetrievalError,
    AssistantRetrievalService,
    InvalidDateRangeError,
    InvalidLifecycleStateError,
    InvalidQueryError,
    InvalidRetrievalLimitError,
    ProvenanceReference,
    RetrievedAction,
    RetrievedActionHistory,
    RetrievedMessage,
    EvidenceSearchResult,
    ConversationTimelineResult,
    UnknownActionError,
    UnknownConversationError,
)
from models.action import ActionEvent, EvidenceReference


def _iso(value: date | datetime | None) -> str | None:
    if value is None:
        return None
    return value.isoformat().replace("+00:00", "Z") if isinstance(value, datetime) else value.isoformat()


def _provenance(reference: ProvenanceReference) -> dict[str, Any]:
    return {
        "source_type": reference.source_type.value,
        "source_id": reference.source_id,
        "timestamp": _iso(reference.timestamp),
        "action_id": reference.action_id,
        "conversation_id": reference.conversation_id,
        "action_event_id": reference.action_event_id,
    }


def _evidence_reference(reference: EvidenceReference) -> dict[str, Any]:
    return {
        "reference_id": reference.reference_id,
        "kind": reference.kind.value,
        "conversation_id": reference.conversation_id,
    }


def _action(result: RetrievedAction) -> dict[str, Any]:
    action = result.action
    return {
        "action_id": action.action_id,
        "conversation_id": action.conversation_id,
        "state": action.lifecycle_state.value,
        "goal": action.goal,
        "resolution_description": action.resolution_description,
        "due_at": _iso(action.due_at),
        "created_at": _iso(action.created_at),
        "updated_at": _iso(action.updated_at),
        "supporting_evidence": [_evidence_reference(item) for item in action.supporting_evidence],
        "provenance": [_provenance(item) for item in result.provenance],
    }


def _event(event: ActionEvent, reference: ProvenanceReference) -> dict[str, Any]:
    return {
        "event_id": event.event_id,
        "action_id": event.action_id,
        "conversation_id": event.conversation_id,
        "event_type": event.event_type.value,
        "timestamp": _iso(event.occurred_at),
        "actor": event.origin.value,
        "previous_state": event.previous_state.value if event.previous_state else None,
        "resulting_state": event.resulting_state.value if event.resulting_state else None,
        "reason": event.provenance.reason,
        "reason_code": event.provenance.reason_code,
        "supporting_evidence": [_evidence_reference(item) for item in event.supporting_evidence],
        "provenance": _provenance(reference),
    }


def _message(message: RetrievedMessage) -> dict[str, Any]:
    payload = {
        "message_id": message.message_id,
        "conversation_id": message.conversation_id,
        "timestamp": _iso(message.timestamp),
        "direction": message.direction.value,
        "sender_name": message.sender_name,
        "sender_email": message.sender_email,
        "recipients": list(message.recipients),
        "subject": message.subject,
        "excerpt": message.excerpt,
        "provenance": _provenance(message.provenance),
    }
    if hasattr(message, "matched_fields"):
        payload["matched_fields"] = list(message.matched_fields)
    return payload


def _encode(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


def _error_code(error: AssistantRetrievalError) -> str:
    return {
        UnknownActionError: "unknown_action",
        UnknownConversationError: "unknown_conversation",
        InvalidLifecycleStateError: "invalid_lifecycle_state",
        InvalidDateRangeError: "invalid_date_range",
        InvalidQueryError: "invalid_query",
        InvalidRetrievalLimitError: "invalid_limit",
    }.get(type(error), "retrieval_error")


def _safe_call(operation: str, callback) -> str:
    try:
        return _encode({"ok": True, "operation": operation, "result": callback()})
    except AssistantRetrievalError as error:
        return _encode(
            {
                "ok": False,
                "operation": operation,
                "error": {"code": _error_code(error), "message": str(error)},
            }
        )
    except Exception:
        return _encode(
            {
                "ok": False,
                "operation": operation,
                "error": {"code": "retrieval_error", "message": "Unable to retrieve Assistant context."},
            }
        )


class AssistantReadOnlyToolset:
    """Build the five bounded read-only tools over one retrieval service."""

    def __init__(self, service: AssistantRetrievalService):
        self.service = service

    @classmethod
    def from_db_path(cls, db_path: str | Path) -> "AssistantReadOnlyToolset":
        return cls(AssistantRetrievalService(str(db_path)))

    def tools(self) -> list[BaseTool]:
        service = self.service

        @tool("list_actions")
        def list_actions(
            state: str | None = None,
            due_before: str | None = None,
            due_after: str | None = None,
            limit: int | None = None,
        ) -> str:
            """List bounded durable Actions by lifecycle state and due-date bounds."""
            return _safe_call(
                "list_actions",
                lambda: {
                    "actions": [
                        _action(item)
                        for item in service.list_actions(
                            state=state,
                            due_before=_parse_date_bound(due_before, "due_before"),
                            due_after=_parse_date_bound(due_after, "due_after"),
                            limit=limit,
                        )
                    ]
                },
            )

        @tool("get_action")
        def get_action(action_id: str) -> str:
            """Get one durable Action, including its current state and evidence references."""
            return _safe_call("get_action", lambda: {"action": _action(service.get_action(action_id))})

        @tool("get_action_history")
        def get_action_history(action_id: str) -> str:
            """Get bounded ordered ActionEvent history for one Action."""

            def retrieve() -> dict[str, Any]:
                result: RetrievedActionHistory = service.get_action_history(action_id)
                return {
                    "action": _action(result.action),
                    "events": [_event(event, reference) for event, reference in zip(result.events, result.provenance)],
                    "provenance": [_provenance(item) for item in result.provenance],
                }

            return _safe_call("get_action_history", retrieve)

        @tool("search_evidence")
        def search_evidence(query: str, limit: int | None = None) -> str:
            """Search bounded normalized communication evidence lexically."""

            def retrieve() -> dict[str, Any]:
                result: EvidenceSearchResult = service.search_evidence(query, limit=limit)
                return {
                    "query": result.query,
                    "hits": [_message(item) for item in result.hits],
                    "provenance": [_provenance(item) for item in result.provenance],
                }

            return _safe_call("search_evidence", retrieve)

        @tool("get_conversation_timeline")
        def get_conversation_timeline(conversation_id: str, limit: int | None = None) -> str:
            """Get a bounded chronological timeline of normalized messages."""

            def retrieve() -> dict[str, Any]:
                result: ConversationTimelineResult = service.get_conversation_timeline(
                    conversation_id,
                    limit=limit,
                )
                return {
                    "conversation_id": result.conversation_id,
                    "messages": [_message(item) for item in result.messages],
                    "provenance": [_provenance(item) for item in result.provenance],
                }

            return _safe_call("get_conversation_timeline", retrieve)

        return [
            list_actions,
            get_action,
            get_action_history,
            search_evidence,
            get_conversation_timeline,
        ]


def _parse_date_bound(value: str | None, name: str) -> date | datetime | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise InvalidDateRangeError(f"{name} must be an ISO date or datetime.")
    text = value.strip()
    try:
        if len(text) == 10:
            return date.fromisoformat(text)
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as error:
        raise InvalidDateRangeError(f"{name} must be an ISO date or datetime.") from error


__all__ = ["AssistantReadOnlyToolset"]
