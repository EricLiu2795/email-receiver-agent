"""Explicit live synthetic OpenAI evaluation; this command may incur API usage."""

import sys

from evaluation.dataset_loader import EvaluationDatasetError, load_evaluation_cases
from evaluation.evaluator import EvaluationError, evaluate_classifier
from evaluation.report_renderer import render_evaluation_report
from llm.openai_client import OpenAIClientConfigurationError, OpenAIStructuredModelClient
from llm.structured_classifier import StructuredLLMClassifier


def run_evaluation(openai_client):
    classifier = StructuredLLMClassifier(openai_client, openai_client.model_id)
    return evaluate_classifier(load_evaluation_cases(), classifier.classify_email), openai_client.usage_summary


def main():
    print("OpenAI synthetic evaluation is explicitly live and may incur API usage.", file=sys.stderr)
    try:
        result, usage = run_evaluation(OpenAIStructuredModelClient())
    except (OpenAIClientConfigurationError, EvaluationDatasetError, EvaluationError) as exc:
        print(f"OpenAI evaluation failed: {exc}", file=sys.stderr)
        return 1
    print(render_evaluation_report(result))
    print(
        "OpenAI usage: "
        f"attempted={usage.attempted_requests} successful={usage.successful_requests} "
        f"input_tokens={usage.input_tokens} output_tokens={usage.output_tokens}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
