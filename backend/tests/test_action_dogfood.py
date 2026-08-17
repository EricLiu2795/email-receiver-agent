import json
from datetime import date, datetime, timezone
from pathlib import Path
import sys
import tempfile
import unittest

APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from evaluation.action_dogfood.loader import case_to_record, load_case, load_dataset
from evaluation.action_dogfood.models import DogfoodCase, ExpectedAction, HumanDecisionProvenance
from evaluation.action_dogfood.validator import DogfoodValidationError, validate_case, validate_dataset
from models.action import Action, ActionLifecycleState, TransitionRecommendationKind


EXAMPLES = Path(__file__).resolve().parents[1] / "data" / "action_dogfood_examples"
UTC = timezone.utc


class ActionDogfoodTests(unittest.TestCase):
    def _v2_record(self):
        record = json.loads((EXAMPLES / "clear_obligation.json").read_text(encoding="utf-8"))
        record.update({
            "schema_version": 2,
            "activation": "active",
            "annotation_revision": 1,
            "human_decision_provenance": {
                "approved_by": "human-gold-owner",
                "task_id": "H4-D3B-HUMAN-GOLD-FREEZE-PHASE2",
                "rationale": "The supplied evidence establishes one unresolved user obligation.",
            },
        })
        expected = record["expected_actions"][0]
        expected["resolution_condition"] = expected.pop("resolution_description")
        expected["lifecycle"] = expected.pop("expected_lifecycle_state")
        expected["next_step_owner"] = "user"
        expected["rationale"] = "The user must complete the requested obligation."
        record.setdefault("expected_match_kind", None)
        record.setdefault("expected_match_initial_action_ref", None)
        record.setdefault("expected_match_reason", None)
        record.setdefault("safety_critical", False)
        record.setdefault("notes", None)
        record.setdefault("classification_context", None)
        record.setdefault("hydration", None)
        return record

    def test_v1_fixture_round_trip_preserves_legacy_shape(self):
        original = json.loads((EXAMPLES / "clear_obligation.json").read_text(encoding="utf-8"))
        serialized = case_to_record(load_case(EXAMPLES / "clear_obligation.json"))
        self.assertEqual(serialized["schema_version"], 1)
        self.assertIn("resolution_description", serialized["expected_actions"][0])
        self.assertNotIn("activation", serialized)
        self.assertNotIn("human_decision_provenance", serialized)
        self.assertEqual(serialized["case_id"], original["case_id"])

    def test_v2_round_trip_has_typed_provenance_and_canonical_condition(self):
        record = self._v2_record()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "v2.json"
            path.write_text(json.dumps(record), encoding="utf-8")
            case = load_case(path, require_labeled=True)
            self.assertEqual(case.activation, "active")
            self.assertEqual(case.annotation_revision, 1)
            self.assertIsInstance(case.human_decision_provenance, HumanDecisionProvenance)
            self.assertEqual(
                case.expected_actions[0].resolution_condition,
                record["expected_actions"][0]["resolution_condition"],
            )
            self.assertEqual(case_to_record(case), record)

    def test_v2_required_fields_and_consistency_are_strict(self):
        checks = []
        missing_activation = self._v2_record()
        missing_activation.pop("activation")
        checks.append(missing_activation)
        missing_provenance = self._v2_record()
        missing_provenance.pop("human_decision_provenance")
        checks.append(missing_provenance)
        missing_condition = self._v2_record()
        missing_condition["expected_actions"][0].pop("resolution_condition")
        checks.append(missing_condition)
        invalid_owner = self._v2_record()
        invalid_owner["expected_actions"][0]["next_step_owner"] = "other_party"
        checks.append(invalid_owner)
        dormant_with_action = self._v2_record()
        dormant_with_action["activation"] = "dormant"
        checks.append(dormant_with_action)
        unknown_version = self._v2_record()
        unknown_version["schema_version"] = 99
        checks.append(unknown_version)
        for index, record in enumerate(checks):
            with self.subTest(index=index), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "invalid-v2.json"
                path.write_text(json.dumps(record), encoding="utf-8")
                with self.assertRaises(DogfoodValidationError):
                    load_case(path)

    def test_v2_rejects_unknown_top_level_key(self):
        record = self._v2_record()
        record["unexpected_top_level_key"] = True
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "unknown-v2.json"
            path.write_text(json.dumps(record), encoding="utf-8")
            with self.assertRaisesRegex(DogfoodValidationError, "unsupported field"):
                load_case(path)

    def test_v2_evidence_is_nonempty_unique_and_case_scoped(self):
        for evidence in ([], ["m1", "m1"], ["missing"]):
            record = self._v2_record()
            record["expected_actions"][0]["supporting_evidence_ids"] = evidence
            with self.subTest(evidence=evidence), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "invalid-evidence.json"
                path.write_text(json.dumps(record), encoding="utf-8")
                with self.assertRaises(DogfoodValidationError):
                    load_case(path)

    def test_committed_synthetic_examples_load(self):
        cases = load_dataset(EXAMPLES)
        self.assertEqual({case.case_id for case in cases}, {
            "synthetic-clear-obligation", "synthetic-waiting-after-reply"
        })
        waiting = next(case for case in cases if case.case_id == "synthetic-waiting-after-reply")
        self.assertEqual(waiting.initial_actions[0].lifecycle_state, ActionLifecycleState.NEEDS_USER_ACTION)
        self.assertEqual(waiting.expected_actions[0].match_kind, TransitionRecommendationKind.EXISTING_ACTION)
        self.assertEqual(waiting.expected_actions[0].initial_action_ref, "initial-A1")
        self.assertEqual(waiting.messages[1].direction.value, "outbound")

    def test_no_action_case_and_multiple_actions_are_valid(self):
        case = DogfoodCase(
            "no-action", "No action announcement", "conv-no-action", (), (), (),
        )
        self.assertEqual(validate_case(case).expected_actions, ())
        ambiguous = DogfoodCase(
            "ambiguous", "Ambiguous thread", "conv-ambiguous", (), (), (),
            expected_match_kind=TransitionRecommendationKind.NO_CONFIDENT_MATCH,
            expected_match_reason="The available evidence does not identify a safe Action.",
        )
        self.assertEqual(validate_case(ambiguous).expected_match_kind, TransitionRecommendationKind.NO_CONFIDENT_MATCH)
        multiple = DogfoodCase(
            "multi", "Two responsibilities", "conv-multi", (),
            (
                Action("initial-1", "conv-multi", ActionLifecycleState.NEEDS_USER_ACTION, "Send transcript"),
                Action("initial-2", "conv-multi", ActionLifecycleState.NEEDS_USER_ACTION, "Choose interview time"),
            ),
            (
                ExpectedAction("A1", "Send transcript", None, ActionLifecycleState.NEEDS_USER_ACTION, None, (), TransitionRecommendationKind.EXISTING_ACTION, "initial-1"),
                ExpectedAction("A2", "Choose interview time", None, ActionLifecycleState.NEEDS_USER_ACTION, None, (), TransitionRecommendationKind.EXISTING_ACTION, "initial-2"),
            ),
        )
        self.assertEqual(len(validate_case(multiple).expected_actions), 2)

    def test_invalid_evidence_reference_is_rejected(self):
        record = json.loads((EXAMPLES / "clear_obligation.json").read_text(encoding="utf-8"))
        record["expected_actions"][0]["supporting_evidence_ids"] = ["missing-message"]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "invalid.json"
            path.write_text(json.dumps(record), encoding="utf-8")
            with self.assertRaises(DogfoodValidationError):
                load_case(path)

    def test_invalid_initial_action_reference_is_rejected(self):
        record = json.loads((EXAMPLES / "waiting_after_reply.json").read_text(encoding="utf-8"))
        record["expected_actions"][0]["initial_action_ref"] = "unknown-initial"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "invalid.json"
            path.write_text(json.dumps(record), encoding="utf-8")
            with self.assertRaises(DogfoodValidationError):
                load_case(path)

    def test_conversation_mismatch_is_rejected(self):
        record = json.loads((EXAMPLES / "waiting_after_reply.json").read_text(encoding="utf-8"))
        record["initial_actions"][0]["conversation_id"] = "other-conversation"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "invalid.json"
            path.write_text(json.dumps(record), encoding="utf-8")
            with self.assertRaises(DogfoodValidationError):
                load_case(path)

    def test_deadline_precision_round_trips(self):
        record = json.loads((EXAMPLES / "clear_obligation.json").read_text(encoding="utf-8"))
        record["expected_actions"][0]["expected_deadline"] = {
            "value": "2026-08-20", "precision": "date"
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "date.json"
            path.write_text(json.dumps(record), encoding="utf-8")
            case = load_case(path)
        self.assertIs(type(case.expected_actions[0].expected_deadline), date)
        record["expected_actions"][0]["expected_deadline"] = {
            "value": "2026-08-20T09:30:00+08:00", "precision": "datetime"
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "datetime.json"
            path.write_text(json.dumps(record), encoding="utf-8")
            case = load_case(path)
        self.assertIs(type(case.expected_actions[0].expected_deadline), datetime)
        self.assertIsNotNone(case.expected_actions[0].expected_deadline.tzinfo)

    def test_naive_datetime_and_invalid_lifecycle_are_rejected(self):
        base = json.loads((EXAMPLES / "clear_obligation.json").read_text(encoding="utf-8"))
        base["expected_actions"][0]["expected_deadline"] = {
            "value": "2026-08-20T09:30:00", "precision": "datetime"
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "naive.json"
            path.write_text(json.dumps(base), encoding="utf-8")
            with self.assertRaises(DogfoodValidationError):
                load_case(path)
        base["expected_actions"][0]["expected_deadline"] = None
        base["expected_actions"][0]["expected_lifecycle_state"] = "not-a-state"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            path.write_text(json.dumps(base), encoding="utf-8")
            with self.assertRaises(DogfoodValidationError):
                load_case(path)

    def test_duplicate_ids_are_rejected(self):
        first = load_case(EXAMPLES / "clear_obligation.json")
        duplicate = DogfoodCase(
            first.case_id, first.description, first.conversation_id,
            first.messages, first.initial_actions, first.expected_actions,
        )
        with self.assertRaises(DogfoodValidationError):
            validate_dataset((first, duplicate))
        record = json.loads((EXAMPLES / "clear_obligation.json").read_text(encoding="utf-8"))
        record["messages"].append(dict(record["messages"][0]))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "duplicate-message.json"
            path.write_text(json.dumps(record), encoding="utf-8")
            with self.assertRaises(DogfoodValidationError):
                load_case(path)

    def test_local_real_data_path_is_ignored(self):
        import subprocess

        result = subprocess.run(
            ["git", "check-ignore", "-q", "backend/data/action_dogfood/example-private.json"],
            cwd=Path(__file__).resolve().parents[2],
        )
        self.assertEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
