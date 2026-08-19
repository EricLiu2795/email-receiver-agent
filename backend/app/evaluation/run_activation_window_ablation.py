"""Activation evidence-window ablation runner (evaluation-only).

Runs the frozen H4 dogfood evaluator with the ONLY experimental variable being
the activation evidence window (latest_1 / latest_3 / full), using the frozen
K2.6 model and the frozen D3B gold.  Production behavior is not changed.

Usage:
    PYTHONPATH=backend/app python -m evaluation.run_activation_window_ablation \
        --dataset-dir <d3b cases> --output-dir <out> [--cases id1,id2,...] --live
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from evaluation.action_dogfood.context import ContextMode, prepare_requests
from evaluation.action_dogfood.loader import load_dataset
from evaluation.action_dogfood.runner import execute_live, gold_hashes, score_records, write_json, write_jsonl
from evaluation.activation_window import WINDOW_VARIANTS
from evaluation.model_config import ModelConfig
from evaluation.model_evaluator import load_result, persist_result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset-dir", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--variants", nargs="+", choices=WINDOW_VARIANTS, default=list(WINDOW_VARIANTS))
    parser.add_argument("--cases", default=None, help="comma-separated focused case ids (default: all)")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--expected-case-count", type=int, default=18)
    args = parser.parse_args(argv)

    dataset_dir = Path(args.dataset_dir)
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    before = gold_hashes(dataset_dir)
    cases = tuple(load_dataset(dataset_dir, require_labeled=True))
    if len(cases) != args.expected_case_count:
        raise SystemExit(f"Strict dataset count mismatch: expected {args.expected_case_count}, got {len(cases)}.")
    if args.cases:
        wanted = {item.strip() for item in args.cases.split(",") if item.strip()}
        cases = tuple(case for case in cases if case.case_id in wanted)
        print(f"focused_cases={len(cases)} ids={','.join(case.case_id for case in cases)}")
    write_json(output_dir / "gold_hashes_before.json", before)

    if not args.live:
        print("dry_run=true provider_calls=0 (pass --live to run)")
        return 0

    from llm.action_semantics import create_action_semantics_model

    model = create_action_semantics_model("kimi", model_id="kimi-k2.6", timeout_seconds=120)
    prepared = prepare_requests(cases, (ContextMode.PRODUCTION_CONTEXT,))
    results = {}
    for variant in args.variants:
        variant_dir = output_dir / variant
        variant_dir.mkdir(parents=True, exist_ok=True)
        records = execute_live(
            cases, prepared, model,
            provider="kimi", model_id="kimi-k2.6",
            progress=lambda *_: None,
            activation_window=variant,
        )
        scores = score_records(cases, records)
        write_jsonl(variant_dir / "predictions.jsonl", records)
        write_json(variant_dir / "scores.json", scores)
        config = ModelConfig("kimi", "kimi-k2.6")
        result = load_result(variant_dir, config)
        persist_result(result, variant_dir / "result.json")
        results[variant] = result.to_dict()
        print(f"variant={variant} activation_accuracy={result.quality.activation_accuracy} "
              f"active_recall={result.quality.active_recall} dormant_specificity={result.quality.dormant_specificity} "
              f"f1={result.quality.detection_f1}")

    summary = {
        "experiment": "activation evidence-window ablation (frozen D3B, kimi-k2.6, production_context)",
        "variants": results,
    }
    (output_dir / "ablation_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    after = gold_hashes(dataset_dir)
    if before != after:
        raise SystemExit("Gold fixtures changed during the ablation run.")
    print(f"ablation_complete variants={len(results)} gold_hash_unchanged=true")
    return 0


if __name__ == "__main__":
    sys.exit(main())
