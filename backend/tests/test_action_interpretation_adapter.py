import json
from datetime import datetime, timezone
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from llm.action_interpretation import (  # noqa: E402
    ACTION_INTERPRETATION_RESPONSE_FORMAT,
    ActionInterpretationModelAdapter,
    bounded_action_interpretation_request,
    create_action_interpretation_model,
)
from models.action import Action, ActionLifecycleState  # noqa: E402
from models.normalized_email import MessageDirection, NormalizedEmail  # noqa: E402
from services.action_interpretation import (  # noqa: E402
    ActionInterpretationRequest,
    ActionInterpretationService,
    ConversationEvidencePack,
)


UTC = timezone.utc


def make_email(message_id="m1", body="Please send your availability.", direction=MessageDirection.INBOUND):
    return NormalizedEmail(
        id=message_id,
        account="acct",
        provider="fake",
        from_name="Recruiter" if direction is MessageDirection.INBOUND else "User",
        from_email="recruiter@example.test" if direction is MessageDirection.INBOUND else "user@example.test",
        to=["user@example.test"] if direction is MessageDirection.INBOUND else ["recruiter@example.test"],
        subject="Interview scheduling",
        received_at=datetime(2026, 1, 1, tzinfo=UTC),
        body=body,
        has_attachments=False,
        direction=direction,
    )


