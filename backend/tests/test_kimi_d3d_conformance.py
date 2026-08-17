"""Deterministic tests for the H4-D3D Kimi structured conformance repair.

Covers: provider schema adaptation (enum-free reason_codes for Kimi), request
serialization, interpreter diagnostics (stage/category/field path/expected/
observed), evaluator diagnostic persistence, and error clustering. No network.
"""

from datetime import datetime, timezone
from pathlib import Path
import json
import sys
import unittest
from unittest.mock import patch


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))


from llm.action_semantics import (  # noqa: E402
    ACTION_ACTIVATION_SCHEMA,
    KIMI_ACTION_ACTIVATION_RESPONSE_FORMAT,
    KIMI_ACTION_ACTIVATION_SCHEMA,
    ActionActivationRequest,
)
from llm.kimi_client import KimiStructuredModelClient  # noqa: E402
from models.normalized_email import MessageDirection, NormalizedEmail  # noqa: E402
from services.action_semantics_interpretation import (  # noqa: E402
    ActionSemanticsInterpretationError,
    ActionSemanticsInterpreter,
)
from evaluation.action_dogfood.context import ContextMode, prepare_requests  # noqa: E402
from evaluation.action_dogfood.models import DogfoodCase, ExpectedAction  # noqa: E402
from evaluation.action_dogfood.runner import execute_live, score_records  # noqa: E402
from models.action import ActionLifecycleState, TransitionRecommendationKind  # noqa: E402


UTC = timezone.utc


def message(identifier="m1"):
    return NormalizedEmail(
        id=identifier, account="synthetic", provider="synthetic", from_name="Sender",
        from_email="sender@example.test", to=["user@example.test"], subject="Task",
        received_at=datetime(2026, 8, 1, tzinfo=UTC), body="Please provide the document.",
        has_attachments=False, direction=MessageDirection.INBOUND,
    )


def gold(identifier="A1"):
    return ExpectedAction(
        identifier, "Provide document", "Document received",
        ActionLifecycleState.NEEDS_USER_ACTION, None, ("m1",),
        TransitionRecommendationKind.NEW_ACTION, None,
    )


def case(case_id="case-1"):
    return DogfoodCase(
        case_id, "Synthetic case", f"conv-{case_id}", (message(),), (), (gold(),)
    )


class FakeDelta:
    def __init__(self, content):
        self.content = content


class FakeStream:
    def __init__(self, content):
        self.content = content

    def __iter__(self):
        chunk = type("Chunk", (), {
            "choices": [type("Choice", (), {"delta": FakeDelta(self.content)})()],
            "usage": None,
        })()
        return iter([chunk])


class FakeCompletions:
    def __init__(self, content):
        self.content = content
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return FakeStream(self.content)


class FakeSDK:
    def __init__(self, content):
        self.chat = type("Chat", (), {"completions": FakeCompletions(content)})()

    def with_options(self, **kwargs):
        return self


class MalformedActivationModel:
    """Provider fake returning a structurally-invalid activation object."""

    model_id = "malformed-model"

    def generate_action_activation(self, request):
        return {"message_requires_user_action": True}  # missing 4 required fields

    def generate_process_discovery(self, request):
        return {"processes": []}

    def generate_action_identity(self, request):
        return {"matches": []}


