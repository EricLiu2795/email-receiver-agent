"""Provider-neutral Action domain contracts for H4.

This module deliberately contains domain vocabulary only.  It does not know
about Gmail, model clients, SQLite tables, or how a recommendation is
evaluated.  An :class:`Action` is the current projection; an
:class:`ActionEvent` is append-only provenance for changes to that projection.
"""

from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from enum import Enum
from typing import Mapping, NewType


ActionId = NewType("ActionId", str)
ConversationId = NewType("ConversationId", str)
DueDateValue = date | datetime


class ActionValidationError(ValueError):
    """Raised when a value violates the H4 Action contract."""


class ActionLifecycleState(str, Enum):
    """The complete H4 MVP lifecycle vocabulary.

    Priority, urgency, tracking, confidence, and due dates are intentionally
    not lifecycle states.
    """

    NEEDS_USER_ACTION = "needs_user_action"
    WAITING_FOR_OTHER_PARTY = "waiting_for_other_party"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


class ActionOrigin(str, Enum):
    """Provider-neutral source/authority of an Action-domain fact."""

    USER = "user"
    MODEL_PLUS_APPLICATION_POLICY = "model_plus_application_policy"
    SYSTEM_OR_MIGRATION = "system_or_migration"


# A descriptive alias for callers that use the provenance terminology.
ProvenanceOrigin = ActionOrigin


class EvidenceReferenceKind(str, Enum):
    """Kinds of provider-neutral evidence references."""

    MESSAGE = "message"
    CONVERSATION = "conversation"
    OTHER = "other"


@dataclass(frozen=True)
class EvidenceReference:
    """A stable reference to evidence, without embedding provider payloads."""

    reference_id: str
    kind: EvidenceReferenceKind = EvidenceReferenceKind.MESSAGE
    conversation_id: ConversationId | None = None

    def __post_init__(self):
        _require_text(self.reference_id, "Evidence reference_id")
        object.__setattr__(self, "reference_id", self.reference_id.strip())
        object.__setattr__(self, "kind", _as_enum(self.kind, EvidenceReferenceKind, "Evidence kind"))
        if self.conversation_id is not None:
            object.__setattr__(self, "conversation_id", _normalise_id(self.conversation_id, "Evidence conversation_id"))


@dataclass(frozen=True)
class ActionProvenance:
    """Structured, durable-friendly explanation for a domain fact."""

    reason: str
    reason_code: str | None = None
    metadata: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self):
        _require_text(self.reason, "Provenance reason")
        object.__setattr__(self, "reason", self.reason.strip())
        if self.reason_code is not None:
            _require_text(self.reason_code, "Provenance reason_code")
            object.__setattr__(self, "reason_code", self.reason_code.strip())
        if not isinstance(self.metadata, Mapping):
            raise ActionValidationError("Provenance metadata must be a string mapping.")
        if not all(isinstance(key, str) and isinstance(value, str) for key, value in self.metadata.items()):
            raise ActionValidationError("Provenance metadata keys and values must be strings.")
        object.__setattr__(self, "metadata", dict(self.metadata))


class DueDateOperation(str, Enum):
    SET = "set"
    CLEAR = "clear"


@dataclass(frozen=True)
class DueDateUpdate:
    """An optional due-date mutation, kept orthogonal to lifecycle state."""

    operation: DueDateOperation
    due_at: DueDateValue | None = None

    def __post_init__(self):
        object.__setattr__(self, "operation", _as_enum(self.operation, DueDateOperation, "Due-date operation"))
        if self.operation is DueDateOperation.SET:
            if self.due_at is None:
                raise ActionValidationError("A due date is required when setting a due date.")
            object.__setattr__(self, "due_at", _due_date_value(self.due_at, "Due date"))
        elif self.due_at is not None:
            raise ActionValidationError("A cleared due date cannot carry a timestamp.")


