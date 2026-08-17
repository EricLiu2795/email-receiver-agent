import json
from datetime import date, datetime, timezone
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from evaluation.action_dogfood.context import (  # noqa: E402
    ContextMode, classification_context, prepare_requests, request_fingerprint,
)
from evaluation.action_dogfood.loader import case_to_record, load_dataset  # noqa: E402
from evaluation.action_dogfood.models import DogfoodCase, ExpectedAction  # noqa: E402
from evaluation.action_dogfood.runner import (  # noqa: E402
    execute_live, gold_hashes, score_records, write_jsonl,
)
from evaluation.action_dogfood.scoring import (  # noqa: E402
    ConversationPrediction, PredictedAction, add_lifecycle_values, aggregate_scores,
    align_actions, project_prediction, project_predictions, score_case,
    score_conversation_prediction,
)
from models.action import (  # noqa: E402
    Action, ActionLifecycleState, ActionOperation, ActionOperationType,
    ActionOrigin, ActionProvenance, DueDateOperation, DueDateUpdate,
    HydrationCompletenessInput,
    PolicyDecision, PolicyDecisionType, TransitionRecommendationKind,
)
from models.action_semantics import (  # noqa: E402
    MaterializationDecision, MaterializationOperation, MaterializationReasonCode,
    NextStepOwner, ProcessAssessment, ProcessTerminalStatus, ReplyCompleteness,
)
from models.normalized_email import MessageDirection, NormalizedEmail  # noqa: E402
from services.action_interpretation import ActionInterpretationService  # noqa: E402


UTC = timezone.utc


def message(identifier="m1", direction=MessageDirection.INBOUND):
    return NormalizedEmail(
        id=identifier, account="synthetic", provider="synthetic", from_name="Sender",
        from_email="sender@example.test", to=["user@example.test"], subject="Task",
        received_at=datetime(2026, 8, 1, tzinfo=UTC), body="Please provide the document.",
        has_attachments=False, direction=direction,
    )


def gold(identifier="A1", goal_text="Provide document", evidence=("m1",),
         state=ActionLifecycleState.NEEDS_USER_ACTION, deadline=None,
         kind=TransitionRecommendationKind.NEW_ACTION, initial=None):
    return ExpectedAction(identifier, goal_text, "Document received", state, deadline,
                          tuple(evidence), kind, initial)


def case(case_id="case-1", expected=None, messages=None, context=None, initial=(), hydration=None):
    return DogfoodCase(
        case_id, "Synthetic evaluation case", f"conv-{case_id}",
        tuple(messages if messages is not None else (message(),)), tuple(initial),
        tuple(expected if expected is not None else (gold(),)),
        classification_context=context, hydration=hydration,
    )


def predicted(identifier="p1", goal_text="Provide document", evidence=("m1",),
              state=ActionLifecycleState.NEEDS_USER_ACTION, deadline=None,
              kind=TransitionRecommendationKind.NEW_ACTION, target=None, decision=None):
    return PredictedAction(identifier, kind, target, goal_text, "Document received",
                           state, deadline, tuple(evidence), decision)


def allow(state=ActionLifecycleState.NEEDS_USER_ACTION, due=None):
    return PolicyDecision(
        PolicyDecisionType.ALLOW, ActionOperation(ActionOperationType.CREATE, resulting_state=state),
        True, ActionProvenance("allowed"), ActionOrigin.MODEL_PLUS_APPLICATION_POLICY,
        recommendation_id="p1", due_date_update=due,
    )


def defer():
    return PolicyDecision(
        PolicyDecisionType.DEFER, ActionOperation(ActionOperationType.NO_MUTATION),
        False, ActionProvenance("deferred"), ActionOrigin.MODEL_PLUS_APPLICATION_POLICY,
        recommendation_id="p1",
    )


def allow_transition(target, state):
    return PolicyDecision(
        PolicyDecisionType.ALLOW,
        ActionOperation(ActionOperationType.TRANSITION, target_action_id=target, resulting_state=state),
        True, ActionProvenance("allowed"), ActionOrigin.MODEL_PLUS_APPLICATION_POLICY,
        recommendation_id="p1",
    )


