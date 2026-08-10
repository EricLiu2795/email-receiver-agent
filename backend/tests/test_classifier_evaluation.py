from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from classifiers.rule_classifier import classify_email
from evaluation.dataset_loader import EvaluationDatasetError, load_evaluation_cases
from evaluation.evaluator import evaluate_classifier
from evaluation.models import ClassificationEvaluationCase
from evaluation.report_renderer import render_evaluation_report
from models.classification import ClassificationResult
from models.normalized_email import NormalizedEmail


def make_case(case_id, priority, requires_action):
    email = NormalizedEmail(
        id=case_id, account="evaluation", provider="synthetic", from_name="Sender",
        from_email="sender@example.test", to=["recipient@example.test"], subject=f"Subject {case_id}",
        received_at=datetime(2026, 1, 1, tzinfo=timezone.utc), body="PRIVATE EVALUATION BODY",
        has_attachments=False,
    )
    return ClassificationEvaluationCase(case_id, email, priority, requires_action, notes="synthetic note")


class ClassifierEvaluationTests(unittest.TestCase):
    def test_case_validation_rejects_invalid_expected_priority(self):
        with self.assertRaisesRegex(ValueError, "Expected priority"):
            make_case("bad", "critical", True)

    def test_loader_creates_typed_cases_and_rejects_malformed_records(self):
        cases = load_evaluation_cases()
        self.assertEqual(len(cases), 26)
        self.assertIsInstance(cases[0].email, NormalizedEmail)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bad.json"
            path.write_text(json.dumps([{"case_id": "bad"}]), encoding="utf-8")
            with self.assertRaises(EvaluationDatasetError):
                load_evaluation_cases(path)

    def test_blind_holdout_is_separate_balanced_and_typed(self):
        holdout_path = APP_DIR.parent / "data" / "classification_holdout_cases_v1.json"
        cases = load_evaluation_cases(holdout_path)
        self.assertEqual(len(cases), 60)
        self.assertEqual({case.expected_priority for case in cases}, {"high", "medium", "low"})
        self.assertEqual(sum(case.expected_priority == "high" for case in cases), 20)
        self.assertEqual(sum(case.expected_priority == "medium" for case in cases), 20)
        self.assertEqual(sum(case.expected_priority == "low" for case in cases), 20)
        self.assertEqual(sum(case.expected_requires_action for case in cases), 20)
        self.assertTrue(all(isinstance(case.email, NormalizedEmail) for case in cases))
        development_ids = {case.case_id for case in load_evaluation_cases()}
        self.assertTrue(development_ids.isdisjoint(case.case_id for case in cases))

    def test_priority_action_metrics_confusion_and_failures(self):
        cases = [
            make_case("high", "high", True),
            make_case("medium", "medium", False),
            make_case("low", "low", True),
        ]
        predictions = {
            "high": ClassificationResult("high", True, "ok", "rule", "act"),
            "medium": ClassificationResult("high", True, "wrong", "rule", "act"),
            "low": ClassificationResult("low", False, "wrong", None, None),
        }
        result = evaluate_classifier(cases, lambda email: predictions[email.id])
        self.assertAlmostEqual(result.priority_accuracy, 2 / 3)
        metrics = dict(result.priority_metrics)
        self.assertAlmostEqual(metrics["high"].precision, 0.5)
        self.assertAlmostEqual(metrics["high"].recall, 1.0)
        self.assertAlmostEqual(metrics["high"].f1, 2 / 3)
        self.assertEqual(dict(result.priority_confusion_matrix)["medium"], (1, 0, 0))
        self.assertEqual((result.action_metrics.false_positive_count, result.action_metrics.false_negative_count), (1, 1))
        self.assertAlmostEqual(result.action_metrics.precision, 0.5)
        self.assertAlmostEqual(result.action_metrics.recall, 0.5)
        self.assertEqual(len(result.failures), 2)
        self.assertEqual(result.failures[0].case_id, "medium")
        self.assertEqual(result.failures[0].expected_priority, "medium")
        self.assertEqual(result.failures[0].predicted_priority, "high")

    def test_zero_denominators_and_report_privacy(self):
        result = evaluate_classifier(
            [make_case("only-low", "low", False)],
            lambda _email: ClassificationResult("low", False, "No keyword matched.", None, None),
        )
        self.assertEqual(result.action_metrics.precision, 0.0)
        self.assertEqual(result.action_metrics.recall, 0.0)
        report = render_evaluation_report(result)
        self.assertIn("Priority accuracy: 1.000", report)
        self.assertNotIn("PRIVATE EVALUATION BODY", report)

    def test_injected_classifier_dataset_run_is_deterministic_and_does_not_touch_state(self):
        state_path = APP_DIR.parent / "data" / "state.json"
        existed = state_path.exists()
        before = state_path.read_bytes() if existed else None
        first = evaluate_classifier(load_evaluation_cases(), classify_email)
        second = evaluate_classifier(load_evaluation_cases(), classify_email)
        self.assertEqual(first, second)
        self.assertEqual(state_path.exists(), existed)
        if existed:
            self.assertEqual(state_path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