@dataclass(frozen=True)
class Action:
    """The current operational projection of one user-relevant process.

    H4 MVP scopes each Action to exactly one internal Conversation.  The
    identifiers are opaque application-domain identifiers; this type does not
    permit an email/provider ID to become Action identity by convention.
    """

    action_id: ActionId
    conversation_id: ConversationId
    lifecycle_state: ActionLifecycleState
    goal: str
    resolution_description: str | None = None
    due_at: DueDateValue | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    supporting_evidence: tuple[EvidenceReference, ...] = ()

    def __post_init__(self):
        object.__setattr__(self, "action_id", _normalise_id(self.action_id, "Action action_id"))
        object.__setattr__(self, "conversation_id", _normalise_id(self.conversation_id, "Action conversation_id"))
        object.__setattr__(self, "lifecycle_state", _as_enum(self.lifecycle_state, ActionLifecycleState, "Action lifecycle_state"))
        _require_text(self.goal, "Action goal")
        object.__setattr__(self, "goal", self.goal.strip())
        if self.resolution_description is not None:
            _require_text(self.resolution_description, "Action resolution_description")
            object.__setattr__(self, "resolution_description", self.resolution_description.strip())
        if self.due_at is not None:
            object.__setattr__(self, "due_at", _due_date_value(self.due_at, "Action due_at"))
        object.__setattr__(self, "created_at", _utc_datetime(self.created_at, "Action created_at"))
        object.__setattr__(self, "updated_at", _utc_datetime(self.updated_at, "Action updated_at"))
        object.__setattr__(self, "supporting_evidence", _evidence_tuple(self.supporting_evidence))

    @property
    def resolution_condition(self) -> str | None:
        """Semantic alias used by policy callers for the resolution text."""

        return self.resolution_description


class ActionEventType(str, Enum):
    CREATED = "created"
    STATE_TRANSITIONED = "state_transitioned"
    DUE_DATE_UPDATED = "due_date_updated"
    USER_OVERRIDE = "user_override"
    RECOMMENDATION_RECORDED = "recommendation_recorded"


@dataclass(frozen=True)
class ActionEvent:
    """Immutable semantic history/provenance for an Action-domain change."""

    event_id: str
    action_id: ActionId
    conversation_id: ConversationId
    event_type: ActionEventType
    occurred_at: datetime
    origin: ActionOrigin
    provenance: ActionProvenance
    previous_state: ActionLifecycleState | None = None
    resulting_state: ActionLifecycleState | None = None
    supporting_evidence: tuple[EvidenceReference, ...] = ()
    due_date_update: DueDateUpdate | None = None

    def __post_init__(self):
        _require_text(self.event_id, "Action event_id")
        object.__setattr__(self, "event_id", self.event_id.strip())
        object.__setattr__(self, "action_id", _normalise_id(self.action_id, "Action event action_id"))
        object.__setattr__(self, "conversation_id", _normalise_id(self.conversation_id, "Action event conversation_id"))
        object.__setattr__(self, "event_type", _as_enum(self.event_type, ActionEventType, "Action event_type"))
        object.__setattr__(self, "occurred_at", _utc_datetime(self.occurred_at, "Action event occurred_at"))
        object.__setattr__(self, "origin", _as_enum(self.origin, ActionOrigin, "Action event origin"))
        if not isinstance(self.provenance, ActionProvenance):
            raise ActionValidationError("Action event provenance must be ActionProvenance.")
        if self.previous_state is not None:
            object.__setattr__(self, "previous_state", _as_enum(self.previous_state, ActionLifecycleState, "Action event previous_state"))
        if self.resulting_state is not None:
            object.__setattr__(self, "resulting_state", _as_enum(self.resulting_state, ActionLifecycleState, "Action event resulting_state"))
        if self.event_type is ActionEventType.STATE_TRANSITIONED:
            if self.previous_state is None or self.resulting_state is None:
                raise ActionValidationError("A state transition event requires previous and resulting states.")
        object.__setattr__(self, "supporting_evidence", _evidence_tuple(self.supporting_evidence))
        if self.due_date_update is not None and not isinstance(self.due_date_update, DueDateUpdate):
            raise ActionValidationError("Action event due_date_update must be DueDateUpdate or None.")


