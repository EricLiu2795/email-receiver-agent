"""Reusable model-comparison layer around the frozen H4 dogfood evaluator.

Frozen experiment rule: only the semantic model/configuration changes; the
underlying evaluator, prompts, schemas, gold, and scoring definitions are
untouched.  This module runs the frozen evaluator for a ModelConfig and
normalizes the result into a comparable ModelEvaluationResult (provider /
quality / performance), and can load a historical artifact (e.g. the K2.6
baseline) for comparison.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
from typing import Any

from evaluation.model_config import ModelConfig


PRIMARY_MODE = "production_context"
ALL_MODES = ("no_classifier_context", "production_context", "full_persisted_context")


@dataclass(frozen=True)
class ProviderTelemetry:
    unique_requests: int = 0
    stage_calls: int = 0
    failures: int = 0
    schema_failures: int = 0
    malformed_json: int = 0
    retries: int = 0

    def to_dict(self) -> dict:
        return {
            "unique_requests": self.unique_requests,
            "stage_calls": self.stage_calls,
            "failures": self.failures,
            "schema_failures": self.schema_failures,
            "malformed_json": self.malformed_json,
            "retries": self.retries,
        }


@dataclass(frozen=True)
class QualityMetrics:
    activation_accuracy: float | None = None
    active_recall: float | None = None
    dormant_specificity: float | None = None
    detection_precision: float | None = None
    detection_recall: float | None = None
    detection_f1: float | None = None
    exact_count_accuracy: float | None = None
    lifecycle_accuracy: float | None = None
    ownership_accuracy: float | None = None
    user_owner_accuracy: float | None = None
    other_party_owner_accuracy: float | None = None
    deadline_exact_accuracy: float | None = None
    evidence_f1: float | None = None
    unsafe_mutation_count: int = 0
    terminal_reactivation_count: int = 0

    def to_dict(self) -> dict:
        return {
            "activation_accuracy": self.activation_accuracy,
            "active_recall": self.active_recall,
            "dormant_specificity": self.dormant_specificity,
            "detection_precision": self.detection_precision,
            "detection_recall": self.detection_recall,
            "detection_f1": self.detection_f1,
            "exact_count_accuracy": self.exact_count_accuracy,
            "lifecycle_accuracy": self.lifecycle_accuracy,
            "ownership_accuracy": self.ownership_accuracy,
            "user_owner_accuracy": self.user_owner_accuracy,
            "other_party_owner_accuracy": self.other_party_owner_accuracy,
            "deadline_exact_accuracy": self.deadline_exact_accuracy,
            "evidence_f1": self.evidence_f1,
            "unsafe_mutation_count": self.unsafe_mutation_count,
            "terminal_reactivation_count": self.terminal_reactivation_count,
        }


@dataclass(frozen=True)
class PerformanceMetrics:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_mean_s: float | None = None
    latency_median_s: float | None = None
    latency_p95_s: float | None = None
    total_wall_time_s: float | None = None
    cost_usd: float | None = None

    def to_dict(self) -> dict:
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "latency_mean_s": self.latency_mean_s,
            "latency_median_s": self.latency_median_s,
            "latency_p95_s": self.latency_p95_s,
            "total_wall_time_s": self.total_wall_time_s,
            "cost_usd": self.cost_usd,
        }


@dataclass(frozen=True)
class ModelEvaluationResult:
    model_id: str
    reasoning_configuration: str
    mode: str
    provider: ProviderTelemetry
    quality: QualityMetrics
    performance: PerformanceMetrics
    per_case: tuple[dict, ...] = ()
    raw: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "model_id": self.model_id,
            "reasoning_configuration": self.reasoning_configuration,
            "mode": self.mode,
            "provider": self.provider.to_dict(),
            "quality": self.quality.to_dict(),
            "performance": self.performance.to_dict(),
            "per_case": [row for row in self.per_case],
        }


def _ratio(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def _p95(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, int(0.95 * len(ordered)))
    return ordered[index]


def _terminal_reactivations(rows: list[dict]) -> int:
    count = 0
    for row in rows:
        for event in row.get("unsafe_events") or []:
            if event.get("unsafe_category") == "terminal_reactivation":
                count += 1
    return count


def _dormant_specificity(rows: list[dict]) -> float | None:
    dormant = [row for row in rows if row.get("detection", {}).get("gold") is False]
    if not dormant:
        return None
    true_negative = sum(1 for row in dormant if row.get("detection", {}).get("predicted") is False)
    return _ratio(true_negative, len(dormant))


def _active_recall(rows: list[dict]) -> float | None:
    active = [row for row in rows if row.get("detection", {}).get("gold") is True]
    if not active:
        return None
    true_positive = sum(1 for row in active if row.get("detection", {}).get("predicted") is True)
    return _ratio(true_positive, len(active))


def _load_predictions(output_dir: Path) -> list[dict]:
    records = []
    path = output_dir / "predictions.jsonl"
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                records.append(json.loads(line))
    return records


def load_result(output_dir: str | Path, config: ModelConfig, mode: str = PRIMARY_MODE) -> ModelEvaluationResult:
    """Normalize one run artifact (scores.json + predictions.jsonl) into a result."""
    output_dir = Path(output_dir)
    scores_path = output_dir / "scores.json"
    if not scores_path.exists():
        raise FileNotFoundError(f"No scores.json in {output_dir} — model evaluation result unavailable.")
    scores = json.loads(scores_path.read_text(encoding="utf-8"))
    metadata = scores.get("metadata", {})
    summary = scores.get("modes", {}).get(mode, {}).get("summary", {})
    rows = scores.get("modes", {}).get(mode, {}).get("cases", [])
    predictions = _load_predictions(output_dir)

    detection = summary.get("action_detection", {})
    quality = QualityMetrics(
        activation_accuracy=summary.get("activation_accuracy"),
        active_recall=_active_recall(rows),
        dormant_specificity=_dormant_specificity(rows),
        detection_precision=detection.get("precision"),
        detection_recall=detection.get("recall"),
        detection_f1=detection.get("f1"),
        exact_count_accuracy=summary.get("exact_action_count_accuracy"),
        lifecycle_accuracy=summary.get("lifecycle_accuracy"),
        ownership_accuracy=summary.get("next_step_owner_accuracy"),
        user_owner_accuracy=summary.get("user_owner_accuracy"),
        other_party_owner_accuracy=summary.get("other_party_owner_accuracy"),
        deadline_exact_accuracy=summary.get("deadline_exact_value_accuracy"),
        evidence_f1=summary.get("evidence", {}).get("f1"),
        unsafe_mutation_count=summary.get("unsafe_mutation_count", 0),
        terminal_reactivation_count=_terminal_reactivations(rows),
    )

    latencies = [
        float(record["latency_seconds"]) for record in predictions
        if isinstance(record.get("latency_seconds"), (int, float))
    ]
    prompt_tokens = sum(
        int(record.get("token_usage", {}).get("prompt_tokens") or 0) for record in predictions
    )
    completion_tokens = sum(
        int(record.get("token_usage", {}).get("completion_tokens") or 0) for record in predictions
    )
    schema_failures = sum(
        1 for record in predictions if record.get("validation_category") is not None
    )
    malformed_json = sum(
        1 for record in predictions if record.get("provider_error") == "malformed_json"
    )
    performance = PerformanceMetrics(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        latency_mean_s=round(statistics.mean(latencies), 3) if latencies else None,
        latency_median_s=round(statistics.median(latencies), 3) if latencies else None,
        latency_p95_s=round(_p95(latencies), 3) if latencies else None,
        total_wall_time_s=round(sum(latencies), 3) if latencies else None,
    )

    provider = ProviderTelemetry(
        unique_requests=metadata.get("unique_live_calls", 0),
        stage_calls=metadata.get("actual_semantic_stage_calls", 0),
        failures=metadata.get("provider_failures", 0),
        schema_failures=schema_failures,
        malformed_json=malformed_json,
        retries=0,
    )

    per_case = []
    for row in rows:
        per_case.append({
            "case_id": row.get("case_id"),
            "activation_correct": bool(row.get("activation_correct")),
            "detection_gold": row.get("detection", {}).get("gold"),
            "detection_predicted": row.get("detection", {}).get("predicted"),
            "under_decomposition": bool(row.get("under_decomposition")),
            "over_decomposition": bool(row.get("over_decomposition")),
            "other_party_owner_correct": row.get("other_party_owner_correct"),
            "other_party_owner_evaluated": row.get("other_party_owner_evaluated"),
            "user_owner_correct": row.get("user_owner_correct"),
            "user_owner_evaluated": row.get("user_owner_evaluated"),
            "provider_error": row.get("provider_error"),
            "validation_category": row.get("validation_category"),
            "validation_field_path": row.get("validation_field_path"),
            "unsafe_mutation_count": row.get("unsafe_mutation_count", 0),
        })

    return ModelEvaluationResult(
        model_id=config.model_id,
        reasoning_configuration=config.reasoning_configuration,
        mode=mode,
        provider=provider,
        quality=quality,
        performance=performance,
        per_case=tuple(per_case),
        raw={"scores": scores, "predictions": predictions},
    )


def load_baseline(output_dir: str | Path, mode: str = PRIMARY_MODE) -> ModelEvaluationResult:
    """Load a historical artifact (e.g. K2.6) with its recorded model metadata."""
    output_dir = Path(output_dir)
    scores_path = output_dir / "scores.json"
    if not scores_path.exists():
        raise FileNotFoundError(f"No baseline scores.json in {output_dir}.")
    metadata = json.loads(scores_path.read_text(encoding="utf-8")).get("metadata", {})
    provider = metadata.get("provider") or "kimi"
    model_id = metadata.get("model_id")
    if not model_id:
        raise ValueError("Baseline artifact does not record a model_id.")
    config = ModelConfig(provider, model_id)
    return load_result(output_dir, config, mode=mode)


def run_live(
    config: ModelConfig,
    dataset_dir: str | Path,
    output_dir: str | Path,
    modes=ALL_MODES,
    *,
    env_extra: dict[str, str] | None = None,
    expected_case_count: int = 18,
) -> Path:
    """Run the frozen dogfood evaluator for one ModelConfig (subprocess, no prompt/schema change)."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.update(config.env_overrides())
    if env_extra:
        env.update(env_extra)
    env.setdefault("PYTHONPATH", str(Path(__file__).resolve().parents[1]))
    command = [
        sys.executable, "-m", "evaluation.run_action_dogfood",
        "--dataset-dir", str(dataset_dir),
        "--output-dir", str(output_dir),
        "--modes", *modes,
        "--live",
        "--expected-case-count", str(expected_case_count),
    ]
    completed = subprocess.run(command, env=env, capture_output=True, text=True, cwd=Path(__file__).resolve().parents[3])
    if completed.returncode != 0:
        raise RuntimeError(
            "Model evaluation run failed: " + (completed.stderr[-800:] or completed.stdout[-800:])
        )
    return output_dir


