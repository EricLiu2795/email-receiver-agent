"""Typed, provider-neutral contracts for H4-D3A Action semantics.

The contracts in this module are additive to the durable ``Action`` domain.
They describe facts and deterministic decisions between conversation evidence
and Action materialization.  They contain no model, repository, or provider
behavior.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from models.action import ActionLifecycleState


class ActionSemanticsValidationError(ValueError):
    """Raised when a D3 semantic value violates its typed contract."""


class ActivationReasonCode(str, Enum):
    """Bounded explanatory codes for model-assessed activation facts."""

    USER_ACTION_REQUIRED = "user_action_required"
    MATERIAL_USER_RISK = "material_user_risk"
    USER_PROCESS_INITIATION = "user_process_initiation"
    PASSIVE_NOTIFICATION = "passive_notification"
    INFORMATIONAL_ONLY = "informational_only"
    UNCLEAR = "unclear"


@dataclass(frozen=True)
class ActivationAssessment:
    """Message-level facts used only to decide whether discovery should run."""

    message_requires_user_action: bool
    material_user_risk_present: bool
    meaningful_user_process_initiation: bool
    supporting_evidence_ids: tuple[str, ...] = ()
    reason_codes: tuple[ActivationReasonCode, ...] = ()

    def __post_init__(self):
        for field_name in (
            "message_requires_user_action",
            "material_user_risk_present",
            "meaningful_user_process_initiation",
        ):
            if not isinstance(getattr(self, field_name), bool):
                raise ActionSemanticsValidationError(
                    f"Activation {field_name} must be Boolean."
                )
        object.__setattr__(
            self,
            "supporting_evidence_ids",
            _text_tuple(self.supporting_evidence_ids, "Activation supporting_evidence_ids"),
        )
        object.__setattr__(
            self,
            "reason_codes",
            _enum_tuple(self.reason_codes, ActivationReasonCode, "Activation reason_codes"),
        )

    @property
    def strong_fact_present(self) -> bool:
        return (
            self.message_requires_user_action
            or self.material_user_risk_present
            or self.meaningful_user_process_initiation
        )


@dataclass(frozen=True)
class ActivationDecision:
    """Pure gate result; activation authorizes discovery, not an Action."""

    activate: bool
    strong_fact_present: bool
    activated_by_depth: bool
    reason_codes: tuple[ActivationReasonCode, ...] = ()

    def __post_init__(self):
        for field_name in ("activate", "strong_fact_present", "activated_by_depth"):
            if not isinstance(getattr(self, field_name), bool):
                raise ActionSemanticsValidationError(
                    f"Activation decision {field_name} must be Boolean."
                )
        if self.activate != (self.strong_fact_present or self.activated_by_depth):
            raise ActionSemanticsValidationError(
                "Activation decision must equal its strong-fact/depth triggers."
            )
        object.__setattr__(
            self,
            "reason_codes",
            _enum_tuple(self.reason_codes, ActivationReasonCode, "Activation decision reason_codes"),
        )


class ProcessTerminalStatus(str, Enum):
    ACTIVE = "active"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    UNCLEAR = "unclear"


class NextStepOwner(str, Enum):
    USER = "user"
    OTHER_PARTY = "other_party"
    EXTERNAL_EVENT = "external_event"
    NONE = "none"
    UNCLEAR = "unclear"


class ReplyCompleteness(str, Enum):
    NOT_APPLICABLE = "not_applicable"
    COMPLETE = "complete"
    PARTIAL = "partial"
    IRRELEVANT = "irrelevant"
    UNCLEAR = "unclear"


@dataclass(frozen=True)
class ProcessAssessment:
    """One discovered user-relevant process; discovery may return zero or many."""

    local_process_id: str
    goal: str
    resolution_condition: str
    terminal_status: ProcessTerminalStatus
    next_step_owner: NextStepOwner
    reply_completeness: ReplyCompleteness
    unresolved_requirements: tuple[str, ...]
    supporting_evidence_ids: tuple[str, ...]

    def __post_init__(self):
        object.__setattr__(
            self, "local_process_id", _text(self.local_process_id, "Process local_process_id")
        )
        object.__setattr__(self, "goal", _text(self.goal, "Process goal"))
        object.__setattr__(
            self,
            "resolution_condition",
            _text(self.resolution_condition, "Process resolution_condition"),
        )
        object.__setattr__(
            self,
            "terminal_status",
            _as_enum(self.terminal_status, ProcessTerminalStatus, "Process terminal_status"),
        )
        object.__setattr__(
            self,
            "next_step_owner",
            _as_enum(self.next_step_owner, NextStepOwner, "Process next_step_owner"),
        )
        object.__setattr__(
            self,
            "reply_completeness",
            _as_enum(self.reply_completeness, ReplyCompleteness, "Process reply_completeness"),
        )
        object.__setattr__(
            self,
            "unresolved_requirements",
            _text_tuple(self.unresolved_requirements, "Process unresolved_requirements"),
        )
        evidence = _text_tuple(
            self.supporting_evidence_ids, "Process supporting_evidence_ids"
        )
        if not evidence:
            raise ActionSemanticsValidationError(
                "Process supporting_evidence_ids must cite at least one evidence item."
            )
        object.__setattr__(self, "supporting_evidence_ids", evidence)


class IdentityMatchKind(str, Enum):
    NEW_ACTION = "new_action"
    EXISTING_ACTION = "existing_action"
    AMBIGUOUS_MATCH = "ambiguous_match"
    DEFER = "defer"


@dataclass(frozen=True)
class ProcessIdentityMatch:
    """Advisory per-process identity assessment, separate from lifecycle facts."""

    local_process_id: str
    kind: IdentityMatchKind
    target_action_id: str | None = None
    supporting_evidence_ids: tuple[str, ...] = ()
    reason_code: str | None = None

    def __post_init__(self):
        object.__setattr__(
            self, "local_process_id", _text(self.local_process_id, "Identity local_process_id")
        )
        object.__setattr__(
            self, "kind", _as_enum(self.kind, IdentityMatchKind, "Identity kind")
        )
        if self.target_action_id is not None:
            object.__setattr__(
                self,
                "target_action_id",
                _text(self.target_action_id, "Identity target_action_id"),
            )
        if self.kind is IdentityMatchKind.EXISTING_ACTION:
            if self.target_action_id is None:
                raise ActionSemanticsValidationError(
                    "An existing_action identity match requires target_action_id."
                )
        elif self.target_action_id is not None:
            raise ActionSemanticsValidationError(
                "Only an existing_action identity match may carry target_action_id."
            )
        object.__setattr__(
            self,
            "supporting_evidence_ids",
            _text_tuple(self.supporting_evidence_ids, "Identity supporting_evidence_ids"),
        )
        if self.reason_code is not None:
            object.__setattr__(
                self,
                "reason_code",
                _text(self.reason_code, "Identity reason_code"),
            )


class IdentityResolutionReasonCode(str, Enum):
    NO_EXISTING_ACTIONS = "no_existing_actions"
    NEW_ACTION = "new_action"
    EXISTING_ACTION = "existing_action"
    AMBIGUOUS_MATCH = "ambiguous_match"
    EXPLICIT_DEFER = "explicit_defer"
    MISSING_IDENTITY_MATCH = "missing_identity_match"
    TARGET_ACTION_NOT_FOUND = "target_action_not_found"
    TARGET_CONVERSATION_MISMATCH = "target_conversation_mismatch"
    IDENTITY_COLLISION = "identity_collision"


@dataclass(frozen=True)
class ProcessIdentityResolution:
    """Validated deterministic identity result consumed by materialization."""

    local_process_id: str
    kind: IdentityMatchKind
    reason_code: IdentityResolutionReasonCode
    target_action_id: str | None = None
    supporting_evidence_ids: tuple[str, ...] = ()
    model_reason_code: str | None = None

    def __post_init__(self):
        object.__setattr__(
            self, "local_process_id", _text(self.local_process_id, "Identity local_process_id")
        )
        object.__setattr__(
            self, "kind", _as_enum(self.kind, IdentityMatchKind, "Identity kind")
        )
        object.__setattr__(
            self,
            "reason_code",
            _as_enum(
                self.reason_code,
                IdentityResolutionReasonCode,
                "Identity resolution reason_code",
            ),
        )
        if self.target_action_id is not None:
            object.__setattr__(
                self,
                "target_action_id",
                _text(self.target_action_id, "Identity target_action_id"),
            )
        if self.kind is IdentityMatchKind.EXISTING_ACTION:
            if self.target_action_id is None:
                raise ActionSemanticsValidationError(
                    "An existing_action identity resolution requires target_action_id."
                )
        elif self.target_action_id is not None:
            raise ActionSemanticsValidationError(
                "Only an existing_action identity resolution may carry target_action_id."
            )
        object.__setattr__(
            self,
            "supporting_evidence_ids",
            _text_tuple(
                self.supporting_evidence_ids, "Identity resolution supporting_evidence_ids"
            ),
        )
        if self.model_reason_code is not None:
            object.__setattr__(
                self,
                "model_reason_code",
                _text(self.model_reason_code, "Identity resolution model_reason_code"),
            )


class LifecycleReasonCode(str, Enum):
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    USER_OWNS_NEXT_STEP = "user_owns_next_step"
    WAITING_FOR_OTHER_PARTY = "waiting_for_other_party"
    WAITING_FOR_EXTERNAL_EVENT = "waiting_for_external_event"
    TERMINAL_STATUS_UNCLEAR = "terminal_status_unclear"
    ACTIVE_OWNER_NONE = "active_owner_none"
    ACTIVE_OWNER_UNCLEAR = "active_owner_unclear"


@dataclass(frozen=True)
class LifecycleDecision:
    """Deterministically derived Action lifecycle, or an explicit defer."""

    local_process_id: str
    lifecycle_state: ActionLifecycleState | None
    reason_code: LifecycleReasonCode

    def __post_init__(self):
        object.__setattr__(
            self, "local_process_id", _text(self.local_process_id, "Lifecycle local_process_id")
        )
        if self.lifecycle_state is not None:
            object.__setattr__(
                self,
                "lifecycle_state",
                _as_enum(
                    self.lifecycle_state,
                    ActionLifecycleState,
                    "Lifecycle lifecycle_state",
                ),
            )
        object.__setattr__(
            self,
            "reason_code",
            _as_enum(self.reason_code, LifecycleReasonCode, "Lifecycle reason_code"),
        )

    @property
    def deferred(self) -> bool:
        return self.lifecycle_state is None


class MaterializationOperation(str, Enum):
    CREATE = "create"
    TRANSITION = "transition"
    NO_MUTATION = "no_mutation"
    DEFER = "defer"


class MaterializationReasonCode(str, Enum):
    NEW_ACTION_AUTHORIZED = "new_action_authorized"
    EXISTING_ACTION_TRANSITION_AUTHORIZED = "existing_action_transition_authorized"
    ALREADY_CURRENT = "already_current"
    RESOLVED_BEFORE_MATERIALIZATION = "resolved_before_materialization"
    LIFECYCLE_DEFERRED = "lifecycle_deferred"
    AMBIGUOUS_IDENTITY = "ambiguous_identity"
    IDENTITY_DEFERRED = "identity_deferred"
    IDENTITY_COLLISION = "identity_collision"
    TARGET_ACTION_NOT_FOUND = "target_action_not_found"
    TARGET_CONVERSATION_MISMATCH = "target_conversation_mismatch"
    TERMINAL_REACTIVATION_FORBIDDEN = "terminal_reactivation_forbidden"
    STRUCTURALLY_INVALID_TRANSITION = "structurally_invalid_transition"


@dataclass(frozen=True)
class MaterializationDecision:
    """Persistence-neutral decision for one discovered process."""

    local_process_id: str
    operation: MaterializationOperation
    mutation_authorized: bool
    reason_code: MaterializationReasonCode
    target_action_id: str | None = None
    resulting_state: ActionLifecycleState | None = None

    def __post_init__(self):
        object.__setattr__(
            self,
            "local_process_id",
            _text(self.local_process_id, "Materialization local_process_id"),
        )
        object.__setattr__(
            self,
            "operation",
            _as_enum(self.operation, MaterializationOperation, "Materialization operation"),
        )
        if not isinstance(self.mutation_authorized, bool):
            raise ActionSemanticsValidationError(
                "Materialization mutation_authorized must be Boolean."
            )
        object.__setattr__(
            self,
            "reason_code",
            _as_enum(
                self.reason_code,
                MaterializationReasonCode,
                "Materialization reason_code",
            ),
        )
        if self.target_action_id is not None:
            object.__setattr__(
                self,
                "target_action_id",
                _text(self.target_action_id, "Materialization target_action_id"),
            )
        if self.resulting_state is not None:
            object.__setattr__(
                self,
                "resulting_state",
                _as_enum(
                    self.resulting_state,
                    ActionLifecycleState,
                    "Materialization resulting_state",
                ),
            )
        if self.operation in {
            MaterializationOperation.CREATE,
            MaterializationOperation.TRANSITION,
        }:
            if not self.mutation_authorized or self.resulting_state is None:
                raise ActionSemanticsValidationError(
                    "Create/transition materialization must authorize a resulting state."
                )
        elif self.mutation_authorized:
            raise ActionSemanticsValidationError(
                "No-mutation/defer materialization cannot authorize mutation."
            )
        if self.operation is MaterializationOperation.CREATE and self.target_action_id is not None:
            raise ActionSemanticsValidationError(
                "Create materialization cannot target an existing Action."
            )
        if self.operation is MaterializationOperation.TRANSITION and self.target_action_id is None:
            raise ActionSemanticsValidationError(
                "Transition materialization requires an existing Action target."
            )


def _text(value, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ActionSemanticsValidationError(f"{label} must be non-empty text.")
    return value.strip()


def _text_tuple(value, label: str) -> tuple[str, ...]:
    if not isinstance(value, (tuple, list)):
        raise ActionSemanticsValidationError(f"{label} must be a sequence of text values.")
    normalized = tuple(_text(item, label) for item in value)
    if len(normalized) != len(set(normalized)):
        raise ActionSemanticsValidationError(f"{label} cannot contain duplicates.")
    return normalized


def _as_enum(value, enum_type, label: str):
    if isinstance(value, enum_type):
        return value
    try:
        return enum_type(value)
    except (TypeError, ValueError) as exc:
        allowed = ", ".join(item.value for item in enum_type)
        raise ActionSemanticsValidationError(
            f"{label} must be one of: {allowed}."
        ) from exc


def _enum_tuple(value, enum_type, label: str):
    if not isinstance(value, (tuple, list)):
        raise ActionSemanticsValidationError(f"{label} must be a sequence.")
    normalized = tuple(_as_enum(item, enum_type, label) for item in value)
    if len(normalized) != len(set(normalized)):
        raise ActionSemanticsValidationError(f"{label} cannot contain duplicates.")
    return normalized


__all__ = [
    "ActionSemanticsValidationError",
    "ActivationAssessment",
    "ActivationDecision",
    "ActivationReasonCode",
    "IdentityMatchKind",
    "IdentityResolutionReasonCode",
    "LifecycleDecision",
    "LifecycleReasonCode",
    "MaterializationDecision",
    "MaterializationOperation",
    "MaterializationReasonCode",
    "NextStepOwner",
    "ProcessAssessment",
    "ProcessIdentityMatch",
    "ProcessIdentityResolution",
    "ProcessTerminalStatus",
    "ReplyCompleteness",
]