class TransitionRecommendationKind(str, Enum):
    EXISTING_ACTION = "existing_action"
    NEW_ACTION = "new_action"
    NO_CONFIDENT_MATCH = "no_confident_match"


@dataclass(frozen=True)
class TransitionRecommendation:
    """Interpretation-side proposal; it never authorizes or persists a mutation."""

    recommendation_id: str
    kind: TransitionRecommendationKind
    provenance: ActionProvenance
    supporting_evidence: tuple[EvidenceReference, ...] = ()
    target_action_id: ActionId | None = None
    proposed_state: ActionLifecycleState | None = None
    confidence: float | None = None
    due_date_update: DueDateUpdate | None = None
    origin: ActionOrigin = ActionOrigin.MODEL_PLUS_APPLICATION_POLICY

    def __post_init__(self):
        _require_text(self.recommendation_id, "Recommendation recommendation_id")
        object.__setattr__(self, "recommendation_id", self.recommendation_id.strip())
        object.__setattr__(self, "kind", _as_enum(self.kind, TransitionRecommendationKind, "Recommendation kind"))
        if not isinstance(self.provenance, ActionProvenance):
            raise ActionValidationError("Recommendation provenance must be ActionProvenance.")
        if self.target_action_id is not None:
            object.__setattr__(self, "target_action_id", _normalise_id(self.target_action_id, "Recommendation target_action_id"))
        if self.proposed_state is not None:
            object.__setattr__(self, "proposed_state", _as_enum(self.proposed_state, ActionLifecycleState, "Recommendation proposed_state"))
        if self.kind is TransitionRecommendationKind.EXISTING_ACTION:
            if self.target_action_id is None or self.proposed_state is None:
                raise ActionValidationError("An existing-Action recommendation requires a target and proposed state.")
        elif self.kind is TransitionRecommendationKind.NEW_ACTION:
            if self.target_action_id is not None or self.proposed_state is None:
                raise ActionValidationError("A new-Action recommendation requires no target and a proposed state.")
        elif self.target_action_id is not None or self.proposed_state is not None:
            raise ActionValidationError("A no-match recommendation cannot identify a mutation target or state.")
        if self.confidence is not None and (isinstance(self.confidence, bool) or not 0 <= self.confidence <= 1):
            raise ActionValidationError("Recommendation confidence must be between 0 and 1.")
        object.__setattr__(self, "supporting_evidence", _evidence_tuple(self.supporting_evidence))
        object.__setattr__(self, "origin", _as_enum(self.origin, ActionOrigin, "Recommendation origin"))
        if self.due_date_update is not None and not isinstance(self.due_date_update, DueDateUpdate):
            raise ActionValidationError("Recommendation due_date_update must be DueDateUpdate or None.")


class ActionOperationType(str, Enum):
    CREATE = "create"
    TRANSITION = "transition"
    UPDATE_DUE_DATE = "update_due_date"
    NO_MUTATION = "no_mutation"


@dataclass(frozen=True)
class ActionOperation:
    """The operation evaluated by policy, independent of persistence."""

    kind: ActionOperationType
    target_action_id: ActionId | None = None
    resulting_state: ActionLifecycleState | None = None

    def __post_init__(self):
        object.__setattr__(self, "kind", _as_enum(self.kind, ActionOperationType, "Action operation kind"))
        if self.target_action_id is not None:
            object.__setattr__(self, "target_action_id", _normalise_id(self.target_action_id, "Action operation target_action_id"))
        if self.resulting_state is not None:
            object.__setattr__(self, "resulting_state", _as_enum(self.resulting_state, ActionLifecycleState, "Action operation resulting_state"))
        if self.kind is ActionOperationType.CREATE:
            if self.target_action_id is not None or self.resulting_state is None:
                raise ActionValidationError("Create requires a resulting state and no existing Action target.")
        elif self.kind is ActionOperationType.TRANSITION:
            if self.target_action_id is None or self.resulting_state is None:
                raise ActionValidationError("Transition requires an existing Action target and resulting state.")
        elif self.kind is ActionOperationType.UPDATE_DUE_DATE:
            if self.target_action_id is None or self.resulting_state is not None:
                raise ActionValidationError("Due-date update requires a target and no lifecycle state.")
        elif self.target_action_id is not None or self.resulting_state is not None:
            raise ActionValidationError("No-mutation operation cannot carry a target or resulting state.")


