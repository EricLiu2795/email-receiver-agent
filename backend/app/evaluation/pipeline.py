"""Structured, provider-neutral evaluation runs and artifact serialization."""

from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import time
from typing import Callable
from uuid import uuid4

from evaluation.models import ClassificationEvaluationCase, PRIORITIES
from models.classification import ClassificationResult
from models.normalized_email import NormalizedEmail


@dataclass(frozen=True)
class EvaluationPrediction:
    """Evaluation-only observability wrapper around a classification result.

    Production fallback behavior is not changed. A provider adapter or an
    evaluation wrapper can use this type to make provider failures and fallback
    results visible instead of silently treating them as provider successes.
    """

    classification: ClassificationResult | None
    provider_success: bool | None = None
    fallback_used: bool = False
    error_category: str | None = None
    latency_seconds: float | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None


@dataclass(frozen=True)
class CaseEvaluationRecord:
    case_id: str
    expected_priority: str
    predicted_priority: str | None
    expected_requires_action: bool
    predicted_requires_action: bool | None
    expected_category: str | None
    reason: str | None
    suggested_action: str | None
    matched_rule: str | None
    correct_priority: bool | None
    correct_action: bool | None
    latency_seconds: float | None
    prompt_tokens: int | None
    completion_tokens: int | None
    total_tokens: int | None
    provider_success: bool | None
    fallback_used: bool
    error_category: str | None


@dataclass(frozen=True)
class RunManifest:
    run_id: str
    timestamp: str
    dataset_name: str
    dataset_version: str
    dataset_hash: str
    case_count: int
    provider: str | None
    model_id: str | None
    policy_version: str | None
    prompt_hash: str | None
    git_revision: str | None
    mode: str
    holdout: bool


def _safe_divide(numerator: int | float, denominator: int | float) -> float:
    return numerator / denominator if denominator else 0.0


def _label_metrics(matrix: list[list[int]], index: int) -> dict[str, float | int]:
    true_positive = matrix[index][index]
    false_positive = sum(matrix[row][index] for row in range(3) if row != index)
    false_negative = sum(matrix[index][column] for column in range(3) if column != index)
    precision = _safe_divide(true_positive, true_positive + false_positive)
    recall = _safe_divide(true_positive, true_positive + false_negative)
    return {
        "precision": precision,
        "recall": recall,
        "f1": _safe_divide(2 * precision * recall, precision + recall),
        "support": sum(matrix[index]),
    }


def _normalize_prediction(value) -> EvaluationPrediction:
    if isinstance(value, EvaluationPrediction):
        return value
    if isinstance(value, ClassificationResult):
        return EvaluationPrediction(classification=value)
    raise TypeError("Evaluation classifier must return ClassificationResult or EvaluationPrediction.")


def classify_with_fallback_for_evaluation(
    email: NormalizedEmail,
    primary_classifier: Callable[[NormalizedEmail], ClassificationResult],
    fallback_classifier: Callable[[NormalizedEmail], ClassificationResult],
    error_category: Callable[[Exception], str] | None = None,
) -> EvaluationPrediction:
    """Expose fallback use for evaluation without changing production fallback code."""
    started = time.perf_counter()
    try:
        result = primary_classifier(email)
    except Exception as exc:
        category = error_category(exc) if error_category else exc.__class__.__name__.lower()
        fallback = fallback_classifier(email)
        return EvaluationPrediction(
            classification=fallback,
            provider_success=False,
            fallback_used=True,
            error_category=category,
            latency_seconds=time.perf_counter() - started,
        )
    return EvaluationPrediction(
        classification=result,
        provider_success=True,
        fallback_used=False,
        latency_seconds=time.perf_counter() - started,
    )


def _error_category(exc: Exception) -> str:
    return exc.__class__.__name__.lower()


