from datetime import date, datetime, timezone
from pathlib import Path
import sys
import unittest


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from models.action import (  # noqa: E402
    Action,
    ActionLifecycleState,
    ActionOrigin,
    ActionOperationType,
    ActionProvenance,
    DueDateOperation,
    DueDateUpdate,
    HydrationCompletenessInput,
    PolicyDecisionType,
    TransitionRecommendation,
    TransitionRecommendationKind,
    UserOverride,
    UserOverrideType,
)
from services.action_transition_policy import (  # noqa: E402
    ActionEvidenceFacts,
    ActionPolicyContext,
    ActionPolicyInput,
    ActionPolicyReasonCode,
    evaluate_action_transition,
)


NOW = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
REASON = ActionProvenance("Structured evidence supports the proposed operation.", "test_evidence")


def make_action(state, action_id="action-1", conversation_id="conversation-1"):
    return Action(action_id, conversation_id, state, "Resolve the operational request")


def make_recommendation(kind, state, target_action_id=None, recommendation_id="rec-1", due_date_update=None):
    return TransitionRecommendation(
        recommendation_id,
        kind,
        REASON,
        target_action_id=target_action_id,
        proposed_state=state,
        due_date_update=due_date_update,
    )


def make_input(
    recommendation,
    current_action=None,
    evidence=None,
    hydration=None,
    user_override=None,
    conversation_id="conversation-1",
):
    return ActionPolicyInput(
        context=ActionPolicyContext(current_action, conversation_id),
        recommendation=recommendation,
        evidence=evidence or ActionEvidenceFacts(),
        hydration=hydration or HydrationCompletenessInput(False, False),
        user_override=user_override,
    )


