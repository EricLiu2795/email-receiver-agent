from datetime import datetime, timezone
import importlib
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from evaluation.run_openai_evaluation import run_evaluation
from llm.gemini_client import GeminiStructuredModelClient
from llm.openai_client import (
    OPENAI_CLASSIFICATION_SCHEMA,
    OpenAIClientConfigurationError,
    OpenAIRequestError,
    OpenAIResponseError,
    OpenAIStructuredModelClient,
)
from llm.provider_factory import (
    LLMProviderConfigurationError,
    create_structured_model_client,
)
from llm.structured_classifier import (
    LLMClassificationRequest,
    LLMResponseValidationError,
    StructuredLLMClassifier,
    classify_email_with_fallback,
)
from models.normalized_email import NormalizedEmail


class FakeUsage:
    def __init__(self, input_tokens=0, output_tokens=0):
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens


class FakeResponse:
    def __init__(self, output_text=None, usage=None):
        self.output_text = output_text
        self.usage = usage


class FakeResponses:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.response


class FakeOpenAISDK:
    def __init__(self, response=None, error=None):
        self.responses = FakeResponses(response, error)
        self.timeout_values = []

    def with_options(self, **kwargs):
        self.timeout_values.append(kwargs.get("timeout"))
        return self


class FakeGeminiSDK:
    """Factory selection needs no Gemini call, only the expected SDK surface."""

    class Models:
        def generate_content(self, **_kwargs):
            raise AssertionError("Factory test must not call Gemini.")

    models = Models()


def valid_mapping(**overrides):
    value = {
        "priority": "high",
        "requires_action": True,
        "reason": "Concise reason.",
        "suggested_action": None,
        "matched_rule": "llm",
    }
    value.update(overrides)
    return value


def make_request():
    return LLMClassificationRequest(
        "openai-fake",
        "fixed classification instructions",
        "Sender",
        "sender@example.test",
        "Urgent subject",
        datetime(2026, 1, 1, tzinfo=timezone.utc),
        "PRIVATE BODY EXCERPT",
        True,
    )


def make_email():
    return NormalizedEmail(
        id="openai-email",
        account="test",
        provider="synthetic",
        from_name="Sender",
        from_email="sender@example.test",
        to=["recipient@example.test"],
        subject="Urgent subject",
        received_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        body="PRIVATE BODY EXCERPT",
        has_attachments=False,
    )


