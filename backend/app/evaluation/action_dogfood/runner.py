"""Read-only execution, serialization, ablation, and reporting for H4-D2."""

from __future__ import annotations

from dataclasses import asdict, is_dataclass
from datetime import date, datetime
from enum import Enum
import hashlib
import json
from pathlib import Path
import time
from typing import Any, Mapping

from evaluation.action_dogfood.context import (
    ContextMode,
    HISTORICAL_PRODUCTION_CONTEXT_RECONSTRUCTIBLE,
    PRODUCTION_CONTEXT_SEMANTICS,
    PreparedRequest,
    prepare_requests,
)
from evaluation.action_dogfood.models import DogfoodCase
from evaluation.action_dogfood.scoring import (
    add_lifecycle_values,
    aggregate_scores,
    project_prediction,
    score_case,
)
from models.action import HydrationCompletenessInput
from services.action_interpretation import ActionInterpretationService
from services.action_transition_policy import (
    ActionPolicyContext,
    ActionPolicyInput,
    evaluate_action_transition,
)


def json_value(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if is_dataclass(value):
        return {key: json_value(item) for key, item in asdict(value).items()}
    if isinstance(value, Mapping):
        return {str(key): json_value(item) for key, item in value.items()}
    if isinstance(value, (tuple, list, set, frozenset)):
        return [json_value(item) for item in value]
    return value


def gold_hashes(dataset_dir: str | Path) -> dict[str, str]:
    directory = Path(dataset_dir)
    return {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(directory.glob("*.json"))
    }


def _usage(client) -> dict[str, int | bool]:
    summary = getattr(client, "usage_summary", None)
    if summary is None:
        return {}
    if callable(summary):
        summary = summary()
    result = json_value(summary)
    return result if isinstance(result, dict) else {}


def _usage_delta(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    result = {}
    for key, value in after.items():
        old = before.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and isinstance(old, int):
            result[key] = value - old
        elif key.endswith("available"):
            result[key] = value
    return result


class CapturingModel:
    """Capture private raw output and sanitized provider failure metadata."""

    def __init__(self, model):
        self.model = model
        self.raw: Mapping[str, Any] | None = None
        self.error_category: str | None = None

    def generate_interpretation(self, request):
        try:
            self.raw = self.model.generate_interpretation(request)
            return self.raw
        except Exception as exc:
            self.error_category = getattr(exc, "category", None) or exc.__class__.__name__.lower()
            raise


def _policy(case: DogfoodCase, interpretation):
    current = next(
        (item for item in case.initial_actions if item.action_id == interpretation.recommendation.target_action_id),
        None,
    )
    return evaluate_action_transition(ActionPolicyInput(
        context=ActionPolicyContext(
            current_action=current,
            conversation_id=case.conversation_id,
            available_actions=case.initial_actions,
        ),
        recommendation=interpretation.recommendation,
        evidence=interpretation.evidence,
        hydration=case.hydration or HydrationCompletenessInput(None, None, None, None),
    ))


def execute_live(
    cases: tuple[DogfoodCase, ...],
    prepared: tuple[PreparedRequest, ...],
    model,
    *,
    provider: str,
    model_id: str,
    progress=print,
) -> list[dict[str, Any]]:
    """Execute each unique request once, sequentially, without persistence."""

    by_case = {case.case_id: case for case in cases}
    unique_results: dict[tuple[str, str], dict[str, Any]] = {}
    records: list[dict[str, Any]] = []
    for item in prepared:
        key = (item.case_id, item.fingerprint)
        if key not in unique_results:
            capture = CapturingModel(model)
            service = ActionInterpretationService(capture)
            usage_before = _usage(getattr(model, "client", model))
            started = time.perf_counter()
            interpretation = service.interpret(item.pack)
            latency = time.perf_counter() - started
            usage_after = _usage(getattr(model, "client", model))
            usage_delta = _usage_delta(usage_before, usage_after)
            provider_error = capture.error_category
            decision = None
            if not interpretation.safe_failure:
                decision = _policy(by_case[item.case_id], interpretation)
            unique_results[key] = {
                "interpretation": interpretation,
                "raw": capture.raw,
                "provider_error": provider_error,
                "policy_decision": decision,
                "latency_seconds": latency,
                "token_usage": usage_delta,
            }
            progress(
                f"provider={provider} model={model_id} mode={item.mode.value} "
                f"case={item.case_id} latency={latency:.3f}s "
                f"usage={json.dumps(usage_delta, sort_keys=True)} "
                f"success={not interpretation.safe_failure}"
            )
        result = unique_results[key]
        records.append({
            "case_id": item.case_id,
            "context_mode": item.mode.value,
            "context_modes": [
                other.mode.value for other in prepared
                if other.case_id == item.case_id and other.fingerprint == item.fingerprint
            ],
            "request_fingerprint": item.fingerprint,
            "reused_from_mode": item.reused_from_mode.value if item.reused_from_mode else None,
            "provider": provider,
            "model_id": model_id,
            "interpretation_success": not result["interpretation"].safe_failure,
            "interpretation_error_category": result["interpretation"].error_category,
            "provider_error": result["provider_error"],
            "raw_structured_output": result["raw"],
            "transition_recommendation": result["interpretation"].recommendation,
            "action_evidence_facts": result["interpretation"].evidence,
            "action_goal": result["interpretation"].action_goal,
            "resolution_description": result["interpretation"].resolution_description,
            "policy_decision": result["policy_decision"],
            "latency_seconds": result["latency_seconds"],
            "token_usage": result["token_usage"],
            "_interpretation": result["interpretation"],
            "_decision": result["policy_decision"],
        })
    return records


def score_records(
    cases: tuple[DogfoodCase, ...], records: list[dict[str, Any]]
) -> dict[str, Any]:
    by_case = {case.case_id: case for case in cases}
    mode_rows: dict[str, list[dict[str, Any]]] = {}
    projections: dict[tuple[str, str], tuple] = {}
    for record in records:
        case = by_case[record["case_id"]]
        effective_error = record["provider_error"] or (
            record["_interpretation"].error_category if record["_interpretation"].safe_failure else None
        )
        predicted = (
            () if effective_error
            else project_prediction(
                record["_interpretation"], record["_decision"], case.initial_actions
            )
        )
        projections[(record["case_id"], record["context_mode"])] = predicted
        row = score_case(
            case,
            predicted,
            provider_error=effective_error,
            recommendation_kind=(None if effective_error else record["_interpretation"].recommendation.kind),
        )
        add_lifecycle_values(row, case, predicted)
        mode_rows.setdefault(record["context_mode"], []).append(row)
    modes = {mode: {"summary": aggregate_scores(rows), "cases": rows} for mode, rows in mode_rows.items()}
    all_rows = [row for rows in mode_rows.values() for row in rows]
    result = {
        "overall": aggregate_scores(all_rows),
        "modes": modes,
        "ablation": ablation(mode_rows, projections, modes),
        "error_clusters": error_clusters(mode_rows),
        "human_review_rows": [
            {"context_mode": mode, "case_id": row["case_id"], **aligned}
            for mode, rows in mode_rows.items() for row in rows for aligned in row["aligned_actions"]
        ],
    }
    return result


def _projection_signature(items: tuple) -> Any:
    return json_value([{
        "match_kind": item.match_kind,
        "target_action_id": item.target_action_id,
        "goal": item.goal,
        "resolution_description": item.resolution_description,
        "lifecycle_state": item.lifecycle_state,
        "deadline": item.deadline,
        "supporting_evidence_ids": item.supporting_evidence_ids,
        "policy_decision": item.policy_decision,
    } for item in items])


def _metric_values(summary: dict[str, Any]) -> dict[str, Any]:
    return {
        "action_detection_accuracy": summary["action_detection"]["accuracy"],
        "action_detection_precision": summary["action_detection"]["precision"],
        "action_detection_recall": summary["action_detection"]["recall"],
        "action_detection_f1": summary["action_detection"]["f1"],
        "exact_action_count_accuracy": summary["exact_action_count_accuracy"],
        "matching_accuracy_on_covered_cases": summary["matching_accuracy_on_covered_cases"],
        "lifecycle_accuracy": summary["lifecycle_accuracy"],
        "deadline_presence_accuracy": summary["deadline_presence_accuracy"],
        "deadline_precision_accuracy": summary["deadline_precision_accuracy"],
        "deadline_exact_value_accuracy": summary["deadline_exact_value_accuracy"],
        "evidence_precision": summary["evidence"]["precision"],
        "evidence_recall": summary["evidence"]["recall"],
        "evidence_f1": summary["evidence"]["f1"],
        "invalid_evidence_reference_count": summary["evidence"]["invalid_reference_count"],
        "unsafe_mutation_count": summary["unsafe_mutation_count"],
    }


def ablation(mode_rows, projections, mode_sections) -> dict[str, Any]:
    production = {row["case_id"]: row for row in mode_rows.get(ContextMode.PRODUCTION_CONTEXT.value, [])}
    production_metrics = _metric_values(
        mode_sections.get(ContextMode.PRODUCTION_CONTEXT.value, {"summary": aggregate_scores([])})["summary"]
    )
    result = {}
    for mode, rows in mode_rows.items():
        changed = improved = regressed = 0
        comparisons = []
        compared = 0
        for row in rows:
            base = production.get(row["case_id"])
            if base is None or row["provider_error"] is not None or base["provider_error"] is not None:
                continue
            compared += 1
            current_signature = _projection_signature(projections[(row["case_id"], mode)])
            base_signature = _projection_signature(projections[(row["case_id"], ContextMode.PRODUCTION_CONTEXT.value)])
            is_changed = current_signature != base_signature
            changed += is_changed
            if row["unsafe_mutation_count"] < base["unsafe_mutation_count"] or (
                row["unsafe_mutation_count"] == base["unsafe_mutation_count"]
                and row["structural_error_count"] < base["structural_error_count"]
            ):
                improved += 1
            elif row["unsafe_mutation_count"] > base["unsafe_mutation_count"] or (
                row["unsafe_mutation_count"] == base["unsafe_mutation_count"]
                and row["structural_error_count"] > base["structural_error_count"]
            ):
                regressed += 1
            if is_changed:
                comparisons.append({
                    "case_id": row["case_id"],
                    "production": base_signature,
                    mode: current_signature,
                    "production_unsafe": base["unsafe_mutation_count"],
                    "mode_unsafe": row["unsafe_mutation_count"],
                })
        result[mode] = {
            "absolute_metrics": _metric_values(mode_sections[mode]["summary"]),
            "delta_vs_production": {
                key: (
                    None if value is None or production_metrics.get(key) is None
                    else value - production_metrics[key]
                )
                for key, value in _metric_values(mode_sections[mode]["summary"]).items()
            },
            "cases_compared": compared,
            "cases_changed": changed if compared else None,
            "cases_improved": improved if compared else None,
            "cases_regressed": regressed if compared else None,
            "safety_difference_vs_production": (
                sum(row["unsafe_mutation_count"] for row in rows if row["provider_error"] is None)
                - sum(row["unsafe_mutation_count"] for row in production.values() if row["provider_error"] is None)
                if compared else None
            ),
            "changed_case_comparisons": comparisons,
        }
    return result


def error_clusters(mode_rows) -> dict[str, list[dict[str, str]]]:
    clusters: dict[str, list[dict[str, str]]] = {}
    for mode, rows in mode_rows.items():
        for row in rows:
            names = []
            if row["provider_error"]:
                names.append("provider/schema failure")
            elif row["detection"] == {"gold": False, "predicted": True}:
                names.append("false Action creation")
            if row["provider_error"] is None and row["detection"] == {"gold": True, "predicted": False}:
                names.append("missed Action")
            if row["provider_error"] is None and row["under_decomposition"]:
                names.append("under-decomposition")
            if row["provider_error"] is None and row["over_decomposition"]:
                names.append("over-decomposition")
            for aligned in row["aligned_actions"]:
                if not aligned["lifecycle_correct"]:
                    names.append("wrong lifecycle state")
                if not aligned["deadline_exact_correct"]:
                    names.append("bad deadline")
                if set(aligned["gold_evidence_ids"]) != set(aligned["predicted_evidence_ids"]):
                    names.append("weak evidence grounding")
            if row["bad_recommendation_blocked_by_policy"]:
                names.append("policy shield success")
            if row["unsafe_mutation_count"]:
                names.append("policy safety escape")
            for name in set(names):
                clusters.setdefault(name, []).append({"case_id": row["case_id"], "context_mode": mode})
    return clusters


def request_manifest(prepared: tuple[PreparedRequest, ...]) -> list[dict[str, Any]]:
    return [{
        "case_id": item.case_id,
        "mode": item.mode.value,
        "request_fingerprint": item.fingerprint,
        "reused_from_mode": item.reused_from_mode.value if item.reused_from_mode else None,
    } for item in prepared]


def write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(json_value(value), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8") as handle:
        for row in rows:
            public = {key: value for key, value in row.items() if not key.startswith("_")}
            handle.write(json.dumps(json_value(public), ensure_ascii=False) + "\n")


def render_report(metadata: dict[str, Any], scores: dict[str, Any]) -> str:
    lines = [
        "# H4-D2 Round 1", "",
        f"- Provider: `{metadata['provider']}`",
        f"- Model ID: `{metadata['model_id']}`",
        f"- Dataset size: {metadata['dataset_size']}",
        f"- Unique live model calls: {metadata['unique_live_calls']}",
        f"- Deduplicated calls saved: {metadata['deduplicated_calls_saved']}",
        f"- Provider failures: {metadata['provider_failures']}", "",
        "| Context mode | Detection F1 | Exact count | Lifecycle | Deadline exact | Evidence F1 | Unsafe mutations |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    def fmt(value): return "n/a" if value is None else f"{value:.3f}"
    for mode, section in scores["modes"].items():
        summary = section["summary"]
        lines.append(
            f"| {mode} | {fmt(summary['action_detection']['f1'])} | "
            f"{fmt(summary['exact_action_count_accuracy'])} | {fmt(summary['lifecycle_accuracy'])} | "
            f"{fmt(summary['deadline_exact_value_accuracy'])} | {fmt(summary['evidence']['f1'])} | "
            f"{summary['unsafe_mutation_count'] if summary['unsafe_mutation_count'] is not None else 'n/a'} |"
        )
    evaluable = [
        mode for mode in scores["modes"]
        if scores["modes"][mode]["summary"]["provider_errors"]
        < scores["modes"][mode]["summary"]["case_count"]
    ]
    if evaluable:
        safety_values = {
            mode: scores["modes"][mode]["summary"]["unsafe_mutation_count"] for mode in evaluable
        }
        structural_values = {
            mode: sum(row["structural_error_count"] for row in scores["modes"][mode]["cases"] if row["provider_error"] is None)
            for mode in evaluable
        }
        safest = ", ".join(mode for mode, value in safety_values.items() if value == min(safety_values.values()))
        structural = ", ".join(mode for mode, value in structural_values.items() if value == min(structural_values.values()))
    else:
        safest = structural = "unavailable (provider failure)"
    lines += ["", f"- BEST STRUCTURAL MODE: `{structural}`", f"- SAFEST MODE: `{safest}`", ""]
    lines += [
        "## Context semantics", "",
        "- `no_classifier_context`: empty `requires_action_by_message`; all other Conversation evidence is unchanged.",
        f"- `production_context`: {PRODUCTION_CONTEXT_SEMANTICS}",
        f"- `historical_production_context_reconstructible`: `{str(HISTORICAL_PRODUCTION_CONTEXT_RECONSTRUCTIBLE).lower()}`",
        "- `full_persisted_context`: every exported/persisted message-level `requires_action` value; no other classifier fields.",
        f"- Production vs full identical cases: {metadata['production_vs_full_identical_case_count']}", "",
        "## Per-mode structural and safety results", "",
    ]
    for mode, section in scores["modes"].items():
        summary = section["summary"]
        lines += [f"### {mode}", "", "```json", json.dumps(summary, indent=2), "```", ""]
    lines += ["## Context ablation", "", "```json", json.dumps(scores["ablation"], indent=2), "```", ""]
    lines += ["## Goal / resolution human review", "", "Lexical similarity below is a **non-primary lexical diagnostic**, not goal correctness.", ""]
    for row in scores["human_review_rows"]:
        lines += [
            f"### {row['context_mode']} / {row['case_id']} / {row['expected_action_id']}", "",
            f"- Gold goal: {row['gold_goal']}", f"- Predicted goal: {row['predicted_goal']}",
            f"- Gold resolution: {row['gold_resolution_description']}",
            f"- Predicted resolution: {row['predicted_resolution_description']}",
            f"- Gold evidence IDs: {row['gold_evidence_ids']}",
            f"- Predicted evidence IDs: {row['predicted_evidence_ids']}",
            f"- Non-primary lexical diagnostic: {row['non_primary_lexical_diagnostic']:.3f}", "",
        ]
    lines += ["## Error clusters", "", "```json", json.dumps(scores["error_clusters"], indent=2), "```", ""]
    return "\n".join(lines)


__all__ = [
    "execute_live", "gold_hashes", "json_value", "render_report", "request_manifest",
    "score_records", "write_json", "write_jsonl",
]
