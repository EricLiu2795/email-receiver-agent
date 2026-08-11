"""Pure H4B4 Action transition policy.

The policy consumes already-interpreted evidence facts and the frozen H4B1
domain contracts.  It does not parse messages, inspect persistence, call a
provider/model, or perform the mutation represented by its result.
"""

from dataclasses import dataclass, field
from enum import Enum

from models.action import (
    Action,
    ActionLifecycleState,
    ActionOperation,
    ActionOperationType,
    ActionOrigin,
    ActionProvenance,
    ActionValidationError,
    ConversationId,
    DueDateUpdate,
    HydrationCompletenessInput,
    PolicyDecision,
    PolicyDecisionType,
    TransitionRecommendation,
    TransitionRecommendationKind,
    UserOverride,
    UserOverrideType,
    is_transition_structurally_allowed,
)


class ActionPolicyReasonCode(str, Enum):
    """Machine-readable categories for policy outcomes."""

    NO_CONFIDENT_MATCH = "no_confident_match"
    TARGET_ACTION_NOT_FOUND = "target_action_not_found"
    TARGET_CONVERSATION_MISMATCH = "target_conversation_mismatch"
    MALFORMED_POLICY_CONTEXT = "malformed_policy_context"
    STRUCTURALLY_INVALID_TRANSITION = "structurally_invalid_transition"
    TERMINAL_REACTIVATION_FORBIDDEN = "terminal_reactivation_forbidden"
    USER_DISMISSED_RECOMMENDATION = "user_dismissed_recommendation"
    POSITIVE_OBLIGATION_REQUIRED = "positive_obligation_required"
    POSITIVE_INBOUND_OBLIGATION_REQUIRED = "positive_inbound_obligation_required"
    SUBSTANTIVE_RESPONSE_REQUIRED = "substantive_response_required"
    COMPLETE_CHRONOLOGY_REQUIRED = "complete_chronology_required"
    EXPLICIT_RESOLUTION_REQUIRED = "explicit_resolution_required"
    EXPLICIT_CANCELLATION_REQUIRED = "explicit_cancellation_required"
    NEW_ACTION_AUTHORIZED = "new_action_authorized"
    WAITING_TRANSITION_AUTHORIZED = "waiting_transition_authorized"
    COMPLETION_AUTHORIZED = "completion_authorized"
    CANCELLATION_AUTHORIZED = "cancellation_authorized"
    USER_OVERRIDE_AUTHORIZED = "user_override_authorized"
    DUE_DATE_OVERRIDE_AUTHORIZED = "due_date_override_authorized"


@dataclass(frozen=True)
class ActionEvidenceFacts:
    """Structured interpretation facts consumed by policy.

    These booleans are deliberately not derived by this module.  The
    interpretation layer supplies them after considering source evidence.
    H4B4 never parses email text and never treats ``requires_action`` alone as
    authorization to create or mutate an Action.
    """

    explicit_user_obligation_present: bool = False
    explicit_inbound_obligation_present: bool = False
    substantive_user_response_present: bool = False
    explicit_resolution_evidence_present: bool = False
    explicit_cancellation_evidence_present: bool = False

    def __post_init__(self):
        for field_name in (
            "explicit_user_obligation_present",
            "explicit_inbound_obligation_present",
            "substantive_user_response_present",
            "explicit_resolution_evidence_present",
            "explicit_cancellation_evidence_present",
        ):
            if not isinstance(getattr(self, field_name), bool):
                raise ActionValidationError(f"Action evidence {field_name} must be Boolean.")


@dataclass(frozen=True)
class ActionPolicyContext:
    """Non-persistent structural facts supplied by the caller.

    ``current_action`` and ``available_actions`` are supplied by orchestration
    or a repository-facing adapter.  The policy never looks them up.  The
    optional Conversation ID is the expected scope for the recommendation;
    when omitted, the selected Action's Conversation supplies the scope.
    """

    current_action: Action | None = None
    conversation_id: ConversationId | None = None
    available_actions: tuple[Action, ...] = field(default_factory=tuple)

    def __post_init__(self):
        if self.current_action is not None and not isinstance(self.current_action, Action):
            raise ActionValidationError("Policy current_action must be Action or None.")
        if self.conversation_id is not None:
            _require_text(self.conversation_id, "Policy conversation_id")
            object.__setattr__(self, "conversation_id", self.conversation_id.strip())
        if not isinstance(self.available_actions, (tuple, list)):
            raise ActionValidationError("Policy available_actions must be a sequence of Actions.")
        actions = tuple(self.available_actions)
        if not all(isinstance(action, Action) for action in actions):
            raise ActionValidationError("Policy available_actions must contain only Actions.")
        action_ids = [action.action_id for action in actions]
        if len(action_ids) != len(set(action_ids)):
            raise ActionValidationError("Policy available_actions cannot contain duplicate Action IDs.")
        object.__setattr__(self, "available_actions", actions)