def make_action():
    return Action(
        action_id="action-1",
        conversation_id="conversation-1",
        lifecycle_state=ActionLifecycleState.NEEDS_USER_ACTION,
        goal="Reach a confirmed interview time.",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        updated_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


def make_request():
    return ActionInterpretationRequest(
        instructions="Interpret only the supplied evidence.",
        conversation_id="conversation-1",
        messages=({
            "evidence_id": "m1",
            "direction": "inbound",
            "sender": "recruiter@example.test",
            "recipients": ["user@example.test"],
            "subject": "Interview",
            "body": "x" * 100,
            "received_at": "2026-01-01T00:00:00+00:00",
            "rfc_message_id": None,
            "in_reply_to": None,
            "references": [],
        },),
        active_actions=({
            "action_id": "action-1",
            "conversation_id": "conversation-1",
            "lifecycle_state": "needs_user_action",
            "goal": "Reach a confirmed interview time.",
            "resolution_description": "Interview time is confirmed.",
            "due": None,
        },),
        terminal_actions=(),
        requires_action_by_message={"m1": True},
        hydration=None,
    )


def valid_response(**overrides):
    result = {
        "recommendation_id": "rec-1",
        "kind": "existing_action",
        "target_action_id": "action-1",
        "proposed_state": "waiting_for_other_party",
        "reason": "The supplied outbound response addresses the active obligation.",
        "reason_code": "substantive_response",
        "confidence": 0.9,
        "supporting_evidence_ids": ["m1"],
        "explicit_user_obligation_present": False,
        "explicit_inbound_obligation_present": False,
        "substantive_user_response_present": True,
        "explicit_resolution_evidence_present": False,
        "explicit_cancellation_evidence_present": False,
        "action_goal": None,
        "resolution_description": None,
        "due_date_operation": None,
        "due_at": None,
        "due_at_precision": None,
    }
    result.update(overrides)
    return result


class FakeInterpretationClient:
    model_id = "fake-action-model"

    def __init__(self, response=None, error=None):
        self.response = response if response is not None else valid_response()
        self.error = error
        self.requests = []

    def generate_interpretation(self, request, timeout_seconds=None):
        self.requests.append((request, timeout_seconds))
        if self.error:
            raise self.error
        return self.response


class ActionInterpretationAdapterTests(unittest.TestCase):
    def test_adapter_bounds_evidence_and_preserves_action_context(self):
        client = FakeInterpretationClient()
        adapter = ActionInterpretationModelAdapter(client, max_body_chars=12, timeout_seconds=7)
        response = adapter.generate_interpretation(make_request())
        self.assertEqual(response["target_action_id"], "action-1")
        request, timeout = client.requests[0]
        self.assertEqual(timeout, 7)
        self.assertEqual(len(request.messages[0]["body"]), 12)
        self.assertEqual(request.active_actions[0]["action_id"], "action-1")
        self.assertEqual(request.requires_action_by_message, {"m1": True})

    def test_public_pure_bounding_helper_has_adapter_parity(self):
        source = make_request()
        expected = bounded_action_interpretation_request(source, 12)
        client = FakeInterpretationClient()
        ActionInterpretationModelAdapter(client, max_body_chars=12).generate_interpretation(source)
        self.assertEqual(client.requests[0][0], expected)

    def test_adapter_feeds_service_validation_and_model_failure_is_safe(self):
        pack = ConversationEvidencePack(
            conversation_id="conversation-1",
            messages=(make_email(),),
            active_actions=(make_action(),),
        )
        result = ActionInterpretationService(
            ActionInterpretationModelAdapter(FakeInterpretationClient())
        ).interpret(pack)
        self.assertFalse(result.safe_failure)
        self.assertEqual(result.recommendation.target_action_id, "action-1")

        failed = ActionInterpretationService(
            ActionInterpretationModelAdapter(FakeInterpretationClient(error=RuntimeError("private body")))
        ).interpret(pack)
        self.assertTrue(failed.safe_failure)
        self.assertEqual(failed.error_category, "model_failure")

    def test_minimal_provider_neutral_client_shape_is_supported(self):
        class MinimalClient:
            def generate_interpretation(self, request):
                self.request = request
                return valid_response()

        client = MinimalClient()
        result = ActionInterpretationModelAdapter(client).generate_interpretation(make_request())
        self.assertEqual(result["recommendation_id"], "rec-1")
        self.assertEqual(client.request.conversation_id, "conversation-1")

    def test_factory_uses_existing_provider_factory(self):
        client = FakeInterpretationClient()
        with patch("llm.provider_factory.create_structured_model_client", return_value=client) as factory:
            adapter = create_action_interpretation_model("kimi", timeout_seconds=5)
        factory.assert_called_once_with("kimi")
        self.assertIs(adapter.client, client)
        self.assertEqual(adapter.model_id, "fake-action-model")

    def test_provider_factory_resolves_identity_without_constructing_client(self):
        from llm.provider_factory import configured_structured_model_identity

        with patch("config.LLM_PROVIDER", "kimi"), patch("config.KIMI_MODEL_ID", "configured-kimi"):
            self.assertEqual(
                configured_structured_model_identity(), ("kimi", "configured-kimi")
            )

    def test_openai_response_format_is_strict_and_request_is_bounded(self):
        class FakeResponse:
            output_text = json.dumps(valid_response())
            usage = None

        class Responses:
            def __init__(self):
                self.calls = []

            def create(self, **kwargs):
                self.calls.append(kwargs)
                return FakeResponse()

        class SDK:
            def __init__(self):
                self.responses = Responses()

        from llm.openai_client import OpenAIStructuredModelClient

        sdk = SDK()
        client = OpenAIStructuredModelClient("fake-key", "action-model", sdk_client=sdk)
        result = ActionInterpretationModelAdapter(client, max_body_chars=12).generate_interpretation(make_request())
        self.assertEqual(result["kind"], "existing_action")
        call = sdk.responses.calls[0]
        self.assertEqual(call["text"]["format"], ACTION_INTERPRETATION_RESPONSE_FORMAT)
        sent = json.loads(call["input"])
        self.assertEqual(sent["candidate_actions"]["active"][0]["action_id"], "action-1")
        self.assertNotIn("x" * 100, call["input"])

    def test_invalid_model_output_remains_service_validation_failure(self):
        pack = ConversationEvidencePack(
            conversation_id="conversation-1",
            messages=(make_email(),),
            active_actions=(make_action(),),
        )
        invalid = ActionInterpretationModelAdapter(
            FakeInterpretationClient(response=valid_response(target_action_id="unknown"))
        )
        result = ActionInterpretationService(invalid).interpret(pack)
        self.assertTrue(result.safe_failure)
        self.assertEqual(result.recommendation.kind.value, "no_confident_match")

    def test_no_match_and_timezone_aware_deadline_are_preserved_for_service_validation(self):
        pack = ConversationEvidencePack(
            conversation_id="conversation-1",
            messages=(make_email(),),
            active_actions=(make_action(),),
        )
        no_match = valid_response(
            kind="no_confident_match",
            target_action_id=None,
            proposed_state=None,
            supporting_evidence_ids=[],
            due_date_operation=None,
        )
        result = ActionInterpretationService(
            ActionInterpretationModelAdapter(FakeInterpretationClient(response=no_match))
        ).interpret(pack)
        self.assertFalse(result.safe_failure)
        self.assertEqual(result.recommendation.kind.value, "no_confident_match")

        aware = valid_response(
            due_date_operation="set",
            due_at="2026-03-20T14:30:00+08:00",
            due_at_precision="datetime",
        )
        result = ActionInterpretationService(
            ActionInterpretationModelAdapter(FakeInterpretationClient(response=aware))
        ).interpret(pack)
        self.assertFalse(result.safe_failure)
        self.assertEqual(
            result.recommendation.due_date_update.due_at.astimezone(UTC),
            datetime(2026, 3, 20, 6, 30, tzinfo=UTC),
        )


if __name__ == "__main__":
    unittest.main()