class KimiD3DConformanceTests(unittest.TestCase):
    def test_kimi_activation_schema_drops_enum_but_openai_keeps_it(self):
        # Kimi reason_codes is a plain string array; OpenAI/Gemini keep the enum.
        kimi_items = KIMI_ACTION_ACTIVATION_SCHEMA["properties"]["reason_codes"]["items"]
        self.assertNotIn("enum", kimi_items)
        self.assertNotIn("uniqueItems", KIMI_ACTION_ACTIVATION_SCHEMA["properties"]["reason_codes"])
        openai_items = ACTION_ACTIVATION_SCHEMA["properties"]["reason_codes"]["items"]
        self.assertIn("enum", openai_items)
        self.assertEqual(
            set(openai_items["enum"]),
            {
                "user_action_required", "material_user_risk", "user_process_initiation",
                "passive_notification", "informational_only", "unclear",
            },
        )

    def test_activation_schema_feature_inventory(self):
        schema = ACTION_ACTIVATION_SCHEMA
        self.assertEqual(schema["type"], "object")
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(
            set(schema["required"]),
            {
                "message_requires_user_action", "material_user_risk_present",
                "meaningful_user_process_initiation", "supporting_evidence_ids", "reason_codes",
            },
        )
        for key in (
            "message_requires_user_action", "material_user_risk_present",
            "meaningful_user_process_initiation",
        ):
            self.assertEqual(schema["properties"][key], {"type": "boolean"})
        self.assertEqual(schema["properties"]["supporting_evidence_ids"]["type"], "array")
        self.assertEqual(schema["properties"]["reason_codes"]["items"]["type"], "string")

    def test_kimi_request_serialization_uses_nested_json_schema_and_kimi_schema(self):
        valid = {
            "message_requires_user_action": True,
            "material_user_risk_present": False,
            "meaningful_user_process_initiation": False,
            "supporting_evidence_ids": ["m1"],
            "reason_codes": ["user_action_required"],
        }
        sdk = FakeSDK(json.dumps(valid))
        client = KimiStructuredModelClient(
            "fake-key", "https://api.moonshot.ai/v1", "kimi-k2.6", sdk_client=sdk
        )
        request = ActionActivationRequest("conv-1", {
            "evidence_id": "m1", "direction": "inbound", "sender": "s@x.test",
            "recipients": ["u@x.test"], "subject": "Task", "body": "Do it",
            "received_at": "2026-08-01T09:00:00+00:00",
        })
        client.generate_action_activation(request)
        call = sdk.chat.completions.calls[0]
        self.assertEqual(call["response_format"], KIMI_ACTION_ACTIVATION_RESPONSE_FORMAT)
        self.assertEqual(call["response_format"]["type"], "json_schema")
        self.assertTrue(call["response_format"]["json_schema"]["strict"])
        self.assertEqual(call["response_format"]["json_schema"]["schema"], KIMI_ACTION_ACTIVATION_SCHEMA)
        self.assertTrue(call["stream"])
        self.assertEqual(call["extra_body"], {"thinking": {"type": "disabled"}})

    def test_interpreter_diagnostic_carries_stage_category_path_expected_observed(self):
        class Stub:
            def __init__(self, response):
                self.response = response

            def generate_action_activation(self, request):
                return self.response

            def generate_process_discovery(self, request):
                return {"processes": []}

            def generate_action_identity(self, request):
                return {"matches": []}

        # missing field
        with self.assertRaises(ActionSemanticsInterpretationError) as cm:
            ActionSemanticsInterpreter(Stub({"message_requires_user_action": True})).assess_activation(
                "conv-1", message()
            )
        diag = cm.exception.diagnostic
        self.assertEqual(diag.stage.value, "activation")
        self.assertEqual(diag.category, "missing_field")
        self.assertEqual(diag.field_path, "activation.material_user_risk_present")
        self.assertIn("supporting_evidence_ids", diag.expected_constraint)

        # wrapper object -> unexpected field (all required keys present plus one extra)
        wrapped = {
            "message_requires_user_action": True,
            "material_user_risk_present": False,
            "meaningful_user_process_initiation": False,
            "supporting_evidence_ids": ["m1"],
            "reason_codes": ["user_action_required"],
            "assessment": {},
        }
        with self.assertRaises(ActionSemanticsInterpretationError) as cm2:
            ActionSemanticsInterpreter(Stub(wrapped)).assess_activation("conv-1", message())
        self.assertEqual(cm2.exception.diagnostic.category, "unexpected_field")
        self.assertEqual(cm2.exception.diagnostic.field_path, "activation.assessment")

        # invalid enum value in reason_codes
        bad_enum = {
            "message_requires_user_action": True,
            "material_user_risk_present": False,
            "meaningful_user_process_initiation": False,
            "supporting_evidence_ids": ["m1"],
            "reason_codes": ["DEADLINE_IMPOSED"],
        }
        with self.assertRaises(ActionSemanticsInterpretationError) as cm3:
            ActionSemanticsInterpreter(Stub(bad_enum)).assess_activation("conv-1", message())
        diag3 = cm3.exception.diagnostic
        self.assertEqual(diag3.category, "enum_error")
        self.assertEqual(diag3.field_path, "activation.reason_codes[0]")
        self.assertIn("user_action_required", diag3.expected_constraint)
        self.assertIn("DEADLINE_IMPOSED", diag3.observed_summary)

        # non-boolean
        non_bool = {
            "message_requires_user_action": "yes",
            "material_user_risk_present": False,
            "meaningful_user_process_initiation": False,
            "supporting_evidence_ids": ["m1"],
            "reason_codes": [],
        }
        with self.assertRaises(ActionSemanticsInterpretationError) as cm4:
            ActionSemanticsInterpreter(Stub(non_bool)).assess_activation("conv-1", message())
        self.assertEqual(cm4.exception.diagnostic.category, "type_error")
        self.assertIn("boolean", cm4.exception.diagnostic.expected_constraint)

    def test_execute_live_persists_structured_validation_diagnostics(self):
        item = case()
        prepared = prepare_requests((item,), (ContextMode.NO_CLASSIFIER_CONTEXT,))
        model = MalformedActivationModel()
        records = execute_live((item,), prepared, model, provider="kimi",
                               model_id=model.model_id, progress=lambda *_: None)
        record = records[0]
        self.assertEqual(record["provider_error"], "validation:missing_field")
        self.assertEqual(record["semantic_stage"], "activation")
        self.assertEqual(record["validation_category"], "missing_field")
        self.assertEqual(record["validation_field_path"], "activation.material_user_risk_present")
        self.assertIn("supporting_evidence_ids", record["validation_expected"])

    def test_error_clusters_preserve_validation_category_and_field(self):
        item = case()
        prepared = prepare_requests((item,), (ContextMode.NO_CLASSIFIER_CONTEXT,))
        model = MalformedActivationModel()
        records = execute_live((item,), prepared, model, provider="kimi",
                               model_id=model.model_id, progress=lambda *_: None)
        scores = score_records((item,), records)
        cluster_names = set(scores["error_clusters"])
        self.assertIn("validation:missing_field@activation.material_user_risk_present", cluster_names)

    def test_generic_provider_failure_still_reports_runtimeerror(self):
        class RaisingModel:
            model_id = "raising-model"

            def generate_action_activation(self, request):
                raise RuntimeError("private detail")

            def generate_process_discovery(self, request):
                raise RuntimeError("private detail")

            def generate_action_identity(self, request):
                raise RuntimeError("private detail")

        item = case()
        prepared = prepare_requests((item,), (ContextMode.NO_CLASSIFIER_CONTEXT,))
        records = execute_live((item,), prepared, RaisingModel(), provider="kimi",
                               model_id="raising-model", progress=lambda *_: None)
        self.assertTrue(all(r["provider_error"] == "runtimeerror" for r in records))
        self.assertTrue(all(r["validation_category"] is None for r in records))


if __name__ == "__main__":
    unittest.main()