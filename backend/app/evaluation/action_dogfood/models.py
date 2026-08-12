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
from models.normalized_email import NormalizedEmail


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

    @property
    def evidence_ids(self) -> frozenset[str]:
        return frozenset(message.id for message in self.messages)

    @property
    def initial_action_ids(self) -> frozenset[str]:
        return frozenset(action.action_id for action in self.initial_actions)
