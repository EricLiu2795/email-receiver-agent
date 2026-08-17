"""Typed contracts for provider-neutral H4 Action dogfood cases."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from models.action import (
    Action,
    ActionLifecycleState,
    HydrationCompletenessInput,
    TransitionRecommendationKind,
)
from models.action_semantics import NextStepOwner
from models.normalized_email import NormalizedEmail


@dataclass(frozen=True)
class HumanDecisionProvenance:
    """Typed provenance for an approved human gold decision."""

    approved_by: str
    task_id: str
    rationale: str

    def __post_init__(self):
        for field_name in ("approved_by", "task_id", "rationale"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field_name} must be non-empty text.")
            object.__setattr__(self, field_name, value.strip())


@dataclass(frozen=True)
class ExpectedAction:
    """Human ground truth for one operational Action in a case."""

    expected_action_id: str
    goal: str
    resolution_description: str | None
    expected_lifecycle_state: ActionLifecycleState | None
    expected_deadline: date | datetime | None
    supporting_evidence_ids: tuple[str, ...]
    match_kind: TransitionRecommendationKind
    initial_action_ref: str | None = None
    notes: str | None = None
    resolution_condition: str | None = None
    next_step_owner: NextStepOwner | None = None
    rationale: str | None = None

    def __post_init__(self):
        condition = self.resolution_condition
        if condition is None:
            condition = self.resolution_description
        elif self.resolution_description is not None and condition != self.resolution_description:
            raise ValueError("resolution_condition and resolution_description must agree.")
        object.__setattr__(self, "resolution_condition", condition)
        if self.next_step_owner is not None:
            object.__setattr__(self, "next_step_owner", NextStepOwner(self.next_step_owner))

    @property
    def canonical_resolution_condition(self) -> str | None:
        """Canonical v2 field with the legacy scoring alias preserved."""

        return self.resolution_condition


class AnnotationStatus:
    """The minimal human-label state for a dogfood snapshot."""

    UNLABELED = "unlabeled"
    LABELED = "labeled"


@dataclass(frozen=True)
class DogfoodCase:
    """One internal Conversation snapshot plus human-written expectations."""

    case_id: str
    description: str
    conversation_id: str
    messages: tuple[NormalizedEmail, ...]
    initial_actions: tuple[Action, ...]
    expected_actions: tuple[ExpectedAction, ...]
    expected_match_kind: TransitionRecommendationKind | None = None
    expected_match_initial_action_ref: str | None = None
    expected_match_reason: str | None = None
    safety_critical: bool = False
    notes: str | None = None
    annotation_status: str = AnnotationStatus.LABELED
    classification_context: dict[str, bool] | None = None
    hydration: HydrationCompletenessInput | None = None
    activation: str | None = None
    annotation_revision: int | None = None
    human_decision_provenance: HumanDecisionProvenance | None = None

    @property
    def evidence_ids(self) -> frozenset[str]:
        return frozenset(message.id for message in self.messages)

    @property
    def initial_action_ids(self) -> frozenset[str]:
        return frozenset(action.action_id for action in self.initial_actions)
