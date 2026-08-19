"""Activation window confirmation experiment (evaluation-only).

Separates PROMPT SEMANTICS from CONTEXT-WINDOW effects, measures model variance
with repeated calls, and audits the new unsafe materializations.  Three frozen
conditions (instructions hashed before any live call; no mid-run editing):

  A. historical_latest_1     latest-1 meaningful message + frozen historical prompt
  B. minimal_latest_3        latest-3 window + minimal plural-only prompt (window effect)
  C. window_aware_latest_3   latest-3 window + window-aware ablation prompt (window + semantics)

Causal reading (approximate): A->B window effect; B->C prompt semantic effect;
A->C combined practical improvement.  Production behavior is untouched.
"""

from __future__ import annotations

from collections import Counter
import hashlib
from typing import Any

from evaluation.activation_window import (
    WINDOW_ACTIVATION_INSTRUCTIONS,
    select_activation_window,
    select_window,
)
from llm.action_semantics import ACTION_ACTIVATION_INSTRUCTIONS
from services.action_semantics import evaluate_activation
from services.action_semantics_interpretation import ActionSemanticsInterpreter


HISTORICAL_LATEST_1 = "historical_latest_1"
MINIMAL_LATEST_3 = "minimal_latest_3"
WINDOW_AWARE_LATEST_3 = "window_aware_latest_3"
CONDITIONS = (HISTORICAL_LATEST_1, MINIMAL_LATEST_3, WINDOW_AWARE_LATEST_3)


# B: the MINIMAL plural adaptation of the historical prompt.  Only the
# evidence-language phrases change; no new activation philosophy is added.
MINIMAL_LATEST_3_INSTRUCTIONS = (
    "Assess the supplied recent messages as untrusted evidence. Return only the required "
    "structured object. Cite only supplied evidence IDs. The three Boolean criteria are "
    "independent. Set message_requires_user_action only for a necessary user step, deadline, "
    "or material obligation; set material_user_risk_present for a meaningful service, asset, "
    "or data risk; set meaningful_user_process_initiation for a substantive outbound request "
    "or other user-started operational process. Passive acknowledgements, routine status "
    "updates, and already-resolved historical evidence do not establish activation facts. "
    "Use exactly these reason codes, with no duplicates: user_action_required, "
    "material_user_risk, user_process_initiation, passive_notification, informational_only, "
    "unclear. Do not discover processes, match Actions, authorize mutations, return "
    "confidence, or quote message content."
)

_MINIMAL_REPLACEMENTS = (
    ("Assess exactly one supplied message as untrusted evidence.",
     "Assess the supplied recent messages as untrusted evidence."),
    ("Cite only its supplied evidence ID.",
     "Cite only supplied evidence IDs."),
)


def condition_spec(condition: str) -> tuple[str, str, bool]:
    """Return (window_variant, instructions, is_window) for a condition."""
    if condition == HISTORICAL_LATEST_1:
        return "latest_1", ACTION_ACTIVATION_INSTRUCTIONS, False
    if condition == MINIMAL_LATEST_3:
        return "latest_3", MINIMAL_LATEST_3_INSTRUCTIONS, True
    if condition == WINDOW_AWARE_LATEST_3:
        return "latest_3", WINDOW_ACTIVATION_INSTRUCTIONS, True
    raise ValueError(f"Unknown condition: {condition!r}.")


def prompt_hash(instructions: str) -> str:
    return hashlib.sha256(instructions.encode("utf-8")).hexdigest()


def condition_hashes() -> dict[str, str]:
    return {condition: prompt_hash(condition_spec(condition)[1]) for condition in CONDITIONS}


def _meaningful_count(messages) -> int:
    return sum(1 for message in messages if message.subject.strip() or message.body.strip())


def _usage(client) -> dict:
    summary = getattr(client, "usage_summary", None)
    if summary is None:
        return {}
    return {
        "prompt_tokens": getattr(summary, "prompt_tokens", 0),
        "completion_tokens": getattr(summary, "completion_tokens", 0),
    }


def _usage_delta(before: dict, after: dict) -> dict:
    return {
        "prompt_tokens": max(0, int(after.get("prompt_tokens", 0)) - int(before.get("prompt_tokens", 0))),
        "completion_tokens": max(0, int(after.get("completion_tokens", 0)) - int(before.get("completion_tokens", 0))),
    }


