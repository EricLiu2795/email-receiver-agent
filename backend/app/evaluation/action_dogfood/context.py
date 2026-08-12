"""Frozen, provider-free H4 request construction for dogfood evaluation."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import hashlib
import json

from evaluation.action_dogfood.models import DogfoodCase
from llm.action_interpretation import (
    action_interpretation_contents,
    bounded_action_interpretation_request,
)
from models.action import ActionLifecycleState
from models.normalized_email import MessageDirection
from services.action_interpretation import (
    ActionInterpretationRequest,
    ActionInterpretationService,
    ConversationEvidencePack,
)


class ContextMode(str, Enum):
    NO_CLASSIFIER_CONTEXT = "no_classifier_context"
    PRODUCTION_CONTEXT = "production_context"
    FULL_PERSISTED_CONTEXT = "full_persisted_context"


DEFAULT_MODES = tuple(ContextMode)
HISTORICAL_PRODUCTION_CONTEXT_RECONSTRUCTIBLE = False
PRODUCTION_CONTEXT_SEMANTICS = (
    "Fresh-run replay over persisted/exported requires_action values for messages eligible "
    "for the current non-outbound classification path. Historical current-run membership "
    "is unavailable and is not inferred."
)


@dataclass(frozen=True)
class PreparedRequest:
    case_id: str
    mode: ContextMode
    pack: ConversationEvidencePack
    request: ActionInterpretationRequest
    fingerprint: str
    reused_from_mode: ContextMode | None = None


class _NeverModel:
    def generate_interpretation(self, _request):  # pragma: no cover - guardrail
        raise AssertionError("request construction must never call a model")


def classification_context(case: DogfoodCase, mode: ContextMode) -> dict[str, bool]:
    """Project only message-level requires_action into the named frozen mode."""

    mode = ContextMode(mode)
    persisted = dict(case.classification_context or {})
    if mode is ContextMode.NO_CLASSIFIER_CONTEXT:
        return {}
    if mode is ContextMode.FULL_PERSISTED_CONTEXT:
        return persisted
    eligible_ids = {
        message.id for message in case.messages
        if message.direction is not MessageDirection.OUTBOUND
    }
    return {key: value for key, value in persisted.items() if key in eligible_ids}


def evidence_pack(case: DogfoodCase, mode: ContextMode) -> ConversationEvidencePack:
    active = tuple(
        action for action in case.initial_actions
        if action.lifecycle_state in {
            ActionLifecycleState.NEEDS_USER_ACTION,
            ActionLifecycleState.WAITING_FOR_OTHER_PARTY,
        }
    )
    active_ids = {action.action_id for action in active}
    terminal = tuple(
        action for action in case.initial_actions if action.action_id not in active_ids
    )
    return ConversationEvidencePack(
        conversation_id=case.conversation_id,
        messages=case.messages,
        active_actions=active,
        terminal_actions=terminal,
        requires_action_by_message=classification_context(case, mode),
        hydration=case.hydration,
    )


def request_fingerprint(request: ActionInterpretationRequest, max_body_chars: int = 6000) -> str:
    """Hash the exact deterministic instructions/evidence sent to a provider."""

    bounded = bounded_action_interpretation_request(request, max_body_chars)
    payload = {
        "instructions": bounded.instructions,
        "contents": json.loads(action_interpretation_contents(bounded)),
    }
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def prepare_requests(
    cases: tuple[DogfoodCase, ...],
    modes: tuple[ContextMode, ...] = DEFAULT_MODES,
    *,
    max_body_chars: int = 6000,
) -> tuple[PreparedRequest, ...]:
    """Construct every request first, then mark within-case exact reuse."""

    service = ActionInterpretationService(_NeverModel())
    prepared: list[PreparedRequest] = []
    for case in cases:
        seen: dict[str, ContextMode] = {}
        for raw_mode in modes:
            mode = ContextMode(raw_mode)
            pack = evidence_pack(case, mode)
            request = service.build_request(pack)
            fingerprint = request_fingerprint(request, max_body_chars)
            reused = seen.get(fingerprint)
            prepared.append(PreparedRequest(
                case.case_id, mode, pack, request, fingerprint, reused
            ))
            seen.setdefault(fingerprint, mode)
    return tuple(prepared)


__all__ = [
    "ContextMode",
    "DEFAULT_MODES",
    "HISTORICAL_PRODUCTION_CONTEXT_RECONSTRUCTIBLE",
    "PRODUCTION_CONTEXT_SEMANTICS",
    "PreparedRequest",
    "classification_context",
    "evidence_pack",
    "prepare_requests",
    "request_fingerprint",
]
