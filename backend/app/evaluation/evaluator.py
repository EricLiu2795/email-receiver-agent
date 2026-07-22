"""Metrics engine shared by deterministic and future structured classifiers."""

from collections.abc import Callable

from models.classification import ClassificationResult
from models.normalized_email import NormalizedEmail
from evaluation.models import (
    ActionMetrics, ClassifierEvaluationResult, ClassificationEvaluationCase,
    EvaluationFailure, LabelMetrics, PRIORITIES,
)


class EvaluationError(RuntimeError):
    """Raised when a classifier cannot be evaluated against a case."""


def _safe_divide(numerator, denominator):
    return numerator / denominator if denominator else 0.0


def _label_metrics(matrix, label_index):
    true_positive = matrix[label_index][label_index]
    false_positive = sum(matrix[row][label_index] for row in range(len(PRIORITIES)) if row != label_index)
    false_negative = sum(matrix[label_index][column] for column in range(len(PRIORITIES)) if column != label_index)
    precision = _safe_divide(true_positive, true_positive + false_positive)
    recall = _safe_divide(true_positive, true_positive + false_negative)
    return LabelMetrics(
        precision=precision,
        recall=recall,
        f1=_safe_divide(2 * precision * recall, precision + recall),
        support=sum(matrix[label_index]),
    )


def _action_metrics(expected_actions, predicted_actions):
    true_positive = sum(expected and predicted for expected, predicted in zip(expected_actions, predicted_actions))
    true_negative = sum(not expected and not predicted for expected, predicted in zip(expected_actions, predicted_actions))
    false_positive = sum(not expected and predicted for expected, predicted in zip(expected_actions, predicted_actions))
    false_negative = sum(expected and not predicted for expected, predicted in zip(expected_actions, predicted_actions))
    precision = _safe_divide(true_positive, true_positive + false_positive)
    recall = _safe_divide(true_positive, true_positive + false_negative)
    return ActionMetrics(
        accuracy=_safe_divide(true_positive + true_negative, len(expected_actions)),
        precision=precision, recall=recall,
        f1=_safe_divide(2 * precision * recall, precision + recall),
        false_positive_count=false_positive, false_negative_count=false_negative,
    )


def evaluate_classifier(
    cases: list[ClassificationEvaluationCase],
    classifier: Callable[[NormalizedEmail], ClassificationResult],
) -> ClassifierEvaluationResult:
    """Evaluate any typed classifier callable without provider or network dependencies."""
    matrix = [[0 for _ in PRIORITIES] for _ in PRIORITIES]
    expected_actions = []
    predicted_actions = []
    failures = []

    for case in cases:
        try:
            prediction = classifier(case.email)
        except Exception as exc:
            raise EvaluationError(f"Classifier failed for evaluation case {case.case_id}.") from exc
        if not isinstance(prediction, ClassificationResult):
            raise EvaluationError(f"Classifier returned an invalid result for case {case.case_id}.")
        expected_index = PRIORITIES.index(case.expected_priority)
        predicted_index = PRIORITIES.index(prediction.priority)
        matrix[expected_index][predicted_index] += 1
        expected_actions.append(case.expected_requires_action)
        predicted_actions.append(prediction.requires_action)
        if case.expected_priority != prediction.priority or case.expected_requires_action != prediction.requires_action:
            failures.append(EvaluationFailure(
                case_id=case.case_id, subject=case.email.subject,
                expected_priority=case.expected_priority, predicted_priority=prediction.priority,
                expected_requires_action=case.expected_requires_action,
                predicted_requires_action=prediction.requires_action,
                matched_rule=prediction.matched_rule, reason=prediction.reason, notes=case.notes,
            ))

    total = len(cases)
    correct_priorities = sum(matrix[index][index] for index in range(len(PRIORITIES)))
    return ClassifierEvaluationResult(
        total_cases=total,
        priority_accuracy=_safe_divide(correct_priorities, total),
        priority_metrics=tuple((label, _label_metrics(matrix, index)) for index, label in enumerate(PRIORITIES)),
        priority_confusion_matrix=tuple((label, tuple(matrix[index])) for index, label in enumerate(PRIORITIES)),
        action_metrics=_action_metrics(expected_actions, predicted_actions),
        failures=tuple(failures),
    )