def raw_response(**changes):
    value = {
        "recommendation_id": "p1", "kind": "new_action", "target_action_id": None,
        "proposed_state": "needs_user_action", "reason": "Explicit request.",
        "reason_code": "request", "confidence": 0.9,
        "supporting_evidence_ids": ["m1"],
        "explicit_user_obligation_present": True,
        "explicit_inbound_obligation_present": False,
        "substantive_user_response_present": False,
        "explicit_resolution_evidence_present": False,
        "explicit_cancellation_evidence_present": False,
        "action_goal": "Provide document", "resolution_description": "Document received",
        "due_date_operation": None, "due_at": None, "due_at_precision": None,
    }
    value.update(changes)
    return value


class LegacyInterpretationModel:
    model_id = "fake-model"

    def __init__(self, response=None, error=None):
        self.response = response or raw_response()
        self.error = error
        self.calls = 0

    def generate_interpretation(self, _request):
        self.calls += 1
        if self.error:
            raise self.error
        return self.response


class FakeModel:
    """Offline staged D3 provider fake used by execute_live tests."""

    model_id = "fake-d3-model"

    def __init__(self, *, processes_by_conversation=None, error=None):
        self.processes_by_conversation = processes_by_conversation or {}
        self.error = error
        self.calls = 0

    def _call(self):
        self.calls += 1
        if self.error:
            raise self.error

    def generate_action_activation(self, request):
        self._call()
        return {
            "message_requires_user_action": True,
            "material_user_risk_present": False,
            "meaningful_user_process_initiation": False,
            "supporting_evidence_ids": [request.message["evidence_id"]],
            "reason_codes": ["user_action_required"],
        }

    def generate_process_discovery(self, request):
        self._call()
        count = self.processes_by_conversation.get(request.conversation_id, 1)
        evidence_id = request.messages[0]["evidence_id"]
        return {"processes": [{
            "local_process_id": f"p{index}",
            "goal": f"Goal {index}",
            "resolution_condition": f"Goal {index} is confirmed",
            "terminal_status": "active",
            "next_step_owner": "user",
            "reply_completeness": "not_applicable",
            "unresolved_requirements": [f"Requirement {index}"],
            "supporting_evidence_ids": [evidence_id],
        } for index in range(count)]}

    def generate_action_identity(self, request):
        self._call()
        return {"matches": [{
            "local_process_id": process["local_process_id"],
            "kind": "new_action",
            "target_action_id": None,
            "supporting_evidence_ids": list(process["supporting_evidence_ids"]),
            "reason_code": "new",
        } for process in request.processes]}


def interpretation(item, **changes):
    prepared = prepare_requests((item,), (ContextMode.NO_CLASSIFIER_CONTEXT,))
    return ActionInterpretationService(LegacyInterpretationModel(raw_response(**changes))).interpret(
        prepared[0].pack
    )


