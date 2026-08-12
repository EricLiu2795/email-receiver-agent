import json
from datetime import date, datetime, timezone
from pathlib import Path
import sys
import tempfile
import unittest

APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from evaluation.action_dogfood.loader import load_case, load_dataset
from evaluation.action_dogfood.models import DogfoodCase, ExpectedAction
from evaluation.action_dogfood.validator import DogfoodValidationError, validate_case, validate_dataset
from models.action import Action, ActionLifecycleState, TransitionRecommendationKind


EXAMPLES = Path(__file__).resolve().parents[1] / "data" / "action_dogfood_examples"
UTC = timezone.utc


class ActionDogfoodTests(unittest.TestCase):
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