@dataclass(frozen=True)
class ActionPolicyInput:
    """Complete immutable input to the deterministic evaluator."""

    context: ActionPolicyContext
    recommendation: TransitionRecommendation
    evidence: ActionEvidenceFacts
    hydration: HydrationCompletenessInput
    user_override: UserOverride | None = None

    def __post_init__(self):
        if not isinstance(self.context, ActionPolicyContext):
            raise ActionValidationError("Policy context must be ActionPolicyContext.")
        if not isinstance(self.recommendation, TransitionRecommendation):
            raise ActionValidationError("Policy recommendation must be TransitionRecommendation.")
        if not isinstance(self.evidence, ActionEvidenceFacts):
            raise ActionValidationError("Policy evidence must be ActionEvidenceFacts.")
        if not isinstance(self.hydration, HydrationCompletenessInput):
            raise ActionValidationError("Policy hydration must be HydrationCompletenessInput.")
        if self.user_override is not None and not isinstance(self.user_override, UserOverride):
            raise ActionValidationError("Policy user_override must be UserOverride or None.")


def evaluate_action_transition(policy_input: ActionPolicyInput) -> PolicyDecision:
    """Evaluate one recommendation without persisting or executing it."""

    if not isinstance(policy_input, ActionPolicyInput):
        raise ActionValidationError("evaluate_action_transition requires ActionPolicyInput.")

    recommendation = policy_input.recommendation
    if policy_input.user_override is not None:
        override_decision = _evaluate_user_override(policy_input)
        if override_decision is not None:
            return override_decision

    if recommendation.kind is TransitionRecommendationKind.NO_CONFIDENT_MATCH:
        return _non_allow(
            policy_input,
            PolicyDecisionType.DEFER,
            ActionOperation(ActionOperationType.NO_MUTATION),
            ActionPolicyReasonCode.NO_CONFIDENT_MATCH,
        )

    if recommendation.kind is TransitionRecommendationKind.NEW_ACTION:
        return _evaluate_new_action(policy_input)

    target = _find_target_action(policy_input.context, recommendation.target_action_id)
    if target is None:
        return _non_allow(
            policy_input,
            PolicyDecisionType.REJECT,
            ActionOperation(ActionOperationType.NO_MUTATION),
            ActionPolicyReasonCode.TARGET_ACTION_NOT_FOUND,
        )
    if not _conversation_matches(policy_input.context, target):
        return _non_allow(
            policy_input,
            PolicyDecisionType.REJECT,
            _transition_operation(target, recommendation.proposed_state),
            ActionPolicyReasonCode.TARGET_CONVERSATION_MISMATCH,
        )

    operation = _transition_operation(target, recommendation.proposed_state)
    current_state = target.lifecycle_state
    proposed_state = recommendation.proposed_state

    if not is_transition_structurally_allowed(current_state, proposed_state):
        reason_code = (
            ActionPolicyReasonCode.TERMINAL_REACTIVATION_FORBIDDEN
            if _is_terminal_reactivation(current_state, proposed_state)
            else ActionPolicyReasonCode.STRUCTURALLY_INVALID_TRANSITION
        )
        return _non_allow(policy_input, PolicyDecisionType.REJECT, operation, reason_code)

    if current_state == proposed_state:
        return _allow(
            policy_input,
            operation,
            recommendation.due_date_update,
            ActionPolicyReasonCode.USER_OVERRIDE_AUTHORIZED
            if recommendation.origin is ActionOrigin.USER
            else ActionPolicyReasonCode.POSITIVE_OBLIGATION_REQUIRED,
        )

    if current_state is ActionLifecycleState.NEEDS_USER_ACTION and proposed_state is ActionLifecycleState.WAITING_FOR_OTHER_PARTY:
        if not policy_input.evidence.substantive_user_response_present:
            return _non_allow(policy_input, PolicyDecisionType.DEFER, operation, ActionPolicyReasonCode.SUBSTANTIVE_RESPONSE_REQUIRED)
        if not _complete_chronology(policy_input.hydration):
            return _non_allow(policy_input, PolicyDecisionType.DEFER, operation, ActionPolicyReasonCode.COMPLETE_CHRONOLOGY_REQUIRED)
        return _allow(policy_input, operation, recommendation.due_date_update, ActionPolicyReasonCode.WAITING_TRANSITION_AUTHORIZED)

    if current_state is ActionLifecycleState.WAITING_FOR_OTHER_PARTY and proposed_state is ActionLifecycleState.NEEDS_USER_ACTION:
        if not policy_input.evidence.explicit_inbound_obligation_present:
            return _non_allow(policy_input, PolicyDecisionType.DEFER, operation, ActionPolicyReasonCode.POSITIVE_INBOUND_OBLIGATION_REQUIRED)
        return _allow(policy_input, operation, recommendation.due_date_update, ActionPolicyReasonCode.POSITIVE_INBOUND_OBLIGATION_REQUIRED)

    if proposed_state is ActionLifecycleState.COMPLETED:
        if not _complete_chronology(policy_input.hydration):
            return _non_allow(policy_input, PolicyDecisionType.DEFER, operation, ActionPolicyReasonCode.COMPLETE_CHRONOLOGY_REQUIRED)
        if not policy_input.evidence.explicit_resolution_evidence_present:
            return _non_allow(policy_input, PolicyDecisionType.DEFER, operation, ActionPolicyReasonCode.EXPLICIT_RESOLUTION_REQUIRED)
        return _allow(policy_input, operation, recommendation.due_date_update, ActionPolicyReasonCode.COMPLETION_AUTHORIZED)

    if proposed_state is ActionLifecycleState.CANCELLED:
        if not policy_input.evidence.explicit_cancellation_evidence_present:
            return _non_allow(policy_input, PolicyDecisionType.DEFER, operation, ActionPolicyReasonCode.EXPLICIT_CANCELLATION_REQUIRED)
        return _allow(policy_input, operation, recommendation.due_date_update, ActionPolicyReasonCode.CANCELLATION_AUTHORIZED)

    return _non_allow(
        policy_input,
        PolicyDecisionType.REJECT,
        operation,
        ActionPolicyReasonCode.STRUCTURALLY_INVALID_TRANSITION,
    )