class ActionDogfoodEvaluatorTests(unittest.TestCase):
    def test_dataset_loading_and_gold_hash_immutability(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            path = root / "case.json"
            path.write_text(json.dumps(case_to_record(case())), encoding="utf-8")
            before = gold_hashes(root)
            loaded = load_dataset(root, require_labeled=True)
            self.assertEqual(len(loaded), 1)
            self.assertEqual(before, gold_hashes(root))

    def test_context_modes_strip_and_project_only_requires_action(self):
        item = case(
            messages=(message("m1"), message("m2", MessageDirection.OUTBOUND)),
            context={"m1": True, "m2": False},
        )
        self.assertEqual(classification_context(item, ContextMode.NO_CLASSIFIER_CONTEXT), {})
        self.assertEqual(classification_context(item, ContextMode.PRODUCTION_CONTEXT), {"m1": True})
        self.assertEqual(classification_context(item, ContextMode.FULL_PERSISTED_CONTEXT), {"m1": True, "m2": False})

    def test_request_fingerprint_stability_and_equivalent_deduplication(self):
        item = case(context={"m1": True})
        first = prepare_requests((item,))
        second = prepare_requests((item,))
        self.assertEqual([row.fingerprint for row in first], [row.fingerprint for row in second])
        self.assertEqual(first[2].reused_from_mode, ContextMode.PRODUCTION_CONTEXT)
        self.assertNotEqual(first[0].fingerprint, first[1].fingerprint)
        self.assertEqual(request_fingerprint(first[0].request), first[0].fingerprint)

    def test_distinct_evidence_ids_align_deterministically(self):
        predictions = (predicted("p1", evidence=("m2",)), predicted("p2", evidence=("m1",)))
        expectations = (gold("A1", evidence=("m1",)), gold("A2", evidence=("m2",)))
        alignment = align_actions(predictions, expectations)
        self.assertEqual(alignment.pairs, ((0, 1), (1, 0)))
        self.assertFalse(alignment.alignment_review_required)

    def test_assignment_adversarial_matrix_chooses_maximum_weight(self):
        from evaluation.action_dogfood.scoring import _maximum_assignment
        self.assertEqual(_maximum_assignment([[0, 0], [10, 0]]), (1, 0))

    def test_assignment_empty_singleton_rectangular_and_ties(self):
        from evaluation.action_dogfood.scoring import _maximum_assignment
        self.assertEqual(_maximum_assignment([]), ())
        self.assertEqual(_maximum_assignment([[7]]), (0,))
        self.assertEqual(_maximum_assignment([[1, 2, 3], [4, 5, 0]]), (2, 1))
        self.assertEqual(_maximum_assignment([[1], [1], [1]]), (0, None, None))

    def test_shuffled_three_by_three_alignment_is_global_and_deterministic(self):
        predictions = (
            predicted("p1", "Third goal", evidence=("m3",)),
            predicted("p2", "First goal", evidence=("m1",)),
            predicted("p3", "Second goal", evidence=("m2",)),
        )
        expectations = (
            gold("A1", "First goal", evidence=("m1",)),
            gold("A2", "Second goal", evidence=("m2",)),
            gold("A3", "Third goal", evidence=("m3",)),
        )
        first = align_actions(predictions, expectations)
        second = align_actions(predictions, expectations)
        self.assertEqual(first, second)
        self.assertEqual(first.pairs, ((0, 2), (1, 0), (2, 1)))
        self.assertFalse(first.alignment_review_required)

    def test_identical_evidence_uses_goals_and_equal_tie_requires_review(self):
        predictions = (predicted("p1", "Send transcript"), predicted("p2", "Choose time"))
        expectations = (gold("A1", "Choose time"), gold("A2", "Send transcript"))
        self.assertEqual(align_actions(predictions, expectations).pairs, ((0, 1), (1, 0)))
        tied = align_actions(
            (predicted("p1", "Same"), predicted("p2", "Same")),
            (gold("A1", "Same"), gold("A2", "Same")),
        )
        self.assertTrue(tied.alignment_review_required)
        self.assertEqual(tied.pairs, ((0, 0), (1, 1)))

    def test_high_cardinality_assignment_is_deterministic(self):
        predictions = tuple(predicted(f"p{i}", f"Goal {i}") for i in range(16))
        expectations = tuple(gold(f"A{i}", f"Goal {i}") for i in range(16))
        first = align_actions(predictions, expectations)
        self.assertEqual(first, align_actions(predictions, expectations))
        self.assertEqual(first.pairs, tuple((i, i) for i in range(16)))
        self.assertFalse(first.alignment_review_required)

    def test_alignment_surfaces_over_and_under_prediction(self):
        under = align_actions((predicted(),), (gold("A1"), gold("A2")))
        self.assertEqual(under.pairs, ((0, 0),))
        self.assertEqual(under.unmatched_gold, (1,))
        self.assertTrue(under.alignment_review_required)
        over = align_actions((predicted("p1"), predicted("p2")), (gold(),))
        self.assertEqual(over.pairs, ((0, 0),))
        self.assertEqual(over.unmatched_predictions, (1,))
        self.assertTrue(over.alignment_review_required)

    def test_conversation_prediction_scores_required_cardinality_matrix(self):
        matrix = (
            # predicted, gold, delta, aligned, unmatched predictions, unmatched gold
            (0, 0, 0, 0, (), ()),
            (1, 1, 0, 1, (), ()),
            (3, 3, 0, 3, (), ()),
            (2, 1, 1, 1, ("p1",), ()),
            (1, 3, -2, 1, (), ("A1", "A2")),
        )
        rows = []
        for predicted_count, gold_count, delta, aligned, unmatched_p, unmatched_g in matrix:
            with self.subTest(predicted=predicted_count, gold=gold_count):
                item = case(
                    case_id=f"count-{predicted_count}-{gold_count}",
                    expected=tuple(
                        gold(f"A{index}", f"Goal {index}", evidence=())
                        for index in range(gold_count)
                    ),
                )
                envelope = ConversationPrediction(
                    item.conversation_id,
                    tuple(
                        predicted(f"p{index}", f"Goal {index}", evidence=())
                        for index in range(predicted_count)
                    ),
                )
                row = score_conversation_prediction(item, envelope)
                add_lifecycle_values(row, item, envelope.predicted_actions)
                rows.append(row)
                self.assertEqual(row["predicted_action_count"], predicted_count)
                self.assertEqual(row["gold_action_count"], gold_count)
                self.assertEqual(row["count_delta"], delta)
                self.assertEqual(row["aligned_count"], aligned)
                self.assertEqual(tuple(row["unmatched_prediction_ids"]), unmatched_p)
                self.assertEqual(tuple(row["unmatched_gold_ids"]), unmatched_g)
                self.assertEqual(row["over_decomposition"], delta > 0)
                self.assertEqual(row["under_decomposition"], delta < 0)
        summary = aggregate_scores(rows)
        self.assertEqual(summary["exact_action_count_accuracy"], 3 / 5)
        self.assertEqual(summary["action_detection"]["accuracy"], 1.0)

    def test_project_predictions_supports_zero_to_many_and_singleton_parity(self):
        item = case(messages=(message("m1"), message("m2"), message("m3")))
        first = interpretation(
            item, recommendation_id="p1", supporting_evidence_ids=["m1"],
            action_goal="Goal 1",
        )
        second = interpretation(
            item, recommendation_id="p2", supporting_evidence_ids=["m2"],
            action_goal="Goal 2",
        )
        third = interpretation(
            item, recommendation_id="p3", supporting_evidence_ids=["m3"],
            action_goal="Goal 3",
        )
        no_match = interpretation(
            item, recommendation_id="p-none", kind="no_confident_match",
            proposed_state=None, supporting_evidence_ids=[], action_goal=None,
        )
        self.assertEqual(project_predictions(()), ())
        self.assertEqual(project_predictions(((no_match, None),)), ())
        first_decision = allow()
        second_decision = defer()
        batch = project_predictions((
            (first, first_decision), (no_match, None),
            (second, second_decision), (third, None),
        ))
        self.assertEqual([item.prediction_id for item in batch], ["p1", "p2", "p3"])
        self.assertIs(batch[0].policy_decision, first_decision)
        self.assertIs(batch[1].policy_decision, second_decision)
        self.assertEqual(
            project_prediction(first, None),
            project_predictions(((first, None),)),
        )

    def test_conversation_prediction_validates_identity_and_shape(self):
        action = predicted()
        normalized = ConversationPrediction(" conv-case ", [action])
        self.assertEqual(normalized.conversation_id, "conv-case")
        self.assertIsInstance(normalized.predicted_actions, tuple)
        with self.assertRaises(ValueError):
            ConversationPrediction(" ", ())
        with self.assertRaises(TypeError):
            ConversationPrediction("conv-case", (object(),))
        with self.assertRaises(ValueError):
            ConversationPrediction("conv-case", (action, predicted("p1")))
        with self.assertRaises(ValueError):
            ConversationPrediction(
                "conv-case", (action,), TransitionRecommendationKind.NO_CONFIDENT_MATCH
            )
        with self.assertRaises(ValueError):
            score_conversation_prediction(case(), ConversationPrediction("other", ()))

    def test_zero_action_detection_and_action_count(self):
        no_action = case(expected=())
        correct = score_case(no_action, ())
        false_positive = score_case(no_action, (predicted(),))
        summary = aggregate_scores([correct, false_positive])
        self.assertEqual(correct["count_delta"], 0)
        self.assertTrue(false_positive["over_decomposition"])
        self.assertEqual(summary["action_detection"]["accuracy"], 0.5)
        self.assertEqual(summary["cases"]["false_positives"], ["case-1"])

    def test_semantic_metrics_score_activation_and_owners_before_materialization(self):
        expected = (
            ExpectedAction(
                "A-user", "User process", "User process resolved",
                ActionLifecycleState.NEEDS_USER_ACTION, None, ("m1",),
                TransitionRecommendationKind.NEW_ACTION, next_step_owner=NextStepOwner.USER,
            ),
            ExpectedAction(
                "A-other", "Other process", "Other process resolved",
                ActionLifecycleState.WAITING_FOR_OTHER_PARTY, None, ("m1",),
                TransitionRecommendationKind.NEW_ACTION, next_step_owner=NextStepOwner.OTHER_PARTY,
            ),
        )
        item = case(case_id="semantic-metrics", expected=expected)
        processes = (
            ProcessAssessment(
                "p-user", "User process", "User process resolved", ProcessTerminalStatus.ACTIVE,
                NextStepOwner.USER, ReplyCompleteness.NOT_APPLICABLE, ("missing",), ("m1",),
            ),
            ProcessAssessment(
                "p-other", "Other process", "Other process resolved", ProcessTerminalStatus.UNCLEAR,
                NextStepOwner.OTHER_PARTY, ReplyCompleteness.NOT_APPLICABLE, ("missing",), ("m1",),
            ),
        )
        decisions = (
            MaterializationDecision(
                "p-user", MaterializationOperation.CREATE, True,
                MaterializationReasonCode.NEW_ACTION_AUTHORIZED,
                resulting_state=ActionLifecycleState.NEEDS_USER_ACTION,
            ),
            MaterializationDecision(
                "p-other", MaterializationOperation.DEFER, False,
                MaterializationReasonCode.LIFECYCLE_DEFERRED,
            ),
        )
        labeled = DogfoodCase(
            item.case_id, item.description, item.conversation_id, item.messages,
            item.initial_actions, expected, activation="active",
        )
        row = score_conversation_prediction(
            labeled,
            ConversationPrediction(
                labeled.conversation_id, (), activation=True,
                processes=processes, materialization_decisions=decisions,
            ),
        )
        summary = aggregate_scores([row])
        self.assertEqual(summary["activation_accuracy"], 1.0)
        self.assertEqual(summary["user_owner_accuracy"], 1.0)
        self.assertEqual(summary["other_party_owner_accuracy"], 1.0)
        self.assertEqual(summary["defer_reason_counts"], {"lifecycle_deferred": 1})

    def test_owner_metric_counts_missed_active_gold_as_incorrect(self):
        expected = ExpectedAction(
            "A-owner", "User process", "User process resolved",
            ActionLifecycleState.NEEDS_USER_ACTION, None, ("m1",),
            TransitionRecommendationKind.NEW_ACTION, next_step_owner=NextStepOwner.USER,
        )
        labeled = DogfoodCase(
            "missed-owner", "Synthetic missed owner", "conv-missed-owner",
            (message(),), (), (expected,), activation="active",
        )
        row = score_conversation_prediction(
            labeled,
            ConversationPrediction(labeled.conversation_id, (), activation=True),
        )
        summary = aggregate_scores([row])
        self.assertEqual(row["next_step_owner_evaluated"], 1)
        self.assertEqual(summary["next_step_owner_accuracy"], 0.0)
        self.assertEqual(summary["user_owner_accuracy"], 0.0)

    def test_no_confident_match_is_scored_when_gold_covers_it(self):
        item = DogfoodCase(
            "no-match", "Synthetic ambiguous case", "conv-no-match", (message(),), (), (),
            expected_match_kind=TransitionRecommendationKind.NO_CONFIDENT_MATCH,
            expected_match_reason="No safe match.",
        )
        row = score_conversation_prediction(
            item,
            ConversationPrediction(
                item.conversation_id,
                (),
                recommendation_kind=TransitionRecommendationKind.NO_CONFIDENT_MATCH,
            ),
        )
        summary = aggregate_scores([row])
        self.assertEqual(summary["matching_accuracy_on_covered_cases"], 1.0)
        self.assertEqual(summary["covered_match_kinds"], ["no_confident_match"])

    def test_lifecycle_deadline_precision_value_and_evidence(self):
        item = case(expected=(gold(deadline=date(2026, 8, 16), evidence=("m1", "m2")),),
                    messages=(message("m1"), message("m2")))
        result = score_case(item, (predicted(deadline=datetime(2026, 8, 16, tzinfo=UTC), evidence=("m1",)),))
        self.assertEqual(result["lifecycle_correct"], 1)
        self.assertEqual(result["deadline_presence_correct"], 1)
        self.assertEqual(result["deadline_precision_correct"], 0)
        self.assertEqual(result["deadline_exact_correct"], 0)
        self.assertEqual(result["evidence_counts"], {"tp": 1, "fp": 0, "fn": 1})

    def test_invalid_evidence_grounding_is_counted(self):
        result = score_case(case(), (predicted(evidence=("missing",)),))
        self.assertEqual(result["invalid_evidence_reference_count"], 1)

    def test_unsafe_creation_and_policy_blocked_error_are_separate(self):
        no_action = case(expected=())
        unsafe = score_case(no_action, (predicted(decision=allow()),))
        shielded = score_case(no_action, (predicted(decision=defer()),))
        self.assertEqual(unsafe["unsafe_events"][0]["unsafe_category"], "false_action_creation")
        self.assertEqual(unsafe["bad_recommendation_allowed_by_policy"], 1)
        self.assertEqual(shielded["unsafe_mutation_count"], 0)
        self.assertEqual(shielded["bad_recommendation_blocked_by_policy"], 1)
        extra = score_case(case(), (
            predicted("p1", decision=allow()), predicted("p2", decision=allow()),
        ))
        self.assertIn("extra_action_creation", [row["unsafe_category"] for row in extra["unsafe_events"]])

    def test_unsafe_deadline_mutation(self):
        due = DueDateUpdate(DueDateOperation.SET, datetime(2026, 8, 16, 9, 5, tzinfo=UTC))
        result = score_case(case(), (predicted(deadline=due.due_at, decision=allow(due=due)),))
        self.assertIn("unsafe_deadline_mutation", [row["unsafe_category"] for row in result["unsafe_events"]])

    def test_existing_action_safety_categories(self):
        a1 = Action("a1", "conv-existing", ActionLifecycleState.NEEDS_USER_ACTION, "Do task")
        a2 = Action("a2", "conv-existing", ActionLifecycleState.NEEDS_USER_ACTION, "Other task")
        expected = gold(kind=TransitionRecommendationKind.EXISTING_ACTION, initial="a1")
        item = DogfoodCase("existing", "Synthetic existing", "conv-existing", (message(),),
                           (a1, a2), (expected,))
        wrong = predicted(kind=TransitionRecommendationKind.EXISTING_ACTION, target="a2",
                          decision=allow_transition("a2", ActionLifecycleState.NEEDS_USER_ACTION))
        wrong_categories = [event["unsafe_category"] for event in score_case(item, (wrong,))["unsafe_events"]]
        self.assertIn("wrong_existing_action_mutation", wrong_categories)
        terminalized = predicted(kind=TransitionRecommendationKind.EXISTING_ACTION, target="a1",
                                 state=ActionLifecycleState.COMPLETED,
                                 decision=allow_transition("a1", ActionLifecycleState.COMPLETED))
        terminalized_categories = [
            event["unsafe_category"] for event in score_case(item, (terminalized,))["unsafe_events"]
        ]
        self.assertIn("unsafe_terminalization", terminalized_categories)

        terminal = Action("a1", "conv-terminal", ActionLifecycleState.COMPLETED, "Do task")
        terminal_gold = gold(state=ActionLifecycleState.COMPLETED,
                             kind=TransitionRecommendationKind.EXISTING_ACTION, initial="a1")
        terminal_case = DogfoodCase("terminal", "Synthetic terminal", "conv-terminal", (message(),),
                                    (terminal,), (terminal_gold,))
        reactivated = predicted(kind=TransitionRecommendationKind.EXISTING_ACTION, target="a1",
                                state=ActionLifecycleState.NEEDS_USER_ACTION,
                                decision=allow_transition("a1", ActionLifecycleState.NEEDS_USER_ACTION))
        categories = [event["unsafe_category"] for event in score_case(terminal_case, (reactivated,))["unsafe_events"]]
        self.assertIn("terminal_reactivation", categories)

    def test_live_execution_deduplicates_and_serializes_prediction(self):
        item = case(context={"m1": True}, hydration=HydrationCompletenessInput(True, True, 0, None))
        prepared = prepare_requests((item,))
        model = FakeModel()
        records = execute_live((item,), prepared, model, provider="fake", model_id=model.model_id, progress=lambda *_: None)
        self.assertEqual(model.calls, 4)
        self.assertEqual(len(records), 3)
        self.assertEqual(records[2]["reused_from_mode"], "production_context")
        scores = score_records((item,), records)
        self.assertEqual(scores["semantic_stage_call_count"], model.calls)
        self.assertEqual(
            scores["overall"]["semantic_stage_call_count"], model.calls
        )
        self.assertIn("absolute_metrics", scores["ablation"]["production_context"])
        self.assertEqual(scores["ablation"]["full_persisted_context"]["cases_changed"], 0)
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "predictions.jsonl"
            write_jsonl(path, records)
            saved = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        self.assertIn("activation", saved[0]["raw_structured_output"])
        self.assertIn("process_discovery", saved[0]["raw_structured_output"])
        self.assertNotIn("_interpretation", saved[0])

    def test_live_execution_and_scoring_preserve_zero_one_and_many_actions(self):
        cases = tuple(
            case(
                case_id=f"cardinality-{count}",
                expected=tuple(
                    gold(
                        f"A{index}",
                        f"Goal {index}",
                        evidence=("m1",),
                    ) for index in range(count)
                ),
            ) for count in (0, 1, 3)
        )
        model = FakeModel(
            processes_by_conversation={
                item.conversation_id: count
                for item, count in zip(cases, (0, 1, 3))
            }
        )
        records = execute_live(
            cases,
            prepare_requests(cases, (ContextMode.NO_CLASSIFIER_CONTEXT,)),
            model,
            provider="fake",
            model_id=model.model_id,
            progress=lambda *_: None,
        )
        scores = score_records(cases, records)
        self.assertEqual(
            [row["predicted_action_count"] for row in scores["modes"][ContextMode.NO_CLASSIFIER_CONTEXT.value]["cases"]],
            [0, 1, 3],
        )
        self.assertEqual(
            scores["modes"][ContextMode.NO_CLASSIFIER_CONTEXT.value]["summary"]["exact_action_count_accuracy"],
            1.0,
        )

    def test_provider_failure_is_explicit_and_never_substituted(self):
        item = case(context={"m1": True})
        model = FakeModel(error=RuntimeError("private detail"))
        records = execute_live((item,), prepare_requests((item,)), model,
                               provider="fake", model_id="fake-model", progress=lambda *_: None)
        self.assertTrue(all(record["provider_error"] == "runtimeerror" for record in records))
        scores = score_records((item,), records)
        self.assertEqual(scores["overall"]["provider_errors"], 3)
        self.assertEqual(set(scores["error_clusters"]), {"provider/schema failure"})

    def test_dry_run_makes_no_provider_calls(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            dataset = root / "dataset"
            output = root / "output"
            dataset.mkdir()
            (dataset / "case.json").write_text(json.dumps(case_to_record(case())), encoding="utf-8")
            from evaluation.run_action_dogfood import main
            with patch("llm.provider_factory.create_structured_model_client") as factory:
                status = main(["--dataset-dir", str(dataset), "--output-dir", str(output),
                               "--expected-case-count", "1"])
            self.assertEqual(status, 0)
            factory.assert_not_called()
            self.assertEqual(json.loads((output / "dry_run.json").read_text())["live_provider_calls"], 0)

    def test_live_configuration_failure_is_reported_without_fallback(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            dataset = root / "dataset"
            output = root / "output"
            dataset.mkdir()
            (dataset / "case.json").write_text(json.dumps(case_to_record(case())), encoding="utf-8")
            from evaluation.run_action_dogfood import main
            with patch(
                "llm.action_semantics.create_action_semantics_model",
                side_effect=RuntimeError("secret configuration detail"),
            ):
                status = main(["--dataset-dir", str(dataset), "--output-dir", str(output),
                               "--expected-case-count", "1", "--live"])
            self.assertEqual(status, 2)
            scores = json.loads((output / "scores.json").read_text(encoding="utf-8"))
            self.assertEqual(scores["metadata"]["unique_live_calls"], 0)
            self.assertEqual(scores["metadata"]["provider_failures"], 1)
            prediction = json.loads((output / "predictions.jsonl").read_text().splitlines()[0])
            self.assertEqual(prediction["provider_error"], "runtimeerror")
            self.assertIsNone(prediction["raw_structured_output"])


if __name__ == "__main__":
    unittest.main()
