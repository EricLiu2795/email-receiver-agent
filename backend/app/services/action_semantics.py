"""Pure code orchestration for H4-D3A Action semantics.

This module deliberately performs no model calls and no persistence.  Model
outputs enter as typed assessments; code owns activation, identity guards,
lifecycle derivation, and safe materialization decisions.
"""

from __future__ import annotations

from collections import Counter

from models.action import (
    Action,
    ActionLifecycleState,
    is_active_state,
    is_terminal_state,
    is_transition_structurally_allowed,
)
from models.action_semantics import (
    ActionSemanticsValidationError,
    ActivationAssessment,
    ActivationDecision,
    IdentityMatchKind,
    IdentityResolutionReasonCode,
    LifecycleDecision,
    LifecycleReasonCode,
    MaterializationDecision,
    MaterializationOperation,
    MaterializationReasonCode,
    NextStepOwner,
    ProcessAssessment,
    ProcessIdentityMatch,
    ProcessIdentityResolution,
    ProcessTerminalStatus,
)


MEANINGFUL_MESSAGE_ACTIVATION_THRESHOLD = 2


def evaluate_activation(
    assessment: ActivationAssessment,
    meaningful_message_count: int,
) -> ActivationDecision:
    """Authorize discovery only when message-level semantic facts are strong.

    Meaningful conversation depth remains a diagnostic signal for accumulated
    evidence, but it is never sufficient authorization by itself. Activation
    still does not prove that a durable process or Action exists.
    """

    if not isinstance(assessment, ActivationAssessment):
        raise ActionSemanticsValidationError(
            "evaluate_activation requires ActivationAssessment."
        )
    if (
        isinstance(meaningful_message_count, bool)
        or not isinstance(meaningful_message_count, int)
        or meaningful_message_count < 0
    ):
        raise ActionSemanticsValidationError(
            "meaningful_message_count must be a non-negative integer."
        )
    strong = assessment.strong_fact_present
    by_depth = meaningful_message_count >= MEANINGFUL_MESSAGE_ACTIVATION_THRESHOLD
    return ActivationDecision(
        activate=strong,
        strong_fact_present=strong,
        meaningful_depth_present=by_depth,
        reason_codes=assessment.reason_codes,
    )


def should_activate(
    assessment: ActivationAssessment,
    meaningful_message_count: int,
) -> bool:
    """Boolean convenience wrapper for the pure activation gate."""

    return evaluate_activation(assessment, meaningful_message_count).activate


def validate_activation_evidence_scope(
    assessment: ActivationAssessment,
    conversation_evidence_ids,
) -> ActivationAssessment:
    """Reject activation citations outside the supplied Conversation evidence."""

    if not isinstance(assessment, ActivationAssessment):
        raise ActionSemanticsValidationError(
            "Activation evidence validation requires ActivationAssessment."
        )
    scope = _evidence_scope(conversation_evidence_ids)
    _require_subset(
        assessment.supporting_evidence_ids,
        scope,
        "Activation assessment",
    )
    return assessment


def validate_process_evidence_scope(
    processes,
    conversation_evidence_ids,
) -> tuple[ProcessAssessment, ...]:
    """Validate a 0..N discovery result against one Conversation's evidence."""

    processes = _process_tuple(processes)
    scope = _evidence_scope(conversation_evidence_ids)
    for process in processes:
        _require_subset(process.supporting_evidence_ids, scope, process.local_process_id)
    return processes


def validate_identity_evidence_scope(
    matches,
    conversation_evidence_ids,
) -> tuple[ProcessIdentityMatch, ...]:
    """Reject identity citations outside the supplied Conversation evidence."""

    matches = _match_tuple(matches)
    scope = _evidence_scope(conversation_evidence_ids)
    for match in matches:
        _require_subset(match.supporting_evidence_ids, scope, match.local_process_id)
    return matches


