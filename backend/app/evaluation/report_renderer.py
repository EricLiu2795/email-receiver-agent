"""Deterministic, privacy-safe text report for offline classifier evaluation."""

from evaluation.models import ClassifierEvaluationResult, PRIORITIES


def render_evaluation_report(result: ClassifierEvaluationResult) -> str:
    lines = [
        "========== Classifier Evaluation ==========",
        f"Cases: {result.total_cases}",
        f"Priority accuracy: {result.priority_accuracy:.3f}",
        f"Action required — precision: {result.action_metrics.precision:.3f}, recall: {result.action_metrics.recall:.3f}, F1: {result.action_metrics.f1:.3f}",
        f"Action false positives: {result.action_metrics.false_positive_count}",
        f"Action false negatives: {result.action_metrics.false_negative_count}",
        "Priority metrics:",
    ]
    for label, metrics in result.priority_metrics:
        lines.append(f" {label}: precision={metrics.precision:.3f} recall={metrics.recall:.3f} f1={metrics.f1:.3f} support={metrics.support}")
    lines.append("Priority confusion matrix (expected rows; predicted high/medium/low):")
    for label, row in result.priority_confusion_matrix:
        lines.append(f" {label}: {row[0]} {row[1]} {row[2]}")
    lines.append(f"Failures: {len(result.failures)}")
    for failure in result.failures:
        lines.append(
            f" {failure.case_id}: priority {failure.expected_priority}->{failure.predicted_priority}; "
            f"action {failure.expected_requires_action}->{failure.predicted_requires_action}; "
            f"rule={failure.matched_rule}; subject={failure.subject}"
        )
    return "\n".join(lines)
