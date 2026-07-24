"""Explicit live synthetic Gemini evaluation; this command may incur API usage."""

import sys

from evaluation.dataset_loader import EvaluationDatasetError, load_evaluation_cases
from evaluation.evaluator import EvaluationError, evaluate_classifier
from evaluation.report_renderer import render_evaluation_report
from llm.gemini_client import GeminiClientConfigurationError, GeminiStructuredModelClient
from llm.structured_classifier import StructuredLLMClassifier


def run_evaluation(gemini_client):
    classifier = StructuredLLMClassifier(gemini_client, gemini_client.model_id)
    return evaluate_classifier(load_evaluation_cases(), classifier.classify_email), gemini_client.usage_summary


def main():
    print("Gemini synthetic evaluation is explicitly live and may incur API usage.", file=sys.stderr)
    try:
        result, usage = run_evaluation(GeminiStructuredModelClient())
    except (GeminiClientConfigurationError, EvaluationDatasetError, EvaluationError) as exc:
        print(f"Gemini evaluation failed: {exc}", file=sys.stderr)
        return 1
    print(render_evaluation_report(result))
    print(f"Gemini usage: attempted={usage.attempted_requests} successful={usage.successful_requests} input_tokens={usage.input_tokens} output_tokens={usage.output_tokens}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