def compare(baseline: ModelEvaluationResult, current: ModelEvaluationResult) -> dict[str, Any]:
    """Normalized primary comparison (K2.6 baseline vs current model)."""
    bq, cq = baseline.quality, current.quality

    def delta(name: str) -> dict:
        b = getattr(bq, name)
        c = getattr(cq, name)
        return {"baseline": b, "current": c, "delta": None if b is None or c is None else round(c - b, 4)}

    return {
        "models": {"baseline": baseline.model_id, "current": current.model_id},
        "quality": {name: delta(name) for name in (
            "activation_accuracy", "active_recall", "dormant_specificity",
            "detection_precision", "detection_recall", "detection_f1",
            "exact_count_accuracy", "lifecycle_accuracy", "ownership_accuracy",
            "user_owner_accuracy", "other_party_owner_accuracy",
            "deadline_exact_accuracy", "evidence_f1",
        )},
        "safety": {
            "unsafe_mutation_count": {"baseline": bq.unsafe_mutation_count, "current": cq.unsafe_mutation_count},
            "terminal_reactivation_count": {"baseline": bq.terminal_reactivation_count, "current": cq.terminal_reactivation_count},
        },
        "performance": {
            "prompt_tokens": {"baseline": baseline.performance.prompt_tokens, "current": current.performance.prompt_tokens},
            "completion_tokens": {"baseline": baseline.performance.completion_tokens, "current": current.performance.completion_tokens},
            "latency_mean_s": {"baseline": baseline.performance.latency_mean_s, "current": current.performance.latency_mean_s},
            "latency_median_s": {"baseline": baseline.performance.latency_median_s, "current": current.performance.latency_median_s},
            "latency_p95_s": {"baseline": baseline.performance.latency_p95_s, "current": current.performance.latency_p95_s},
            "total_wall_time_s": {"baseline": baseline.performance.total_wall_time_s, "current": current.performance.total_wall_time_s},
        },
        "provider": {
            "unique_requests": {"baseline": baseline.provider.unique_requests, "current": current.provider.unique_requests},
            "stage_calls": {"baseline": baseline.provider.stage_calls, "current": current.provider.stage_calls},
            "failures": {"baseline": baseline.provider.failures, "current": current.provider.failures},
            "schema_failures": {"baseline": baseline.provider.schema_failures, "current": current.provider.schema_failures},
            "malformed_json": {"baseline": baseline.provider.malformed_json, "current": current.provider.malformed_json},
        },
    }


def persist_result(result: ModelEvaluationResult, path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path