def resolve_process_identities(
    processes,
    existing_actions,
    proposed_matches=(),
    *,
    conversation_id: str,
    conversation_evidence_ids=None,
) -> tuple[ProcessIdentityResolution, ...]:
    """Validate identity proposals and deterministically prevent collisions.

    With no existing Actions, every discovered process is necessarily new; no
    model identity call is needed.  When candidates exist, every process is
    resolved independently and two processes may never claim the same Action.
    All invalid, missing, or colliding mappings become explicit defers.
    """

    conversation_id = _text(conversation_id, "conversation_id")
    processes = _process_tuple(processes)
    # Terminal Actions are historical records, never automatic identity
    # candidates.  They remain available to the separate materialization
    # guard so an explicitly proposed terminal target can still be rejected.
    actions = tuple(
        action for action in _action_tuple(existing_actions)
        if is_active_state(action.lifecycle_state)
    )
    matches = _match_tuple(proposed_matches)
    process_ids = {process.local_process_id for process in processes}
    unknown_process_ids = {match.local_process_id for match in matches} - process_ids
    if unknown_process_ids:
        raise ActionSemanticsValidationError(
            "Identity matches reference unknown local processes: "
            + ", ".join(sorted(unknown_process_ids))
            + "."
        )
    if conversation_evidence_ids is not None:
        validate_process_evidence_scope(processes, conversation_evidence_ids)
        validate_identity_evidence_scope(matches, conversation_evidence_ids)

    if not actions:
        return tuple(
            ProcessIdentityResolution(
                local_process_id=process.local_process_id,
                kind=IdentityMatchKind.NEW_ACTION,
                reason_code=IdentityResolutionReasonCode.NO_EXISTING_ACTIONS,
                supporting_evidence_ids=process.supporting_evidence_ids,
            )
            for process in processes
        )

    matches_by_process = {match.local_process_id: match for match in matches}
    actions_by_id = {action.action_id: action for action in actions}
    resolutions = []
    for process in processes:
        match = matches_by_process.get(process.local_process_id)
        if match is None:
            resolutions.append(
                _identity_defer(
                    process,
                    IdentityResolutionReasonCode.MISSING_IDENTITY_MATCH,
                )
            )
            continue
        if match.kind is IdentityMatchKind.NEW_ACTION:
            resolutions.append(
                ProcessIdentityResolution(
                    process.local_process_id,
                    IdentityMatchKind.NEW_ACTION,
                    IdentityResolutionReasonCode.NEW_ACTION,
                    supporting_evidence_ids=match.supporting_evidence_ids,
                    model_reason_code=match.reason_code,
                )
            )
            continue
        if match.kind is IdentityMatchKind.AMBIGUOUS_MATCH:
            resolutions.append(
                ProcessIdentityResolution(
                    process.local_process_id,
                    IdentityMatchKind.AMBIGUOUS_MATCH,
                    IdentityResolutionReasonCode.AMBIGUOUS_MATCH,
                    supporting_evidence_ids=match.supporting_evidence_ids,
                    model_reason_code=match.reason_code,
                )
            )
            continue
        if match.kind is IdentityMatchKind.DEFER:
            resolutions.append(
                _identity_defer(
                    process,
                    IdentityResolutionReasonCode.EXPLICIT_DEFER,
                    match.supporting_evidence_ids,
                    match.reason_code,
                )
            )
            continue

        target = actions_by_id.get(match.target_action_id)
        if target is None:
            resolutions.append(
                _identity_defer(
                    process,
                    IdentityResolutionReasonCode.TARGET_ACTION_NOT_FOUND,
                    match.supporting_evidence_ids,
                    match.reason_code,
                )
            )
        elif target.conversation_id != conversation_id:
            resolutions.append(
                _identity_defer(
                    process,
                    IdentityResolutionReasonCode.TARGET_CONVERSATION_MISMATCH,
                    match.supporting_evidence_ids,
                    match.reason_code,
                )
            )
        else:
            resolutions.append(
                ProcessIdentityResolution(
                    process.local_process_id,
                    IdentityMatchKind.EXISTING_ACTION,
                    IdentityResolutionReasonCode.EXISTING_ACTION,
                    target_action_id=target.action_id,
                    supporting_evidence_ids=match.supporting_evidence_ids,
                    model_reason_code=match.reason_code,
                )
            )

    target_counts = Counter(
        item.target_action_id
        for item in resolutions
        if item.kind is IdentityMatchKind.EXISTING_ACTION
    )
    collisions = {target for target, count in target_counts.items() if count > 1}
    if collisions:
        resolutions = [
            _identity_defer(
                next(
                    process
                    for process in processes
                    if process.local_process_id == resolution.local_process_id
                ),
                IdentityResolutionReasonCode.IDENTITY_COLLISION,
                resolution.supporting_evidence_ids,
                resolution.model_reason_code,
            )
            if resolution.target_action_id in collisions
            else resolution
            for resolution in resolutions
        ]
    return tuple(resolutions)


