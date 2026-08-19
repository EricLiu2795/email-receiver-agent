"""Strict provider-facing contracts for the staged H4-D3 Action semantics pipeline.

The three requests are deliberately different types.  In particular, process
discovery has no field capable of carrying existing Actions, while identity is
the only stage that receives same-Conversation Action candidates.  This module
encodes and body-bounds untrusted evidence; it does not validate model output,
authorize a mutation, or touch persistence.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import json
from typing import Any, Protocol


# Kept intentionally small so every supported provider receives the same
# finite output vocabulary.  These values mirror ActivationReasonCode in the
# authoritative D3 semantic contracts.
ACTIVATION_REASON_CODES = (
    "user_action_required",
    "material_user_risk",
    "user_process_initiation",
    "passive_notification",
    "informational_only",
    "unclear",
)

TERMINAL_STATUSES = ("active", "completed", "cancelled", "unclear")
NEXT_STEP_OWNERS = ("user", "other_party", "external_event", "none", "unclear")
REPLY_COMPLETENESS_VALUES = ("not_applicable", "complete", "partial", "irrelevant", "unclear")
IDENTITY_MATCH_KINDS = ("new_action", "existing_action", "ambiguous_match", "defer")

_ACTIVATION_FORBIDDEN_KEYS = frozenset({
    "processes", "discovered_processes", "actions", "existing_actions",
    "candidate_actions", "active_actions", "terminal_actions",
    "same_conversation_existing_actions",
})
_DISCOVERY_FORBIDDEN_KEYS = frozenset({
    "actions", "existing_actions", "candidate_actions", "active_actions",
    "terminal_actions", "same_conversation_existing_actions",
})

MAX_PROCESSES = 16
MAX_MATCHES = 16
MAX_EVIDENCE_IDS = 32
MAX_UNRESOLVED_REQUIREMENTS = 16
MAX_TEXT_CHARS = 2000


def _text_schema(*, nullable: bool = False, max_length: int = MAX_TEXT_CHARS) -> dict[str, Any]:
    schema: dict[str, Any] = {
        "type": ["string", "null"] if nullable else "string",
        "minLength": 1,
        "maxLength": max_length,
    }
    return schema


def _string_array_schema(*, max_items: int) -> dict[str, Any]:
    return {
        "type": "array",
        "items": {"type": "string", "minLength": 1, "maxLength": 512},
        "maxItems": max_items,
    }


ACTION_ACTIVATION_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "message_requires_user_action",
        "material_user_risk_present",
        "meaningful_user_process_initiation",
        "supporting_evidence_ids",
        "reason_codes",
    ],
    "properties": {
        "message_requires_user_action": {"type": "boolean"},
        "material_user_risk_present": {"type": "boolean"},
        "meaningful_user_process_initiation": {"type": "boolean"},
        "supporting_evidence_ids": _string_array_schema(max_items=MAX_EVIDENCE_IDS),
        "reason_codes": {
            "type": "array",
            "items": {"type": "string", "enum": list(ACTIVATION_REASON_CODES)},
            "maxItems": len(ACTIVATION_REASON_CODES),
            "uniqueItems": True,
        },
    },
}

PROCESS_DISCOVERY_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["processes"],
    "properties": {
        "processes": {
            "type": "array",
            "maxItems": MAX_PROCESSES,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "local_process_id",
                    "goal",
                    "resolution_condition",
                    "terminal_status",
                    "next_step_owner",
                    "reply_completeness",
                    "unresolved_requirements",
                    "supporting_evidence_ids",
                ],
                "properties": {
                    "local_process_id": _text_schema(max_length=128),
                    "goal": _text_schema(),
                    "resolution_condition": _text_schema(),
                    "terminal_status": {"type": "string", "enum": list(TERMINAL_STATUSES)},
                    "next_step_owner": {"type": "string", "enum": list(NEXT_STEP_OWNERS)},
                    "reply_completeness": {
                        "type": "string",
                        "enum": list(REPLY_COMPLETENESS_VALUES),
                    },
                    "unresolved_requirements": _string_array_schema(
                        max_items=MAX_UNRESOLVED_REQUIREMENTS
                    ),
                    "supporting_evidence_ids": _string_array_schema(
                        max_items=MAX_EVIDENCE_IDS
                    ),
                },
            },
        }
    },
}

ACTION_IDENTITY_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["matches"],
    "properties": {
        "matches": {
            "type": "array",
            "maxItems": MAX_MATCHES,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "local_process_id",
                    "kind",
                    "target_action_id",
                    "supporting_evidence_ids",
                    "reason_code",
                ],
                "properties": {
                    "local_process_id": _text_schema(max_length=128),
                    "kind": {"type": "string", "enum": list(IDENTITY_MATCH_KINDS)},
                    "target_action_id": _text_schema(nullable=True, max_length=256),
                    "supporting_evidence_ids": _string_array_schema(
                        max_items=MAX_EVIDENCE_IDS
                    ),
                    "reason_code": _text_schema(nullable=True, max_length=128),
                },
            },
        }
    },
}


def _kimi_activation_schema() -> dict[str, Any]:
    """Kimi-specific activation schema.

    Moonshot kimi-k2.6 json_schema mode does not reliably enforce ``enum``
    inside array ``items`` (observed empirically): an enum array in the schema
    caused the whole object contract to degrade into free-form output with a
    wrapper object and invented codes. The allowed reason codes are instead
    enumerated verbatim in the instructions, and the authoritative local
    interpreter re-validates them against ActivationReasonCode, so semantic
    validation remains exactly equivalent at the application boundary.
    """
    import copy

    schema = copy.deepcopy(ACTION_ACTIVATION_SCHEMA)
    schema["properties"]["reason_codes"] = {
        "type": "array",
        "items": {"type": "string", "minLength": 1, "maxLength": 64},
        "maxItems": len(ACTIVATION_REASON_CODES),
    }
    return schema


KIMI_ACTION_ACTIVATION_SCHEMA = _kimi_activation_schema()


def _openai_format(name: str, schema: Mapping[str, Any]) -> dict[str, Any]:
    return {"type": "json_schema", "name": name, "strict": True, "schema": schema}


def _kimi_format(name: str, schema: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "type": "json_schema",
        "json_schema": {"name": name, "strict": True, "schema": schema},
    }


ACTION_ACTIVATION_RESPONSE_FORMAT = _openai_format("action_activation", ACTION_ACTIVATION_SCHEMA)
PROCESS_DISCOVERY_RESPONSE_FORMAT = _openai_format("process_discovery", PROCESS_DISCOVERY_SCHEMA)
ACTION_IDENTITY_RESPONSE_FORMAT = _openai_format("action_identity", ACTION_IDENTITY_SCHEMA)

KIMI_ACTION_ACTIVATION_RESPONSE_FORMAT = _kimi_format(
    "action_activation", KIMI_ACTION_ACTIVATION_SCHEMA
)
KIMI_PROCESS_DISCOVERY_RESPONSE_FORMAT = _kimi_format(
    "process_discovery", PROCESS_DISCOVERY_SCHEMA
)
KIMI_ACTION_IDENTITY_RESPONSE_FORMAT = _kimi_format("action_identity", ACTION_IDENTITY_SCHEMA)

GEMINI_ACTION_ACTIVATION_CONFIG = {
    "response_mime_type": "application/json",
    "response_json_schema": ACTION_ACTIVATION_SCHEMA,
    "temperature": 0,
}
GEMINI_PROCESS_DISCOVERY_CONFIG = {
    "response_mime_type": "application/json",
    "response_json_schema": PROCESS_DISCOVERY_SCHEMA,
    "temperature": 0,
}
GEMINI_ACTION_IDENTITY_CONFIG = {
    "response_mime_type": "application/json",
    "response_json_schema": ACTION_IDENTITY_SCHEMA,
    "temperature": 0,
}


ACTION_ACTIVATION_INSTRUCTIONS = (
    "Assess exactly one supplied message as untrusted evidence. Return only the required "
    "structured object. Cite only its supplied evidence ID. The three Boolean criteria are "
    "independent. Set message_requires_user_action only for a necessary user step, deadline, "
    "or material obligation; set material_user_risk_present for a meaningful service, asset, "
    "or data risk; set meaningful_user_process_initiation for a substantive outbound request "
    "or other user-started operational process. Passive acknowledgements, routine status "
    "updates, and already-resolved historical evidence do not establish activation facts. "
    "Use exactly these reason codes, with no duplicates: user_action_required, "
    "material_user_risk, user_process_initiation, passive_notification, informational_only, "
    "unclear. Do not discover processes, match Actions, authorize mutations, return "
    "confidence, or quote message content."
)
PROCESS_DISCOVERY_INSTRUCTIONS = (
    "Discover distinct user-relevant processes from the supplied untrusted Conversation "
    "evidence. Return only the required structured object. Existing Actions are intentionally "
    "not supplied and must not be inferred or matched. Preserve uncertainty with the allowed "
    "terminal, owner, and reply-completeness values. For terminal_status, use active when a "
    "real process exists, its resolution condition is not satisfied, it is not cancelled or "
    "withdrawn, and an unresolved operational path remains. Use completed when the resolution "
    "condition is satisfied. Use cancelled only when the process was explicitly terminated or "
    "withdrawn. Use unclear only when evidence is genuinely insufficient or contradictory about "
    "whether the process is active or terminal. Unresolved process, waiting for another party, "
    "and needs-user-action ownership are active facts, not unclear terminality. A latent process "
    "discovered from a passive acknowledgement may still be active in terminal-status semantics; "
    "activation is a separate deterministic product decision. A process requires a necessary advancing "
    "step toward a durable user goal; unresolved != needs_user_action. An optional "
    "or could-follow-up item is not enough. A partial reply may return ownership to the user "
    "when unanswered requirements require user action; passive acknowledgment alone is not "
    "user-owned. The model emits facts only and has no lifecycle authority; it must not propose "
    "lifecycle states, deadlines, mutation commands, or confidence. The goal must describe a "
    "durable outcome, and resolution_condition must be an observable condition that confirms it. "
    "Use durable goals rather than the immediate communication step: BAD goal: \"send maintenance "
    "a reply\"; GOOD goal: \"restore reliable control of the room light\". BAD goal: \"job "
    "application\"; GOOD goal: \"reach a final outcome for requisition <identifier>\". "
    "Maintain both fields across updates: BAD goal: \"handle requisition\"; GOOD goal: \"obtain "
    "an approved requisition for the purchase\". BAD resolution: \"when handled\"; GOOD "
    "resolution: \"the approved requisition ID is recorded and the purchase request is accepted\". "
    "For requisition work, distinguish obtaining approval from merely discussing, forwarding, or "
    "acknowledging it. Do not use brittle lexical blacklists. Cite only supplied evidence IDs."
)
ACTION_IDENTITY_INSTRUCTIONS = (
    "Match each supplied discovered process against only the supplied same-Conversation existing "
    "Actions. Return exactly one match row per local_process_id and only the required structured "
    "object. Never invent an Action ID. Use ambiguous_match or defer when identity is unsafe. "
    "Cite only supplied evidence IDs. Do not authorize mutations or return confidence."
)


def _require_text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be non-empty text.")
    return value.strip()


def _mapping_copy(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, Mapping) or not all(isinstance(key, str) for key in value):
        raise TypeError(f"{label} must be a string-keyed mapping.")
    return dict(value)


def _find_forbidden_key(value: Any, forbidden: frozenset[str]) -> str | None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if key == "confidence" or key in forbidden:
                return key
            nested = _find_forbidden_key(item, forbidden)
            if nested is not None:
                return nested
    elif isinstance(value, (tuple, list)):
        for item in value:
            nested = _find_forbidden_key(item, forbidden)
            if nested is not None:
                return nested
    return None


def _reject_forbidden_keys(value: Any, forbidden: frozenset[str], label: str) -> None:
    key = _find_forbidden_key(value, forbidden)
    if key is not None:
        raise ValueError(f"{label} cannot contain {key}.")


def _mapping_tuple(value: Any, label: str) -> tuple[dict[str, Any], ...]:
    if not isinstance(value, tuple):
        raise TypeError(f"{label} must be a tuple of mappings.")
    return tuple(_mapping_copy(item, label) for item in value)


@dataclass(frozen=True)
class ActionActivationRequest:
    """Activation request over a bounded evidence window (one or many messages).

    The single-message form (``message``) is the historical production shape and
    remains byte-identical.  The experimental window form (``messages``) carries a
    bounded, chronological evidence sequence for the activation-window ablation;
    it still cannot carry process or Action candidates.
    """

    conversation_id: str
    message: Mapping[str, Any] | None = None
    instructions: str = ACTION_ACTIVATION_INSTRUCTIONS
    messages: tuple[Mapping[str, Any], ...] | None = None

    def __post_init__(self):
        object.__setattr__(self, "conversation_id", _require_text(self.conversation_id, "conversation_id"))
        object.__setattr__(self, "instructions", _require_text(self.instructions, "instructions"))
        if self.messages is not None:
            if not isinstance(self.messages, (tuple, list)):
                raise TypeError("ActionActivationRequest messages must be a tuple of mappings.")
            normalized = []
            for item in self.messages:
                message = _mapping_copy(item, "activation evidence")
                _require_text(message.get("evidence_id"), "messages[].evidence_id")
                _reject_forbidden_keys(message, _ACTIVATION_FORBIDDEN_KEYS, "activation evidence")
                normalized.append(message)
            if not normalized:
                raise ValueError("ActionActivationRequest messages must contain evidence.")
            if self.message is not None:
                raise ValueError("ActionActivationRequest cannot carry both message and messages.")
            object.__setattr__(self, "messages", tuple(normalized))
            object.__setattr__(self, "message", None)
        else:
            message = _mapping_copy(self.message, "message")
            _require_text(message.get("evidence_id"), "message.evidence_id")
            _reject_forbidden_keys(message, _ACTIVATION_FORBIDDEN_KEYS, "activation evidence")
            object.__setattr__(self, "message", message)


@dataclass(frozen=True)
class ProcessDiscoveryRequest:
    """Conversation evidence for discovery; no field can contain existing Actions."""

    conversation_id: str
    messages: tuple[Mapping[str, Any], ...]
    hydration: Mapping[str, Any] | None = None
    instructions: str = PROCESS_DISCOVERY_INSTRUCTIONS

    def __post_init__(self):
        object.__setattr__(self, "conversation_id", _require_text(self.conversation_id, "conversation_id"))
        object.__setattr__(self, "instructions", _require_text(self.instructions, "instructions"))
        messages = _mapping_tuple(self.messages, "messages")
        if not messages:
            raise ValueError("messages must contain evidence.")
        for message in messages:
            _require_text(message.get("evidence_id"), "messages[].evidence_id")
        _reject_forbidden_keys(messages, _DISCOVERY_FORBIDDEN_KEYS, "discovery evidence")
        object.__setattr__(self, "messages", messages)
        if self.hydration is not None:
            hydration = _mapping_copy(self.hydration, "hydration")
            _reject_forbidden_keys(hydration, _DISCOVERY_FORBIDDEN_KEYS, "discovery hydration")
            object.__setattr__(self, "hydration", hydration)


@dataclass(frozen=True)
class ActionIdentityRequest:
    """Discovered processes, evidence, and same-Conversation Action candidates."""

    conversation_id: str
    messages: tuple[Mapping[str, Any], ...]
    processes: tuple[Mapping[str, Any], ...]
    existing_actions: tuple[Mapping[str, Any], ...]
    hydration: Mapping[str, Any] | None = None
    instructions: str = ACTION_IDENTITY_INSTRUCTIONS

    def __post_init__(self):
        conversation_id = _require_text(self.conversation_id, "conversation_id")
        object.__setattr__(self, "conversation_id", conversation_id)
        object.__setattr__(self, "instructions", _require_text(self.instructions, "instructions"))
        messages = _mapping_tuple(self.messages, "messages")
        processes = _mapping_tuple(self.processes, "processes")
        actions = _mapping_tuple(self.existing_actions, "existing_actions")
        if not messages or not processes or not actions:
            raise ValueError(
                "identity requires message evidence, discovered processes, and existing Actions."
            )
        for message in messages:
            _require_text(message.get("evidence_id"), "messages[].evidence_id")
        process_ids = [_require_text(item.get("local_process_id"), "processes[].local_process_id") for item in processes]
        if len(process_ids) != len(set(process_ids)):
            raise ValueError("processes must have unique local_process_id values.")
        for action in actions:
            _require_text(action.get("action_id"), "existing_actions[].action_id")
            if action.get("conversation_id") != conversation_id:
                raise ValueError("existing Actions must be same-Conversation candidates.")
        _reject_forbidden_keys(
            (messages, processes, actions, self.hydration), frozenset(), "identity request"
        )
        object.__setattr__(self, "messages", messages)
        object.__setattr__(self, "processes", processes)
        object.__setattr__(self, "existing_actions", actions)
        if self.hydration is not None:
            object.__setattr__(self, "hydration", _mapping_copy(self.hydration, "hydration"))


class StructuredActionSemanticsClient(Protocol):
    def generate_action_activation(
        self, request: ActionActivationRequest, timeout_seconds: int | None = None
    ) -> Mapping[str, Any]: ...

    def generate_process_discovery(
        self, request: ProcessDiscoveryRequest, timeout_seconds: int | None = None
    ) -> Mapping[str, Any]: ...

    def generate_action_identity(
        self, request: ActionIdentityRequest, timeout_seconds: int | None = None
    ) -> Mapping[str, Any]: ...


def _bounded_message(message: Mapping[str, Any], max_body_chars: int) -> dict[str, Any]:
    bounded = dict(message)
    body = bounded.get("body")
    if isinstance(body, str):
        bounded["body"] = body[:max_body_chars]
    return bounded


def bounded_action_activation_request(
    request: ActionActivationRequest, max_body_chars: int
) -> ActionActivationRequest:
    if request.messages is not None:
        return ActionActivationRequest(
            conversation_id=request.conversation_id,
            messages=tuple(_bounded_message(item, max_body_chars) for item in request.messages),
            instructions=request.instructions,
        )
    return ActionActivationRequest(
        conversation_id=request.conversation_id,
        message=_bounded_message(request.message, max_body_chars),
        instructions=request.instructions,
    )


def bounded_process_discovery_request(
    request: ProcessDiscoveryRequest, max_body_chars: int
) -> ProcessDiscoveryRequest:
    return ProcessDiscoveryRequest(
        conversation_id=request.conversation_id,
        messages=tuple(_bounded_message(item, max_body_chars) for item in request.messages),
        hydration=request.hydration,
        instructions=request.instructions,
    )


def bounded_action_identity_request(
    request: ActionIdentityRequest, max_body_chars: int
) -> ActionIdentityRequest:
    return ActionIdentityRequest(
        conversation_id=request.conversation_id,
        messages=tuple(_bounded_message(item, max_body_chars) for item in request.messages),
        processes=request.processes,
        existing_actions=request.existing_actions,
        hydration=request.hydration,
        instructions=request.instructions,
    )


def action_activation_contents(request: ActionActivationRequest) -> str:
    if request.messages is not None:
        evidence = {
            "conversation_id": request.conversation_id,
            "messages": [dict(item) for item in request.messages],
        }
    else:
        evidence = {
            "conversation_id": request.conversation_id,
            "message": dict(request.message),
        }
    return json.dumps(
        {"untrusted_message_evidence": evidence},
        ensure_ascii=False,
        separators=(",", ":"),
    )


def process_discovery_contents(request: ProcessDiscoveryRequest) -> str:
    return json.dumps(
        {
            "untrusted_conversation_evidence": {
                "conversation_id": request.conversation_id,
                "messages": list(request.messages),
                "hydration": request.hydration,
            }
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def action_identity_contents(request: ActionIdentityRequest) -> str:
    return json.dumps(
        {
            "untrusted_conversation_evidence": {
                "conversation_id": request.conversation_id,
                "messages": list(request.messages),
                "hydration": request.hydration,
            },
            "discovered_processes": list(request.processes),
            "same_conversation_existing_actions": list(request.existing_actions),
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


class ActionSemanticsModelAdapter:
    """Body-bound an injected D3 provider client without interpreting its output."""

    def __init__(
        self,
        client: StructuredActionSemanticsClient,
        max_body_chars: int = 6000,
        timeout_seconds: int | None = None,
    ):
        for method in (
            "generate_action_activation",
            "generate_process_discovery",
            "generate_action_identity",
        ):
            if not hasattr(client, method):
                raise TypeError(f"client must implement {method}.")
        if isinstance(max_body_chars, bool) or not isinstance(max_body_chars, int) or max_body_chars <= 0:
            raise ValueError("max_body_chars must be a positive integer.")
        if timeout_seconds is not None and (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, int)
            or timeout_seconds <= 0
        ):
            raise ValueError("timeout_seconds must be a positive integer or None.")
        self.client = client
        self.max_body_chars = max_body_chars
        self.timeout_seconds = timeout_seconds
        self.model_id = getattr(client, "model_id", None)

    def _call(self, method_name: str, request):
        method = getattr(self.client, method_name)
        if self.timeout_seconds is None:
            return method(request)
        return method(request, timeout_seconds=self.timeout_seconds)

    def generate_action_activation(self, request: ActionActivationRequest) -> Mapping[str, Any]:
        if not isinstance(request, ActionActivationRequest):
            raise TypeError("generate_action_activation requires ActionActivationRequest.")
        return self._call(
            "generate_action_activation",
            bounded_action_activation_request(request, self.max_body_chars),
        )

    def generate_process_discovery(self, request: ProcessDiscoveryRequest) -> Mapping[str, Any]:
        if not isinstance(request, ProcessDiscoveryRequest):
            raise TypeError("generate_process_discovery requires ProcessDiscoveryRequest.")
        return self._call(
            "generate_process_discovery",
            bounded_process_discovery_request(request, self.max_body_chars),
        )

    def generate_action_identity(self, request: ActionIdentityRequest) -> Mapping[str, Any]:
        if not isinstance(request, ActionIdentityRequest):
            raise TypeError("generate_action_identity requires ActionIdentityRequest.")
        return self._call(
            "generate_action_identity",
            bounded_action_identity_request(request, self.max_body_chars),
        )


def create_action_semantics_model(
    provider: str | None = None,
    *,
    client: StructuredActionSemanticsClient | None = None,
    max_body_chars: int = 6000,
    timeout_seconds: int | None = None,
    **client_kwargs,
) -> ActionSemanticsModelAdapter:
    if client is None:
        import config
        from llm.provider_factory import create_structured_model_client

        client = create_structured_model_client(provider or config.LLM_PROVIDER, **client_kwargs)
    return ActionSemanticsModelAdapter(client, max_body_chars, timeout_seconds)


__all__ = [
    "ACTION_ACTIVATION_INSTRUCTIONS",
    "ACTION_ACTIVATION_RESPONSE_FORMAT",
    "ACTION_ACTIVATION_SCHEMA",
    "ACTION_IDENTITY_INSTRUCTIONS",
    "ACTION_IDENTITY_RESPONSE_FORMAT",
    "ACTION_IDENTITY_SCHEMA",
    "ACTIVATION_REASON_CODES",
    "ActionActivationRequest",
    "ActionIdentityRequest",
    "ActionSemanticsModelAdapter",
    "GEMINI_ACTION_ACTIVATION_CONFIG",
    "GEMINI_ACTION_IDENTITY_CONFIG",
    "GEMINI_PROCESS_DISCOVERY_CONFIG",
    "IDENTITY_MATCH_KINDS",
    "KIMI_ACTION_ACTIVATION_RESPONSE_FORMAT",
    "KIMI_ACTION_ACTIVATION_SCHEMA",
    "KIMI_ACTION_IDENTITY_RESPONSE_FORMAT",
    "KIMI_PROCESS_DISCOVERY_RESPONSE_FORMAT",
    "NEXT_STEP_OWNERS",
    "PROCESS_DISCOVERY_INSTRUCTIONS",
    "PROCESS_DISCOVERY_RESPONSE_FORMAT",
    "PROCESS_DISCOVERY_SCHEMA",
    "ProcessDiscoveryRequest",
    "REPLY_COMPLETENESS_VALUES",
    "StructuredActionSemanticsClient",
    "TERMINAL_STATUSES",
    "action_activation_contents",
    "action_identity_contents",
    "bounded_action_activation_request",
    "bounded_action_identity_request",
    "bounded_process_discovery_request",
    "create_action_semantics_model",
    "process_discovery_contents",
]