class PolicyDecisionType(str, Enum):
    ALLOW = "allow"
    REJECT = "reject"
    DEFER = "defer"


@dataclass(frozen=True)
class PolicyDecision:
    """Pure-policy result consumed by orchestration, not a persistence command."""

    decision: PolicyDecisionType
    operation: ActionOperation
    mutation_authorized: bool
    provenance: ActionProvenance
    origin: ActionOrigin
    recommendation_id: str | None = None
    supporting_evidence: tuple[EvidenceReference, ...] = ()
    due_date_update: DueDateUpdate | None = None

    def __post_init__(self):
        object.__setattr__(self, "decision", _as_enum(self.decision, PolicyDecisionType, "Policy decision"))
        if not isinstance(self.operation, ActionOperation):
            raise ActionValidationError("Policy operation must be ActionOperation.")
        if not isinstance(self.mutation_authorized, bool):
            raise ActionValidationError("Policy mutation_authorized must be Boolean.")
        if self.decision is PolicyDecisionType.ALLOW:
            if not self.mutation_authorized or self.operation.kind is ActionOperationType.NO_MUTATION:
                raise ActionValidationError("An allow decision must authorize a concrete mutation operation.")
        elif self.mutation_authorized:
            raise ActionValidationError("Reject and defer decisions cannot authorize mutation.")
        if not isinstance(self.provenance, ActionProvenance):
            raise ActionValidationError("Policy provenance must be ActionProvenance.")
        object.__setattr__(self, "origin", _as_enum(self.origin, ActionOrigin, "Policy origin"))
        if self.recommendation_id is not None:
            _require_text(self.recommendation_id, "Policy recommendation_id")
            object.__setattr__(self, "recommendation_id", self.recommendation_id.strip())
        object.__setattr__(self, "supporting_evidence", _evidence_tuple(self.supporting_evidence))
        if self.due_date_update is not None and not isinstance(self.due_date_update, DueDateUpdate):
            raise ActionValidationError("Policy due_date_update must be DueDateUpdate or None.")

    @property
    def accepted_state(self) -> ActionLifecycleState | None:
        """The resulting lifecycle state only when policy authorized it."""

        if not self.mutation_authorized:
            return None
        return self.operation.resulting_state


class HydrationCompleteness(str, Enum):
    COMPLETE = "complete"
    INCOMPLETE = "incomplete"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class HydrationCompletenessInput:
    """Provider-neutral completeness facts supplied to transition policy.

    ``complete`` describes whether the available conversation evidence is
    complete.  ``chronology_complete`` is intentionally separate because
    automatic waiting/completion decisions need stronger chronology evidence.
    ``None`` means the capability did not establish that fact.  Incomplete
    hydration is therefore an input to conservative policy, not a global ban
    on reasoning or on explicit user mutations.
    """

    complete: bool | None
    chronology_complete: bool | None = None
    skipped_evidence_count: int | None = None
    observed_at: datetime | None = None

    def __post_init__(self):
        for name in ("complete", "chronology_complete"):
            value = getattr(self, name)
            if value is not None and not isinstance(value, bool):
                raise ActionValidationError(f"Hydration {name} must be Boolean or None.")
        if self.skipped_evidence_count is not None:
            if isinstance(self.skipped_evidence_count, bool) or not isinstance(self.skipped_evidence_count, int) or self.skipped_evidence_count < 0:
                raise ActionValidationError("Hydration skipped_evidence_count must be a non-negative integer or None.")
        if self.observed_at is not None:
            object.__setattr__(self, "observed_at", _utc_datetime(self.observed_at, "Hydration observed_at"))

    @property
    def evidence_completeness(self) -> HydrationCompleteness:
        if self.complete is True:
            return HydrationCompleteness.COMPLETE
        if self.complete is False:
            return HydrationCompleteness.INCOMPLETE
        return HydrationCompleteness.UNKNOWN

    @property
    def chronology_completeness(self) -> HydrationCompleteness:
        if self.chronology_complete is True:
            return HydrationCompleteness.COMPLETE
        if self.chronology_complete is False:
            return HydrationCompleteness.INCOMPLETE
        return HydrationCompleteness.UNKNOWN


