from datetime import datetime, timezone
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from classifiers import rule_classifier
from connectors.sample_connector import load_emails as load_sample_emails
from digest.classification_adapter import to_legacy_digest_dict
from models.classification import ClassificationResult, ClassificationValidationError
from models.normalized_email import NormalizedEmail


def make_email(**overrides):
    values = {
        "id": "id", "account": "account", "provider": "sample",
        "from_name": "Sender", "from_email": "sender@example.com",
        "to": ["recipient@example.com"], "subject": "Routine update",
        "received_at": datetime(2026, 1, 1, tzinfo=timezone.utc), "body": "Hello",
        "has_attachments": False, "labels": ["inbox"],
    }
    values.update(overrides)
    return NormalizedEmail(**values)


class RuleClassifierTests(unittest.TestCase):
    def test_result_validation_and_invalid_priority(self):
        result = ClassificationResult("high", True, "Matched keyword: urgent.", "urgent", "Respond.")
        self.assertEqual(result.priority, "high")
        with self.assertRaises(ClassificationValidationError):
            ClassificationResult("critical", True, "reason", None, None)

    def test_high_medium_default_low_and_case_insensitive_matching(self):
        high = rule_classifier.classify_email(make_email(subject="URGENT request"))
        medium = rule_classifier.classify_email(make_email(subject="Project update"))
        low = rule_classifier.classify_email(make_email(subject="Hello there"))
        self.assertEqual((high.priority, high.matched_rule), ("high", "urgent"))
        self.assertEqual((medium.priority, medium.matched_rule), ("medium", "project"))
        self.assertEqual((low.priority, low.matched_rule), ("low", None))

    def test_reason_and_action_are_deterministic_and_separate_from_email(self):
        email = make_email(subject="Interview availability")
        recipients_before = list(email.to)
        labels_before = list(email.labels)
        result = rule_classifier.classify_email(email)
        self.assertEqual(result.reason, "Matched keyword: availability.")
        self.assertEqual(result.suggested_action, "Reply with your availability.")
        self.assertEqual(email.to, recipients_before)
        self.assertEqual(email.labels, labels_before)
        self.assertFalse(hasattr(email, "suggested_action"))

    def test_negative_action_phrases_disable_action(self):
        no_action = rule_classifier.classify_email(
            make_email(subject="Project update", body="No action required at this time.")
        )
        no_response = rule_classifier.classify_email(
            make_email(subject="Meeting", body="No response needed.")
        )
        self.assertFalse(no_action.requires_action)
        self.assertIsNone(no_action.suggested_action)
        self.assertFalse(no_response.requires_action)
        self.assertIn("no response needed", no_response.reason)

    def test_buckets_classify_once_preserve_order_and_are_fresh(self):
        emails = [
            make_email(id="high-1", subject="Urgent"),
            make_email(id="medium-1", subject="Project"),
            make_email(id="high-2", subject="Interview"),
            make_email(id="low-1", subject="Hello"),
        ]
        with patch.object(rule_classifier, "classify_email", wraps=rule_classifier.classify_email) as classify:
            buckets = rule_classifier.bucket_emails(emails)
        self.assertEqual(classify.call_count, len(emails))
        self.assertEqual([item.email.id for item in buckets.high], ["high-1", "high-2"])
        self.assertEqual([item.email.id for item in buckets.medium], ["medium-1"])
        self.assertEqual([item.email.id for item in buckets.low], ["low-1"])
        self.assertIsNot(buckets.high, rule_classifier.bucket_emails(emails).high)

    def test_digest_compatibility_adapter_copies_mutables(self):
        classified = rule_classifier.bucket_emails([make_email(subject="Urgent")]).high[0]
        digest_email = to_legacy_digest_dict(classified)
        self.assertTrue({"subject", "from_email", "matched_keyword", "suggested_action", "priority"}.issubset(digest_email))
        digest_email["labels"].append("changed")
        self.assertEqual(classified.email.labels, ["inbox"])

    def test_sample_bucket_counts_remain_baseline_distribution(self):
        buckets = rule_classifier.bucket_emails(load_sample_emails())
        self.assertEqual((len(buckets.high), len(buckets.medium), len(buckets.low)), (5, 2, 3))


if __name__ == "__main__":
    unittest.main()