def evaluate_action_policy(policy_input: ActionPolicyInput) -> PolicyDecision:
    """Descriptive alias for callers that name the boundary as policy."""

    return evaluate_action_transition(policy_input)


def _evaluate_new_action(policy_input: ActionPolicyInput) -> PolicyDecision:
    recommendation = policy_input.recommendation
    operation = ActionOperation(ActionOperationType.CREATE, resulting_state=recommendation.proposed_state)
    if recommendation.proposed_state is not ActionLifecycleState.NEEDS_USER_ACTION:
        return _non_allow(policy_input, PolicyDecisionType.REJECT, operation, ActionPolicyReasonCode.STRUCTURALLY_INVALID_TRANSITION)
    if _expected_conversation_id(policy_input.context, None, policy_input) is None:
        return _non_allow(policy_input, PolicyDecisionType.REJECT, operation, ActionPolicyReasonCode.MALFORMED_POLICY_CONTEXT)
    if not (
        policy_input.evidence.explicit_user_obligation_present
        or policy_input.evidence.explicit_inbound_obligation_present
    ):
        return _non_allow(policy_input, PolicyDecisionType.DEFER, operation, ActionPolicyReasonCode.POSITIVE_OBLIGATION_REQUIRED)
    return _allow(policy_input, operation, recommendation.due_date_update, ActionPolicyReasonCode.NEW_ACTION_AUTHORIZED)


def _evaluate_user_override(policy_input: ActionPolicyInput) -> PolicyDecision | None:
    override = policy_input.user_override
    if override is None:
        return None
    recommendation = policy_input.recommendation

    if override.override_type is UserOverrideType.DISMISS_RECOMMENDATION:
        if override.recommendation_id != recommendation.recommendation_id:
            return _non_allow(
                policy_input,
                PolicyDecisionType.REJECT,
                ActionOperation(ActionOperationType.NO_MUTATION),
                ActionPolicyReasonCode.USER_DISMISSED_RECOMMENDATION,
                origin=ActionOrigin.USER,
            )
        return _non_allow(
            policy_input,
            PolicyDecisionType.REJECT,
            ActionOperation(ActionOperationType.NO_MUTATION),
            ActionPolicyReasonCode.USER_DISMISSED_RECOMMENDATION,
            origin=ActionOrigin.USER,
        )

    target = _find_target_action(policy_input.context, override.action_id)
    if target is None:
        return _non_allow(
            policy_input,
            PolicyDecisionType.REJECT,
            ActionOperation(ActionOperationType.NO_MUTATION),
            ActionPolicyReasonCode.TARGET_ACTION_NOT_FOUND,
            origin=ActionOrigin.USER,
        )
    if not _conversation_matches(policy_input.context, target):
        return _non_allow(
            policy_input,
            PolicyDecisionType.REJECT,
            ActionOperation(ActionOperationType.NO_MUTATION),
            ActionPolicyReasonCode.TARGET_CONVERSATION_MISMATCH,
            origin=ActionOrigin.USER,
        )

    if override.override_type is UserOverrideType.OVERRIDE_DUE_DATE:
        return _allow(
            policy_input,
            ActionOperation(ActionOperationType.UPDATE_DUE_DATE, target_action_id=target.action_id),
            override.due_date_update,
            ActionPolicyReasonCode.DUE_DATE_OVERRIDE_AUTHORIZED,
            origin=ActionOrigin.USER,
        )

    proposed_state = override.resulting_state
    operation = _transition_operation(target, proposed_state)
    if not is_transition_structurally_allowed(target.lifecycle_state, proposed_state):
        reason_code = (
            ActionPolicyReasonCode.TERMINAL_REACTIVATION_FORBIDDEN
            if _is_terminal_reactivation(target.lifecycle_state, proposed_state)
            else ActionPolicyReasonCode.STRUCTURALLY_INVALID_TRANSITION
        )
        return _non_allow(policy_input, PolicyDecisionType.REJECT, operation, reason_code, origin=ActionOrigin.USER)
    return _allow(
        policy_input,
        operation,
        override.due_date_update,
        ActionPolicyReasonCode.USER_OVERRIDE_AUTHORIZED,
        origin=ActionOrigin.USER,
    )


