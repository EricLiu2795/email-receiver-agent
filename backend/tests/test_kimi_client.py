from datetime import datetime, timezone
import importlib
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from evaluation.run_kimi_evaluation import run_evaluation
from llm.kimi_client import (
    KIMI_CLASSIFICATION_SCHEMA,
    KimiClientConfigurationError,
    KimiRequestError,
    KimiResponseError,
    KimiStructuredModelClient,
)
from llm.provider_factory import create_structured_model_client
from llm.structured_classifier import (
    LLMClassificationRequest,
    LLMResponseValidationError,
    StructuredLLMClassifier,
)
from models.normalized_email import NormalizedEmail


class FakeUsage:
    def __init__(self, prompt_tokens=0, completion_tokens=0, total_tokens=0):
        self.prompt_tokens = prompt_tokens
        self.completion_tokens = completion_tokens
        self.total_tokens = total_tokens


class FakeMessage:
    def __init__(self, content=None):
        self.content = content


class FakeChoice:
    def __init__(self, content=None):
        self.message = FakeMessage(content)


class FakeDelta:
    def __init__(self, content=None):
        self.content = content


class FakeChunk:
    def __init__(self, content=None, usage=None, choices=None):
        self.choices = choices if choices is not None else [type("StreamChoice", (), {"delta": FakeDelta(content)})()]
        self.usage = usage


class FakeStream:
    def __init__(self, chunks):
        self.chunks = chunks

    def __iter__(self):
        return iter(self.chunks)


class FakeCompletion:
    def __init__(self, content=None, choices=None, usage=None):
        self.choices = choices if choices is not None else [FakeChoice(content)]
        self.usage = usage

    def __iter__(self):
        if not self.choices:
            return iter([FakeChunk(choices=[], usage=self.usage)])
        return iter([FakeChunk(self.choices[0].message.content, usage=self.usage)])


class FakeCompletions:
    def __init__(self, completion=None, error=None):
        self.completion = completion
        self.error = error
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.completion


class FakeChat:
    def __init__(self, completion=None, error=None):
        self.completions = FakeCompletions(completion, error)


class FakeKimiSDK:
    def __init__(self, completion=None, error=None):
        self.chat = FakeChat(completion, error)
        self.timeout_values = []

    def with_options(self, **kwargs):
        self.timeout_values.append(kwargs.get("timeout"))
        return self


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
        "kimi-k2.6", "fixed classification instructions", "Sender", "sender@example.test",
        "Urgent subject", datetime(2026, 1, 1, tzinfo=timezone.utc),
        "PRIVATE BODY EXCERPT", True,
    )


def make_email():
    return NormalizedEmail(
        id="kimi-email", account="test", provider="synthetic", from_name="Sender",
        from_email="sender@example.test", to=["recipient@example.test"], subject="Urgent subject",
        received_at=datetime(2026, 1, 1, tzinfo=timezone.utc), body="PRIVATE BODY EXCERPT",
        has_attachments=False,
    )


