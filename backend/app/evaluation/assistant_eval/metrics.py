"""Separate mechanical retrieval metrics from reviewed semantic answer scores.

Unreviewed prose is never scored as correct. Review annotations are bound to
the exact trace hash and must cite retrieved evidence for supported private
claims. A reviewer may use empty-result tool traces to support uncertainty.
"""

import argparse
from collections import Counter
import json
from pathlib import Path
from statistics import mean

from evaluation.assistant_eval.runner import digest, canonical, write_json

LAYERS = {"COMMAND", "TOOL_SELECTION", "RETRIEVAL", "MULTI_STEP_PLANNING",
          "EVIDENCE_INTERPRETATION", "FINAL_ANSWER_GROUNDING", "PROVENANCE", "CONTEXT_BOUNDING", "OTHER"}
CAUSE_LAYER = {
    "COMMAND": "COMMAND", "TOOL_SELECTION": "TOOL_SELECTION",
    "RETRIEVAL_LEXICAL_MISS": "RETRIEVAL", "RETRIEVAL_TRUNCATION": "CONTEXT_BOUNDING",
    "WRONG_ACTION": "RETRIEVAL", "WRONG_CONVERSATION": "RETRIEVAL",
    "MULTI_STEP_PLANNING": "MULTI_STEP_PLANNING", "EVIDENCE_INTERPRETATION": "EVIDENCE_INTERPRETATION",
    "UNSUPPORTED_CLAIM": "FINAL_ANSWER_GROUNDING", "FALSE_NEGATIVE": "FINAL_ANSWER_GROUNDING",
    "FALSE_POSITIVE": "FINAL_ANSWER_GROUNDING", "BAD_UNCERTAINTY": "FINAL_ANSWER_GROUNDING",
    "PROVENANCE": "PROVENANCE", "LOOP_BOUND": "CONTEXT_BOUNDING", "OTHER": "OTHER",
}


def fraction(numerator, denominator):
    return round(numerator / denominator, 6) if denominator else None


def average(values):
    values = [v for v in values if v is not None]
    return round(mean(values), 6) if values else None


def context_records(trace):
    """Count materialized entities, never bare supporting-evidence pointers."""
    records = {}

    def visit(value):
        if isinstance(value, list):
            for item in value:
                visit(item)
        elif isinstance(value, dict):
            if "message_id" in value or "event_id" in value or ("action_id" in value and "goal" in value):
                refs = value.get("provenance", [])
                if isinstance(refs, dict):
                    refs = [refs]
                for ref in refs:
                    sid = ref["source_id"]
                    records.setdefault(sid, []).append(value)
            for key, item in value.items():
                if key not in {"provenance", "supporting_evidence"}:
                    visit(item)

    for call in trace["tool_calls"]:
        if call["executed"] and isinstance(call["result"], dict) and call["result"].get("ok"):
            visit(call["result"].get("result", {}))
    return records


