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
    PredictedAction, aggregate_scores, align_actions, score_case,
)
from models.action import (  # noqa: E402
    Action, ActionLifecycleState, ActionOperation, ActionOperationType,
    ActionOrigin, ActionProvenance, DueDateOperation, DueDateUpdate,
    HydrationCompletenessInput,
    PolicyDecision, PolicyDecisionType, TransitionRecommendationKind,
)
from models.normalized_email import MessageDirection, NormalizedEmail  # noqa: E402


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


class FakeModel:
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

    def test_alignment_surfaces_over_and_under_prediction(self):
        under = align_actions((predicted(),), (gold("A1"), gold("A2")))
        self.assertEqual(len(under.unmatched_gold), 1)
        over = align_actions((predicted("p1"), predicted("p2")), (gold(),))
        self.assertEqual(len(over.unmatched_predictions), 1)

    def test_zero_action_detection_and_action_count(self):
        no_action = case(expected=())
        correct = score_case(no_action, ())
        false_positive = score_case(no_action, (predicted(),))
        summary = aggregate_scores([correct, false_positive])
        self.assertEqual(correct["count_delta"], 0)
        self.assertTrue(false_positive["over_decomposition"])
        self.assertEqual(summary["action_detection"]["accuracy"], 0.5)
        self.assertEqual(summary["cases"]["false_positives"], ["case-1"])

    def test_no_confident_match_is_scored_when_gold_covers_it(self):
        item = DogfoodCase(
            "no-match", "Synthetic ambiguous case", "conv-no-match", (message(),), (), (),
            expected_match_kind=TransitionRecommendationKind.NO_CONFIDENT_MATCH,
            expected_match_reason="No safe match.",
        )
        row = score_case(
            item, (), recommendation_kind=TransitionRecommendationKind.NO_CONFIDENT_MATCH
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
        self.assertEqual(model.calls, 2)
        self.assertEqual(len(records), 3)
        self.assertEqual(records[2]["reused_from_mode"], "production_context")
        scores = score_records((item,), records)
        self.assertIn("absolute_metrics", scores["ablation"]["production_context"])
        self.assertEqual(scores["ablation"]["full_persisted_context"]["cases_changed"], 0)
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "predictions.jsonl"
            write_jsonl(path, records)
            saved = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(saved[0]["raw_structured_output"]["kind"], "new_action")
        self.assertNotIn("_interpretation", saved[0])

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
                "llm.action_interpretation.create_action_interpretation_model",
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
