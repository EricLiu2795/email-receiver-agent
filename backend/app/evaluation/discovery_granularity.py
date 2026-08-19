"""Process Discovery granularity ablation (evaluation-only, K2.6).

A/B comparison of the frozen baseline PROCESS_DISCOVERY_INSTRUCTIONS against a
minimal negative-granularity clarification (GRANULARITY_DISCOVERY).  Everything
else is frozen: gold, activation (window-aware latest-3 is the gating condition
for reachability), discovery schema, identity, lifecycle, materialization,
scoring, provider, evidence, hydration.

The experimental prompt is derived from the exact baseline text by appending a
bounded granularity rule (no case-specific vocabulary).  Both strings are hashed
before any live call; no mid-run edits.
"""

from __future__ import annotations

from collections import Counter
import hashlib
from typing import Any

from llm.action_semantics import PROCESS_DISCOVERY_INSTRUCTIONS
from services.action_semantics_interpretation import ActionSemanticsInterpreter


BASELINE_DISCOVERY = "baseline_discovery"
GRANULARITY_DISCOVERY = "granularity_discovery"
DISCOVERY_CONDITIONS = (BASELINE_DISCOVERY, GRANULARITY_DISCOVERY)


# B: the minimal negative-granularity clarification, appended verbatim to the
# baseline prompt.  Domain-general; no meter/ceiling/landlord/water/BGE terms.
GRANULARITY_RULE = (
    " A distinct process must have an independently meaningful durable user goal and "
    "an independently observable resolution condition. A missing piece of "
    "information, intermediate step, clarification, or requirement whose only "
    "purpose is to complete another discovered process belongs in that process's "
    "unresolved_requirements rather than becoming a sibling process. Evidence "
    "explicitly attributed to the same incident, cause, or an already-resolved "
    "source remains context for the parent or current process unless it represents "
    "a genuinely independent unresolved operational goal. Do not merge genuinely "
    "independent durable goals merely because they occur in the same Conversation, "
    "involve the same sender, or concern the same property, account, or project."
)

GRANULARITY_DISCOVERY_INSTRUCTIONS = PROCESS_DISCOVERY_INSTRUCTIONS + GRANULARITY_RULE


def discovery_spec(condition: str) -> tuple[str, bool]:
    """Return (instructions, is_granularity) for a discovery condition."""
    if condition == BASELINE_DISCOVERY:
        return PROCESS_DISCOVERY_INSTRUCTIONS, False
    if condition == GRANULARITY_DISCOVERY:
        return GRANULARITY_DISCOVERY_INSTRUCTIONS, True
    raise ValueError(f"Unknown discovery condition: {condition!r}.")


def prompt_hash(instructions: str) -> str:
    return hashlib.sha256(instructions.encode("utf-8")).hexdigest()


def condition_hashes() -> dict[str, str]:
    return {condition: prompt_hash(discovery_spec(condition)[0]) for condition in DISCOVERY_CONDITIONS}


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


class InstructionInjectingModel:
    """Delegating model wrapper that swaps ProcessDiscovery instructions.

    All other stages pass through to the wrapped model unchanged.  The wrapped
    interpreter keeps its full validation path; only the discovery instruction
    differs.  ``client`` is exposed for cumulative usage accounting.
    """

    def __init__(self, model, instructions: str):
        self._model = model
        self._instructions = instructions
        self.client = getattr(model, "client", None)

    def generate_process_discovery(self, request):
        from llm.action_semantics import ProcessDiscoveryRequest
        injected = ProcessDiscoveryRequest(
            request.conversation_id,
            request.messages,
            request.hydration,
            instructions=self._instructions,
        )
        return self._model.generate_process_discovery(injected)

    def __getattr__(self, name):
        return getattr(self._model, name)


