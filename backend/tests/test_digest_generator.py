from datetime import datetime, timezone
import importlib.util
from pathlib import Path
import sys
import unittest


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from classifiers.rule_classifier import bucket_emails
from connectors.sample_connector import load_emails as load_sample_emails
from digest.digest_generator import build_digest, render_digest_text
from models.classification import ClassificationBuckets
from models.normalized_email import NormalizedEmail


def make_email(**overrides):
    values = {
        "id": "id", "account": "account", "provider": "sample",
        "from_name": "Sender", "from_email": "sender@example.com",
        "to": ["recipient@example.com"], "subject": "Routine update",
        "received_at": datetime(2026, 1, 1, tzinfo=timezone.utc), "body": "PRIVATE BODY",
        "has_attachments": False, "labels": ["inbox"],
    }
    values.update(overrides)
    return NormalizedEmail(**values)


class DigestGeneratorTests(unittest.TestCase):
    def test_empty_buckets_produce_valid_empty_digest_and_text(self):
        generated_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
        digest = build_digest(ClassificationBuckets(), generated_at)
        self.assertEqual((digest.total_count, digest.action_required_count), (0, 0))
        self.assertEqual([section.name for section in digest.sections], ["High Priority", "Medium Priority", "Low Priority"])
        self.assertIn("0 low-priority email(s) summarized.", render_digest_text(digest))

    def test_counts_sections_order_and_item_identity(self):
        emails = [
            make_email(id="high-1", subject="Urgent"),
            make_email(id="medium-1", subject="Project"),
            make_email(id="high-2", subject="Interview"),
            make_email(id="low-1", subject="Hello", body="No match"),
        ]
        digest = build_digest(bucket_emails(emails), datetime(2026, 1, 1, tzinfo=timezone.utc))
        self.assertEqual((digest.total_count, digest.action_required_count), (4, 3))
        sections = {section.name: section.items for section in digest.sections}
        self.assertEqual([item.email_id for item in sections["High Priority"]], ["high-1", "high-2"])
        self.assertEqual([item.email_id for item in sections["Medium Priority"]], ["medium-1"])
        self.assertEqual([item.email_id for item in sections["Low Priority"]], ["low-1"])

    def test_items_preserve_thread_action_and_exclude_body(self):
        email = make_email(id="threaded", thread_id="thread-123", subject="Urgent", has_attachments=True)
        item = build_digest(bucket_emails([email])).sections[0].items[0]
        self.assertEqual((item.email_id, item.thread_id), ("threaded", "thread-123"))
        self.assertTrue(item.has_attachments)
        self.assertIsNotNone(item.suggested_action)
        self.assertNotIn("body", item.__dataclass_fields__)

    def test_no_action_medium_update_preserves_none_suggested_action(self):
        email = make_email(subject="Project update", body="No further action is required.")
        item = build_digest(bucket_emails([email])).sections[1].items[0]
        self.assertFalse(item.requires_action)
        self.assertIsNone(item.suggested_action)

    def test_generated_at_and_rendering_are_deterministic(self):
        generated_at = datetime(2026, 1, 1, 8, tzinfo=timezone.utc)
        buckets = bucket_emails([make_email(subject="Urgent")])
        first = build_digest(buckets, generated_at)
        second = build_digest(buckets, generated_at)
        self.assertEqual(first.generated_at, generated_at)
        self.assertEqual(render_digest_text(first), render_digest_text(second))

    def test_renderer_handles_each_section_and_never_prints_body(self):
        for subject, expected_section in (("Urgent", "High Priority"), ("Project", "Medium Priority"), ("Hello", "Low Priority")):
            with self.subTest(subject=subject):
                text = render_digest_text(build_digest(bucket_emails([make_email(subject=subject)])))
                self.assertIn(expected_section, text)
                self.assertNotIn("PRIVATE BODY", text)

    def test_builder_does_not_mutate_typed_inputs(self):
        email = make_email(subject="Urgent")
        buckets = bucket_emails([email])
        labels_before = list(email.labels)
        build_digest(buckets)
        self.assertEqual(email.labels, labels_before)
        self.assertEqual(buckets.high[0].email, email)

    def test_sample_digest_counts_and_old_adapter_absence(self):
        digest = build_digest(bucket_emails(load_sample_emails()))
        counts = [len(section.items) for section in digest.sections]
        self.assertEqual((counts, digest.total_count), ([5, 2, 3], 10))
        self.assertIsNone(importlib.util.find_spec("digest.classification_adapter"))


if __name__ == "__main__":
    unittest.main()