def _record_case(case: ClassificationEvaluationCase, prediction: EvaluationPrediction) -> CaseEvaluationRecord:
    result = prediction.classification
    predicted_priority = result.priority if result is not None else None
    predicted_action = result.requires_action if result is not None else None
    return CaseEvaluationRecord(
        case_id=case.case_id,
        expected_priority=case.expected_priority,
        predicted_priority=predicted_priority,
        expected_requires_action=case.expected_requires_action,
        predicted_requires_action=predicted_action,
        expected_category=case.expected_matched_category,
        reason=result.reason if result is not None else None,
        suggested_action=result.suggested_action if result is not None else None,
        matched_rule=result.matched_rule if result is not None else None,
        correct_priority=(predicted_priority == case.expected_priority) if result is not None else None,
        correct_action=(predicted_action == case.expected_requires_action) if result is not None else None,
        latency_seconds=prediction.latency_seconds,
        prompt_tokens=prediction.prompt_tokens,
        completion_tokens=prediction.completion_tokens,
        total_tokens=prediction.total_tokens,
        provider_success=prediction.provider_success,
        fallback_used=prediction.fallback_used,
        error_category=prediction.error_category,
    )


def _metrics(records: list[CaseEvaluationRecord], elapsed_seconds: float) -> dict:
    scored = [record for record in records if record.predicted_priority is not None]
    matrix = [[0, 0, 0] for _ in PRIORITIES]
    for record in scored:
        matrix[PRIORITIES.index(record.expected_priority)][PRIORITIES.index(record.predicted_priority)] += 1

    expected_actions = [record.expected_requires_action for record in scored]
    predicted_actions = [record.predicted_requires_action for record in scored]
    true_positive = sum(expected and predicted for expected, predicted in zip(expected_actions, predicted_actions))
    true_negative = sum(not expected and not predicted for expected, predicted in zip(expected_actions, predicted_actions))
    false_positive = sum(not expected and predicted for expected, predicted in zip(expected_actions, predicted_actions))
    false_negative = sum(expected and not predicted for expected, predicted in zip(expected_actions, predicted_actions))
    action_precision = _safe_divide(true_positive, true_positive + false_positive)
    action_recall = _safe_divide(true_positive, true_positive + false_negative)

    transitions = Counter(
        f"{record.expected_priority}_to_{record.predicted_priority}"
        for record in scored
        if record.expected_priority != record.predicted_priority
    )
    failures = [record for record in records if record.error_category]
    slices: dict[str, dict] = {}
    by_category: dict[str, list[CaseEvaluationRecord]] = defaultdict(list)
    for record in scored:
        if record.expected_category:
            by_category[record.expected_category].append(record)
    for category, category_records in sorted(by_category.items()):
        action_correct = sum(record.correct_action is True for record in category_records)
        slices[category] = {
            "case_count": len(category_records),
            "priority_accuracy": _safe_divide(
                sum(record.correct_priority is True for record in category_records), len(category_records)
            ),
            "action_accuracy": _safe_divide(action_correct, len(category_records)),
            "action_false_positives": sum(
                record.expected_requires_action is False and record.predicted_requires_action is True
                for record in category_records
            ),
            "action_false_negatives": sum(
                record.expected_requires_action is True and record.predicted_requires_action is False
                for record in category_records
            ),
        }

    provider_attempted = sum(record.provider_success is not None for record in records)
    provider_successes = sum(record.provider_success is True for record in records)
    provider_failures = provider_attempted - provider_successes
    prompt_values = [record.prompt_tokens for record in records if record.prompt_tokens is not None]
    completion_values = [record.completion_tokens for record in records if record.completion_tokens is not None]
    total_values = [record.total_tokens for record in records if record.total_tokens is not None]
    latencies = [record.latency_seconds for record in records if record.latency_seconds is not None]

    def token_total(values):
        return sum(values) if values else None

    return {
        "case_count": len(records),
        "scored_case_count": len(scored),
        "failed_case_count": len(records) - len(scored),
        "priority_accuracy": _safe_divide(
            sum(record.correct_priority is True for record in scored), len(scored)
        ),
        "priority_metrics": {
            label: _label_metrics(matrix, index) for index, label in enumerate(PRIORITIES)
        },
        "priority_confusion_matrix": {
            label: {predicted: matrix[index][column] for column, predicted in enumerate(PRIORITIES)}
            for index, label in enumerate(PRIORITIES)
        },
        "action_accuracy": _safe_divide(true_positive + true_negative, len(scored)),
        "action_precision": action_precision,
        "action_recall": action_recall,
        "action_f1": _safe_divide(2 * action_precision * action_recall, action_precision + action_recall),
        "action_false_positives": false_positive,
        "action_false_negatives": false_negative,
        "high_to_medium": transitions.get("high_to_medium", 0),
        "high_to_low": transitions.get("high_to_low", 0),
        "medium_to_high": transitions.get("medium_to_high", 0),
        "medium_to_low": transitions.get("medium_to_low", 0),
        "low_to_medium": transitions.get("low_to_medium", 0),
        "low_to_high": transitions.get("low_to_high", 0),
        "action_false_negative_case_ids": [
            record.case_id for record in scored
            if record.expected_requires_action and record.predicted_requires_action is False
        ],
        "action_false_positive_case_ids": [
            record.case_id for record in scored
            if not record.expected_requires_action and record.predicted_requires_action is True
        ],
        "request_attempted": provider_attempted,
        "request_successful": provider_successes,
        "request_failed": provider_failures,
        "fallback_count": sum(record.fallback_used for record in records),
        "provider_error_categories": dict(Counter(
            record.error_category for record in records if record.error_category
        )),
        "prompt_tokens": token_total(prompt_values),
        "completion_tokens": token_total(completion_values),
        "total_tokens": token_total(total_values),
        "elapsed_seconds": elapsed_seconds,
        "average_latency_seconds": _safe_divide(sum(latencies), len(latencies)),
        "slices": slices,
    }