def resolve_process_identity(*args, **kwargs) -> tuple[ProcessIdentityResolution, ...]:
    """Singular-named compatibility alias for the batch identity boundary."""

    return resolve_process_identities(*args, **kwargs)


def derive_lifecycle(process: ProcessAssessment) -> LifecycleDecision:
    """Derive lifecycle solely from terminal status and next-step ownership."""

    if not isinstance(process, ProcessAssessment):
        raise ActionSemanticsValidationError(
            "derive_lifecycle requires ProcessAssessment."
        )
    if process.terminal_status is ProcessTerminalStatus.COMPLETED:
        return LifecycleDecision(
            process.local_process_id,
            ActionLifecycleState.COMPLETED,
            LifecycleReasonCode.COMPLETED,
        )
    if process.terminal_status is ProcessTerminalStatus.CANCELLED:
        return LifecycleDecision(
            process.local_process_id,
            ActionLifecycleState.CANCELLED,
            LifecycleReasonCode.CANCELLED,
        )
    if process.terminal_status is ProcessTerminalStatus.UNCLEAR:
        return LifecycleDecision(
            process.local_process_id,
            None,
            LifecycleReasonCode.TERMINAL_STATUS_UNCLEAR,
        )
    if process.next_step_owner is NextStepOwner.USER:
        return LifecycleDecision(
            process.local_process_id,
            ActionLifecycleState.NEEDS_USER_ACTION,
            LifecycleReasonCode.USER_OWNS_NEXT_STEP,
        )
    if process.next_step_owner is NextStepOwner.OTHER_PARTY:
        return LifecycleDecision(
            process.local_process_id,
            ActionLifecycleState.WAITING_FOR_OTHER_PARTY,
            LifecycleReasonCode.WAITING_FOR_OTHER_PARTY,
        )
    if process.next_step_owner is NextStepOwner.EXTERNAL_EVENT:
        return LifecycleDecision(
            process.local_process_id,
            ActionLifecycleState.WAITING_FOR_OTHER_PARTY,
            LifecycleReasonCode.WAITING_FOR_EXTERNAL_EVENT,
        )
    reason = (
        LifecycleReasonCode.ACTIVE_OWNER_NONE
        if process.next_step_owner is NextStepOwner.NONE
        else LifecycleReasonCode.ACTIVE_OWNER_UNCLEAR
    )
    return LifecycleDecision(process.local_process_id, None, reason)


