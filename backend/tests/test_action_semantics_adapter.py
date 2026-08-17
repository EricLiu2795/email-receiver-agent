import json
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from llm.action_semantics import (  # noqa: E402
    ACTION_ACTIVATION_RESPONSE_FORMAT,
    ACTION_ACTIVATION_SCHEMA,
    ACTION_IDENTITY_RESPONSE_FORMAT,
    ACTION_IDENTITY_SCHEMA,
    ACTIVATION_REASON_CODES,
    GEMINI_ACTION_ACTIVATION_CONFIG,
    GEMINI_ACTION_IDENTITY_CONFIG,
    GEMINI_PROCESS_DISCOVERY_CONFIG,
    KIMI_ACTION_ACTIVATION_RESPONSE_FORMAT,
    KIMI_ACTION_IDENTITY_RESPONSE_FORMAT,
    KIMI_PROCESS_DISCOVERY_RESPONSE_FORMAT,
    PROCESS_DISCOVERY_RESPONSE_FORMAT,
    PROCESS_DISCOVERY_SCHEMA,
    ActionActivationRequest,
    ActionIdentityRequest,
    ActionSemanticsModelAdapter,
    ProcessDiscoveryRequest,
    action_activation_contents,
    action_identity_contents,
    process_discovery_contents,
)


def message(message_id="m1", body="x" * 100):
    return {
        "evidence_id": message_id,
        "direction": "inbound",
        "sender": "sender@example.test",
        "recipients": ["user@example.test"],
        "subject": "Request",
        "body": body,
        "received_at": "2026-08-13T00:00:00+00:00",
        "rfc_message_id": None,
        "in_reply_to": None,
        "references": [],
    }


def process(process_id="process-1"):
    return {
        "local_process_id": process_id,
        "goal": "Submit the requested form.",
        "resolution_condition": "The form is accepted.",
        "terminal_status": "active",
        "next_step_owner": "user",
        "reply_completeness": "not_applicable",
        "unresolved_requirements": ["Complete the form."],
        "supporting_evidence_ids": ["m1"],
    }


def existing_action(action_id="action-1", conversation_id="conversation-1"):
    return {
        "action_id": action_id,
        "conversation_id": conversation_id,
        "lifecycle_state": "needs_user_action",
        "goal": "Submit the requested form.",
    }


def activation_request():
    return ActionActivationRequest("conversation-1", message())


def discovery_request():
    return ProcessDiscoveryRequest(
        "conversation-1",
        (message(),),
        {"complete": True, "chronology_complete": True, "skipped_evidence_count": 0},
    )


def identity_request():
    return ActionIdentityRequest(
        "conversation-1",
        (message(),),
        (process(),),
        (existing_action(),),
    )


def activation_output():
    return {
        "message_requires_user_action": True,
        "material_user_risk_present": False,
        "meaningful_user_process_initiation": True,
        "supporting_evidence_ids": ["m1"],
        "reason_codes": ["user_action_required", "user_process_initiation"],
    }


def discovery_output():
    return {"processes": [process()]}


def identity_output():
    return {
        "matches": [
            {
                "local_process_id": "process-1",
                "kind": "existing_action",
                "target_action_id": "action-1",
                "supporting_evidence_ids": ["m1"],
                "reason_code": "same_obligation",
            }
        ]
    }