def _find_target_action(context: ActionPolicyContext, target_action_id) -> Action | None:
    if target_action_id is None:
        return None
    candidates = []
    if context.current_action is not None:
        candidates.append(context.current_action)
    candidates.extend(context.available_actions)
    for action in candidates:
        if action.action_id == target_action_id:
            return action
    return None


def _conversation_matches(context: ActionPolicyContext, action: Action) -> bool:
    expected = _expected_conversation_id(context, action, None)
    return expected is None or action.conversation_id == expected


def _expected_conversation_id(context: ActionPolicyContext, action: Action | None, policy_input: ActionPolicyInput | None) -> ConversationId | None:
    if context.conversation_id is not None:
        return context.conversation_id
    if action is not None:
        return action.conversation_id
    if context.current_action is not None:
        return context.current_action.conversation_id
    if policy_input is not None:
        evidence_conversation_ids = {
            evidence.conversation_id
            for evidence in policy_input.recommendation.supporting_evidence
            if evidence.conversation_id is not None
        }
        if len(evidence_conversation_ids) == 1:
            return next(iter(evidence_conversation_ids))
    return None


def _transition_operation(action: Action, proposed_state: ActionLifecycleState) -> ActionOperation:
    return ActionOperation(
        ActionOperationType.TRANSITION,
        target_action_id=action.action_id,
        resulting_state=proposed_state,
    )


def _complete_chronology(hydration: HydrationCompletenessInput) -> bool:
    return hydration.complete is True and hydration.chronology_complete is True


def _is_terminal_reactivation(current_state, proposed_state) -> bool:
    return current_state in {
        ActionLifecycleState.COMPLETED,
        ActionLifecycleState.CANCELLED,
    } and proposed_state in {
        ActionLifecycleState.NEEDS_USER_ACTION,
        ActionLifecycleState.WAITING_FOR_OTHER_PARTY,
    }


def _allow(policy_input, operation, due_date_update, reason_code, origin=None):
    return _decision(
        policy_input,
        PolicyDecisionType.ALLOW,
        operation,
        True,
        reason_code,
        due_date_update=due_date_update,
        origin=origin,
    )


def _non_allow(policy_input, decision, operation, reason_code, origin=None):
    return _decision(
        policy_input,
        decision,
        operation,
        False,
        reason_code,
        origin=origin,
    )


def _decision(policy_input, decision, operation, authorized, reason_code, due_date_update=None, origin=None):
    recommendation = policy_input.recommendation
    provenance = ActionProvenance(
        reason=reason_code.value.replace("_", " "),
        reason_code=reason_code.value,
        metadata={"policy": "h4b4"},
    )
    return PolicyDecision(
        decision=decision,
        operation=operation,
        mutation_authorized=authorized,
        provenance=provenance,
        origin=origin or recommendation.origin,
        recommendation_id=recommendation.recommendation_id,
        supporting_evidence=recommendation.supporting_evidence,
        due_date_update=due_date_update,
    )


def _require_text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ActionValidationError(f"{label} must be non-empty text.")


__all__ = [
    "ActionEvidenceFacts",
    "ActionPolicyContext",
    "ActionPolicyInput",
    "ActionPolicyReasonCode",
    "evaluate_action_policy",
    "evaluate_action_transition",
]
