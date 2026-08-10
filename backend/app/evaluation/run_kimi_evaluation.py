"""Explicit live synthetic Kimi evaluation; this command may incur API usage."""

import argparse
from dataclasses import dataclass
import importlib
import sys
import time

from evaluation.dataset_loader import EvaluationDatasetError, load_evaluation_cases
from evaluation.evaluator import EvaluationError, evaluate_classifier
from evaluation.report_renderer import render_evaluation_report
from llm.kimi_client import (
    KimiClientConfigurationError,
    KimiRequestError,
    KimiResponseError,
    KimiStructuredModelClient,
)
from llm.structured_classifier import LLMResponseValidationError, StructuredLLMClassifier


@dataclass(frozen=True)
class KimiCaseOutcome:
    case_id: str
    expected_priority: str
    predicted_priority: str
    expected_requires_action: bool
    predicted_requires_action: bool


@dataclass(frozen=True)
class KimiEvaluationTiming:
    elapsed_seconds: float
    average_latency_seconds: float
    case_outcomes: tuple[KimiCaseOutcome, ...] = ()


def run_evaluation(kimi_client, case_id=None, clock=time.perf_counter):
    cases = load_evaluation_cases()
    if case_id is not None:
        cases = [case for case in cases if case.case_id == case_id]
        if not cases:
            raise EvaluationError("Requested evaluation case was not found.")
    config = importlib.import_module("config")
    classifier = StructuredLLMClassifier(
        kimi_client,
        kimi_client.model_id,
        timeout_seconds=config.LLM_REQUEST_TIMEOUT_SECONDS,
    )
    outcomes = []

    def classify_and_record(email):
        prediction = classifier.classify_email(email)
        case = next(case for case in cases if case.email.id == email.id)
        outcomes.append(KimiCaseOutcome(
            case_id=case.case_id,
            expected_priority=case.expected_priority,
            predicted_priority=prediction.priority,
            expected_requires_action=case.expected_requires_action,
            predicted_requires_action=prediction.requires_action,
        ))
        return prediction

    started = clock()
    result = evaluate_classifier(cases, classify_and_record)
    elapsed_seconds = clock() - started
    return result, kimi_client.usage_summary, KimiEvaluationTiming(
        elapsed_seconds=elapsed_seconds,
        average_latency_seconds=elapsed_seconds / len(cases),
        case_outcomes=tuple(outcomes),
    )


def _failure_category(error):
    current = error
    while current is not None:
        if isinstance(current, KimiResponseError):
            return current.category
        if isinstance(current, KimiRequestError):
            return current.category
        if isinstance(current, LLMResponseValidationError):
            return "schema_validation_error"
        current = current.__cause__
    return "configuration_or_evaluation"


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run the synthetic classifier evaluation against Kimi.")
    parser.add_argument("--case-id", help="Run only one synthetic case by its stable ID.")
    parser.add_argument("--model-id", help="Override KIMI_MODEL_ID, for example kimi-k3.")
    arguments = parser.parse_args(argv)
    print("Kimi synthetic evaluation is explicitly live and may incur API usage.", file=sys.stderr)
    try:
        client = KimiStructuredModelClient(model_id=arguments.model_id)
        result, usage, timing = run_evaluation(client, arguments.case_id)
    except (KimiClientConfigurationError, EvaluationDatasetError, EvaluationError) as exc:
        print(f"Kimi evaluation failed: category={_failure_category(exc)}", file=sys.stderr)
        return 1
    print(render_evaluation_report(result))
    if arguments.case_id:
        for outcome in timing.case_outcomes:
            print(
                "Case classification: "
                f"case_id={outcome.case_id} "
                f"expected_priority={outcome.expected_priority} "
                f"predicted_priority={outcome.predicted_priority} "
                f"expected_requires_action={outcome.expected_requires_action} "
                f"predicted_requires_action={outcome.predicted_requires_action}"
            )
    if usage.usage_available:
        usage_text = (
            f"prompt_tokens={usage.prompt_tokens} completion_tokens={usage.completion_tokens} "
            f"total_tokens={usage.total_tokens}"
        )
    else:
        usage_text = "prompt_tokens=unavailable completion_tokens=unavailable total_tokens=unavailable"
    print(
        "Kimi usage: "
        f"attempted={usage.attempted_requests} successful={usage.successful_requests} {usage_text}"
    )
    print(
        f"Kimi timing: elapsed_seconds={timing.elapsed_seconds:.3f} "
        f"average_latency_seconds={timing.average_latency_seconds:.3f}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