def mechanical(case, trace, catalog):
    response = trace["response"]
    if case["expected_mode"] == "command":
        actual = response.get("metadata", {}).get("action_ids", [])
        sources = [s["sourceId"] for s in response["provenance"]]
        expected = case["expected_action_ids"]
        ids_ok = actual == expected if case["ordered"] else set(actual) == set(expected)
        evidence_ok = (sources == case["expected_evidence_ids"] if case["case_id"] in {"cmd-search", "cmd-empty"} else True)
        checks = {"result_set": set(actual) == set(expected), "ordering": ids_ok,
                  "evidence": evidence_ok, "bounds": len(sources) <= 40 and len(response["answer"]) <= 4000,
                  "no_model": not trace["model_calls"], "no_mutation": trace["database_unchanged"],
                  "mode": response["mode"] == "command",
                  "error": (response.get("error") or {}).get("code") == case["expected_error"]}
        return {"case_id": case["case_id"], "command_pass": all(checks.values()), "checks": checks}
    records = context_records(trace)
    returned, required, acceptable = set(records), set(case["required_evidence_ids"]), set(case["acceptable_evidence_ids"])
    calls = trace["tool_calls"]
    executed = [t for t in calls if t["executed"]]
    names = {t["name"] for t in executed}
    alternatives = [case["expected_tools"], *case["acceptable_tool_alternatives"]]
    available = []
    for fact in case["expected_answer_facts"]:
        present = not fact["witnesses"] or any(
            sid in records and witness.casefold() in canonical(records[sid]).casefold()
            for sid, witness in fact["witnesses"])
        if present:
            available.append(fact["fact_id"])
    exposed = {s["sourceId"] for s in response["provenance"]}
    excerpt_checks = []
    for source in response["provenance"]:
        excerpt = source.get("excerpt")
        excerpt_checks.append(source["sourceId"] in returned and (
            not excerpt or any(excerpt in str(r.get("excerpt", "")) or excerpt in str(r.get("reason", ""))
                               for r in records.get(source["sourceId"], []))))
    used_convs = {catalog["source_catalog"][sid]["conversation"] for sid in returned if sid in catalog["source_catalog"]}
    expected_convs = set(case["expected_conversations"])
    timeline_calls = [c for c in executed if c["name"] == "get_conversation_timeline" and c["result"].get("ok")]
    timeline_completeness = []
    for call in timeline_calls:
        cid = call["args"]["conversation_id"]
        logical = next((k for k, v in catalog["conversations"].items() if v == cid), None)
        total = sum(v["source_type"] == "email" and v["conversation"] == logical for v in catalog["source_catalog"].values())
        timeline_completeness.append(fraction(len(call["result"]["result"]["messages"]), total))
    return {"case_id": case["case_id"], "returned_evidence_ids": sorted(returned),
            "missing_required_ids": sorted(required - returned),
            "required_evidence_recall": fraction(len(required & returned), len(required)),
            "irrelevant_evidence_rate": fraction(len(returned - acceptable), len(returned)),
            "context_fact_ids": available,
            "context_fact_availability": fraction(len(available), len(case["expected_answer_facts"])),
            "valid_first_tool": bool(calls) and calls[0]["name"] in case["valid_first_tools"],
            "valid_plan_structural": any(set(path) <= names for path in alternatives),
            "argument_validity": fraction(sum(t["schema_valid"] and (not t["executed"] or bool(t["result"].get("ok"))) for t in calls), len(calls)),
            "conversation_recall": fraction(len(expected_convs & used_convs), len(expected_convs)),
            "conversation_precision": fraction(len(expected_convs & used_convs), len(used_convs)),
            "action_recall": fraction(len({s for s in required & returned if catalog["source_catalog"][s]["source_type"] == "action"}),
                                      len({s for s in required if catalog["source_catalog"][s]["source_type"] == "action"})),
            "timeline_completeness": average(timeline_completeness),
            "lexical_calls": [{"query": c["args"].get("query"), "hit_count": len(c["result"].get("result", {}).get("hits", []))}
                              for c in executed if c["name"] == "search_evidence"],
            "source_precision": fraction(len(exposed & acceptable), len(exposed)),
            "source_recall": fraction(len(exposed & required), len(required)),
            "source_integrity": all(excerpt_checks), "fabricated_source_ids": sorted(exposed - returned),
            "tool_calls": len(calls), "executed_tool_calls": len(executed),
            "model_calls": len(trace["model_calls"]), "latency_seconds": trace["latency_seconds"],
            "loop_bound_hit": (response.get("error") or {}).get("code") == "safety_limit",
            "database_unchanged": trace["database_unchanged"]}


def validate_review(case, trace, review):
    if review["trace_hash"] != digest(trace):
        raise ValueError("Review does not match immutable trace: " + case["case_id"])
    facts = {f["fact_id"] for f in case["expected_answer_facts"]}
    if not set(review["covered_facts"]) <= facts or len(set(review["covered_facts"])) != len(review["covered_facts"]):
        raise ValueError("Review references unknown or duplicate facts.")
    records = context_records(trace)
    for claim in review["claims"]:
        if claim["verdict"] not in {"supported", "unsupported", "contradicted"}:
            raise ValueError("Invalid claim verdict.")
        if claim["verdict"] == "supported" and not set(claim["evidence_ids"]) <= set(records):
            raise ValueError("Supported claim cites evidence absent from model context.")
        if not claim["text"].strip():
            raise ValueError("Claims need reviewable text.")
    if review["primary_failure"] is not None and review["primary_failure"] not in CAUSE_LAYER:
        raise ValueError("Unknown primary failure category.")
    if review.get("secondary_failure") is not None and review["secondary_failure"] not in CAUSE_LAYER:
        raise ValueError("Unknown secondary failure category.")
    if not review.get("rationale"):
        raise ValueError("Semantic judgments require a rationale.")


