import json
from datetime import datetime, timezone
from pathlib import Path
import sys
import tempfile
import unittest

APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from evaluation.action_dogfood.loader import load_case, load_dataset
from evaluation.action_dogfood.storage import DogfoodSQLiteReader
from evaluation.action_dogfood.validator import DogfoodValidationError
from models.action import Action, ActionLifecycleState
from models.classification import ClassificationResult
from models.normalized_email import MessageDirection, NormalizedEmail
from storage.action_repository import ActionRepository
from storage.sqlite_store import SQLiteStore


UTC = timezone.utc


def _email(identifier, when, direction):
    return NormalizedEmail(
        id=identifier, account="dogfood", provider="synthetic",
        from_name="Sender", from_email="sender@example.test", to=["user@example.test"],
        subject="Subject", received_at=when, body=f"Body for {identifier}",
        has_attachments=False, thread_id="thread-1", direction=direction,
    )


class DogfoodExporterTests(unittest.TestCase):
    def _database(self, root):
        path = Path(root) / "source.sqlite3"
        with SQLiteStore(path) as store:
            first = _email("m1", datetime(2026, 8, 1, tzinfo=UTC), MessageDirection.INBOUND)
            second = _email("m2", datetime(2026, 8, 2, tzinfo=UTC), MessageDirection.OUTBOUND)
            store.upsert_email(first)
            conversation_id = store.conversation_id_for_email(first)
            store.upsert_email(second)
            store.upsert_classification(first, ClassificationResult("high", True, "reason", None, None), "synthetic", "test")
        return path, conversation_id

    def test_summaries_preview_and_read_only(self):
        with tempfile.TemporaryDirectory() as root:
            path, conversation_id = self._database(root)
            before = path.read_bytes()
            with DogfoodSQLiteReader(path) as reader:
                summaries = reader.summaries()
                self.assertEqual(len(summaries), 1)
                self.assertEqual((summaries[0].inbound_count, summaries[0].outbound_count), (1, 1))
                self.assertEqual([item.id for item in reader.conversation_messages(conversation_id)], ["m1", "m2"])
                self.assertEqual(summaries[0].requires_action_count, 1)
            self.assertEqual(path.read_bytes(), before)

    def test_candidate_order_and_filters_are_deterministic(self):
        with tempfile.TemporaryDirectory() as root:
            path, first_conversation = self._database(root)
            with SQLiteStore(path) as store:
                later = _email("m3", datetime(2026, 8, 4, tzinfo=UTC), MessageDirection.INBOUND)
                later.thread_id = "thread-2"
                later.provider_conversation_id = "thread-2"
                store.upsert_email(later)
                later_conversation = store.conversation_id_for_email(later)
            with DogfoodSQLiteReader(path) as reader:
                summaries = reader.summaries(has_outbound=False)
                self.assertEqual([item.conversation_id for item in summaries], [later_conversation])
                all_summaries = reader.summaries()
                self.assertEqual(all_summaries[0].conversation_id, later_conversation)
                self.assertEqual(reader.summaries(min_messages=2)[0].conversation_id, first_conversation)

    def test_export_is_unlabeled_and_round_trips(self):
        with tempfile.TemporaryDirectory() as root:
            path, conversation_id = self._database(root)
            output = Path(root) / "exports"
            from evaluation.export_action_dogfood import main
            self.assertEqual(main(["--database", str(path), "--conversation-id", conversation_id,
                                   "--case-id", "case-1", "--output-dir", str(output)]), 0)
            case = load_case(output / "case-1.json")
            self.assertEqual(case.annotation_status, "unlabeled")
            with self.assertRaises(DogfoodValidationError):
                load_case(output / "case-1.json", require_labeled=True)
            data = json.loads((output / "case-1.json").read_text())
            self.assertEqual(data["expected_actions"], [])

    def test_labeled_no_action_is_distinct_and_strictly_valid(self):
        with tempfile.TemporaryDirectory() as root:
            path, conversation_id = self._database(root)
            from evaluation.action_dogfood.loader import case_to_record
            from evaluation.action_dogfood.models import DogfoodCase
            case_path = Path(root) / "labeled.json"
            case = DogfoodCase("labeled", "No Action annotation", conversation_id,
                               (), (), (), annotation_status="labeled")
            case_path.write_text(json.dumps(case_to_record(case)), encoding="utf-8")
            self.assertEqual(load_case(case_path, require_labeled=True).expected_actions, ())

    def test_force_and_existing_action_option(self):
        with tempfile.TemporaryDirectory() as root:
            path, conversation_id = self._database(root)
            with SQLiteStore(path) as store:
                repo = ActionRepository(store)
                repo.create_action(Action("a1", conversation_id, ActionLifecycleState.NEEDS_USER_ACTION, "Do thing"))
            output = Path(root) / "exports"
            from evaluation.export_action_dogfood import main
            args = ["--database", str(path), "--conversation-id", conversation_id, "--case-id", "case-1",
                    "--output-dir", str(output), "--include-existing-actions"]
            main(args)
            with self.assertRaises(SystemExit):
                main(args)
            case = load_case(output / "case-1.json")
            self.assertEqual([action.action_id for action in case.initial_actions], ["a1"])
            self.assertEqual(case.expected_actions, ())


if __name__ == "__main__":
    unittest.main()