class KimiClientTests(unittest.TestCase):
    def make_adapter(self, completion=None, error=None, model_id="kimi-k2.6", **kwargs):
        sdk = FakeKimiSDK(completion, error)
        return KimiStructuredModelClient(
            "fake-key", "https://api.moonshot.cn/v1", model_id,
            sdk_client=sdk, **kwargs
        ), sdk

    def test_k2_uses_chat_completions_strict_schema_and_non_thinking_mode(self):
        adapter, sdk = self.make_adapter(
            FakeCompletion(json.dumps(valid_mapping()), usage=FakeUsage(3, 2, 5))
        )
        self.assertEqual(adapter.generate_classification(make_request(), timeout_seconds=9), valid_mapping())
        call = sdk.chat.completions.calls[0]
        self.assertEqual(call["model"], "kimi-k2.6")
        self.assertTrue(call["stream"])
        self.assertEqual(call["stream_options"], {"include_usage": True})
        self.assertEqual(call["response_format"]["type"], "json_schema")
        self.assertTrue(call["response_format"]["json_schema"]["strict"])
        self.assertEqual(call["response_format"]["json_schema"]["schema"], KIMI_CLASSIFICATION_SCHEMA)
        self.assertFalse(call["response_format"]["json_schema"]["schema"]["additionalProperties"])
        self.assertEqual(call["extra_body"], {"thinking": {"type": "disabled"}})
        self.assertNotIn("reasoning_effort", call)
        self.assertFalse(hasattr(sdk, "responses"))
        self.assertEqual(sdk.timeout_values, [9])
        self.assertEqual((adapter.usage_summary.prompt_tokens, adapter.usage_summary.completion_tokens, adapter.usage_summary.total_tokens), (3, 2, 5))

    def test_sdk_factory_receives_moonshot_base_url_and_valid_content_becomes_typed_result(self):
        captured = {}

        def sdk_factory(api_key, base_url):
            captured["api_key"] = api_key
            captured["base_url"] = base_url
            return FakeKimiSDK(FakeCompletion(json.dumps(valid_mapping())))

        adapter = KimiStructuredModelClient(
            api_key="fake-key", base_url="https://api.moonshot.cn/v1", model_id="kimi-k2.6",
            sdk_factory=sdk_factory,
        )
        result = StructuredLLMClassifier(adapter, "kimi-k2.6").classify_email(make_email())
        self.assertEqual(captured["base_url"], "https://api.moonshot.cn/v1")
        self.assertEqual(result.priority, "high")
        self.assertFalse(adapter.usage_summary.usage_available)

    def test_k3_only_receives_reasoning_effort(self):
        adapter, sdk = self.make_adapter(
            FakeCompletion(json.dumps(valid_mapping())), model_id="kimi-k3", reasoning_effort="low"
        )
        adapter.generate_classification(make_request())
        call = sdk.chat.completions.calls[0]
        self.assertEqual(call["reasoning_effort"], "low")
        self.assertNotIn("thinking", call)

    def test_stream_chunks_are_concatenated_and_empty_chunks_are_ignored(self):
        stream = FakeStream([
            FakeChunk("{"),
            FakeChunk(None, choices=[]),
            FakeChunk('"priority":"high","requires_action":true,'),
            FakeChunk('"reason":"ok","suggested_action":null,"matched_rule":"llm"}'),
            FakeChunk(None, usage=FakeUsage(4, 3, 7), choices=[]),
        ])
        adapter, sdk = self.make_adapter(stream)
        result = adapter.generate_classification(make_request())
        self.assertEqual(result, valid_mapping(reason="ok"))
        self.assertEqual(
            (adapter.usage_summary.prompt_tokens, adapter.usage_summary.completion_tokens, adapter.usage_summary.total_tokens),
            (4, 3, 7),
        )
        self.assertEqual(sdk.chat.completions.calls[0]["stream"], True)

    def test_minimized_messages_and_typed_validation_remain_authoritative(self):
        adapter, sdk = self.make_adapter(FakeCompletion(json.dumps(valid_mapping(priority="critical"))))
        classifier = StructuredLLMClassifier(adapter, "kimi-k2.6")
        with self.assertRaises(LLMResponseValidationError):
            classifier.classify_email(make_email())
        sent = json.loads(sdk.chat.completions.calls[0]["messages"][1]["content"])
        self.assertEqual(set(sent["untrusted_email_data"]), {"sender_name", "sender_email", "subject", "received_at", "body_excerpt", "has_attachments"})

    def test_configuration_and_response_failures_are_sanitized(self):
        active_config = importlib.import_module("config")
        with patch.object(active_config, "MOONSHOT_API_KEY", ""), patch.object(
            active_config, "KIMI_MODEL_ID", "kimi-k2.6"
        ):
            with self.assertRaisesRegex(KimiClientConfigurationError, "API key"):
                KimiStructuredModelClient()
        with patch.object(active_config, "MOONSHOT_API_KEY", "private-test-key"), patch.object(
            active_config, "KIMI_MODEL_ID", ""
        ):
            with self.assertRaises(KimiClientConfigurationError) as error:
                KimiStructuredModelClient()
        self.assertNotIn("private-test-key", str(error.exception))

        malformed, _sdk = self.make_adapter(FakeCompletion("not json"))
        with self.assertRaises(KimiResponseError):
            malformed.generate_classification(make_request())
        no_choices, _sdk = self.make_adapter(FakeCompletion(choices=[]))
        with self.assertRaises(KimiResponseError):
            no_choices.generate_classification(make_request())
        empty_content, _sdk = self.make_adapter(FakeCompletion(""))
        with self.assertRaises(KimiResponseError):
            empty_content.generate_classification(make_request())
        failed, _sdk = self.make_adapter(error=RuntimeError("PRIVATE BODY EXCERPT private-test-key"))
        with self.assertRaises(KimiRequestError) as error:
            failed.generate_classification(make_request())
        self.assertEqual(error.exception.category, "provider_request")
        self.assertNotIn("PRIVATE BODY EXCERPT", str(error.exception))
        self.assertNotIn("private-test-key", str(error.exception))

    def test_factory_and_fake_one_case_evaluation(self):
        client = create_structured_model_client(
            "kimi", api_key="fake-key", base_url="https://api.moonshot.cn/v1",
            model_id="kimi-k2.6", sdk_client=FakeKimiSDK(
                FakeCompletion(json.dumps(valid_mapping()), usage=FakeUsage(1, 1, 2))
            )
        )
        self.assertIsInstance(client, KimiStructuredModelClient)
        clock_values = iter((10.0, 10.5))
        result, usage, timing = run_evaluation(client, case_id="eval_01_interview", clock=lambda: next(clock_values))
        self.assertEqual(result.total_cases, 1)
        self.assertEqual((usage.attempted_requests, usage.successful_requests), (1, 1))
        self.assertEqual((usage.prompt_tokens, usage.completion_tokens, usage.total_tokens), (1, 1, 2))
        self.assertEqual((timing.elapsed_seconds, timing.average_latency_seconds), (0.5, 0.5))
        self.assertEqual(timing.case_outcomes[0].case_id, "eval_01_interview")
        self.assertEqual(timing.case_outcomes[0].expected_priority, "high")
        self.assertEqual(timing.case_outcomes[0].predicted_priority, "high")


if __name__ == "__main__":
    unittest.main()
