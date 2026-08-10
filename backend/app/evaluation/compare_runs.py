"""Compare immutable evaluation-run artifacts."""

import argparse
import json
from pathlib import Path


class RunComparisonError(ValueError):
    """Raised when saved evaluation runs cannot be compared."""


def _load_run(path: str | Path) -> tuple[dict, dict, dict[str, dict]]:
    directory = Path(path)
    try:
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        metrics = json.loads((directory / "metrics.json").read_text(encoding="utf-8"))
        predictions = {}
        for line in (directory / "predictions.jsonl").read_text(encoding="utf-8").splitlines():
            if line.strip():
                record = json.loads(line)
                predictions[record["case_id"]] = record
    except (OSError, json.JSONDecodeError, KeyError) as exc:
        raise RunComparisonError(f"Invalid evaluation run artifact: {directory}.") from exc
    return manifest, metrics, predictions


def compare_runs(run_a: str | Path, run_b: str | Path) -> dict:
    manifest_a, metrics_a, predictions_a = _load_run(run_a)
    manifest_b, metrics_b, predictions_b = _load_run(run_b)
    warnings = []
    for field in ("dataset_name", "dataset_version", "dataset_hash"):
        if manifest_a.get(field) != manifest_b.get(field):
            warnings.append(f"Runs use different {field} values.")

    metric_keys = (
        "priority_accuracy", "action_precision", "action_recall", "action_f1",
        "action_false_positives", "action_false_negatives", "fallback_count",
        "average_latency_seconds",
    )
    metric_delta = {}
    for key in metric_keys:
        a_value = metrics_a.get(key)
        b_value = metrics_b.get(key)
        metric_delta[key] = {"a": a_value, "b": b_value, "delta": (b_value - a_value) if isinstance(a_value, (int, float)) and isinstance(b_value, (int, float)) else None}
    for label in ("high", "medium", "low"):
        a_value = metrics_a.get("priority_metrics", {}).get(label, {}).get("recall")
        b_value = metrics_b.get("priority_metrics", {}).get(label, {}).get("recall")
        metric_delta[f"{label}_recall"] = {"a": a_value, "b": b_value, "delta": (b_value - a_value) if isinstance(a_value, (int, float)) and isinstance(b_value, (int, float)) else None}
    a_prompt = metrics_a.get("prompt_tokens")
    b_prompt = metrics_b.get("prompt_tokens")
    metric_delta["prompt_tokens_per_case"] = {
        "a": a_prompt / manifest_a["case_count"] if isinstance(a_prompt, (int, float)) and manifest_a.get("case_count") else None,
        "b": b_prompt / manifest_b["case_count"] if isinstance(b_prompt, (int, float)) and manifest_b.get("case_count") else None,
        "delta": None,
    }
    if metric_delta["prompt_tokens_per_case"]["a"] is not None and metric_delta["prompt_tokens_per_case"]["b"] is not None:
        metric_delta["prompt_tokens_per_case"]["delta"] = metric_delta["prompt_tokens_per_case"]["b"] - metric_delta["prompt_tokens_per_case"]["a"]

    common_ids = sorted(set(predictions_a) & set(predictions_b))
    recovered = []
    regressed = []
    priority_changed = []
    action_changed = []
    for case_id in common_ids:
        left = predictions_a[case_id]
        right = predictions_b[case_id]
        left_correct = left.get("correct_priority") is True and left.get("correct_action") is True
        right_correct = right.get("correct_priority") is True and right.get("correct_action") is True
        if not left_correct and right_correct:
            recovered.append(case_id)
        if left_correct and not right_correct:
            regressed.append(case_id)
        if left.get("predicted_priority") != right.get("predicted_priority"):
            priority_changed.append(case_id)
        if left.get("predicted_requires_action") != right.get("predicted_requires_action"):
            action_changed.append(case_id)

    return {
        "warnings": warnings,
        "metrics": metric_delta,
        "cases_recovered_in_b": recovered,
        "cases_regressed_in_b": regressed,
        "cases_priority_changed": priority_changed,
        "cases_action_changed": action_changed,
    }


def render_comparison(comparison: dict) -> str:
    lines = ["# Evaluation Run Comparison", ""]
    if comparison["warnings"]:
        lines.append("Warnings:")
        lines.extend(f"- {warning}" for warning in comparison["warnings"])
        lines.append("")
    lines.extend(["| Metric | A | B | Delta |", "|---|---:|---:|---:|"])
    for metric, values in comparison["metrics"].items():
        def display(value):
            return "unavailable" if value is None else f"{value:.3f}" if isinstance(value, float) else str(value)
        lines.append(f"| {metric} | {display(values['a'])} | {display(values['b'])} | {display(values['delta'])} |")
    lines.extend([
        "",
        f"- Cases recovered in B: {', '.join(comparison['cases_recovered_in_b']) or 'none'}",
        f"- Cases regressed in B: {', '.join(comparison['cases_regressed_in_b']) or 'none'}",
        f"- Cases whose priority changed: {', '.join(comparison['cases_priority_changed']) or 'none'}",
        f"- Cases whose action prediction changed: {', '.join(comparison['cases_action_changed']) or 'none'}",
    ])
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Compare two saved evaluation runs.")
    parser.add_argument("run_a")
    parser.add_argument("run_b")
    arguments = parser.parse_args(argv)
    try:
        print(render_comparison(compare_runs(arguments.run_a, arguments.run_b)))
    except RunComparisonError as exc:
        print(f"Run comparison failed: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