def evaluate_run(
    cases: list[ClassificationEvaluationCase],
    classifier: Callable[[NormalizedEmail], ClassificationResult | EvaluationPrediction],
    manifest: RunManifest,
    clock=time.perf_counter,
) -> tuple[RunManifest, tuple[CaseEvaluationRecord, ...], dict]:
    started = clock()
    records = []
    for case in cases:
        try:
            prediction = _normalize_prediction(classifier(case.email))
        except Exception as exc:
            prediction = EvaluationPrediction(
                classification=None,
                provider_success=None,
                error_category=_error_category(exc),
            )
        records.append(_record_case(case, prediction))
    elapsed_seconds = clock() - started
    metrics = _metrics(records, elapsed_seconds)
    return manifest, tuple(records), metrics


def create_manifest(
    dataset_metadata,
    provider: str | None,
    model_id: str | None,
    policy_version: str | None,
    prompt: str | None,
    mode: str,
    run_id: str | None = None,
    timestamp: datetime | None = None,
    git_revision: str | None = None,
) -> RunManifest:
    generated_at = timestamp or datetime.now(timezone.utc)
    if generated_at.tzinfo is None:
        raise ValueError("Evaluation manifest timestamp must be timezone-aware.")
    prompt_hash = hashlib.sha256(prompt.encode("utf-8")).hexdigest() if prompt is not None else None
    if git_revision is None:
        try:
            git_revision = subprocess.run(
                ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True
            ).stdout.strip() or None
        except (OSError, subprocess.SubprocessError):
            git_revision = None
    return RunManifest(
        run_id=run_id or f"{generated_at.strftime('%Y%m%dT%H%M%SZ')}_{uuid4().hex[:8]}",
        timestamp=generated_at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
        dataset_name=dataset_metadata.dataset_name,
        dataset_version=dataset_metadata.dataset_version,
        dataset_hash=dataset_metadata.content_hash,
        case_count=dataset_metadata.case_count,
        provider=provider,
        model_id=model_id,
        policy_version=policy_version,
        prompt_hash=prompt_hash,
        git_revision=git_revision,
        mode=mode,
        holdout=dataset_metadata.is_holdout,
    )


