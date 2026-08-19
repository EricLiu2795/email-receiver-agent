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
    ConversationPrediction,
    add_lifecycle_values,
    aggregate_scores,
    project_d3_predictions,
    score_conversation_prediction,
)
from services.action_semantics import (
    decide_materializations,
    evaluate_activation,
    resolve_process_identities,
)
from services.action_semantics_interpretation import (
    ActionSemanticsInterpreter,
    ActionSemanticsInterpretationError,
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
    """Capture raw outputs from each staged D3 semantic call."""

    def __init__(self, model):
        self.model = model
        self.raw: dict[str, Any] = {}
        self.error_category: str | None = None
        self.stage_call_count = 0
        self.stage_call_counts: dict[str, int] = {}

    def _call(self, stage: str, method_name: str, request):
        self.stage_call_count += 1
        self.stage_call_counts[stage] = self.stage_call_counts.get(stage, 0) + 1
        try:
            value = getattr(self.model, method_name)(request)
            self.raw[stage] = value
            return value
        except Exception as exc:
            self.error_category = getattr(exc, "category", None) or exc.__class__.__name__.lower()
            raise

    def generate_action_activation(self, request):
        return self._call("activation", "generate_action_activation", request)

    def generate_process_discovery(self, request):
        return self._call("process_discovery", "generate_process_discovery", request)

    def generate_action_identity(self, request):
        return self._call("identity_matching", "generate_action_identity", request)


def _meaningful_message_count(messages) -> int:
    return sum(bool(item.subject.strip() or item.body.strip()) for item in messages)


def execute_live(
    cases: tuple[DogfoodCase, ...],
    prepared: tuple[PreparedRequest, ...],
    model,
    *,
    provider: str,
    model_id: str,
    progress=print,
    activation_window: str | None = None,
    window_instructions: str | None = None,
) -> list[dict[str, Any]]:
    """Execute each unique request once, sequentially, without persistence."""

    by_case = {case.case_id: case for case in cases}
    unique_results: dict[tuple[str, str], dict[str, Any]] = {}
    records: list[dict[str, Any]] = []
    for item in prepared:
        key = (item.case_id, item.fingerprint)
        if key not in unique_results:
            capture = CapturingModel(model)
            usage_before = _usage(getattr(model, "client", model))
            started = time.perf_counter()
            case = by_case[item.case_id]
            activation_value = None
            processes = ()
            decisions = ()
            validation_diagnostic = None
            provider_error = None
            window_trace = None
            try:
                interpreter = ActionSemanticsInterpreter(capture)
                messages = tuple(item.pack.messages)
                active_actions = tuple(item.pack.active_actions)
                meaningful_count = _meaningful_message_count(messages)
                activation_value = True if active_actions else None
                if not active_actions:
                    meaningful = tuple(
                        message for message in messages
                        if message.subject.strip() or message.body.strip()
                    )
                    if activation_window is None:
                        activation_facts = interpreter.assess_activation(
                            case.conversation_id,
                            meaningful[-1] if meaningful else messages[-1],
                        ) if messages else None
                    else:
                        from evaluation.activation_window import (
                            WINDOW_ACTIVATION_INSTRUCTIONS,
                            select_window,
                        )
                        window = select_window(messages, activation_window)
                        window_trace = {
                            "window_variant": activation_window,
                            "window_message_count": len(window),
                            "evidence_ids": [item.id for item in window],
                            "directions": [item.direction.value for item in window],
                        }
                        activation_facts = interpreter.assess_activation_window(
                            case.conversation_id,
                            window,
                            instructions=window_instructions or WINDOW_ACTIVATION_INSTRUCTIONS,
                        ) if window else None
                    activation = evaluate_activation(
                        activation_facts, meaningful_count
                    ) if activation_facts is not None else None
                    activation_value = activation.activate if activation is not None else None
                    processes = (
                        interpreter.discover_processes(
                            case.conversation_id, messages, item.pack.hydration
                        )
                        if activation and activation.activate else ()
                    )
                elif active_actions:
                    processes = interpreter.discover_processes(
                        case.conversation_id, messages, item.pack.hydration
                    )
                proposed_matches = (
                    interpreter.match_identities(
                        case.conversation_id,
                        messages,
                        processes,
                        active_actions,
                        item.pack.hydration,
                    ) if active_actions and processes else ()
                )
                identities = resolve_process_identities(
                    processes,
                    active_actions,
                    proposed_matches,
                    conversation_id=case.conversation_id,
                    conversation_evidence_ids=tuple(message.id for message in messages),
                )
                decisions = decide_materializations(
                    processes,
                    identities,
                    case.initial_actions,
                    conversation_id=case.conversation_id,
                )
                predicted_actions = project_d3_predictions(
                    processes, identities, decisions
                )
                prediction = ConversationPrediction(
                    case.conversation_id,
                    predicted_actions,
                    recommendation_kind=(
                        predicted_actions[0].match_kind
                        if len(predicted_actions) == 1 else None
                    ),
                    activation=activation_value,
                    processes=processes,
                    materialization_decisions=decisions,
                )
                interpretation_success = True
                interpretation_error = None
            except ActionSemanticsInterpretationError as exc:
                diagnostic = exc.diagnostic
                prediction = ConversationPrediction(
                    case.conversation_id,
                    (),
                    activation=activation_value,
                    processes=processes,
                    materialization_decisions=decisions,
                )
                predicted_actions = ()
                interpretation_success = False
                interpretation_error = diagnostic.category
                if diagnostic.field_path is not None:
                    # Local semantic validation failure (provider call succeeded).
                    validation_diagnostic = diagnostic
                    provider_error = "validation:" + diagnostic.category
                else:
                    # Provider/transport failure wrapped at the model boundary.
                    validation_diagnostic = None
                    provider_error = capture.error_category or diagnostic.category
            except Exception:
                provider_error = capture.error_category or "runtimeerror"
                prediction = ConversationPrediction(
                    case.conversation_id,
                    (),
                    activation=activation_value,
                    processes=processes,
                    materialization_decisions=decisions,
                )
                predicted_actions = ()
                interpretation_success = False
                interpretation_error = capture.error_category or "runtimeerror"
            latency = time.perf_counter() - started
            usage_after = _usage(getattr(model, "client", model))
            usage_delta = _usage_delta(usage_before, usage_after)
            unique_results[key] = {
                "prediction": prediction,
                "raw": capture.raw or None,
                "provider_error": provider_error,
                "latency_seconds": latency,
                "token_usage": usage_delta,
                "interpretation_success": interpretation_success,
                "interpretation_error": interpretation_error,
                "semantic_stage_call_count": capture.stage_call_count,
                "semantic_stage_call_counts": dict(capture.stage_call_counts),
                "semantic_stage": validation_diagnostic.stage.value if validation_diagnostic else None,
                "validation_category": validation_diagnostic.category if validation_diagnostic else None,
                "validation_field_path": validation_diagnostic.field_path if validation_diagnostic else None,
                "validation_expected": validation_diagnostic.expected_constraint if validation_diagnostic else None,
                "validation_observed": validation_diagnostic.observed_summary if validation_diagnostic else None,
                "window_trace": window_trace,
            }
            progress(
                f"provider={provider} model={model_id} mode={item.mode.value} "
                f"case={item.case_id} latency={latency:.3f}s "
                f"usage={json.dumps(usage_delta, sort_keys=True)} "
                f"success={interpretation_success}"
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
            "interpretation_success": result["interpretation_success"],
            "interpretation_error_category": result["interpretation_error"],
            "provider_error": result["provider_error"],
            "semantic_stage": result["semantic_stage"],
            "validation_category": result["validation_category"],
            "validation_field_path": result["validation_field_path"],
            "validation_expected": result["validation_expected"],
            "validation_observed": result["validation_observed"],
            "window_trace": result["window_trace"],
            "raw_structured_output": result["raw"],
            "prediction": result["prediction"],
            "predicted_actions": result["prediction"].predicted_actions,
            "activation": result["prediction"].activation,
            "discovered_processes": result["prediction"].processes,
            "materialization_decisions": result["prediction"].materialization_decisions,
            "semantic_stage_call_count": result["semantic_stage_call_count"],
            "semantic_stage_call_counts": result["semantic_stage_call_counts"],
            "latency_seconds": result["latency_seconds"],
            "token_usage": result["token_usage"],
            "_prediction": result["prediction"],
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
        effective_error = record["provider_error"]
        prediction = record["_prediction"]
        predicted_actions = prediction.predicted_actions
        projections[(record["case_id"], record["context_mode"])] = prediction.predicted_actions
        row = score_conversation_prediction(
            case,
            prediction,
            provider_error=effective_error,
        )
        row["semantic_stage_call_count"] = (
            record["semantic_stage_call_count"]
            if record["reused_from_mode"] is None else 0
        )
        row["semantic_stage"] = record["semantic_stage"]
        row["validation_category"] = record["validation_category"]
        row["validation_field_path"] = record["validation_field_path"]
        add_lifecycle_values(row, case, prediction.predicted_actions)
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
        "semantic_stage_call_count": sum(
            row["semantic_stage_call_count"] for rows in mode_rows.values() for row in rows
        ),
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
        "activation_accuracy": summary["activation_accuracy"],
        "next_step_owner_accuracy": summary["next_step_owner_accuracy"],
        "user_owner_accuracy": summary["user_owner_accuracy"],
        "other_party_owner_accuracy": summary["other_party_owner_accuracy"],
        "defer_reason_counts": summary["defer_reason_counts"],
        "semantic_stage_call_count": summary["semantic_stage_call_count"],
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
                    None if (
                        value is None
                        or production_metrics.get(key) is None
                        or not isinstance(value, (int, float))
                        or not isinstance(production_metrics.get(key), (int, float))
                    )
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
                if row.get("validation_category"):
                    field = f"@{row['validation_field_path']}" if row.get("validation_field_path") else ""
                    names.append(f"validation:{row['validation_category']}{field}")
                else:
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
        f"- Actual semantic stage calls: {metadata.get('actual_semantic_stage_calls', 'n/a')}",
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
        "## D3 semantic instrumentation", "",
        "Activation and ownership metrics are computed from the pre-materialization "
        "semantic facts; deferred processes remain scorable.", "",
    ]
    for mode, section in scores["modes"].items():
        summary = section["summary"]
        lines.append(
            f"- `{mode}`: activation={fmt(summary['activation_accuracy'])}, "
            f"owner={fmt(summary['next_step_owner_accuracy'])}, "
            f"user-owner={fmt(summary['user_owner_accuracy'])}, "
            f"other-party-owner={fmt(summary['other_party_owner_accuracy'])}, "
            f"stage-calls={summary['semantic_stage_call_count']}"
        )
    lines.append("")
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