"""Activation window confirmation CLI (evaluation-only, K2.6).

Runs the focused confirmation set x 3 frozen conditions x N repetitions at the
activation level, persists traces + aggregate + prompt hashes, then an optional
single downstream pass per condition for the safety audit.

Usage:
    PYTHONPATH=backend/app python -m evaluation.run_activation_confirmation \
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
from evaluation.activation_confirmation import (
    CONDITIONS,
    aggregate,
    condition_hashes,
    condition_spec,
    run_one_activation,
)


FOCUSED_CASES = [
    "basement_bge_questions", "ceiling_repair_followup", "maintenance_followups",
    "icloud_storage_warning", "bge_survey_reminder", "github_sudo_code",
    "maintenance_required_followup", "application_thread",
    "musescore_promotion_deadline", "nvidia_application_update", "meshy_application_ack",
]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset-dir", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--cases", default=None, help="comma-separated ids (default: focused set)")
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--downstream", action="store_true", help="one downstream pass per condition")
    parser.add_argument("--downstream-only", action="store_true",
                        help="run only the downstream passes (no activation repetition loop)")
    parser.add_argument("--expected-case-count", type=int, default=18)
    args = parser.parse_args(argv)

    dataset_dir = Path(args.dataset_dir)
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    before = gold_hashes(dataset_dir)
    cases = tuple(load_dataset(dataset_dir, require_labeled=True))
    if len(cases) != args.expected_case_count:
        raise SystemExit(f"Strict dataset count mismatch: expected {args.expected_case_count}, got {len(cases)}.")
    wanted = [item.strip() for item in (args.cases or ",".join(FOCUSED_CASES)).split(",") if item.strip()]
    cases = tuple(case for case in cases if case.case_id in wanted)
    print(f"confirmation_cases={len(cases)} ids={','.join(case.case_id for case in cases)}")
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
    interpreter = ActionSemanticsInterpreter(model)
    client = getattr(model, "client", None)

    traces = []
    if not args.downstream_only:
        for condition in CONDITIONS:
            for repetition in range(args.repetitions):
                for case in cases:
                    messages = tuple(getattr(case, "messages", ()) or ())
                    # run_one_activation snapshots cumulative usage per call, so the
                    # trace records the per-call delta.
                    trace = run_one_activation(interpreter, case, messages, condition, repetition, client)
                    traces.append(trace)
        (output_dir / "activation_traces.jsonl").write_text(
            "\n".join(json.dumps(trace, ensure_ascii=False) for trace in traces) + "\n",
            encoding="utf-8",
        )
    summary_path = output_dir / "confirmation_summary.json"
    if args.downstream_only and summary_path.exists():
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
    else:
        summary = {
            "repetitions": args.repetitions,
            "conditions": hashes,
            "aggregate": aggregate(traces) if traces else None,
            "downstream": None,
        }
    if args.downstream or args.downstream_only:
        downstream = {}
        for condition in CONDITIONS:
            window_variant, instructions, is_window = condition_spec(condition)
            variant_dir = output_dir / ("downstream_" + condition)
            variant_dir.mkdir(parents=True, exist_ok=True)
            prepared = prepare_requests(cases, (ContextMode.PRODUCTION_CONTEXT,))
            records = execute_live(
                cases, prepared, model,
                provider="kimi", model_id="kimi-k2.6", progress=lambda *_: None,
                activation_window=None if not is_window else window_variant,
                window_instructions=None if not is_window else instructions,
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
    summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    after = gold_hashes(dataset_dir)
    if before != after:
        raise SystemExit("Gold fixtures changed during the confirmation run.")
    print(f"confirmation_complete traces={len(traces)} gold_hash_unchanged=true")
    return 0


if __name__ == "__main__":
    sys.exit(main())
