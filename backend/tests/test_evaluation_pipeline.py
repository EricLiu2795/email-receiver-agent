from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from classifiers.rule_classifier import classify_email
from evaluation.compare_runs import compare_runs
from evaluation.dataset_audit import audit_cross_dataset_overlap, audit_dataset
from evaluation.pipeline import (
    EvaluationPrediction,
    classify_with_fallback_for_evaluation,
    create_manifest,
    evaluate_run,
    persist_run,
)
from evaluation.registry import get_dataset_metadata, load_registered_dataset
from evaluation.run_evaluation_pipeline import main as pipeline_main
from models.classification import ClassificationResult
from models.normalized_email import NormalizedEmail


def make_case(case_id="case", priority="high", action=True, category="test"):
    from evaluation.models import ClassificationEvaluationCase

    email = NormalizedEmail(
        id=case_id,
        account="evaluation",
        provider="synthetic",
        from_name="Sender",
        from_email="sender@example.test",
        to=["recipient@example.test"],
        subject=f"Subject {case_id}",
        received_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        body="Synthetic body",
        has_attachments=False,
    )
    return ClassificationEvaluationCase(case_id, email, priority, action, category)


class EvaluationPipelineTests(unittest.TestCase):
    def test_registry_identifies_dev_and_holdout_without_combining(self):
        dev_spec, dev_cases = load_registered_dataset("dev_v1")
        holdout_spec, holdout_cases = load_registered_dataset("holdout_v1")
        self.assertEqual((dev_spec.name, dev_spec.version, len(dev_cases)), ("dev", "v1", 26))
        self.assertEqual((holdout_spec.name, holdout_spec.version, len(holdout_cases)), ("holdout", "v1", 60))
        self.assertNotEqual(dev_spec.path, holdout_spec.path)

    def test_metrics_confusion_and_action_errors(self):
        cases = [make_case("h", "high", True), make_case("m", "medium", True), make_case("l", "low", False)]
        predictions = {
            "h": ClassificationResult("medium", True, "h", "rule", None),
            "m": ClassificationResult("low", False, "m", "rule", None),
            "l": ClassificationResult("medium", True, "l", "rule", None),
        }
        manifest = create_manifest(get_dataset_metadata("dev_v1"), "fake", "fake-1", "policy_v1", "prompt", "offline", run_id="metrics")
        _, records, metrics = evaluate_run(cases, lambda email: predictions[email.id], manifest)
        self.assertEqual(metrics["case_count"], 3)
        self.assertEqual(metrics["priority_accuracy"], 0.0)
        self.assertEqual(metrics["action_false_positives"], 1)
        self.assertEqual(metrics["action_false_negatives"], 1)
        self.assertEqual(metrics["high_to_medium"], 1)
        self.assertEqual(metrics["medium_to_low"], 1)
        self.assertEqual(metrics["low_to_medium"], 1)
        self.assertEqual(metrics["action_false_negative_case_ids"], ["m"])
        self.assertEqual(len(records), 3)

    def test_fallback_is_counted_as_failed_provider_request(self):
        case = make_case("fallback")
        prediction = classify_with_fallback_for_evaluation(
            case.email,
            lambda _email: (_ for _ in ()).throw(RuntimeError("provider unavailable")),
            lambda _email: ClassificationResult("high", True, "rule fallback", "rule", None),
            error_category=lambda _exc: "timeout",
        )
        self.assertTrue(prediction.fallback_used)
        self.assertFalse(prediction.provider_success)
        self.assertEqual(prediction.error_category, "timeout")
        manifest = create_manifest(get_dataset_metadata("dev_v1"), "fake", "fake-1", "policy_v1", None, "offline", run_id="fallback")
        _, _, metrics = evaluate_run([case], lambda _email: prediction, manifest)
        self.assertEqual(metrics["request_attempted"], 1)
        self.assertEqual(metrics["request_successful"], 0)
        self.assertEqual(metrics["request_failed"], 1)
        self.assertEqual(metrics["fallback_count"], 1)
        self.assertEqual(metrics["provider_error_categories"], {"timeout": 1})

    def test_artifacts_and_comparison_are_structured(self):
        case = make_case("same")
        metadata = get_dataset_metadata("dev_v1")
        with tempfile.TemporaryDirectory() as directory:
            manifest_a = create_manifest(metadata, "fake", "a", "policy_v1", "prompt-a", "offline", run_id="run-a")
            manifest_b = create_manifest(metadata, "fake", "b", "policy_v1", "prompt-b", "offline", run_id="run-b")
            _, records_a, metrics_a = evaluate_run([case], lambda _email: ClassificationResult("low", False, "wrong", None, None), manifest_a)
            _, records_b, metrics_b = evaluate_run([case], lambda _email: ClassificationResult("high", True, "right", "rule", None), manifest_b)
            path_a = persist_run(directory, manifest_a, records_a, metrics_a)
            path_b = persist_run(directory, manifest_b, records_b, metrics_b)
            self.assertTrue((path_a / "manifest.json").is_file())
            self.assertTrue((path_a / "predictions.jsonl").is_file())
            self.assertTrue((path_a / "metrics.json").is_file())
            self.assertTrue((path_a / "report.md").is_file())
            manifest = json.loads((path_a / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["prompt_hash"] is not None, True)
            comparison = compare_runs(path_a, path_b)
            self.assertEqual(comparison["cases_recovered_in_b"], ["same"])
            self.assertEqual(comparison["cases_regressed_in_b"], [])

    def test_holdout_requires_explicit_opt_in(self):
        self.assertEqual(pipeline_main(["--dataset", "holdout_v1"]), 2)

    def test_static_audit_reports_distributions_and_no_cross_overlap(self):
        audit = audit_dataset("holdout_v1")
        self.assertEqual(audit.case_count, 60)
        self.assertEqual(audit.priority_distribution, {"high": 20, "medium": 20, "low": 20})
        self.assertEqual(audit.action_distribution, {"true": 20, "false": 40})
        self.assertEqual(audit.duplicate_ids, ())
        self.assertEqual(audit.exact_subject_duplicates, ())
        self.assertEqual(audit.exact_body_duplicates, ())
        overlap = audit_cross_dataset_overlap()
        self.assertEqual(overlap["id_overlap"], [])
        self.assertEqual(overlap["subject_overlap"], [])
        self.assertEqual(overlap["body_overlap"], [])
        self.assertEqual(overlap["near_duplicate_candidates"], [])


if __name__ == "__main__":
    unittest.main()