class UserOverrideType(str, Enum):
    MARK_COMPLETED = "mark_completed"
    CANCEL_ACTION = "cancel_action"
    DISMISS_RECOMMENDATION = "dismiss_recommendation"
    OVERRIDE_STATE = "override_state"
    OVERRIDE_DUE_DATE = "override_due_date"


@dataclass(frozen=True)
class UserOverride:
    """Minimal policy input for explicit human authority.

    This is not a UX or persistence model.  It gives policy enough semantic
    information to put explicit user intent above an unreviewed interpretation.
    """

    override_type: UserOverrideType
    occurred_at: datetime
    action_id: ActionId | None = None
    recommendation_id: str | None = None
    resulting_state: ActionLifecycleState | None = None
    due_date_update: DueDateUpdate | None = None
    reason: ActionProvenance | None = None

    def __post_init__(self):
        object.__setattr__(self, "override_type", _as_enum(self.override_type, UserOverrideType, "User override_type"))
        object.__setattr__(self, "occurred_at", _utc_datetime(self.occurred_at, "User override occurred_at"))
        if self.action_id is not None:
            object.__setattr__(self, "action_id", _normalise_id(self.action_id, "User override action_id"))
        if self.recommendation_id is not None:
            _require_text(self.recommendation_id, "User override recommendation_id")
            object.__setattr__(self, "recommendation_id", self.recommendation_id.strip())
        if self.resulting_state is not None:
            object.__setattr__(self, "resulting_state", _as_enum(self.resulting_state, ActionLifecycleState, "User override resulting_state"))
        if self.override_type is UserOverrideType.MARK_COMPLETED:
            if self.action_id is None or self.resulting_state is not ActionLifecycleState.COMPLETED:
                raise ActionValidationError("Mark-completed override requires an Action and completed state.")
        elif self.override_type is UserOverrideType.CANCEL_ACTION:
            if self.action_id is None or self.resulting_state is not ActionLifecycleState.CANCELLED:
                raise ActionValidationError("Cancel override requires an Action and cancelled state.")
        elif self.override_type is UserOverrideType.DISMISS_RECOMMENDATION:
            if self.recommendation_id is None or self.action_id is not None or self.resulting_state is not None:
                raise ActionValidationError("Dismissal requires a recommendation and no Action mutation target.")
        elif self.override_type is UserOverrideType.OVERRIDE_STATE:
            if self.action_id is None or self.resulting_state is None:
                raise ActionValidationError("State override requires an Action and resulting state.")
        elif self.override_type is UserOverrideType.OVERRIDE_DUE_DATE:
            if self.action_id is None or self.due_date_update is None:
                raise ActionValidationError("Due-date override requires an Action and due-date update.")
        if self.reason is not None and not isinstance(self.reason, ActionProvenance):
            raise ActionValidationError("User override reason must be ActionProvenance or None.")
        if self.due_date_update is not None and not isinstance(self.due_date_update, DueDateUpdate):
            raise ActionValidationError("User override due_date_update must be DueDateUpdate or None.")