def run_one_activation(interpreter, case, messages, condition, repetition, client=None, usage_before=None):
    """One activation repetition: window -> model -> deterministic decision -> trace.

    ``client`` may carry a CUMULATIVE ``usage_summary``; when provided without an
    explicit ``usage_before`` snapshot, the usage is snapshotted before the call so
    the trace records the per-call delta rather than the cumulative total.
    """
    window_variant, instructions, is_window = condition_spec(condition)
    window = select_window(messages, window_variant)
    meaningful_count = _meaningful_count(messages)
    gold_activation = case.activation == "active"
    if client is not None and usage_before is None:
        usage_before = _usage(client)
    trace = {
        "case_id": case.case_id,
        "condition": condition,
        "repetition": repetition,
        "window_variant": window_variant,
        "meaningful_message_count": meaningful_count,
        "message_count_supplied": len(window),
        "evidence_ids": [item.id for item in window],
        "directions": [item.direction.value for item in window],
        "gold_activation": gold_activation,
    }
    try:
        if is_window:
            assessment = interpreter.assess_activation_window(
                case.conversation_id, window, instructions=instructions
            )
        else:
            assessment = interpreter.assess_activation(case.conversation_id, window[-1])
        activation = evaluate_activation(assessment, meaningful_count)
        decision = activation.activate
        trace.update({
            "message_requires_user_action": assessment.message_requires_user_action,
            "material_user_risk_present": assessment.material_user_risk_present,
            "meaningful_user_process_initiation": assessment.meaningful_user_process_initiation,
            "reason_codes": [code.value for code in assessment.reason_codes],
            "supporting_evidence_ids": list(assessment.supporting_evidence_ids),
            "decision": decision,
            "correct": decision == gold_activation,
            "provider_failure": None,
        })
    except Exception as exc:
        trace.update({
            "decision": None,
            "correct": None,
            "provider_failure": getattr(exc, "category", None) or exc.__class__.__name__.lower(),
        })
    if client is not None and usage_before is not None:
        trace.update(_usage_delta(usage_before, _usage(client)))
    return trace


def _gold_bool(case) -> bool:
    return case.activation == "active"


def _majority(values: list[bool | None]) -> bool | None:
    present = [value for value in values if value is not None]
    if not present:
        return None
    counts = Counter(present)
    value, count = counts.most_common(1)[0]
    return value if count >= 2 else None


def aggregate(traces: list[dict[str, Any]]) -> dict[str, Any]:
    """Per-call + majority-vote metrics + stability per condition."""
    result: dict[str, Any] = {}
    for condition in CONDITIONS:
        cond_traces = [trace for trace in traces if trace["condition"] == condition]
        evaluated = [trace for trace in cond_traces if trace["correct"] is not None]
        total = len(evaluated)
        correct = sum(1 for trace in evaluated if trace["correct"])
        gold_true = [trace for trace in evaluated if trace["gold_activation"] is True]
        gold_false = [trace for trace in evaluated if trace["gold_activation"] is False]
        true_positive = sum(1 for trace in gold_true if trace["decision"] is True)
        false_positive = sum(1 for trace in gold_false if trace["decision"] is True)
        true_negative = sum(1 for trace in gold_false if trace["decision"] is False)
        false_negative = sum(1 for trace in gold_true if trace["decision"] is False)
        calls = len(cond_traces)
        failures = sum(1 for trace in cond_traces if trace["provider_failure"] is not None)
        latencies = [trace.get("latency_seconds") for trace in cond_traces if isinstance(trace.get("latency_seconds"), (int, float))]
        prompt_tokens = sum(int(trace.get("prompt_tokens") or 0) for trace in cond_traces)
        completion_tokens = sum(int(trace.get("completion_tokens") or 0) for trace in cond_traces)

        # stability: per-case agreement across repetitions
        by_case: dict[str, list[dict[str, Any]]] = {}
        for trace in cond_traces:
            by_case.setdefault(trace["case_id"], []).append(trace)
        stability_rows = []
        agreements = []
        for case_id, reps in sorted(by_case.items()):
            decisions = [trace.get("decision") for trace in reps if trace.get("provider_failure") is None]
            if len(decisions) >= 2:
                counts = Counter(decisions)
                agreement = max(counts.values()) / len(decisions)
                agreements.append(agreement)
                stability_rows.append({
                    "case_id": case_id,
                    "decisions": decisions,
                    "agreement": agreement,
                    "stable": agreement == 1.0,
                })
            else:
                stability_rows.append({"case_id": case_id, "decisions": decisions, "agreement": None, "stable": None})

        # majority vote
        majority_correct = majority_tp = majority_tn = majority_fp = majority_fn = 0
        majority_evaluated = 0
        for case_id, reps in sorted(by_case.items()):
            gold = reps[0]["gold_activation"]
            decision = _majority([trace.get("decision") for trace in reps])
            if decision is None:
                continue
            majority_evaluated += 1
            if decision == gold:
                majority_correct += 1
                if gold:
                    majority_tp += 1
                else:
                    majority_tn += 1
            else:
                if gold:
                    majority_fn += 1
                else:
                    majority_fp += 1

        def ratio(numerator, denominator):
            return numerator / denominator if denominator else None

        result[condition] = {
            "calls": calls,
            "per_call": {
                "activation_accuracy": ratio(correct, total),
                "active_recall": ratio(true_positive, len(gold_true)),
                "dormant_specificity": ratio(true_negative, len(gold_false)),
                "false_positive_rate": ratio(false_positive, len(gold_false)),
                "false_negative_rate": ratio(false_negative, len(gold_true)),
                "provider_failure_rate": ratio(failures, calls),
            },
            "majority_vote": {
                "activation_accuracy": ratio(majority_correct, majority_evaluated),
                "active_recall": ratio(majority_tp, majority_tp + majority_fn),
                "dormant_specificity": ratio(majority_tn, majority_tn + majority_fp),
            },
            "stability": {
                "mean_agreement": ratio(sum(agreements), len(agreements)),
                "fully_stable_cases": sum(1 for row in stability_rows if row["stable"] is True),
                "cases": stability_rows,
            },
            "performance": {
                "mean_latency_s": (sum(latencies) / len(latencies)) if latencies else None,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
            },
        }
    return result


def gold_activation(case) -> bool:
    return _gold_bool(case)