def decide_materialization(
    process: ProcessAssessment,
    identity: ProcessIdentityResolution,
    existing_actions=(),
    *,
    conversation_id: str,
) -> MaterializationDecision:
    """Return a safe, persistence-neutral materialization decision."""

    if not isinstance(process, ProcessAssessment):
        raise ActionSemanticsValidationError(
            "decide_materialization requires ProcessAssessment."
        )
    if not isinstance(identity, ProcessIdentityResolution):
        raise ActionSemanticsValidationError(
            "decide_materialization requires ProcessIdentityResolution."
        )
    if identity.local_process_id != process.local_process_id:
        raise ActionSemanticsValidationError(
            "Materialization process and identity local_process_id must match."
        )
    conversation_id = _text(conversation_id, "conversation_id")
    actions = _action_tuple(existing_actions)
    lifecycle = derive_lifecycle(process)
    if lifecycle.deferred:
        return _no_materialization(
            process,
            MaterializationOperation.DEFER,
            MaterializationReasonCode.LIFECYCLE_DEFERRED,
        )
    if identity.kind is IdentityMatchKind.AMBIGUOUS_MATCH:
        return _no_materialization(
            process,
            MaterializationOperation.DEFER,
            MaterializationReasonCode.AMBIGUOUS_IDENTITY,
        )
    if identity.kind is IdentityMatchKind.DEFER:
        return _no_materialization(
            process,
            MaterializationOperation.DEFER,
            MaterializationReasonCode.IDENTITY_DEFERRED,
        )

    desired = lifecycle.lifecycle_state
    if identity.kind is IdentityMatchKind.NEW_ACTION:
        if is_terminal_state(desired):
            return MaterializationDecision(
                process.local_process_id,
                MaterializationOperation.NO_MUTATION,
                False,
                MaterializationReasonCode.RESOLVED_BEFORE_MATERIALIZATION,
                resulting_state=desired,
            )
        # Both active states are valid initial materializations.  In
        # particular, a process already waiting must not be fabricated as a
        # needs-user-action Action first.
        return MaterializationDecision(
            process.local_process_id,
            MaterializationOperation.CREATE,
            True,
            MaterializationReasonCode.NEW_ACTION_AUTHORIZED,
            resulting_state=desired,
        )

    actions_by_id = {action.action_id: action for action in actions}
    target = actions_by_id.get(identity.target_action_id)
    if target is None:
        return _no_materialization(
            process,
            MaterializationOperation.DEFER,
            MaterializationReasonCode.TARGET_ACTION_NOT_FOUND,
        )
    if target.conversation_id != conversation_id:
        return _no_materialization(
            process,
            MaterializationOperation.DEFER,
            MaterializationReasonCode.TARGET_CONVERSATION_MISMATCH,
        )
    if is_terminal_state(target.lifecycle_state) and is_active_state(desired):
        return MaterializationDecision(
            process.local_process_id,
            MaterializationOperation.DEFER,
            False,
            MaterializationReasonCode.TERMINAL_REACTIVATION_FORBIDDEN,
            target_action_id=target.action_id,
            resulting_state=desired,
        )
    if target.lifecycle_state is desired:
        return MaterializationDecision(
            process.local_process_id,
            MaterializationOperation.NO_MUTATION,
            False,
            MaterializationReasonCode.ALREADY_CURRENT,
            target_action_id=target.action_id,
            resulting_state=desired,
        )
    if not is_transition_structurally_allowed(target.lifecycle_state, desired):
        return MaterializationDecision(
            process.local_process_id,
            MaterializationOperation.DEFER,
            False,
            MaterializationReasonCode.STRUCTURALLY_INVALID_TRANSITION,
            target_action_id=target.action_id,
            resulting_state=desired,
        )
    return MaterializationDecision(
        process.local_process_id,
        MaterializationOperation.TRANSITION,
        True,
        MaterializationReasonCode.EXISTING_ACTION_TRANSITION_AUTHORIZED,
        target_action_id=target.action_id,
        resulting_state=desired,
    )


def decide_materializations(
    processes,
    identities,
    existing_actions=(),
    *,
    conversation_id: str,
) -> tuple[MaterializationDecision, ...]:
    """Batch wrapper that preserves discovery order and requires full coverage."""

    processes = _process_tuple(processes)
    identities = tuple(identities)
    if not all(isinstance(item, ProcessIdentityResolution) for item in identities):
        raise ActionSemanticsValidationError(
            "identities must contain ProcessIdentityResolution values."
        )
    _require_unique(
        (item.local_process_id for item in identities),
        "Identity resolution local_process_ids",
    )
    by_process = {item.local_process_id: item for item in identities}
    expected = {process.local_process_id for process in processes}
    if set(by_process) != expected:
        raise ActionSemanticsValidationError(
            "Materialization identities must cover every discovered process exactly once."
        )
    target_counts = Counter(
        item.target_action_id
        for item in identities
        if item.kind is IdentityMatchKind.EXISTING_ACTION
    )
    colliding_targets = {
        target_action_id
        for target_action_id, count in target_counts.items()
        if count > 1
    }
    return tuple(
        MaterializationDecision(
            process.local_process_id,
            MaterializationOperation.DEFER,
            False,
            MaterializationReasonCode.IDENTITY_COLLISION,
            target_action_id=by_process[process.local_process_id].target_action_id,
        )
        if by_process[process.local_process_id].target_action_id in colliding_targets
        else decide_materialization(
            process,
            by_process[process.local_process_id],
            existing_actions,
            conversation_id=conversation_id,
        )
        for process in processes
    )