class ActionTransitionPolicyTests(unittest.TestCase):
    def test_no_confident_match_defers_without_mutation(self):
        recommendation = make_recommendation(TransitionRecommendationKind.NO_CONFIDENT_MATCH, None)
        result = evaluate_action_transition(make_input(recommendation))

        self.assertEqual(result.decision, PolicyDecisionType.DEFER)
        self.assertFalse(result.mutation_authorized)
        self.assertEqual(result.operation.kind, ActionOperationType.NO_MUTATION)
        self.assertEqual(result.provenance.reason_code, ActionPolicyReasonCode.NO_CONFIDENT_MATCH.value)

    def test_missing_target_and_wrong_conversation_reject(self):
        missing = make_recommendation(
            TransitionRecommendationKind.EXISTING_ACTION,
            ActionLifecycleState.COMPLETED,
            target_action_id="missing",
        )
        missing_result = evaluate_action_transition(make_input(missing, current_action=make_action(ActionLifecycleState.NEEDS_USER_ACTION)))
        self.assertEqual(missing_result.decision, PolicyDecisionType.REJECT)
        self.assertEqual(missing_result.provenance.reason_code, ActionPolicyReasonCode.TARGET_ACTION_NOT_FOUND.value)

        wrong_scope = make_recommendation(
            TransitionRecommendationKind.EXISTING_ACTION,
            ActionLifecycleState.COMPLETED,
            target_action_id="action-1",
        )
        wrong_scope_result = evaluate_action_transition(
            make_input(
                wrong_scope,
                current_action=make_action(ActionLifecycleState.NEEDS_USER_ACTION, conversation_id="conversation-2"),
                conversation_id="conversation-1",
            )
        )
        self.assertEqual(wrong_scope_result.decision, PolicyDecisionType.REJECT)
        self.assertEqual(wrong_scope_result.provenance.reason_code, ActionPolicyReasonCode.TARGET_CONVERSATION_MISMATCH.value)

    def test_invalid_and_terminal_reactivation_transitions_reject(self):
        invalid = make_recommendation(
            TransitionRecommendationKind.EXISTING_ACTION,
            ActionLifecycleState.CANCELLED,
            target_action_id="action-1",
        )
        invalid_result = evaluate_action_transition(make_input(invalid, current_action=make_action(ActionLifecycleState.COMPLETED)))
        self.assertEqual(invalid_result.decision, PolicyDecisionType.REJECT)
        self.assertEqual(invalid_result.provenance.reason_code, ActionPolicyReasonCode.STRUCTURALLY_INVALID_TRANSITION.value)

        terminal = make_recommendation(
            TransitionRecommendationKind.EXISTING_ACTION,
            ActionLifecycleState.NEEDS_USER_ACTION,
            target_action_id="action-1",
        )
        terminal_result = evaluate_action_transition(make_input(terminal, current_action=make_action(ActionLifecycleState.COMPLETED)))
        self.assertEqual(terminal_result.decision, PolicyDecisionType.REJECT)
        self.assertEqual(terminal_result.provenance.reason_code, ActionPolicyReasonCode.TERMINAL_REACTIVATION_FORBIDDEN.value)

    def test_explicit_user_completion_and_cancellation_bypass_incomplete_hydration(self):
        action = make_action(ActionLifecycleState.NEEDS_USER_ACTION)
        hydration = HydrationCompletenessInput(False, False)

        completion = UserOverride(
            UserOverrideType.MARK_COMPLETED,
            NOW,
            action_id=action.action_id,
            resulting_state=ActionLifecycleState.COMPLETED,
        )
        completion_result = evaluate_action_transition(
            make_input(
                make_recommendation(TransitionRecommendationKind.EXISTING_ACTION, ActionLifecycleState.WAITING_FOR_OTHER_PARTY, action.action_id),
                current_action=action,
                hydration=hydration,
                user_override=completion,
            )
        )
        self.assertEqual(completion_result.decision, PolicyDecisionType.ALLOW)
        self.assertEqual(completion_result.accepted_state, ActionLifecycleState.COMPLETED)

        cancellation = UserOverride(
            UserOverrideType.CANCEL_ACTION,
            NOW,
            action_id=action.action_id,
            resulting_state=ActionLifecycleState.CANCELLED,
        )
        cancellation_result = evaluate_action_transition(
            make_input(
                make_recommendation(TransitionRecommendationKind.EXISTING_ACTION, ActionLifecycleState.WAITING_FOR_OTHER_PARTY, action.action_id),
                current_action=action,
                hydration=hydration,
                user_override=cancellation,
            )
        )
        self.assertEqual(cancellation_result.decision, PolicyDecisionType.ALLOW)
        self.assertEqual(cancellation_result.accepted_state, ActionLifecycleState.CANCELLED)

    def test_user_dismissal_prevents_mutation(self):
        recommendation = make_recommendation(
            TransitionRecommendationKind.NEW_ACTION,
            ActionLifecycleState.NEEDS_USER_ACTION,
            recommendation_id="rec-dismissed",
        )
        dismissal = UserOverride(
            UserOverrideType.DISMISS_RECOMMENDATION,
            NOW,
            recommendation_id=recommendation.recommendation_id,
        )
        result = evaluate_action_transition(
            make_input(
                recommendation,
                evidence=ActionEvidenceFacts(explicit_user_obligation_present=True),
                user_override=dismissal,
            )
        )

        self.assertEqual(result.decision, PolicyDecisionType.REJECT)
        self.assertFalse(result.mutation_authorized)
        self.assertEqual(result.operation.kind, ActionOperationType.NO_MUTATION)
        self.assertEqual(result.provenance.reason_code, ActionPolicyReasonCode.USER_DISMISSED_RECOMMENDATION.value)

    def test_positive_new_and_inbound_obligations_allow_with_incomplete_hydration(self):
        new_recommendation = make_recommendation(
            TransitionRecommendationKind.NEW_ACTION,
            ActionLifecycleState.NEEDS_USER_ACTION,
        )
        new_result = evaluate_action_transition(
            make_input(
                new_recommendation,
                current_action=None,
                evidence=ActionEvidenceFacts(explicit_user_obligation_present=True),
                hydration=HydrationCompletenessInput(False, False),
            )
        )
        self.assertEqual(new_result.decision, PolicyDecisionType.ALLOW)
        self.assertEqual(new_result.operation.kind, ActionOperationType.CREATE)
        self.assertIsNone(new_result.operation.target_action_id)

        waiting_action = make_action(ActionLifecycleState.WAITING_FOR_OTHER_PARTY)
        inbound_recommendation = make_recommendation(
            TransitionRecommendationKind.EXISTING_ACTION,
            ActionLifecycleState.NEEDS_USER_ACTION,
            waiting_action.action_id,
        )
        inbound_result = evaluate_action_transition(
            make_input(
                inbound_recommendation,
                current_action=waiting_action,
                evidence=ActionEvidenceFacts(explicit_inbound_obligation_present=True),
                hydration=HydrationCompletenessInput(False, False),
            )
        )
        self.assertEqual(inbound_result.decision, PolicyDecisionType.ALLOW)
        self.assertEqual(inbound_result.accepted_state, ActionLifecycleState.NEEDS_USER_ACTION)

    def test_waiting_transition_requires_substantive_response_and_complete_chronology(self):
        action = make_action(ActionLifecycleState.NEEDS_USER_ACTION)
        recommendation = make_recommendation(
            TransitionRecommendationKind.EXISTING_ACTION,
            ActionLifecycleState.WAITING_FOR_OTHER_PARTY,
            action.action_id,
        )
        substantive = ActionEvidenceFacts(substantive_user_response_present=True)
        complete = HydrationCompletenessInput(True, True)

        allowed = evaluate_action_transition(make_input(recommendation, action, substantive, complete))
        self.assertEqual(allowed.decision, PolicyDecisionType.ALLOW)

        incomplete = evaluate_action_transition(make_input(recommendation, action, substantive, HydrationCompletenessInput(False, False)))
        self.assertEqual(incomplete.decision, PolicyDecisionType.DEFER)
        self.assertEqual(incomplete.provenance.reason_code, ActionPolicyReasonCode.COMPLETE_CHRONOLOGY_REQUIRED.value)

        not_substantive = evaluate_action_transition(make_input(recommendation, action, ActionEvidenceFacts(), complete))
        self.assertNotEqual(not_substantive.decision, PolicyDecisionType.ALLOW)
        self.assertEqual(not_substantive.provenance.reason_code, ActionPolicyReasonCode.SUBSTANTIVE_RESPONSE_REQUIRED.value)

    def test_automatic_completion_requires_complete_chronology_and_resolution(self):
        action = make_action(ActionLifecycleState.WAITING_FOR_OTHER_PARTY)
        recommendation = make_recommendation(
            TransitionRecommendationKind.EXISTING_ACTION,
            ActionLifecycleState.COMPLETED,
            action.action_id,
        )
        resolution = ActionEvidenceFacts(explicit_resolution_evidence_present=True)

        allowed = evaluate_action_transition(make_input(recommendation, action, resolution, HydrationCompletenessInput(True, True)))
        self.assertEqual(allowed.decision, PolicyDecisionType.ALLOW)

        incomplete = evaluate_action_transition(make_input(recommendation, action, resolution, HydrationCompletenessInput(False, False)))
        self.assertEqual(incomplete.decision, PolicyDecisionType.DEFER)
        self.assertEqual(incomplete.provenance.reason_code, ActionPolicyReasonCode.COMPLETE_CHRONOLOGY_REQUIRED.value)

        no_resolution = evaluate_action_transition(make_input(recommendation, action, ActionEvidenceFacts(), HydrationCompletenessInput(True, True)))
        self.assertEqual(no_resolution.decision, PolicyDecisionType.DEFER)
        self.assertEqual(no_resolution.provenance.reason_code, ActionPolicyReasonCode.EXPLICIT_RESOLUTION_REQUIRED.value)

        outbound_only = evaluate_action_transition(
            make_input(
                recommendation,
                action,
                ActionEvidenceFacts(substantive_user_response_present=True),
                HydrationCompletenessInput(True, True),
            )
        )
        self.assertNotEqual(outbound_only.decision, PolicyDecisionType.ALLOW)

    def test_automatic_cancellation_requires_positive_evidence(self):
        action = make_action(ActionLifecycleState.NEEDS_USER_ACTION)
        recommendation = make_recommendation(
            TransitionRecommendationKind.EXISTING_ACTION,
            ActionLifecycleState.CANCELLED,
            action.action_id,
        )
        allowed = evaluate_action_transition(
            make_input(
                recommendation,
                action,
                ActionEvidenceFacts(explicit_cancellation_evidence_present=True),
                HydrationCompletenessInput(False, False),
            )
        )
        self.assertEqual(allowed.decision, PolicyDecisionType.ALLOW)

        silence = evaluate_action_transition(make_input(recommendation, action))
        self.assertEqual(silence.decision, PolicyDecisionType.DEFER)
        self.assertEqual(silence.provenance.reason_code, ActionPolicyReasonCode.EXPLICIT_CANCELLATION_REQUIRED.value)

    def test_user_state_override_cannot_reopen_terminal_action(self):
        action = make_action(ActionLifecycleState.COMPLETED)
        override = UserOverride(
            UserOverrideType.OVERRIDE_STATE,
            NOW,
            action_id=action.action_id,
            resulting_state=ActionLifecycleState.NEEDS_USER_ACTION,
        )
        recommendation = make_recommendation(
            TransitionRecommendationKind.EXISTING_ACTION,
            ActionLifecycleState.NEEDS_USER_ACTION,
            action.action_id,
        )
        result = evaluate_action_transition(make_input(recommendation, action, user_override=override))

        self.assertEqual(result.decision, PolicyDecisionType.REJECT)
        self.assertEqual(result.provenance.reason_code, ActionPolicyReasonCode.TERMINAL_REACTIVATION_FORBIDDEN.value)

    def test_user_due_date_override_preserves_date_precision(self):
        action = make_action(ActionLifecycleState.NEEDS_USER_ACTION)
        date_only = date(2026, 2, 1)
        override = UserOverride(
            UserOverrideType.OVERRIDE_DUE_DATE,
            NOW,
            action_id=action.action_id,
            due_date_update=DueDateUpdate(DueDateOperation.SET, date_only),
        )
        recommendation = make_recommendation(
            TransitionRecommendationKind.EXISTING_ACTION,
            ActionLifecycleState.NEEDS_USER_ACTION,
            action.action_id,
        )
        result = evaluate_action_transition(make_input(recommendation, action, user_override=override))

        self.assertEqual(result.decision, PolicyDecisionType.ALLOW)
        self.assertEqual(result.operation.kind, ActionOperationType.UPDATE_DUE_DATE)
        self.assertIs(type(result.due_date_update.due_at), date)
        self.assertEqual(result.due_date_update.due_at, date_only)

    def test_equivalent_inputs_are_deterministic(self):
        action = make_action(ActionLifecycleState.WAITING_FOR_OTHER_PARTY)
        recommendation = make_recommendation(
            TransitionRecommendationKind.EXISTING_ACTION,
            ActionLifecycleState.NEEDS_USER_ACTION,
            action.action_id,
        )
        policy_input = make_input(
            recommendation,
            action,
            ActionEvidenceFacts(explicit_inbound_obligation_present=True),
            HydrationCompletenessInput(False, False),
        )

        first = evaluate_action_transition(policy_input)
        second = evaluate_action_transition(policy_input)
        self.assertEqual(first, second)
        self.assertEqual(first.origin, ActionOrigin.MODEL_PLUS_APPLICATION_POLICY)


if __name__ == "__main__":
    unittest.main()
