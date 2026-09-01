"""Focused tests for the extended ActionView projection (history + timestamps).

Covers: createdAt/updatedAt exposure, dueAtPrecision for date-only vs datetime
due dates, lifecycleHistory ordering + eventType mapping derived from the
append-only ActionEvents, and evidenceCount correctness — including the
user_override events appended through PersonalActionService.  No network,
no models.
"""

from datetime import date, timedelta
from pathlib import Path
import sys
import tempfile
import unittest


APP_DIR = Path(__file__).resolve().parents[1] / "app"
TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(APP_DIR))
sys.path.insert(0, str(TESTS_DIR))


from api.personal_action_api import PersonalActionApiApp  # noqa: E402
from models.action import ActionOrigin  # noqa: E402
from storage.action_repository import ActionRepository  # noqa: E402
from storage.sqlite_store import SQLiteStore  # noqa: E402
from test_personal_action_api import _now, _seed  # noqa: E402


class ActionViewHistoryTests(unittest.TestCase):
    def _app(self):
        temp = tempfile.TemporaryDirectory()
        db = Path(temp.name) / "demo.sqlite3"
        _seed(db)
        return PersonalActionApiApp(db), temp

    def test_created_at_and_updated_at_are_present_as_iso(self):
        app, temp = self._app()
        try:
            view = app.action_detail("act-needs")
            self.assertIsNotNone(view)
            self.assertTrue(view["createdAt"])
            self.assertTrue(view["updatedAt"])
            self.assertIn("T", view["createdAt"])
        finally:
            temp.cleanup()

    def test_due_at_precision_distinguishes_date_only_from_datetime(self):
        with tempfile.TemporaryDirectory() as root:
            db = Path(root) / "demo.sqlite3"
            _seed(db)  # act-needs carries a datetime due_at

            # Add a date-only-due action alongside the seeded ones.
            with SQLiteStore(db) as store:
                created = _now()
                due = date.today() + timedelta(days=1)
                action = _seed_module().Action(
                    "act-date-only", "conv-1",
                    _seed_module().ActionLifecycleState.NEEDS_USER_ACTION,
                    "Reply to venue", "Venue confirmed.", due, created, created,
                    (),
                )
                event = _seed_module().ActionEvent(
                    event_id="act-date-only-created", action_id="act-date-only",
                    conversation_id="conv-1", event_type=_seed_module().ActionEventType.CREATED,
                    occurred_at=created, origin=ActionOrigin.SYSTEM_OR_MIGRATION,
                    provenance=_seed_module().ActionProvenance("seed"),
                    resulting_state=action.lifecycle_state,
                )
                ActionRepository(store).create_action_with_event(action, event)

            app = PersonalActionApiApp(db)
            self.assertEqual(app.action_detail("act-needs")["dueAtPrecision"], "datetime")
            self.assertEqual(app.action_detail("act-date-only")["dueAtPrecision"], "date")

    def test_lifecycle_history_ordering_and_event_type_mapping(self):
        app, temp = self._app()
        try:
            result = app.complete("act-needs")
            self.assertTrue(result["ok"])
            history = app.action_detail("act-needs")["lifecycleHistory"]

            types = [entry["eventType"] for entry in history]
            self.assertEqual(types[0], "created")
            self.assertIn("user_override", types)

            override = next(e for e in history if e["eventType"] == "user_override")
            self.assertEqual(override["origin"], "user")
            self.assertEqual(override["previousState"], "needs_user_action")
            self.assertEqual(override["resultingState"], "completed")
            self.assertTrue(override["reason"])

            occurred = [entry["occurredAt"] for entry in history]
            self.assertEqual(occurred, sorted(occurred))  # append-only ordering preserved
        finally:
            temp.cleanup()

    def test_user_override_via_service_appends_history_entry_with_states(self):
        app, temp = self._app()
        try:
            cancelled = app.cancel("act-wait")
            self.assertEqual(cancelled["status"], "cancelled")
            history = app.action_detail("act-wait")["lifecycleHistory"]
            override_entries = [e for e in history if e["eventType"] == "user_override"]
            self.assertEqual(len(override_entries), 1)
            entry = override_entries[0]
            self.assertEqual(entry["origin"], "user")
            self.assertEqual(entry["resultingState"], "cancelled")
        finally:
            temp.cleanup()

    def test_evidence_count_matches_each_event_supporting_evidence(self):
        app, temp = self._app()
        try:
            view = app.action_detail("act-needs")
            created_entry = next(
                e for e in view["lifecycleHistory"] if e["eventType"] == "created"
            )
            self.assertEqual(created_entry["evidenceCount"], len(view["evidence"]))

            with SQLiteStore(app.db_path) as store:
                events = list(ActionRepository(store).list_action_events("act-needs"))
            self.assertEqual(len(events), len(view["lifecycleHistory"]))
            for entry, event in zip(view["lifecycleHistory"], events):
                self.assertEqual(entry["evidenceCount"], len(event.supporting_evidence))
        finally:
            temp.cleanup()


def _seed_module():
    """The sibling test module already exposes the domain classes it seeds with."""
    import test_personal_action_api

    return test_personal_action_api


if __name__ == "__main__":
    unittest.main()
