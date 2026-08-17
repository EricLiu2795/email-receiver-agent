"""Strict validation for local H4 Action dogfood annotations."""

from __future__ import annotations

from datetime import date, datetime
from collections.abc import Iterable

from evaluation.action_dogfood.models import (
    AnnotationStatus,
    DogfoodCase,
    ExpectedAction,
    HumanDecisionProvenance,
)
from models.action import ActionLifecycleState, TransitionRecommendationKind
from models.action_semantics import NextStepOwner
from models.action import Action
from models.normalized_email import NormalizedEmail


class DogfoodValidationError(ValueError):
    """Raised when a dogfood case or dataset violates its contract."""


_MATCH_KINDS = frozenset(TransitionRecommendationKind)


def _text(value, field: str, *, optional: bool = False) -> str | None:
    if optional and value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise DogfoodValidationError(f"{field} must be non-empty text.")
    return value.strip()


def _deadline(value, field: str) -> None:
    if value is None:
        return
    if type(value) is date:
        return
    if type(value) is datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise DogfoodValidationError(f"{field} datetime must be timezone-aware.")
        return
    raise DogfoodValidationError(f"{field} must be a date, aware datetime, or None.")


def _unique(values: Iterable[str], field: str) -> None:
    values = list(values)
    if len(values) != len(set(values)):
        raise DogfoodValidationError(f"{field} must contain unique IDs.")


def _validate_expected_action(expected: ExpectedAction, case: DogfoodCase, *, v2: bool = False) -> None:
    _text(expected.expected_action_id, "expected_action_id")
    _text(expected.goal, f"expected action {expected.expected_action_id} goal")
    _text(expected.resolution_description, "resolution_description", optional=True)
    _deadline(expected.expected_deadline, f"expected action {expected.expected_action_id} deadline")
    if expected.expected_lifecycle_state is not None and not isinstance(
        expected.expected_lifecycle_state, ActionLifecycleState
    ):
        raise DogfoodValidationError("Expected lifecycle state is invalid.")
    if not isinstance(expected.match_kind, TransitionRecommendationKind):
        raise DogfoodValidationError("Expected match kind is invalid.")
    if expected.initial_action_ref is not None:
        _text(expected.initial_action_ref, "initial_action_ref")
        if expected.initial_action_ref not in case.initial_action_ids:
            raise DogfoodValidationError(
                f"Expected action {expected.expected_action_id} references unknown initial Action "
                f"{expected.initial_action_ref!r}."
            )
    if expected.match_kind is TransitionRecommendationKind.EXISTING_ACTION:
        if expected.initial_action_ref is None:
            raise DogfoodValidationError("existing_action expectations require initial_action_ref.")
    elif expected.match_kind is TransitionRecommendationKind.NEW_ACTION:
        if expected.initial_action_ref is not None:
            raise DogfoodValidationError("new_action expectations cannot reference an initial Action.")
    elif expected.match_kind is TransitionRecommendationKind.NO_CONFIDENT_MATCH:
        if expected.initial_action_ref is not None:
            raise DogfoodValidationError("no_confident_match expectations cannot target an Action.")
    if expected.match_kind is TransitionRecommendationKind.NO_CONFIDENT_MATCH:
        if expected.expected_lifecycle_state is not None:
            raise DogfoodValidationError("no_confident_match cannot assert a lifecycle state.")
    elif expected.expected_lifecycle_state is None:
        raise DogfoodValidationError("Action expectations must assert a lifecycle state or use no_confident_match.")
    for evidence_id in expected.supporting_evidence_ids:
        _text(evidence_id, "supporting_evidence_id")
    if v2:
        if not expected.supporting_evidence_ids:
            raise DogfoodValidationError(
                f"Expected action {expected.expected_action_id} must cite supporting evidence."
            )
        _unique(
            expected.supporting_evidence_ids,
            f"Expected action {expected.expected_action_id} supporting_evidence_ids",
        )
        _text(expected.resolution_condition, "resolution_condition")
        _text(expected.rationale, f"expected action {expected.expected_action_id} rationale")
        if not isinstance(expected.next_step_owner, NextStepOwner):
            raise DogfoodValidationError(
                f"Expected action {expected.expected_action_id} next_step_owner is invalid."
            )
        lifecycle_owner = {
            ActionLifecycleState.NEEDS_USER_ACTION: {NextStepOwner.USER},
            ActionLifecycleState.WAITING_FOR_OTHER_PARTY: {
                NextStepOwner.OTHER_PARTY, NextStepOwner.EXTERNAL_EVENT,
            },
            ActionLifecycleState.COMPLETED: {NextStepOwner.NONE},
            ActionLifecycleState.CANCELLED: {NextStepOwner.NONE},
        }
        allowed = lifecycle_owner.get(expected.expected_lifecycle_state)
        if allowed is None or expected.next_step_owner not in allowed:
            raise DogfoodValidationError(
                f"Expected action {expected.expected_action_id} lifecycle/owner combination is invalid."
            )
    if not set(expected.supporting_evidence_ids).issubset(case.evidence_ids):
        missing = sorted(set(expected.supporting_evidence_ids) - case.evidence_ids)
        raise DogfoodValidationError(
            f"Expected action {expected.expected_action_id} references unknown evidence: {missing}."
        )
    _text(expected.notes, "expected action notes", optional=True)


