from datetime import date, datetime, timezone
from pathlib import Path
import sys
import unittest


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from models.action import (  # noqa: E402
    Action,
    ActionEvent,
    ActionEventType,
    ActionLifecycleState,
    ActionOperation,
    ActionOperationType,
    ActionOrigin,
    ActionProvenance,
    DueDateOperation,
    DueDateUpdate,
    EvidenceReference,
    HydrationCompleteness,
    HydrationCompletenessInput,
    PolicyDecision,
    PolicyDecisionType,
    TransitionRecommendation,
    TransitionRecommendationKind,
    UserOverride,
    UserOverrideType,
    is_terminal_state,
    is_transition_structurally_allowed,
)


NOW = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
REASON = ActionProvenance(
    reason="The message asks the user to provide the requested document.",
    reason_code="explicit_request",
    metadata={"source": "offline-fixture"},
)
EVIDENCE = (EvidenceReference("message-1", conversation_id="conversation-1"),)


class ActionDomainTests(unittest.TestCase):
    def test_action_supports_multiple_opaque_actions_in_one_conversation(self):
        first = Action("action-1", "conversation-1", ActionLifecycleState.NEEDS_USER_ACTION, "Send availability")
        second = Action("action-2", "conversation-1", ActionLifecycleState.WAITING_FOR_OTHER_PARTY, "Wait for confirmation")

        self.assertNotEqual(first.action_id, second.action_id)
        self.assertEqual(first.conversation_id, second.conversation_id)
        self.assertNotEqual(first.lifecycle_state, second.lifecycle_state)

    def test_lifecycle_has_exactly_four_states_and_no_terminal_reactivation(self):
        self.assertEqual(
            {state.value for state in ActionLifecycleState},
            {"needs_user_action", "waiting_for_other_party", "completed", "cancelled"},
        )
        self.assertTrue(is_transition_structurally_allowed(
            ActionLifecycleState.NEEDS_USER_ACTION,
            ActionLifecycleState.WAITING_FOR_OTHER_PARTY,
        ))
        self.assertTrue(is_transition_structurally_allowed(
            ActionLifecycleState.WAITING_FOR_OTHER_PARTY,
            ActionLifecycleState.COMPLETED,
        ))
        self.assertFalse(is_transition_structurally_allowed(
            ActionLifecycleState.COMPLETED,
            ActionLifecycleState.NEEDS_USER_ACTION,
        ))
        self.assertFalse(is_transition_structurally_allowed(
            ActionLifecycleState.CANCELLED,
            ActionLifecycleState.WAITING_FOR_OTHER_PARTY,
        ))
        self.assertTrue(is_terminal_state(ActionLifecycleState.COMPLETED))

    def test_recommendation_can_be_existing_new_or_uncertain_without_mutation(self):
        existing = TransitionRecommendation(
            "rec-existing",
            TransitionRecommendationKind.EXISTING_ACTION,
            REASON,
            EVIDENCE,
            target_action_id="action-1",
            proposed_state=ActionLifecycleState.WAITING_FOR_OTHER_PARTY,
            confidence=0.8,
        )
        new = TransitionRecommendation(
            "rec-new",
            TransitionRecommendationKind.NEW_ACTION,
            REASON,
            EVIDENCE,
            proposed_state=ActionLifecycleState.NEEDS_USER_ACTION,
        )
        uncertain = TransitionRecommendation(
            "rec-uncertain",
            TransitionRecommendationKind.NO_CONFIDENT_MATCH,
            REASON,
            EVIDENCE,
        )

        self.assertEqual(existing.target_action_id, "action-1")
        self.assertIsNone(new.target_action_id)
        self.assertIsNone(uncertain.target_action_id)
        self.assertIsNone(uncertain.proposed_state)

    def test_policy_decision_separates_authorization_from_recommendation(self):
        allow = PolicyDecision(
            PolicyDecisionType.ALLOW,
            ActionOperation(ActionOperationType.TRANSITION, "action-1", ActionLifecycleState.COMPLETED),
            True,
            REASON,
            ActionOrigin.USER,
            "rec-existing",
            EVIDENCE,
        )
        defer = PolicyDecision(
            PolicyDecisionType.DEFER,
            ActionOperation(ActionOperationType.NO_MUTATION),
            False,
            REASON,
            ActionOrigin.MODEL_PLUS_APPLICATION_POLICY,
            None,
            EVIDENCE,
        )

        self.assertTrue(allow.mutation_authorized)
        self.assertEqual(allow.accepted_state, ActionLifecycleState.COMPLETED)
        self.assertEqual(allow.recommendation_id, "rec-existing")
        self.assertFalse(defer.mutation_authorized)
        self.assertIsNone(defer.accepted_state)

    def test_action_event_carries_history_and_provider_neutral_origin(self):
        event = ActionEvent(
            "event-1",
            "action-1",
            "conversation-1",
            ActionEventType.STATE_TRANSITIONED,
            NOW,
            ActionOrigin.USER,
            REASON,
            previous_state=ActionLifecycleState.NEEDS_USER_ACTION,
            resulting_state=ActionLifecycleState.COMPLETED,
            supporting_evidence=EVIDENCE,
        )

        self.assertEqual(event.previous_state, ActionLifecycleState.NEEDS_USER_ACTION)
        self.assertEqual(event.resulting_state, ActionLifecycleState.COMPLETED)
        self.assertEqual(event.origin, ActionOrigin.USER)
        self.assertNotIsInstance(event, Action)

    def test_due_date_is_orthogonal_and_hydration_can_be_incomplete(self):
        due_date = DueDateUpdate(DueDateOperation.SET, NOW)
        date_only = date(2026, 1, 2)
        date_only_update = DueDateUpdate(DueDateOperation.SET, date_only)
        action = Action(
            "action-1",
            "conversation-1",
            ActionLifecycleState.NEEDS_USER_ACTION,
            "Provide the document",
            due_at=NOW,
            supporting_evidence=EVIDENCE,
        )
        hydration = HydrationCompletenessInput(
            complete=False,
            chronology_complete=False,
            skipped_evidence_count=2,
            observed_at=NOW,
        )

        self.assertEqual(action.due_at, NOW)
        self.assertEqual(due_date.due_at, NOW)
        self.assertIs(type(date_only_update.due_at), date)
        self.assertEqual(date_only_update.due_at, date_only)
        self.assertEqual(hydration.evidence_completeness, HydrationCompleteness.INCOMPLETE)
        self.assertEqual(hydration.chronology_completeness, HydrationCompleteness.INCOMPLETE)

    def test_due_date_does_not_invent_missing_time_precision(self):
        with self.assertRaises(ValueError):
            DueDateUpdate(DueDateOperation.SET, datetime(2026, 1, 2, 12))

    def test_user_override_expresses_explicit_authority(self):
        completed = UserOverride(
            UserOverrideType.MARK_COMPLETED,
            NOW,
            action_id="action-1",
            resulting_state=ActionLifecycleState.COMPLETED,
            reason=ActionProvenance("User confirmed the outcome."),
        )
        dismissed = UserOverride(
            UserOverrideType.DISMISS_RECOMMENDATION,
            NOW,
            recommendation_id="rec-new",
        )

        self.assertEqual(completed.resulting_state, ActionLifecycleState.COMPLETED)
        self.assertEqual(dismissed.recommendation_id, "rec-new")


if __name__ == "__main__":
    unittest.main()
