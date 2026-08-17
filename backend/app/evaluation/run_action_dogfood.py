"""CLI for the frozen H4-D2 Action dogfood evaluation."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

from evaluation.action_dogfood.context import ContextMode, prepare_requests
from evaluation.action_dogfood.loader import load_dataset
from evaluation.action_dogfood.runner import (
    execute_live,
    gold_hashes,
    render_report,
    request_manifest,
    score_records,
    write_json,
    write_jsonl,
)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the frozen H4 Action dogfood evaluator.")
    parser.add_argument("--dataset-dir", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument(
        "--modes", nargs="+", choices=[item.value for item in ContextMode],
        default=[item.value for item in ContextMode],
    )
    parser.add_argument("--live", action="store_true", help="Explicitly enable configured provider calls.")
    parser.add_argument("--expected-case-count", type=int, default=18)
    return parser


def _configured_identity() -> tuple[str, str]:
    from llm.provider_factory import configured_structured_model_identity

    provider, model_id = configured_structured_model_identity()
    return provider, model_id or "unconfigured"


def _expected_summary(cases) -> dict:
    return {
        "cases": len(cases),
        "no_action_cases": sum(not case.expected_actions for case in cases),
        "expected_actions": sum(len(case.expected_actions) for case in cases),
    }


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    dataset_dir = Path(args.dataset_dir).expanduser().resolve()
    output_dir = Path(args.output_dir).expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    if args.live and (output_dir / "predictions.jsonl").exists():
        raise SystemExit("Refusing to overwrite an existing frozen live prediction run.")

    before_hashes = gold_hashes(dataset_dir)
    cases = load_dataset(dataset_dir, require_labeled=True)
    if len(cases) != args.expected_case_count:
        raise SystemExit(f"Strict dataset count mismatch: expected {args.expected_case_count}, loaded {len(cases)}.")
    modes = tuple(ContextMode(item) for item in args.modes)
    prepared = prepare_requests(cases, modes)
    manifest = request_manifest(prepared)
    write_jsonl(output_dir / "request_manifest.jsonl", manifest)
    write_json(output_dir / "gold_hashes_before.json", before_hashes)

    unique_calls = sum(item.reused_from_mode is None for item in prepared)
    deduplicated = len(prepared) - unique_calls
    production_full_identical = sum(
        next(item.fingerprint for item in prepared if item.case_id == case.case_id and item.mode is ContextMode.PRODUCTION_CONTEXT)
        == next(item.fingerprint for item in prepared if item.case_id == case.case_id and item.mode is ContextMode.FULL_PERSISTED_CONTEXT)
        for case in cases
        if ContextMode.PRODUCTION_CONTEXT in modes and ContextMode.FULL_PERSISTED_CONTEXT in modes
    )
    provider, model_id = _configured_identity()
    print(f"provider={provider} model={model_id}")
    print(f"dataset={len(cases)} prepared_requests={len(prepared)} unique_requests={unique_calls} deduplicated={deduplicated}")

    if not args.live:
        # Exercise scorer edge paths without counting a dry-run placeholder as a prediction.
        from evaluation.action_dogfood.scoring import aggregate_scores, score_case
        aggregate_scores([score_case(case, ()) for case in cases])
        after_hashes = gold_hashes(dataset_dir)
        write_json(output_dir / "gold_hashes_after_dry_run.json", after_hashes)
        if before_hashes != after_hashes:
            raise SystemExit("Gold fixtures changed during dry-run.")
        write_json(output_dir / "dry_run.json", {
            "live_provider_calls": 0,
            "dataset": _expected_summary(cases),
            "prepared_requests": len(prepared),
            "unique_requests": unique_calls,
            "deduplicated_calls_saved": deduplicated,
            "production_vs_full_identical_case_count": production_full_identical,
            "gold_hash_unchanged": True,
        })
        print("dry_run=true provider_calls=0 gold_hash_unchanged=true")
        return 0

    from llm.action_semantics import create_action_semantics_model
    configuration_error = None
    try:
        model = create_action_semantics_model(provider)
        model_id = model.model_id or model_id
    except Exception as exc:
        configuration_error = getattr(exc, "category", None) or exc.__class__.__name__.lower()

        class UnavailableConfiguredModel:
            def _unavailable(self, _request):
                error = RuntimeError("Configured Action semantics provider is unavailable.")
                error.category = configuration_error
                raise error

            generate_action_activation = _unavailable
            generate_process_discovery = _unavailable
            generate_action_identity = _unavailable

        model = UnavailableConfiguredModel()
    print(f"live_provider={provider} live_model={model_id}")
    records = execute_live(cases, prepared, model, provider=provider, model_id=model_id)
    scores = score_records(cases, records)
    provider_failures = sum(record["provider_error"] is not None for record in records if record["reused_from_mode"] is None)
    metadata = {
        "provider": provider,
        "model_id": model_id,
        "dataset_size": len(cases),
        "unique_live_calls": 0 if configuration_error else unique_calls,
        "actual_semantic_stage_calls": sum(
            record["semantic_stage_call_count"]
            for record in records
            if record["reused_from_mode"] is None
        ),
        "deduplicated_calls_saved": deduplicated,
        "provider_failures": provider_failures,
        "production_vs_full_identical_case_count": production_full_identical,
    }
    write_jsonl(
        output_dir / "predictions.jsonl",
        [record for record in records if record["reused_from_mode"] is None],
    )
    write_json(output_dir / "scores.json", {"metadata": metadata, **scores})
    error_rows = [
        {"cluster": cluster, **item}
        for cluster, items in scores["error_clusters"].items() for item in items
    ]
    write_jsonl(output_dir / "errors.jsonl", error_rows)
    (output_dir / "report.md").write_text(render_report(metadata, scores), encoding="utf-8")
    after_hashes = gold_hashes(dataset_dir)
    write_json(output_dir / "gold_hashes_after.json", after_hashes)
    if before_hashes != after_hashes:
        raise SystemExit("Gold fixtures changed during the live run.")
    if configuration_error:
        print(
            f"live_complete=false provider_configuration_error={configuration_error} "
            f"provider_failures={provider_failures} gold_hash_unchanged=true"
        )
        return 2
    print(f"live_complete=true provider_failures={provider_failures} gold_hash_unchanged=true")
    return 0


if __name__ == "__main__":
    sys.exit(main())
