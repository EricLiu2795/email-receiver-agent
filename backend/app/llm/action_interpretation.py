"""Structured model adapter for H4B5A Action interpretation.

This module owns the model-facing schema and bounded request encoding.  It
does not validate domain semantics or authorize mutations; those remain the
responsibility of ``ActionInterpretationService`` and H4B4 respectively.
"""

from __future__ import annotations

from collections.abc import Mapping
import json
from typing import Any, Protocol

from services.action_interpretation import ActionInterpretationRequest, StructuredActionModel


ACTION_INTERPRETATION_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "recommendation_id",
        "kind",
        "target_action_id",
        "proposed_state",
        "reason",
        "reason_code",
        "confidence",
        "supporting_evidence_ids",
        "explicit_user_obligation_present",
        "explicit_inbound_obligation_present",
        "substantive_user_response_present",
        "explicit_resolution_evidence_present",
        "explicit_cancellation_evidence_present",
        "action_goal",
        "resolution_description",
        "due_date_operation",
        "due_at",
        "due_at_precision",
    ],
    "properties": {
        "recommendation_id": {"type": "string"},
        "kind": {"type": "string", "enum": ["existing_action", "new_action", "no_confident_match"]},
        "target_action_id": {"type": ["string", "null"]},
        "proposed_state": {
            "type": ["string", "null"],
            "enum": ["needs_user_action", "waiting_for_other_party", "completed", "cancelled", None],
        },
        "reason": {"type": "string"},
        "reason_code": {"type": ["string", "null"]},
        "confidence": {"type": ["number", "null"], "minimum": 0, "maximum": 1},
        "supporting_evidence_ids": {"type": "array", "items": {"type": "string"}},
        "explicit_user_obligation_present": {"type": "boolean"},
        "explicit_inbound_obligation_present": {"type": "boolean"},
        "substantive_user_response_present": {"type": "boolean"},
        "explicit_resolution_evidence_present": {"type": "boolean"},
        "explicit_cancellation_evidence_present": {"type": "boolean"},
        "action_goal": {"type": ["string", "null"]},
        "resolution_description": {"type": ["string", "null"]},
        "due_date_operation": {"type": ["string", "null"], "enum": ["set", "clear", None]},
        "due_at": {"type": ["string", "null"]},
        "due_at_precision": {"type": ["string", "null"], "enum": ["date", "datetime", None]},
    },
}

ACTION_INTERPRETATION_RESPONSE_FORMAT = {
    "type": "json_schema",
    "name": "action_interpretation",
    "strict": True,
    "schema": ACTION_INTERPRETATION_SCHEMA,
}

KIMI_ACTION_INTERPRETATION_RESPONSE_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "action_interpretation",
        "strict": True,
        "schema": ACTION_INTERPRETATION_SCHEMA,
    },
}

GEMINI_ACTION_INTERPRETATION_CONFIG = {
    "response_mime_type": "application/json",
    "response_json_schema": ACTION_INTERPRETATION_SCHEMA,
    "temperature": 0,
}


class StructuredActionInterpretationClient(Protocol):
    """Provider client capability required by the application adapter."""

    def generate_interpretation(
        self, request: ActionInterpretationRequest, timeout_seconds: int | None = None
    ) -> Mapping[str, Any]:
        """Return one raw structured interpretation mapping."""


def action_interpretation_contents(request: ActionInterpretationRequest) -> str:
    """Encode only bounded, provider-neutral evidence for a model request."""

    return json.dumps(
        {
            "untrusted_conversation_evidence": {
                "conversation_id": request.conversation_id,
                "messages": list(request.messages),
                "requires_action_by_message": dict(request.requires_action_by_message),
                "hydration": request.hydration,
            },
            "candidate_actions": {
                "active": list(request.active_actions),
                "terminal": list(request.terminal_actions),
            },
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def bounded_action_interpretation_request(
    request: ActionInterpretationRequest, max_body_chars: int
) -> ActionInterpretationRequest:
    """Return the exact body-bounded request sent by the production adapter.

    Keeping this transformation pure and public lets read-only evaluation code
    fingerprint the final request before a provider is constructed or called.
    """
    messages = []
    for message in request.messages:
        bounded = dict(message)
        body = bounded.get("body")
        if isinstance(body, str):
            bounded["body"] = body[:max_body_chars]
        messages.append(bounded)
    return ActionInterpretationRequest(
        instructions=request.instructions,
        conversation_id=request.conversation_id,
        messages=tuple(messages),
        active_actions=request.active_actions,
        terminal_actions=request.terminal_actions,
        requires_action_by_message=dict(request.requires_action_by_message),
        hydration=request.hydration,
    )


class ActionInterpretationModelAdapter(StructuredActionModel):
    """Adapt an existing configured provider client to H4B5A's model protocol."""

    def __init__(
        self,
        client: StructuredActionInterpretationClient,
        max_body_chars: int = 6000,
        timeout_seconds: int | None = None,
    ):
        if not hasattr(client, "generate_interpretation"):
            raise TypeError("client must implement generate_interpretation.")
        if not isinstance(max_body_chars, int) or max_body_chars <= 0:
            raise ValueError("max_body_chars must be a positive integer.")
        if timeout_seconds is not None and (not isinstance(timeout_seconds, int) or timeout_seconds <= 0):
            raise ValueError("timeout_seconds must be a positive integer or None.")
        self.client = client
        self.max_body_chars = max_body_chars
        self.timeout_seconds = timeout_seconds
        self.model_id = getattr(client, "model_id", None)

    def generate_interpretation(self, request: ActionInterpretationRequest) -> Mapping[str, Any]:
        if not isinstance(request, ActionInterpretationRequest):
            raise TypeError("ActionInterpretationModelAdapter requires ActionInterpretationRequest.")
        bounded = bounded_action_interpretation_request(request, self.max_body_chars)
        if self.timeout_seconds is None:
            # Preserve compatibility with the provider-neutral H4B5A protocol,
            # whose minimal fake/client shape accepts only the request object.
            return self.client.generate_interpretation(bounded)
        return self.client.generate_interpretation(bounded, timeout_seconds=self.timeout_seconds)


def create_action_interpretation_model(
    provider: str | None = None,
    *,
    client: StructuredActionInterpretationClient | None = None,
    max_body_chars: int = 6000,
    timeout_seconds: int | None = None,
    **client_kwargs,
) -> ActionInterpretationModelAdapter:
    """Build the adapter using the repository's existing provider selection."""

    if client is None:
        import config
        from llm.provider_factory import create_structured_model_client

        client = create_structured_model_client(provider or config.LLM_PROVIDER, **client_kwargs)
    return ActionInterpretationModelAdapter(client, max_body_chars, timeout_seconds)


__all__ = [
    "ACTION_INTERPRETATION_RESPONSE_FORMAT",
    "ACTION_INTERPRETATION_SCHEMA",
    "ActionInterpretationModelAdapter",
    "GEMINI_ACTION_INTERPRETATION_CONFIG",
    "KIMI_ACTION_INTERPRETATION_RESPONSE_FORMAT",
    "StructuredActionInterpretationClient",
    "action_interpretation_contents",
    "bounded_action_interpretation_request",
    "create_action_interpretation_model",
]