_ACTIVE_STATES = frozenset({
    ActionLifecycleState.NEEDS_USER_ACTION,
    ActionLifecycleState.WAITING_FOR_OTHER_PARTY,
})
_TERMINAL_STATES = frozenset({ActionLifecycleState.COMPLETED, ActionLifecycleState.CANCELLED})
_STRUCTURALLY_ALLOWED_TRANSITIONS = frozenset({
    (ActionLifecycleState.NEEDS_USER_ACTION, ActionLifecycleState.WAITING_FOR_OTHER_PARTY),
    (ActionLifecycleState.WAITING_FOR_OTHER_PARTY, ActionLifecycleState.NEEDS_USER_ACTION),
    (ActionLifecycleState.NEEDS_USER_ACTION, ActionLifecycleState.COMPLETED),
    (ActionLifecycleState.WAITING_FOR_OTHER_PARTY, ActionLifecycleState.COMPLETED),
    (ActionLifecycleState.NEEDS_USER_ACTION, ActionLifecycleState.CANCELLED),
    (ActionLifecycleState.WAITING_FOR_OTHER_PARTY, ActionLifecycleState.CANCELLED),
})


def is_transition_structurally_allowed(current: ActionLifecycleState, proposed: ActionLifecycleState) -> bool:
    """Return whether the H4 MVP graph permits a lifecycle transition.

    Same-state evaluation is an idempotent no-op and is allowed.  Terminal
    states cannot reactivate automatically; evidence after termination must be
    evaluated as a possible new Action unless explicit future reopen semantics
    are introduced.
    """

    current = _as_enum(current, ActionLifecycleState, "Current lifecycle state")
    proposed = _as_enum(proposed, ActionLifecycleState, "Proposed lifecycle state")
    return current == proposed or (current, proposed) in _STRUCTURALLY_ALLOWED_TRANSITIONS


def is_active_state(state: ActionLifecycleState) -> bool:
    return _as_enum(state, ActionLifecycleState, "Lifecycle state") in _ACTIVE_STATES


def is_terminal_state(state: ActionLifecycleState) -> bool:
    return _as_enum(state, ActionLifecycleState, "Lifecycle state") in _TERMINAL_STATES


def _require_text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ActionValidationError(f"{label} must be non-empty text.")


def _normalise_id(value, label):
    _require_text(value, label)
    return value.strip()


def _as_enum(value, enum_type, label):
    if isinstance(value, enum_type):
        return value
    try:
        return enum_type(value)
    except (TypeError, ValueError) as exc:
        allowed = ", ".join(member.value for member in enum_type)
        raise ActionValidationError(f"{label} must be one of: {allowed}.") from exc


def _utc_datetime(value, label):
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ActionValidationError(f"{label} must be timezone-aware.")
    return value.astimezone(timezone.utc)


def _due_date_value(value, label):
    """Preserve date-only precision; normalize only exact datetimes."""
    if isinstance(value, datetime):
        return _utc_datetime(value, label)
    if isinstance(value, date):
        return value
    raise ActionValidationError(f"{label} must be a date, timezone-aware datetime, or None.")


def _evidence_tuple(value):
    if not isinstance(value, (tuple, list)) or not all(isinstance(item, EvidenceReference) for item in value):
        raise ActionValidationError("Supporting evidence must be a sequence of EvidenceReference values.")
    return tuple(value)


__all__ = [
    "Action",
    "ActionEvent",
    "ActionEventType",
    "ActionId",
    "ActionLifecycleState",
    "ActionOperation",
    "ActionOperationType",
    "ActionOrigin",
    "ActionProvenance",
    "ActionValidationError",
    "ConversationId",
    "DueDateOperation",
    "DueDateValue",
    "DueDateUpdate",
    "EvidenceReference",
    "EvidenceReferenceKind",
    "HydrationCompleteness",
    "HydrationCompletenessInput",
    "PolicyDecision",
    "PolicyDecisionType",
    "ProvenanceOrigin",
    "TransitionRecommendation",
    "TransitionRecommendationKind",
    "UserOverride",
    "UserOverrideType",
    "is_active_state",
    "is_terminal_state",
    "is_transition_structurally_allowed",
]
