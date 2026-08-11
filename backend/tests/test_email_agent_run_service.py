from datetime import datetime, timezone
from pathlib import Path
import sys
import tempfile
import unittest


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from models.classification import ClassificationResult
from models.normalized_email import NormalizedEmail
from services.email_agent_run import EmailAgentRunService
from storage.sqlite_store import SQLiteStore


def make_email(email_id: str = "message-1") -> NormalizedEmail:
    return NormalizedEmail(
        id=email_id,
        account="test-account",
        provider="test-provider",
        from_name="Sender",
        from_email="sender@example.test",
        to=["user@example.test"],
        subject="A useful update",
        received_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        body="A substantive update.",
        has_attachments=False,
    )


class FakeClassifier:
    def __init__(self):
        self.calls = []

    def classify_email(self, email):
        self.calls.append(email.id)
        return ClassificationResult(
            priority="medium",
            requires_action=False,
            reason="Informational update.",
            matched_rule="test",
            suggested_action=None,
        )


class EmailAgentRunServiceTests(unittest.TestCase):
    def test_service_owns_ingestion_classification_and_digest_persistence(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "agent.sqlite3"
            classifier = FakeClassifier()
            emails = [make_email()]

            result = EmailAgentRunService(
                connector_name="sample",
                db_path=db_path,
                classifier=classifier,
                provider_name="test-provider",
                model_id="test-model",
                loader=lambda: emails,
            ).run(run_id="run-service-test")

            self.assertEqual(classifier.calls, ["message-1"])
            self.assertEqual(result.run_id, "run-service-test")
            self.assertEqual(result.ingested_count, 1)
            self.assertEqual(result.classified_count, 1)
            self.assertEqual(result.digest.total_count, 1)
            self.assertEqual(result.database_counts["emails"], 1)
            self.assertEqual(result.database_counts["digest_runs"], 1)

            with SQLiteStore(db_path) as store:
                self.assertEqual(
                    store.connection.execute("SELECT COUNT(*) FROM delivery_attempts").fetchone()[0],
                    0,
                )

    def test_service_result_preserves_run_mvp_summary_shape_without_delivery(self):
        with tempfile.TemporaryDirectory() as directory:
            result = EmailAgentRunService(
                db_path=Path(directory) / "agent.sqlite3",
                classifier=FakeClassifier(),
                provider_name="test-provider",
                model_id="test-model",
                loader=lambda: [make_email()],
            ).run(run_id="summary-test")

            summary = result.to_summary("console", "not_attempted")
            self.assertEqual(summary["run_id"], "summary-test")
            self.assertEqual(summary["delivery_channel"], "console")
            self.assertEqual(summary["delivery_status"], "not_attempted")
            self.assertEqual(summary["digest_total"], 1)


if __name__ == "__main__":
    unittest.main()