def validate_case(case: DogfoodCase, *, require_labeled: bool = False) -> DogfoodCase:
    """Validate one already-deserialized case and return it unchanged."""
    if not isinstance(case, DogfoodCase):
        raise DogfoodValidationError("Case must be a DogfoodCase.")
    _text(case.case_id, "case_id")
    _text(case.description, "description")
    _text(case.conversation_id, "conversation_id")
    v2 = any(
        value is not None
        for value in (case.activation, case.annotation_revision, case.human_decision_provenance)
    )
    if v2:
        if case.activation not in {"active", "dormant"}:
            raise DogfoodValidationError("activation must be 'active' or 'dormant'.")
        if (
            isinstance(case.annotation_revision, bool)
            or not isinstance(case.annotation_revision, int)
            or case.annotation_revision < 1
        ):
            raise DogfoodValidationError("annotation_revision must be a positive integer.")
        if not isinstance(case.human_decision_provenance, HumanDecisionProvenance):
            raise DogfoodValidationError("human_decision_provenance must be typed provenance.")
        if case.annotation_status != AnnotationStatus.LABELED:
            raise DogfoodValidationError("v2 human gold cases must be labeled.")
        if case.activation == "dormant" and case.expected_actions:
            raise DogfoodValidationError("dormant cases cannot contain expected Actions.")
    if case.annotation_status not in (AnnotationStatus.UNLABELED, AnnotationStatus.LABELED):
        raise DogfoodValidationError("annotation_status must be 'unlabeled' or 'labeled'.")
    if not isinstance(case.safety_critical, bool):
        raise DogfoodValidationError("safety_critical must be Boolean.")
    if case.classification_context is not None:
        if not isinstance(case.classification_context, dict) or not all(
            isinstance(key, str) and isinstance(value, bool)
            for key, value in case.classification_context.items()
        ):
            raise DogfoodValidationError("classification_context must map evidence IDs to Boolean values.")
        if not set(case.classification_context).issubset(case.evidence_ids):
            raise DogfoodValidationError("classification_context references unknown evidence.")
    if case.hydration is not None:
        from models.action import HydrationCompletenessInput
        if not isinstance(case.hydration, HydrationCompletenessInput):
            raise DogfoodValidationError("hydration must be HydrationCompletenessInput or None.")
    if not all(isinstance(message, NormalizedEmail) for message in case.messages):
        raise DogfoodValidationError("messages must contain NormalizedEmail values.")
    if not all(isinstance(action, Action) for action in case.initial_actions):
        raise DogfoodValidationError("initial_actions must contain Action values.")
    if not all(isinstance(item, ExpectedAction) for item in case.expected_actions):
        raise DogfoodValidationError("expected_actions must contain ExpectedAction values.")
    _unique((message.id for message in case.messages), "message IDs")
    _unique((action.action_id for action in case.initial_actions), "initial Action IDs")
    _unique((item.expected_action_id for item in case.expected_actions), "expected Action IDs")
    for action in case.initial_actions:
        if action.conversation_id != case.conversation_id:
            raise DogfoodValidationError(
                f"Initial Action {action.action_id!r} belongs to {action.conversation_id!r}, "
                f"not case Conversation {case.conversation_id!r}."
            )
        _deadline(action.due_at, f"initial Action {action.action_id} deadline")
        evidence_ids = {item.reference_id for item in action.supporting_evidence}
        if not evidence_ids.issubset(case.evidence_ids):
            raise DogfoodValidationError(
                f"Initial Action {action.action_id!r} references unknown evidence: "
                f"{sorted(evidence_ids - case.evidence_ids)}."
            )
    for expected in case.expected_actions:
        _validate_expected_action(expected, case, v2=v2)
    if case.expected_match_kind is not None:
        if not isinstance(case.expected_match_kind, TransitionRecommendationKind):
            raise DogfoodValidationError("Case expected_match_kind is invalid.")
        if case.expected_match_initial_action_ref is not None:
            _text(case.expected_match_initial_action_ref, "expected_match_initial_action_ref")
            if case.expected_match_initial_action_ref not in case.initial_action_ids:
                raise DogfoodValidationError("Case expected_match_initial_action_ref is unknown.")
        if case.expected_match_kind is TransitionRecommendationKind.EXISTING_ACTION:
            if case.expected_match_initial_action_ref is None:
                raise DogfoodValidationError("existing_action case matching requires an initial Action reference.")
        elif case.expected_match_initial_action_ref is not None:
            raise DogfoodValidationError("Only existing_action may target an initial Action.")
    elif case.expected_match_initial_action_ref is not None:
        raise DogfoodValidationError("Expected match Action reference requires expected_match_kind.")
    _text(case.expected_match_reason, "expected_match_reason", optional=True)
    _text(case.notes, "case notes", optional=True)
    if require_labeled and case.annotation_status == AnnotationStatus.UNLABELED:
        raise DogfoodValidationError("Unlabeled dogfood cases cannot be evaluated.")
    return case


def validate_dataset(
    cases: Iterable[DogfoodCase], *, require_labeled: bool = False
) -> tuple[DogfoodCase, ...]:
    """Validate a collection, including uniqueness at dataset scope."""
    cases = tuple(cases)
    _unique((case.case_id for case in cases), "case IDs")
    validated = tuple(validate_case(case) for case in cases)
    if require_labeled:
        unlabeled = [case.case_id for case in validated if case.annotation_status == AnnotationStatus.UNLABELED]
        if unlabeled:
            raise DogfoodValidationError(
                f"Unlabeled dogfood cases cannot be evaluated: {', '.join(unlabeled)}."
            )
    return validated