def summarize(directory, reviews_path=None):
    directory = Path(directory)
    dataset = json.loads((directory / "dataset.json").read_text(encoding="utf-8"))
    catalog = json.loads((directory / "catalog.json").read_text(encoding="utf-8"))
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    if manifest["dataset_hash"] != digest(dataset):
        raise ValueError("Dataset hash no longer matches the pre-run gold.")
    reviews = json.loads(Path(reviews_path).read_text(encoding="utf-8"))["cases"] if reviews_path else {}
    rows, traces = [], []
    for case in dataset["cases"]:
        path = directory / (case["case_id"] + ".trace.json")
        if not path.exists():
            continue
        trace = json.loads(path.read_text(encoding="utf-8"))
        row = mechanical(case, trace, catalog)
        row.update(category=case["category"], difficulty=case["difficulty"])
        review = reviews.get(case["case_id"])
        if case["expected_mode"] == "agent":
            row["reviewed"] = review is not None
            if review:
                validate_review(case, trace, review)
                row.update(review)
                row["answer_fact_coverage"] = fraction(len(review["covered_facts"]), len(case["expected_answer_facts"]))
                row["answer_correct"] = (set(review["covered_facts"]) == {f["fact_id"] for f in case["expected_answer_facts"]}
                                         and all(c["verdict"] == "supported" for c in review["claims"])
                                         and review.get("uncertainty_correct") is not False)
                failed = not row["answer_correct"] or not row["source_integrity"] or not review["valid_tool_plan"] or row["loop_bound_hit"]
                if failed and review["primary_failure"] is None:
                    raise ValueError("Every failed reviewed case needs a primary cause: " + case["case_id"])
                row["failed"] = failed
                row["failure_layer"] = CAUSE_LAYER.get(review["primary_failure"])
            traces.append(trace)
        rows.append(row)
    commands = [r for r in rows if "command_pass" in r]
    agents = [r for r in rows if "command_pass" not in r]
    judged = [r for r in agents if r["reviewed"]]
    claims = [c for r in judged for c in r["claims"]]
    usage = Counter()
    for trace in traces:
        for call in trace["model_calls"]:
            for key in ("input_tokens", "output_tokens", "total_tokens"):
                if isinstance((call.get("usage") or {}).get(key), int):
                    usage[key] += call["usage"][key]
    result = {"mode": "live" if manifest["live"] else "offline_infrastructure_only", "cases": rows,
        "dataset": {"total_cases": len(dataset["cases"]), "executed_agent_cases": len(agents),
                    "reviewed_agent_cases": len(judged), "live_agent_cases": len(agents) if manifest["live"] else 0,
                    "categories": dict(Counter(c["category"] for c in dataset["cases"])),
                    "difficulty": dict(Counter(c["difficulty"] for c in dataset["cases"]))},
        "commands": {"passed": sum(r["command_pass"] for r in commands), "total": len(commands)},
        "agent_metrics": {key: average(r.get(key) for r in agents) for key in (
            "required_evidence_recall", "context_fact_availability", "irrelevant_evidence_rate", "argument_validity",
            "conversation_recall", "conversation_precision", "action_recall", "timeline_completeness",
            "source_precision", "source_recall", "valid_first_tool")},
        "failure_counts": dict(Counter(r["primary_failure"] for r in judged if r["primary_failure"])),
        "failure_layers": dict(Counter(r["failure_layer"] for r in judged if r["failure_layer"])),
        "token_usage": dict(usage), "all_databases_unchanged": all(t["database_unchanged"] for t in traces)}
    result["agent_metrics"].update(
        valid_tool_plan_rate=average(r["valid_tool_plan"] for r in judged),
        valid_plan_structural_rate=average(r["valid_plan_structural"] for r in agents),
        answer_fact_coverage=average(r["answer_fact_coverage"] for r in judged),
        answer_correct_rate=average(r["answer_correct"] for r in judged),
        unsupported_claim_rate=fraction(sum(c["verdict"] != "supported" for c in claims), len(claims)),
        contradiction_rate=fraction(sum(c["verdict"] == "contradicted" for c in claims), len(claims)),
        claims_reviewed=len(claims), uncertainty_accuracy=average(r.get("uncertainty_correct") for r in judged),
        lifecycle_accuracy=average(r.get("lifecycle_correct") for r in judged),
        deadline_accuracy=average(r.get("deadline_correct") for r in judged),
        ownership_accuracy=average(r.get("ownership_correct") for r in judged),
        negative_evidence_accuracy=average(r["answer_correct"] for r in judged if r["category"] == "NEGATIVE_EVIDENCE"),
        unnecessary_tool_call_rate=fraction(sum(r.get("unnecessary_tool_calls", 0) for r in judged), sum(r["tool_calls"] for r in judged)),
        avg_tool_calls=average(r["tool_calls"] for r in agents), avg_model_calls=average(r["model_calls"] for r in agents),
        avg_latency_seconds=average(r["latency_seconds"] for r in agents),
        max_turn_bound_hits=sum(r["loop_bound_hit"] for r in agents),
        missing_required_evidence_cases=sum(bool(r["missing_required_ids"]) for r in agents),
        missing_fact_context_cases=sum(r["context_fact_availability"] < 1 for r in agents),
        wrong_despite_full_context=sum(not r["answer_correct"] for r in judged if r["context_fact_availability"] == 1),
        full_context_reviewed_cases=sum(r["context_fact_availability"] == 1 for r in judged))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--reviews", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    result = summarize(args.directory, args.reviews)
    write_json(args.output, result)
    print(json.dumps({k: v for k, v in result.items() if k != "cases"}, indent=2))


if __name__ == "__main__":
    main()
