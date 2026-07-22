"""Typed contracts for offline classifier evaluation."""

from dataclasses import dataclass

from models.normalized_email import NormalizedEmail


PRIORITIES = ("high", "medium", "low")


@dataclass(frozen=True)
class ClassificationEvaluationCase:
    case_id: str
    email: NormalizedEmail
    expected_priority: str
    expected_requires_action: bool
    expected_matched_category: str | None = None
    notes: str | None = None

    def __post_init__(self):
        if not isinstance(self.case_id, str) or not self.case_id.strip():
            raise ValueError("Evaluation case_id must be a non-empty string.")
        if self.expected_priority not in PRIORITIES:
            raise ValueError("Expected priority must be high, medium, or low.")
        if not isinstance(self.expected_requires_action, bool):
            raise ValueError("Expected requires_action must be Boolean.")


@dataclass(frozen=True)
class LabelMetrics:
    precision: float
    recall: float
    f1: float
    support: int


@dataclass(frozen=True)
class ActionMetrics:
    accuracy: float
    precision: float
    recall: float
    f1: float
    false_positive_count: int
    false_negative_count: int


@dataclass(frozen=True)
class EvaluationFailure:
    case_id: str
    subject: str
    expected_priority: str
    predicted_priority: str
    expected_requires_action: bool
    predicted_requires_action: bool
    matched_rule: str | None
    reason: str
    notes: str | None


@dataclass(frozen=True)
class ClassifierEvaluationResult:
    total_cases: int
    priority_accuracy: float
    priority_metrics: tuple[tuple[str, LabelMetrics], ...]
    priority_confusion_matrix: tuple[tuple[str, tuple[int, int, int]], ...]
    action_metrics: ActionMetrics
    failures: tuple[EvaluationFailure, ...]
