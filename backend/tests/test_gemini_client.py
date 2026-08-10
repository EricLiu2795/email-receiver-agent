from datetime import datetime, timezone
import importlib
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from evaluation.run_gemini_evaluation import run_evaluation
from llm.gemini_client import (
    GEMINI_CLASSIFICATION_SCHEMA, GeminiClientConfigurationError, GeminiRequestError,
    GeminiResponseError, GeminiStructuredModelClient,
)
from llm.structured_classifier import LLMClassificationRequest, LLMResponseValidationError, StructuredLLMClassifier, classify_email_with_fallback
from models.normalized_email import NormalizedEmail


class FakeUsage:
    def __init__(self, prompt_token_count=0, candidates_token_count=0):
        self.prompt_token_count = prompt_token_count
        self.candidates_token_count = candidates_token_count


class FakeResponse:
    def __init__(self, parsed=None, text=None, usage=None):
        self.parsed = parsed
        self.text = text
        self.usage_metadata = usage


class FakeModels:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.calls = []

    def generate_content(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.response


class FakeSDKClient:
    def __init__(self, response=None, error=None):
        self.models = FakeModels(response, error)


def valid_mapping(**overrides):
    value = {"priority": "high", "requires_action": True, "reason": "Concise reason.", "suggested_action": None, "matched_rule": "llm"}
    value.update(overrides)
    return value


def make_email():
    return NormalizedEmail(
        id="gemini-email", account="test", provider="synthetic", from_name="Sender",
        from_email="sender@example.test", to=["recipient@example.test"], subject="Urgent subject",
        received_at=datetime(2026, 1, 1, tzinfo=timezone.utc), body="SECRET BODY EXCERPT",
        has_attachments=True, labels=["private-label"],
    )


class GeminiClientTests(unittest.TestCase):
    def make_adapter(self, response=None, error=None):
        sdk = FakeSDKClient(response, error)
        return GeminiStructuredModelClient("fake-key", "gemini-fake", sdk_client=sdk), sdk

    def request(self):
        return LLMClassificationRequest("gemini-fake", "fixed instructions", "Sender", "sender@example.test", "Subject", datetime(2026, 1, 1, tzinfo=timezone.utc), "SECRET BODY EXCERPT", True)

    def test_adapter_uses_model_structured_schema_and_minimized_contents(self):
        adapter, sdk = self.make_adapter(FakeResponse(parsed=valid_mapping(), usage=FakeUsage(3, 2)))
        result = adapter.generate_classification(self.request(), timeout_seconds=10)
        call = sdk.models.calls[0]
        sent = json.loads(call["contents"])
        self.assertEqual(call["model"], "gemini-fake")
        self.assertEqual(call["config"]["response_mime_type"], "application/json")
        self.assertEqual(call["config"]["response_json_schema"], GEMINI_CLASSIFICATION_SCHEMA)
        self.assertEqual(set(sent["untrusted_email_data"]), {"sender_name", "sender_email", "subject", "received_at", "body_excerpt", "has_attachments"})
        self.assertNotIn("private-label", call["contents"])
        self.assertEqual(result, valid_mapping())
        self.assertEqual(adapter.usage_summary.input_tokens, 3)
        self.assertEqual(adapter.usage_summary.output_tokens, 2)

    def test_missing_key_and_provider_failures_are_sanitized(self):
        active_config = importlib.import_module("config")
        with patch.object(active_config, "GEMINI_API_KEY", ""), patch.object(active_config, "GEMINI_MODEL_ID", ""):
            with self.assertRaisesRegex(GeminiClientConfigurationError, "API key"):
                GeminiStructuredModelClient()
        adapter, _sdk = self.make_adapter(error=RuntimeError("network failure with secret body"))
        with self.assertRaises(GeminiRequestError) as error:
            adapter.generate_classification(self.request())
        self.assertNotIn("SECRET BODY EXCERPT", str(error.exception))

    def test_invalid_empty_response_and_missing_usage_are_safe(self):
        empty, _sdk = self.make_adapter(FakeResponse(parsed=None, text=""))
        with self.assertRaises(GeminiResponseError):
            empty.generate_classification(self.request())
        text_response, _sdk = self.make_adapter(FakeResponse(text=json.dumps(valid_mapping())))
        self.assertEqual(text_response.generate_classification(self.request()), valid_mapping())
        self.assertEqual(text_response.usage_summary.input_tokens, 0)

    def test_existing_structured_validation_and_fallback_remain_authoritative(self):
        adapter, _sdk = self.make_adapter(FakeResponse(parsed=valid_mapping(priority="critical")))
        classifier = StructuredLLMClassifier(adapter, "gemini-fake")
        with self.assertRaises(LLMResponseValidationError):
            classifier.classify_email(make_email())
        failed_adapter, _sdk = self.make_adapter(error=RuntimeError("offline"))
        result = classify_email_with_fallback(make_email(), StructuredLLMClassifier(failed_adapter, "gemini-fake"))
        self.assertEqual(result.priority, "high")

    def test_injected_fake_live_evaluation_reports_usage_without_state_or_gmail(self):
        adapter, _sdk = self.make_adapter(FakeResponse(parsed=valid_mapping(), usage=FakeUsage(1, 1)))
        result, usage = run_evaluation(adapter)
        self.assertEqual(result.total_cases, 26)
        self.assertEqual((usage.attempted_requests, usage.successful_requests), (26, 26))
        self.assertEqual((usage.input_tokens, usage.output_tokens), (26, 26))


if __name__ == "__main__":
    unittest.main()
