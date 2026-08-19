"""Process Discovery granularity ablation CLI (evaluation-only, K2.6).

Stage 1 (focused): discovery-only A/B over the granularity test set x N
repetitions.  Stage 2 (full): all 18 frozen D3B Conversations.  Stage 3
(downstream): one D3 pass per discovery condition under the frozen
window-aware latest-3 activation.  Production behavior is untouched.

Usage:
    PYTHONPATH=backend/app python -m evaluation.run_discovery_granularity \
        --dataset-dir <d3b cases> --output-dir <out> --live [--repetitions 3]
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from evaluation.action_dogfood.context import ContextMode, prepare_requests
from evaluation.action_dogfood.loader import load_dataset
from evaluation.action_dogfood.runner import execute_live, gold_hashes, score_records, write_json, write_jsonl
from evaluation.activation_window import WINDOW_ACTIVATION_INSTRUCTIONS
from evaluation.discovery_granularity import (
    BASELINE_DISCOVERY,
    DISCOVERY_CONDITIONS,
    GRANULARITY_DISCOVERY,
    GRANULARITY_DISCOVERY_INSTRUCTIONS,
    InstructionInjectingModel,
    aggregate,
    condition_hashes,
    discovery_spec,
    run_one_discovery,
)


FOCUSED_CASES = [
    # Group 1 - should collapse
    "basement_bge_questions", "ceiling_repair_followup",
    # Group 2 - must preserve multi-process
    "maintenance_followups",
    # Group 3 - normal single-process controls
    "light_switch_request", "room_lock_password", "codespaces_deadline", "icloud_storage_warning",
    # Group 4 - activation-FP / zero-process controls
    "github_sudo_code", "bge_survey_reminder",
]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset-dir", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--cases", default=None, help="comma-separated ids (default: focused set)")
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--full", action="store_true", help="run all 18 cases (Stage 2)")
    parser.add_argument("--downstream", action="store_true", help="one downstream D3 pass per condition (Stage 3)")
    parser.add_argument("--downstream-only", action="store_true")
    parser.add_argument("--expected-case-count", type=int, default=18)
    args = parser.parse_args(argv)

    dataset_dir = Path(args.dataset_dir)
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    before = gold_hashes(dataset_dir)
    cases = tuple(load_dataset(dataset_dir, require_labeled=True))
    if len(cases) != args.expected_case_count:
        raise SystemExit(f"Strict dataset count mismatch: expected {args.expected_case_count}, got {len(cases)}.")
    if args.full:
        wanted = [case.case_id for case in cases]
    else:
        wanted = [item.strip() for item in (args.cases or ",".join(FOCUSED_CASES)).split(",") if item.strip()]
    cases = tuple(case for case in cases if case.case_id in wanted)
    print(f"granularity_cases={len(cases)} ids={','.join(case.case_id for case in cases)}")
    write_json(output_dir / "gold_hashes_before.json", before)

    hashes = condition_hashes()
    (output_dir / "prompt_hashes.json").write_text(
        json.dumps(hashes, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"prompt_hashes={json.dumps(hashes)}")

    if not (args.live or args.downstream_only):
        print("dry_run=true provider_calls=0 (pass --live and/or --downstream-only)")
        return 0

    from llm.action_semantics import create_action_semantics_model
    from services.action_semantics_interpretation import ActionSemanticsInterpreter

    model = create_action_semantics_model("kimi", model_id="kimi-k2.6", timeout_seconds=120)

    summary_path = output_dir / "granularity_summary.json"
    if args.downstream_only and summary_path.exists():
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
    else:
        summary = {"repetitions": args.repetitions, "conditions": hashes, "discovery": None, "downstream": None}

    if not args.downstream_only:
        traces = []
        for condition in DISCOVERY_CONDITIONS:
            wrapped = InstructionInjectingModel(model, discovery_spec(condition)[0])
            interpreter = ActionSemanticsInterpreter(wrapped)
            client = getattr(wrapped, "client", None)
            for repetition in range(args.repetitions):
                for case in cases:
                    messages = tuple(getattr(case, "messages", ()) or ())
                    trace = run_one_discovery(interpreter, case, messages, condition, repetition, client)
                    traces.append(trace)
        (output_dir / "discovery_traces.jsonl").write_text(
            "\n".join(json.dumps(trace, ensure_ascii=False) for trace in traces) + "\n",
            encoding="utf-8",
        )
        summary["discovery"] = aggregate(traces)
        summary["discovery_cases"] = [case.case_id for case in cases]

    if args.downstream or args.downstream_only:
        downstream = {}
        for condition in DISCOVERY_CONDITIONS:
            variant_dir = output_dir / ("downstream_" + condition)
            variant_dir.mkdir(parents=True, exist_ok=True)
            prepared = prepare_requests(cases, (ContextMode.PRODUCTION_CONTEXT,))
            condition_model = model
            if condition == GRANULARITY_DISCOVERY:
                condition_model = InstructionInjectingModel(model, GRANULARITY_DISCOVERY_INSTRUCTIONS)
            records = execute_live(
                cases, prepared, condition_model,
                provider="kimi", model_id="kimi-k2.6", progress=lambda *_: None,
                activation_window="latest_3",
                window_instructions=WINDOW_ACTIVATION_INSTRUCTIONS,
            )
            scores = score_records(cases, records)
            write_jsonl(variant_dir / "predictions.jsonl", records)
            write_json(variant_dir / "scores.json", scores)
            downstream[condition] = {
                "detection_f1": scores["modes"]["production_context"]["summary"]["action_detection"]["f1"],
                "detection_precision": scores["modes"]["production_context"]["summary"]["action_detection"]["precision"],
                "detection_recall": scores["modes"]["production_context"]["summary"]["action_detection"]["recall"],
                "unsafe_mutation_count": scores["modes"]["production_context"]["summary"]["unsafe_mutation_count"],
                "unsafe_cases": [
                    row["case_id"] for row in scores["modes"]["production_context"]["cases"]
                    if row.get("unsafe_mutation_count", 0) > 0
                ],
            }
            print(f"downstream {condition}: f1={downstream[condition]['detection_f1']} unsafe={downstream[condition]['unsafe_mutation_count']}")
        summary["downstream"] = downstream
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    after = gold_hashes(dataset_dir)
    if before != after:
        raise SystemExit("Gold fixtures changed during the granularity run.")
    print("granularity_complete gold_hash_unchanged=true")
    return 0


if __name__ == "__main__":
    sys.exit(main())