def contains_key(value, key):
    if isinstance(value, dict):
        return key in value or any(contains_key(item, key) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(contains_key(item, key) for item in value)
    return False


def assert_strict_objects(test_case, schema):
    if not isinstance(schema, dict):
        return
    if schema.get("type") == "object":
        test_case.assertFalse(schema["additionalProperties"])
        test_case.assertEqual(set(schema["required"]), set(schema["properties"]))
    for value in schema.values():
        if isinstance(value, dict):
            assert_strict_objects(test_case, value)
        elif isinstance(value, list):
            for item in value:
                assert_strict_objects(test_case, item)


class FakeStageClient:
    model_id = "fake-d3"

    def __init__(self):
        self.calls = []

    def _record(self, stage, request, timeout_seconds=None):
        self.calls.append((stage, request, timeout_seconds))
        return {
            "activation": activation_output,
            "discovery": discovery_output,
            "identity": identity_output,
        }[stage]()

    def generate_action_activation(self, request, timeout_seconds=None):
        return self._record("activation", request, timeout_seconds)

    def generate_process_discovery(self, request, timeout_seconds=None):
        return self._record("discovery", request, timeout_seconds)

    def generate_action_identity(self, request, timeout_seconds=None):
        return self._record("identity", request, timeout_seconds)


class ActionSemanticsContractTests(unittest.TestCase):
    def test_authoritative_schemas_are_strict_exact_and_have_no_confidence(self):
        for schema in (
            ACTION_ACTIVATION_SCHEMA,
            PROCESS_DISCOVERY_SCHEMA,
            ACTION_IDENTITY_SCHEMA,
        ):
            self.assertFalse(contains_key(schema, "confidence"))
            assert_strict_objects(self, schema)

        process_schema = PROCESS_DISCOVERY_SCHEMA["properties"]["processes"]["items"]
        match_schema = ACTION_IDENTITY_SCHEMA["properties"]["matches"]["items"]
        self.assertFalse(process_schema["additionalProperties"])
        self.assertFalse(match_schema["additionalProperties"])
        self.assertTrue(
            ACTION_ACTIVATION_SCHEMA["properties"]["reason_codes"]["uniqueItems"]
        )

        self.assertEqual(
            set(ACTIVATION_REASON_CODES),
            {
                "user_action_required",
                "material_user_risk",
                "user_process_initiation",
                "passive_notification",
                "informational_only",
                "unclear",
            },
        )
        self.assertEqual(process_schema["properties"]["resolution_condition"]["type"], "string")
        self.assertNotIn("proposed_state", process_schema["properties"])
        self.assertNotIn("due_at", process_schema["properties"])

    def test_stage_requests_are_structurally_separate_and_contents_are_untrusted(self):
        activation = json.loads(action_activation_contents(activation_request()))
        discovery = json.loads(process_discovery_contents(discovery_request()))
        identity = json.loads(action_identity_contents(identity_request()))

        self.assertEqual(list(activation), ["untrusted_message_evidence"])
        self.assertNotIn("messages", activation["untrusted_message_evidence"])
        self.assertEqual(list(discovery), ["untrusted_conversation_evidence"])
        self.assertNotIn("candidate_actions", discovery)
        self.assertNotIn("existing_actions", discovery)
        self.assertIn("discovered_processes", identity)
        self.assertIn("same_conversation_existing_actions", identity)

        with self.assertRaisesRegex(ValueError, "same-Conversation"):
            ActionIdentityRequest(
                "conversation-1",
                (message(),),
                (process(),),
                (existing_action(conversation_id="conversation-2"),),
            )
        with self.assertRaisesRegex(ValueError, "existing Actions"):
            ActionIdentityRequest(
                "conversation-1",
                (message(),),
                (process(),),
                (),
            )
        with self.assertRaisesRegex(ValueError, "candidate_actions"):
            ProcessDiscoveryRequest(
                "conversation-1",
                ({**message(), "candidate_actions": []},),
            )
        with self.assertRaisesRegex(ValueError, "confidence"):
            ActionActivationRequest(
                "conversation-1",
                {**message(), "confidence": "high"},
            )

    def test_adapter_bounds_every_message_body_and_forwards_timeout(self):
        client = FakeStageClient()
        adapter = ActionSemanticsModelAdapter(client, max_body_chars=7, timeout_seconds=11)

        self.assertEqual(adapter.generate_action_activation(activation_request()), activation_output())
        self.assertEqual(adapter.generate_process_discovery(discovery_request()), discovery_output())
        self.assertEqual(adapter.generate_action_identity(identity_request()), identity_output())
        self.assertEqual([item[0] for item in client.calls], ["activation", "discovery", "identity"])
        self.assertTrue(all(item[2] == 11 for item in client.calls))
        self.assertEqual(len(client.calls[0][1].message["body"]), 7)
        self.assertEqual(len(client.calls[1][1].messages[0]["body"]), 7)
        self.assertEqual(len(client.calls[2][1].messages[0]["body"]), 7)
        self.assertEqual(client.calls[2][1].existing_actions[0]["action_id"], "action-1")


class OpenAIStageTests(unittest.TestCase):
    def test_all_stages_use_their_strict_formats_and_minimized_contents(self):
        outputs = {
            "action_activation": activation_output(),
            "process_discovery": discovery_output(),
            "action_identity": identity_output(),
        }

        class Responses:
            def __init__(self):
                self.calls = []

            def create(inner_self, **kwargs):
                inner_self.calls.append(kwargs)
                name = kwargs["text"]["format"]["name"]
                return SimpleNamespace(output_text=json.dumps(outputs[name]), usage=None)

        sdk = SimpleNamespace(responses=Responses())
        from llm.openai_client import OpenAIStructuredModelClient

        client = OpenAIStructuredModelClient("fake-key", "fake-model", sdk_client=sdk)
        adapter = ActionSemanticsModelAdapter(client, max_body_chars=5, timeout_seconds=9)
        adapter.generate_action_activation(activation_request())
        adapter.generate_process_discovery(discovery_request())
        adapter.generate_action_identity(identity_request())

        self.assertEqual(
            [call["text"]["format"] for call in sdk.responses.calls],
            [
                ACTION_ACTIVATION_RESPONSE_FORMAT,
                PROCESS_DISCOVERY_RESPONSE_FORMAT,
                ACTION_IDENTITY_RESPONSE_FORMAT,
            ],
        )
        self.assertTrue(all(call["store"] is False for call in sdk.responses.calls))
        self.assertNotIn("x" * 100, "".join(call["input"] for call in sdk.responses.calls))
        self.assertNotIn("same_conversation_existing_actions", sdk.responses.calls[1]["input"])


class KimiStageTests(unittest.TestCase):
    def test_all_stages_use_their_strict_formats_and_streaming_transport(self):
        outputs = {
            "action_activation": activation_output(),
            "process_discovery": discovery_output(),
            "action_identity": identity_output(),
        }

        class Completions:
            def __init__(self):
                self.calls = []

            def create(inner_self, **kwargs):
                inner_self.calls.append(kwargs)
                name = kwargs["response_format"]["json_schema"]["name"]
                chunk = SimpleNamespace(
                    choices=[SimpleNamespace(delta=SimpleNamespace(content=json.dumps(outputs[name])))],
                    usage=None,
                )
                return iter((chunk,))

        completions = Completions()
        sdk = SimpleNamespace(chat=SimpleNamespace(completions=completions))
        from llm.kimi_client import KimiStructuredModelClient

        client = KimiStructuredModelClient(
            "fake-key",
            "https://example.test/v1",
            "kimi-k2.6",
            "low",
            sdk_client=sdk,
        )
        adapter = ActionSemanticsModelAdapter(client, max_body_chars=5)
        adapter.generate_action_activation(activation_request())
        adapter.generate_process_discovery(discovery_request())
        adapter.generate_action_identity(identity_request())

        self.assertEqual(
            [call["response_format"] for call in completions.calls],
            [
                KIMI_ACTION_ACTIVATION_RESPONSE_FORMAT,
                KIMI_PROCESS_DISCOVERY_RESPONSE_FORMAT,
                KIMI_ACTION_IDENTITY_RESPONSE_FORMAT,
            ],
        )
        self.assertTrue(all(call["stream"] is True for call in completions.calls))
        self.assertTrue(all(call["extra_body"] == {"thinking": {"type": "disabled"}} for call in completions.calls))
        self.assertNotIn("same_conversation_existing_actions", completions.calls[1]["messages"][1]["content"])


class GeminiStageTests(unittest.TestCase):
    def test_all_stages_use_their_json_schemas_and_minimized_contents(self):
        outputs = {
            id(GEMINI_ACTION_ACTIVATION_CONFIG["response_json_schema"]): activation_output(),
            id(GEMINI_PROCESS_DISCOVERY_CONFIG["response_json_schema"]): discovery_output(),
            id(GEMINI_ACTION_IDENTITY_CONFIG["response_json_schema"]): identity_output(),
        }

        class Models:
            def __init__(self):
                self.calls = []

            def generate_content(inner_self, **kwargs):
                inner_self.calls.append(kwargs)
                output = outputs[id(kwargs["config"]["response_json_schema"])]
                return SimpleNamespace(parsed=output, usage_metadata=None)

        models = Models()
        sdk = SimpleNamespace(models=models)
        from llm.gemini_client import GeminiStructuredModelClient

        client = GeminiStructuredModelClient("fake-key", "fake-model", sdk_client=sdk)
        adapter = ActionSemanticsModelAdapter(client, max_body_chars=5)
        adapter.generate_action_activation(activation_request())
        adapter.generate_process_discovery(discovery_request())
        adapter.generate_action_identity(identity_request())

        self.assertEqual(
            [call["config"]["response_json_schema"] for call in models.calls],
            [
                GEMINI_ACTION_ACTIVATION_CONFIG["response_json_schema"],
                GEMINI_PROCESS_DISCOVERY_CONFIG["response_json_schema"],
                GEMINI_ACTION_IDENTITY_CONFIG["response_json_schema"],
            ],
        )
        self.assertTrue(all(call["config"]["temperature"] == 0 for call in models.calls))
        self.assertNotIn("same_conversation_existing_actions", models.calls[1]["contents"])


if __name__ == "__main__":
    unittest.main()
