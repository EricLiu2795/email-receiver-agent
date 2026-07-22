"""Manual, offline entry point for evaluating the deterministic classifier."""

import sys

from classifiers.rule_classifier import classify_email
from evaluation.dataset_loader import EvaluationDatasetError, load_evaluation_cases
from evaluation.evaluator import EvaluationError, evaluate_classifier
from evaluation.report_renderer import render_evaluation_report


def main():
    try:
        result = evaluate_classifier(load_evaluation_cases(), classify_email)
    except (EvaluationDatasetError, EvaluationError) as exc:
        print(f"Classifier evaluation failed: {exc}", file=sys.stderr)
        return 1
    print(render_evaluation_report(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
