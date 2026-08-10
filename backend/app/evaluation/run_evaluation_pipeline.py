"""Explicit offline evaluation pipeline with development/holdout protection."""

import argparse
from pathlib import Path
import sys

from classifiers.rule_classifier import classify_email
from evaluation.pipeline import create_manifest, evaluate_run, persist_run, render_run_report
from evaluation.registry import DatasetRegistryError, get_dataset_metadata, load_registered_dataset


DEFAULT_OUTPUT_ROOT = Path(__file__).resolve().parents[3] / "evaluation_runs"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Run the offline deterministic evaluation pipeline.")
    parser.add_argument("--dataset", choices=("dev_v1", "holdout_v1"), default="dev_v1")
    parser.add_argument("--allow-holdout", action="store_true", help="Required for deliberate holdout execution.")
    parser.add_argument("--output-root", default=str(DEFAULT_OUTPUT_ROOT))
    arguments = parser.parse_args(argv)

    if arguments.dataset == "holdout_v1" and not arguments.allow_holdout:
        print("Holdout evaluation requires explicit --allow-holdout.", file=sys.stderr)
        return 2
    try:
        spec, cases = load_registered_dataset(arguments.dataset)
        metadata = get_dataset_metadata(arguments.dataset)
        manifest = create_manifest(
            metadata,
            provider="deterministic",
            model_id="rule-baseline",
            policy_version="email_classification_policy_v1",
            prompt=None,
            mode="offline",
        )
        manifest, records, metrics = evaluate_run(cases, classify_email, manifest)
        run_directory = persist_run(arguments.output_root, manifest, records, metrics)
    except (DatasetRegistryError, OSError, ValueError) as exc:
        print(f"Evaluation pipeline failed: {exc}", file=sys.stderr)
        return 1
    print(render_run_report(manifest, records, metrics))
    print(f"Artifacts: {run_directory}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