def _identity_defer(
    process: ProcessAssessment,
    reason_code: IdentityResolutionReasonCode,
    supporting_evidence_ids=None,
    model_reason_code=None,
) -> ProcessIdentityResolution:
    return ProcessIdentityResolution(
        process.local_process_id,
        IdentityMatchKind.DEFER,
        reason_code,
        supporting_evidence_ids=(
            process.supporting_evidence_ids
            if supporting_evidence_ids is None
            else supporting_evidence_ids
        ),
        model_reason_code=model_reason_code,
    )


def _no_materialization(
    process: ProcessAssessment,
    operation: MaterializationOperation,
    reason_code: MaterializationReasonCode,
) -> MaterializationDecision:
    return MaterializationDecision(
        process.local_process_id,
        operation,
        False,
        reason_code,
    )


def _process_tuple(processes) -> tuple[ProcessAssessment, ...]:
    if not isinstance(processes, (tuple, list)) or not all(
        isinstance(process, ProcessAssessment) for process in processes
    ):
        raise ActionSemanticsValidationError(
            "processes must be a sequence of ProcessAssessment values."
        )
    processes = tuple(processes)
    _require_unique(
        (process.local_process_id for process in processes),
        "Process local_process_ids",
    )
    return processes


def _match_tuple(matches) -> tuple[ProcessIdentityMatch, ...]:
    if not isinstance(matches, (tuple, list)) or not all(
        isinstance(match, ProcessIdentityMatch) for match in matches
    ):
        raise ActionSemanticsValidationError(
            "matches must be a sequence of ProcessIdentityMatch values."
        )
    matches = tuple(matches)
    _require_unique(
        (match.local_process_id for match in matches),
        "Identity match local_process_ids",
    )
    return matches


def _action_tuple(actions) -> tuple[Action, ...]:
    if not isinstance(actions, (tuple, list)) or not all(
        isinstance(action, Action) for action in actions
    ):
        raise ActionSemanticsValidationError(
            "existing_actions must be a sequence of Action values."
        )
    actions = tuple(actions)
    _require_unique((action.action_id for action in actions), "Existing Action IDs")
    return actions


def _evidence_scope(values) -> frozenset[str]:
    if not isinstance(values, (tuple, list, set, frozenset)):
        raise ActionSemanticsValidationError(
            "conversation_evidence_ids must be a sequence of text values."
        )
    normalized = tuple(_text(item, "conversation_evidence_id") for item in values)
    _require_unique(normalized, "Conversation evidence IDs")
    return frozenset(normalized)


def _require_subset(values, scope: frozenset[str], label: str) -> None:
    unknown = set(values) - scope
    if unknown:
        raise ActionSemanticsValidationError(
            f"{label} cites evidence outside the Conversation: "
            + ", ".join(sorted(unknown))
            + "."
        )


def _require_unique(values, label: str) -> None:
    values = tuple(values)
    if len(values) != len(set(values)):
        raise ActionSemanticsValidationError(f"{label} must be unique.")


def _text(value, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ActionSemanticsValidationError(f"{label} must be non-empty text.")
    return value.strip()


__all__ = [
    "MEANINGFUL_MESSAGE_ACTIVATION_THRESHOLD",
    "decide_materialization",
    "decide_materializations",
    "derive_lifecycle",
    "evaluate_activation",
    "resolve_process_identities",
    "resolve_process_identity",
    "should_activate",
    "validate_activation_evidence_scope",
    "validate_identity_evidence_scope",
    "validate_process_evidence_scope",
]
