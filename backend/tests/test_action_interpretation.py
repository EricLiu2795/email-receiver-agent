from datetime import date, datetime, timezone
from pathlib import Path
import sys
import tempfile
import unittest


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from models.action import Action, ActionLifecycleState, HydrationCompletenessInput
from models.normalized_email import MessageDirection, NormalizedEmail
from services.action_interpretation import (
    ActionInterpretationService,
    ConversationEvidencePack,
)
from storage.sqlite_store import SQLiteStore


UTC = timezone.utc


def email(
    message_id="m1",
    direction=MessageDirection.INBOUND,
    body="Please send your availability.",
):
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
        rfc_message_id=f"<{message_id}@example.test>",
    )


def action(action_id="a1", goal="Reach a confirmed interview time"):
    return Action(
        action_id=action_id,
        conversation_id="c1",
        lifecycle_state=ActionLifecycleState.NEEDS_USER_ACTION,
        goal=goal,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        updated_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


class FakeModel:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.requests = []

    def generate_interpretation(self, request):
        self.requests.append(request)
        if self.error:
            raise self.error
        return self.response


def base_response(**overrides):
    response = {
        "recommendation_id": "rec-1",
        "kind": "new_action",
        "reason": "The inbound message assigns a concrete response obligation.",
        "reason_code": "explicit_obligation",
        "supporting_evidence_ids": ["m1"],
        "proposed_state": "needs_user_action",
        "explicit_user_obligation_present": True,
        "explicit_inbound_obligation_present": True,
        "substantive_user_response_present": False,
        "explicit_resolution_evidence_present": False,
        "explicit_cancellation_evidence_present": False,
        "action_goal": "Reach a confirmed interview time.",
        "resolution_description": "Interview time is confirmed.",
    }
    response.update(overrides)
    return response


class ActionInterpretationTests(unittest.TestCase):
    def pack(self, messages=(email(),), active=(), terminal=(), hydration=None, requires_action=None):
        return ConversationEvidencePack(
            conversation_id="c1",
            messages=messages,
            active_actions=active,
            terminal_actions=terminal,
            hydration=hydration,
            requires_action_by_message=requires_action or {},
        )

    def test_new_action_returns_recommendation_facts_and_evidence(self):
        model = FakeModel(base_response())
        result = ActionInterpretationService(model).interpret(self.pack())
        self.assertFalse(result.safe_failure)
        self.assertEqual(result.recommendation.kind.value, "new_action")
        self.assertEqual(result.recommendation.proposed_state, ActionLifecycleState.NEEDS_USER_ACTION)
        self.assertTrue(result.evidence.explicit_inbound_obligation_present)
        self.assertEqual(result.action_goal, "Reach a confirmed interview time.")
        self.assertEqual(result.recommendation.supporting_evidence[0].reference_id, "m1")
        self.assertEqual(len(model.requests), 1)

        contextual_model = FakeModel(base_response())
        ActionInterpretationService(contextual_model).interpret(
            self.pack(requires_action={"m1": True})
        )
        self.assertEqual(contextual_model.requests[0].requires_action_by_message, {"m1": True})

    def test_existing_action_target_must_be_one_supplied_active_action(self):
        response = base_response(
            kind="existing_action",
            target_action_id="a2",
            proposed_state="waiting_for_other_party",
            substantive_user_response_present=True,
            supporting_evidence_ids=["m2"],
        )
        pack = self.pack(
            messages=(email(), email("m2", MessageDirection.OUTBOUND, "Tuesday afternoon works.")),
            active=(action("a1"), action("a2", "Resolve documents")),
        )
        result = ActionInterpretationService(FakeModel(response)).interpret(pack)
        self.assertFalse(result.safe_failure)
        self.assertEqual(result.recommendation.target_action_id, "a2")

    def test_ambiguous_or_unknown_target_is_safe_no_match(self):
        response = base_response(kind="existing_action", target_action_id="missing", proposed_state="completed")
        result = ActionInterpretationService(FakeModel(response)).interpret(self.pack(active=(action("a1"),)))
        self.assertTrue(result.safe_failure)
        self.assertEqual(result.recommendation.kind.value, "no_confident_match")
        self.assertIsNone(result.recommendation.target_action_id)

    def test_no_confident_match_has_no_mutation_target(self):
        response = base_response(
            kind="no_confident_match",
            proposed_state=None,
            target_action_id=None,
            supporting_evidence_ids=[],
            explicit_user_obligation_present=False,
            explicit_inbound_obligation_present=False,
        )
        result = ActionInterpretationService(FakeModel(response)).interpret(self.pack(active=(action(),)))
        self.assertFalse(result.safe_failure)
        self.assertEqual(result.recommendation.kind.value, "no_confident_match")
        self.assertIsNone(result.recommendation.proposed_state)

    def test_substantive_outbound_and_acknowledgement_are_model_facts_not_policy(self):
        substantive = base_response(
            kind="existing_action", target_action_id="a1", proposed_state="waiting_for_other_party",
            supporting_evidence_ids=["m2"], substantive_user_response_present=True,
            explicit_user_obligation_present=False, explicit_inbound_obligation_present=False,
        )
        result = ActionInterpretationService(FakeModel(substantive)).interpret(
            self.pack(messages=(email(), email("m2", MessageDirection.OUTBOUND, "Tuesday works.")), active=(action(),))
        )
        self.assertTrue(result.evidence.substantive_user_response_present)
        self.assertFalse(result.safe_failure)

        acknowledgement = dict(substantive, substantive_user_response_present=False, reason="Acknowledgement only.")
        result = ActionInterpretationService(FakeModel(acknowledgement)).interpret(
            self.pack(messages=(email(), email("m2", MessageDirection.OUTBOUND, "Thanks.")), active=(action(),))
        )
        self.assertFalse(result.evidence.substantive_user_response_present)

    def test_resolution_cancellation_and_deadline_precision(self):
        response = base_response(
            kind="existing_action", target_action_id="a1", proposed_state="completed",
            explicit_user_obligation_present=False, explicit_inbound_obligation_present=False,
            explicit_resolution_evidence_present=True, supporting_evidence_ids=["m1"],
            due_date_operation="set", due_at="2026-03-20", due_at_precision="date",
        )
        result = ActionInterpretationService(FakeModel(response)).interpret(self.pack(active=(action(),)))
        self.assertEqual(result.recommendation.due_date_update.due_at, date(2026, 3, 20))
        self.assertTrue(result.evidence.explicit_resolution_evidence_present)

        cancelled = dict(response, proposed_state="cancelled", explicit_resolution_evidence_present=False, explicit_cancellation_evidence_present=True)
        result = ActionInterpretationService(FakeModel(cancelled)).interpret(self.pack(active=(action(),)))
        self.assertTrue(result.evidence.explicit_cancellation_evidence_present)

        naive = dict(response, due_at="2026-03-20T14:30:00", due_at_precision="datetime")
        result = ActionInterpretationService(FakeModel(naive)).interpret(self.pack(active=(action(),)))
        self.assertTrue(result.safe_failure)

    def test_unknown_evidence_malformed_output_and_model_failure_are_safe(self):
        unknown = ActionInterpretationService(FakeModel(base_response(supporting_evidence_ids=["invented"]))).interpret(self.pack())
        self.assertTrue(unknown.safe_failure)
        malformed = ActionInterpretationService(FakeModel({"kind": "new_action"})).interpret(self.pack())
        self.assertTrue(malformed.safe_failure)
        failed = ActionInterpretationService(FakeModel(error=RuntimeError("provider hidden"))).interpret(self.pack())
        self.assertTrue(failed.safe_failure)
        self.assertEqual(failed.error_category, "model_failure")

    def test_provider_neutral_service_does_not_touch_repository_or_policy(self):
        with tempfile.TemporaryDirectory() as temp:
            store = SQLiteStore(Path(temp) / "db.sqlite3")
            store.initialize()
            try:
                result = ActionInterpretationService(FakeModel(base_response())).interpret(self.pack())
                self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM actions").fetchone()[0], 0)
                self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM action_events").fetchone()[0], 0)
                self.assertIsNotNone(result.recommendation)
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