class OpenAIClientTests(unittest.TestCase):
    def make_adapter(self, response=None, error=None):
        sdk = FakeOpenAISDK(response=response, error=error)
        return OpenAIStructuredModelClient(
            "fake-key", "openai-fake", sdk_client=sdk
        ), sdk

    def test_adapter_uses_responses_strict_schema_and_minimized_input(self):
        adapter, sdk = self.make_adapter(
            FakeResponse(json.dumps(valid_mapping()), FakeUsage(3, 2))
        )
        result = adapter.generate_classification(make_request(), timeout_seconds=11)
        call = sdk.responses.calls[0]
        sent = json.loads(call["input"])
        format_config = call["text"]["format"]

        self.assertEqual(call["model"], "openai-fake")
        self.assertFalse(call["store"])
        self.assertTrue(format_config["strict"])
        self.assertFalse(format_config["schema"]["additionalProperties"])
        self.assertEqual(format_config["schema"], OPENAI_CLASSIFICATION_SCHEMA)
        self.assertEqual(
            set(sent["untrusted_email_data"]),
            {"sender_name", "sender_email", "subject", "received_at", "body_excerpt", "has_attachments"},
        )
        self.assertNotIn("PRIVATE BODY EXCERPT", call["instructions"])
        self.assertEqual(sdk.timeout_values, [11])
        self.assertEqual(result, valid_mapping())
        self.assertEqual((adapter.usage_summary.input_tokens, adapter.usage_summary.output_tokens), (3, 2))

    def test_configuration_response_and_request_errors_are_sanitized(self):
        active_config = importlib.import_module("config")
        with patch.object(active_config, "OPENAI_API_KEY", ""), patch.object(active_config, "OPENAI_MODEL_ID", ""):
            with self.assertRaisesRegex(OpenAIClientConfigurationError, "API key"):
                OpenAIStructuredModelClient()
        with patch.object(active_config, "OPENAI_API_KEY", "private-test-key"), patch.object(
            active_config, "OPENAI_MODEL_ID", ""
        ):
            with self.assertRaises(OpenAIClientConfigurationError) as error:
                OpenAIStructuredModelClient()
        self.assertNotIn("private-test-key", str(error.exception))
        with self.assertRaisesRegex(OpenAIClientConfigurationError, "model ID"):
            OpenAIStructuredModelClient("fake-key", "")

        failed, _sdk = self.make_adapter(error=RuntimeError("PRIVATE BODY EXCERPT"))
        with self.assertRaises(OpenAIRequestError) as error:
            failed.generate_classification(make_request())
        self.assertNotIn("PRIVATE BODY EXCERPT", str(error.exception))

        empty, _sdk = self.make_adapter(FakeResponse(""))
        with self.assertRaises(OpenAIResponseError):
            empty.generate_classification(make_request())
        invalid, _sdk = self.make_adapter(FakeResponse("[]"))
        with self.assertRaises(OpenAIResponseError):
            invalid.generate_classification(make_request())

    def test_explicit_openai_adapter_uses_centrally_loaded_configuration(self):
        sdk = FakeOpenAISDK(FakeResponse(json.dumps(valid_mapping())))
        active_config = importlib.import_module("config")
        with patch.object(active_config, "OPENAI_API_KEY", "test-openai-key"), patch.object(
            active_config, "OPENAI_MODEL_ID", "gpt-5-nano"
        ):
            adapter = OpenAIStructuredModelClient(sdk_client=sdk)
        self.assertEqual(adapter.model_id, "gpt-5-nano")
        self.assertEqual(adapter.generate_classification(make_request()), valid_mapping())

    def test_application_validation_and_fallback_remain_authoritative(self):
        invalid_adapter, _sdk = self.make_adapter(
            FakeResponse(json.dumps(valid_mapping(priority="critical")))
        )
        classifier = StructuredLLMClassifier(invalid_adapter, "openai-fake")
        with self.assertRaises(LLMResponseValidationError):
            classifier.classify_email(make_email())

        failed_adapter, _sdk = self.make_adapter(error=RuntimeError("offline"))
        fallback = classify_email_with_fallback(
            make_email(), StructuredLLMClassifier(failed_adapter, "openai-fake")
        )
        self.assertEqual(fallback.priority, "high")

    def test_provider_factory_selects_both_providers_and_rejects_unknown(self):
        openai_client = create_structured_model_client(
            " OpenAI ", api_key="fake-key", model_id="openai-fake", sdk_client=FakeOpenAISDK()
        )
        gemini_client = create_structured_model_client(
            "gemini", api_key="fake-key", model_id="gemini-fake", sdk_client=FakeGeminiSDK()
        )
        self.assertIsInstance(openai_client, OpenAIStructuredModelClient)
        self.assertIsInstance(gemini_client, GeminiStructuredModelClient)
        with self.assertRaisesRegex(LLMProviderConfigurationError, "Unsupported LLM provider"):
            create_structured_model_client("unsupported")

    def test_injected_fake_evaluation_reports_usage_without_gmail_or_state(self):
        adapter, _sdk = self.make_adapter(
            FakeResponse(json.dumps(valid_mapping()), FakeUsage(1, 1))
        )
        result, usage = run_evaluation(adapter)
        self.assertEqual(result.total_cases, 26)
        self.assertEqual((usage.attempted_requests, usage.successful_requests), (26, 26))
        self.assertEqual((usage.input_tokens, usage.output_tokens), (26, 26))

    def test_missing_usage_is_safe_and_does_not_require_sdk_at_import(self):
        adapter, _sdk = self.make_adapter(FakeResponse(json.dumps(valid_mapping())))
        self.assertEqual(adapter.generate_classification(make_request()), valid_mapping())
        self.assertEqual((adapter.usage_summary.input_tokens, adapter.usage_summary.output_tokens), (0, 0))


if __name__ == "__main__":
    unittest.main()