def render_run_report(manifest: RunManifest, records: tuple[CaseEvaluationRecord, ...], metrics: dict) -> str:
    lines = [
        "# Classification Evaluation",
        "",
        "## Run metadata",
        f"- Run ID: `{manifest.run_id}`",
        f"- Dataset: `{manifest.dataset_name}_{manifest.dataset_version}`",
        f"- Dataset hash: `{manifest.dataset_hash}`",
        f"- Cases: {manifest.case_count}",
        f"- Provider/model: `{manifest.provider or 'unavailable'}` / `{manifest.model_id or 'unavailable'}`",
        f"- Policy version: `{manifest.policy_version or 'unavailable'}`",
        f"- Prompt hash: `{manifest.prompt_hash or 'unavailable'}`",
        f"- Mode: `{manifest.mode}`",
        f"- Holdout: `{manifest.holdout}`",
        "",
        "## Headline metrics",
        f"- Scored cases: {metrics['scored_case_count']}/{metrics['case_count']}",
        f"- Priority accuracy: {metrics['priority_accuracy']:.3f}",
        f"- Action precision: {metrics['action_precision']:.3f}",
        f"- Action recall: {metrics['action_recall']:.3f}",
        f"- Action F1: {metrics['action_f1']:.3f}",
        "",
        "## Priority metrics",
        "| Label | Precision | Recall | F1 | Support |",
        "|---|---:|---:|---:|---:|",
    ]
    for label, values in metrics["priority_metrics"].items():
        lines.append(f"| {label} | {values['precision']:.3f} | {values['recall']:.3f} | {values['f1']:.3f} | {values['support']} |")
    lines.extend([
        "",
        "## Action metrics",
        f"- False positives: {metrics['action_false_positives']}",
        f"- False negatives: {metrics['action_false_negatives']}",
        "",
        "## Confusion matrix",
        "| Expected \\ Predicted | High | Medium | Low |",
        "|---|---:|---:|---:|",
    ])
    for expected, row in metrics["priority_confusion_matrix"].items():
        lines.append(f"| {expected} | {row['high']} | {row['medium']} | {row['low']} |")
    lines.extend([
        "",
        "## Product-critical errors",
        f"- High -> Medium: {metrics['high_to_medium']}",
        f"- High -> Low: {metrics['high_to_low']}",
        f"- Medium -> High: {metrics['medium_to_high']}",
        f"- Medium -> Low: {metrics['medium_to_low']}",
        f"- Low -> Medium: {metrics['low_to_medium']}",
        f"- Low -> High: {metrics['low_to_high']}",
        f"- Action false negatives: {', '.join(metrics['action_false_negative_case_ids']) or 'none'}",
        f"- Action false positives: {', '.join(metrics['action_false_positive_case_ids']) or 'none'}",
        "",
        "## Slice analysis",
    ])
    if metrics["slices"]:
        lines.extend(["| Slice | Cases | Priority accuracy | Action accuracy | Action FP | Action FN |", "|---|---:|---:|---:|---:|---:|"])
        for category, values in metrics["slices"].items():
            lines.append(
                f"| {category} | {values['case_count']} | {values['priority_accuracy']:.3f} | "
                f"{values['action_accuracy']:.3f} | {values['action_false_positives']} | {values['action_false_negatives']} |"
            )
    else:
        lines.append("No slice metadata was available.")
    lines.extend([
        "",
        "## Usage / latency",
        f"- Requests attempted/successful/failed: {metrics['request_attempted']}/{metrics['request_successful']}/{metrics['request_failed']}",
        f"- Fallback count: {metrics['fallback_count']}",
        f"- Prompt/completion/total tokens: {metrics['prompt_tokens'] if metrics['prompt_tokens'] is not None else 'unavailable'} / {metrics['completion_tokens'] if metrics['completion_tokens'] is not None else 'unavailable'} / {metrics['total_tokens'] if metrics['total_tokens'] is not None else 'unavailable'}",
        f"- Elapsed seconds: {metrics['elapsed_seconds']:.3f}",
        f"- Average latency seconds: {metrics['average_latency_seconds']:.3f}",
        "",
        "## Remaining mismatches",
    ])
    mismatches = [record for record in records if record.correct_priority is False or record.correct_action is False]
    if mismatches:
        for record in mismatches:
            lines.append(
                f"- `{record.case_id}`: priority {record.expected_priority} -> {record.predicted_priority}; "
                f"action {record.expected_requires_action} -> {record.predicted_requires_action}"
            )
    else:
        lines.append("None.")
    lines.extend(["", "## Provider failures / fallback usage"])
    lines.append(f"- Error categories: {metrics['provider_error_categories'] or 'none'}")
    return "\n".join(lines) + "\n"


def persist_run(
    output_root: str | Path,
    manifest: RunManifest,
    records: tuple[CaseEvaluationRecord, ...],
    metrics: dict,
) -> Path:
    run_directory = Path(output_root) / manifest.run_id
    run_directory.mkdir(parents=True, exist_ok=False)
    (run_directory / "manifest.json").write_text(json.dumps(asdict(manifest), indent=2) + "\n", encoding="utf-8")
    with (run_directory / "predictions.jsonl").open("w", encoding="utf-8", newline="\n") as output:
        for record in records:
            output.write(json.dumps(asdict(record), sort_keys=True) + "\n")
    (run_directory / "metrics.json").write_text(json.dumps(metrics, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (run_directory / "report.md").write_text(render_run_report(manifest, records, metrics), encoding="utf-8")
    return run_directory