def run_one_discovery(interpreter, case, messages, condition, repetition, client=None, usage_before=None):
    """One discovery repetition: full conversation -> ProcessAssessments -> trace."""
    instructions, _is_granularity = discovery_spec(condition)
    gold_count = len(case.expected_actions)
    if client is not None and usage_before is None:
        usage_before = _usage(client)
    trace = {
        "case_id": case.case_id,
        "condition": condition,
        "repetition": repetition,
        "message_count_supplied": len(messages),
        "gold_process_count": gold_count,
        "gold_activation": case.activation == "active",
    }
    try:
        processes = interpreter.discover_processes(case.conversation_id, messages, case.hydration)
        trace.update({
            "processes": [_process_dict(process) for process in processes],
            "discovered_process_count": len(processes),
            "provider_failure": None,
        })
    except Exception as exc:
        trace.update({
            "processes": [],
            "discovered_process_count": None,
            "provider_failure": getattr(exc, "category", None) or exc.__class__.__name__.lower(),
        })
    if client is not None and usage_before is not None:
        trace.update(_usage_delta(usage_before, _usage(client)))
    return trace


def _process_dict(process) -> dict[str, Any]:
    return {
        "local_process_id": process.local_process_id,
        "goal": process.goal,
        "resolution_condition": process.resolution_condition,
        "terminal_status": process.terminal_status.value,
        "next_step_owner": process.next_step_owner.value,
        "reply_completeness": process.reply_completeness.value,
        "unresolved_requirements": list(process.unresolved_requirements),
        "supporting_evidence_ids": list(process.supporting_evidence_ids),
    }


def _majority(values: list[int | None]) -> int | None:
    present = [value for value in values if value is not None]
    if not present:
        return None
    counts = Counter(present)
    value, count = counts.most_common(1)[0]
    return value if count >= 2 else None


def aggregate(traces: list[dict[str, Any]]) -> dict[str, Any]:
    """Per-condition discovery aggregation with over/under decomposition metrics."""
    result: dict[str, Any] = {}
    for condition in DISCOVERY_CONDITIONS:
        cond_traces = [trace for trace in traces if trace["condition"] == condition]
        calls = len(cond_traces)
        failures = sum(1 for trace in cond_traces if trace["provider_failure"] is not None)
        by_case: dict[str, list[dict[str, Any]]] = {}
        for trace in cond_traces:
            by_case.setdefault(trace["case_id"], []).append(trace)

        rows = []
        over_total = under_total = exact_total = 0
        count_stable = 0
        for case_id, reps in sorted(by_case.items()):
            counts = [trace["discovered_process_count"] for trace in reps if trace["provider_failure"] is None]
            gold = reps[0]["gold_process_count"]
            evaluated = [count for count in counts if count is not None]
            if evaluated:
                exact_total += sum(1 for count in evaluated if count == gold)
                over_total += sum(1 for count in evaluated if count > gold)
                under_total += sum(1 for count in evaluated if count < gold)
            count_stable += 1 if len(set(evaluated)) == 1 and evaluated else 0
            goals = []
            for trace in reps:
                for process in trace.get("processes", []):
                    goals.append(process.get("goal"))
            rows.append({
                "case_id": case_id,
                "gold_process_count": gold,
                "per_repetition_counts": counts,
                "count_stable": len(set(evaluated)) == 1 and bool(evaluated),
                "majority_count": _majority(evaluated),
                "over_decomposition": any(count > gold for count in evaluated) if evaluated else None,
                "under_decomposition": any(count < gold for count in evaluated) if evaluated else None,
                "goals": goals,
            })

        def ratio(numerator, denominator):
            return numerator / denominator if denominator else None

        result[condition] = {
            "calls": calls,
            "provider_failure_rate": ratio(failures, calls),
            "per_repetition_count_accuracy": ratio(exact_total, (exact_total + over_total + under_total) or 1),
            "over_decomposition_rate": ratio(over_total, (exact_total + over_total + under_total) or 1),
            "under_decomposition_rate": ratio(under_total, (exact_total + over_total + under_total) or 1),
            "count_stable_cases": count_stable,
            "cases": rows,
            "performance": {
                "prompt_tokens": sum(int(trace.get("prompt_tokens") or 0) for trace in cond_traces),
                "completion_tokens": sum(int(trace.get("completion_tokens") or 0) for trace in cond_traces),
            },
        }
    return result


def gold_activation(case) -> bool:
    return case.activation == "active"
