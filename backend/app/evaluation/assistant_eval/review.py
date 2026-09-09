"""Bind explicit analyst judgments to one immutable synthetic run.

This command does not judge answers. Notes contain reviewed claim units,
semantic fact decisions and failure causes. It validates and expands those
annotations, then binds each one to its trace. No LLM judge is called.
"""

import argparse
import json
from pathlib import Path

from evaluation.assistant_eval.runner import digest, write_json
from evaluation.assistant_eval.metrics import validate_review


def fingerprint(directory):
    return digest({p.name: json.loads(p.read_text(encoding="utf-8"))
                   for p in sorted(Path(directory).glob("*.json"))
                   if p.name in {"manifest.json", "dataset.json", "catalog.json", "completion.json"}
                   or p.name.endswith(".trace.json")})


def bind(directory, notes):
    directory = Path(directory)
    if notes["run_fingerprint"] != fingerprint(directory):
        raise ValueError("Review notes refer to a different run; do not rebind changed evidence.")
    dataset = json.loads((directory / "dataset.json").read_text(encoding="utf-8"))
    result = {"reviewer": notes["reviewer"], "method": notes["method"],
              "run_fingerprint": notes["run_fingerprint"], "cases": {}}
    for case in dataset["cases"]:
        if case["expected_mode"] == "command":
            continue
        entry = notes["cases"].get(case["case_id"])
        if entry is None:
            continue
        trace = json.loads((directory / (case["case_id"] + ".trace.json")).read_text(encoding="utf-8"))
        review = {"trace_hash": digest(trace),
                  "covered_facts": [f["fact_id"] for f in case["expected_answer_facts"]]
                    if entry["covers"] == "all" else entry["covers"],
                  "claims": [{"text": c[0], "verdict": c[1], "evidence_ids": c[2]} for c in entry["claims"]],
                  "valid_tool_plan": entry["plan"], "primary_failure": entry.get("primary"),
                  "secondary_failure": entry.get("secondary"), "rationale": entry["rationale"],
                  "unnecessary_tool_calls": entry["unnecessary"],
                  **{name + "_correct": entry.get(name) for name in ("uncertainty", "lifecycle", "deadline", "ownership")}}
        validate_review(case, trace, review)
        result["cases"][case["case_id"]] = review
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--notes", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.notes is None:
        print(fingerprint(args.directory))
        return
    if args.output is None:
        parser.error("--output is required with --notes.")
    notes = json.loads(args.notes.read_text(encoding="utf-8"))
    write_json(args.output, bind(args.directory, notes))


if __name__ == "__main__":
    main()
