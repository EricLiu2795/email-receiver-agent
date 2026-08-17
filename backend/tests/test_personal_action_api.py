"""Deterministic tests for the thin Personal Action API + ActionView mapper.

Covers: Action -> ActionView serialization, list/detail reads, complete/cancel
through the application boundary (append-only USER-origin events), missing-action
handling, and no-private-leakage guarantees.  No network, no models.
"""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import tempfile
import unittest


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))


from api.action_view import ActionViewMapper  # noqa: E402
from api.personal_action_api import PersonalActionApiApp  # noqa: E402
from models.action import (  # noqa: E402
    Action, ActionEvent, ActionEventType, ActionLifecycleState, ActionOrigin,
    ActionProvenance, EvidenceReference, EvidenceReferenceKind,
)
from models.normalized_email import MessageDirection, NormalizedEmail  # noqa: E402
from storage.action_repository import ActionRepository  # noqa: E402
from storage.sqlite_store import SQLiteStore  # noqa: E402


def _now():
    return datetime.now(timezone.utc)


def _seed(db_path: Path) -> None:
    """Create a bounded synthetic store (conversations, emails, actions)."""
    with SQLiteStore(db_path) as store:
        store.connection.execute(
            "INSERT INTO conversations(conversation_id, created_at, updated_at) VALUES (?, ?, ?)",
            ("conv-1", _now().isoformat(), _now().isoformat()),
        )
        store.connection.execute(
            "INSERT INTO conversations(conversation_id, created_at, updated_at) VALUES (?, ?, ?)",
            ("conv-2", _now().isoformat(), _now().isoformat()),
        )
        email = NormalizedEmail(
            id="ev-1", account="demo", provider="github", from_name="GitHub",
            from_email="noreply@example.test", to=["user@example.test"], subject="Codespace cleanup",
            received_at=_now(), body="Your cloud codespace is scheduled for deletion. " + ("x" * 500),
            has_attachments=False, direction=MessageDirection.INBOUND,
        )
        store.upsert_email(email)
        store.connection.commit()

        def make(action_id, conv, state, goal, due=None, days_ago=0, evidence=("ev-1",)):
            created = _now() - timedelta(days=days_ago)
            action = Action(
                action_id, conv, state, goal, "Resolution for " + goal, due, created, created,
                tuple(EvidenceReference(item, EvidenceReferenceKind.MESSAGE, conv) for item in evidence),
            )
            event = ActionEvent(
                event_id=action_id + "-created", action_id=action_id, conversation_id=conv,
                event_type=ActionEventType.CREATED, occurred_at=created,
                origin=ActionOrigin.SYSTEM_OR_MIGRATION,
                provenance=ActionProvenance("seed"), resulting_state=state,
                supporting_evidence=action.supporting_evidence,
            )
            ActionRepository(store).create_action_with_event(action, event)

        make("act-needs", "conv-1", ActionLifecycleState.NEEDS_USER_ACTION,
             "Preserve uncommitted cloud work", due=_now() + timedelta(days=2))
        make("act-wait", "conv-2", ActionLifecycleState.WAITING_FOR_OTHER_PARTY,
             "Restore control of a first-floor light", days_ago=3)
        make("act-done", "conv-1", ActionLifecycleState.COMPLETED,
             "Complete a ceiling repair", days_ago=5)


class ActionViewMapperTests(unittest.TestCase):
    def test_maps_core_fields_and_derives_waiting_since_and_recommended(self):
        with tempfile.TemporaryDirectory() as root:
            db = Path(root) / "demo.sqlite3"
            _seed(db)
            app = PersonalActionApiApp(db)
            views = app.list_actions()["actions"]
            by_id = {view["id"]: view for view in views}
            self.assertEqual(set(by_id), {"act-needs", "act-wait"})

            needs = by_id["act-needs"]
            self.assertEqual(needs["status"], "needs_user_action")
            self.assertTrue(needs["deadline"])
            self.assertIsNone(needs["waitingSince"])
            self.assertTrue(needs["recommended"])  # near-deadline projection
            self.assertTrue(needs["rationale"])

            waiting = by_id["act-wait"]
            self.assertEqual(waiting["status"], "waiting_for_other_party")
            self.assertTrue(waiting["waitingSince"])  # derived from created event
            self.assertFalse(waiting["recommended"])

    def test_evidence_view_is_compact_and_never_exposes_full_body(self):
        with tempfile.TemporaryDirectory() as root:
            db = Path(root) / "demo.sqlite3"
            _seed(db)
            view = PersonalActionApiApp(db).action_detail("act-needs")
            self.assertIsNotNone(view)
            self.assertEqual(len(view["evidence"]), 1)
            evidence = view["evidence"][0]
            self.assertEqual(evidence["party"], "GitHub")
            self.assertEqual(evidence["subject"], "Codespace cleanup")
            self.assertEqual(evidence["direction"], "inbound")
            self.assertLessEqual(len(evidence["excerpt"]), 300)
            self.assertNotIn("x" * 500, evidence["excerpt"])  # full body never leaked
            self.assertNotIn("body", view)


class PersonalActionApiAppTests(unittest.TestCase):
    def _app(self):
        temp = tempfile.TemporaryDirectory()
        db = Path(temp.name) / "demo.sqlite3"
        _seed(db)
        return PersonalActionApiApp(db), temp

    def test_list_active_only_by_default_and_all_with_include_completed(self):
        app, temp = self._app()
        try:
            active = app.list_actions()["actions"]
            self.assertEqual({a["id"] for a in active}, {"act-needs", "act-wait"})
            all_actions = app.list_actions(include_completed=True)["actions"]
            self.assertEqual({a["id"] for a in all_actions}, {"act-needs", "act-wait", "act-done"})
        finally:
            temp.cleanup()

    def test_detail_present_and_missing(self):
        app, temp = self._app()
        try:
            self.assertIsNotNone(app.action_detail("act-needs"))
            self.assertIsNone(app.action_detail("missing-action"))
        finally:
            temp.cleanup()

    def test_complete_and_cancel_persist_and_create_user_origin_event(self):
        app, temp = self._app()
        try:
            result = app.complete("act-needs")
            self.assertTrue(result["ok"])
            self.assertEqual(result["status"], "completed")
            self.assertEqual(app.action_detail("act-needs")["status"], "completed")
            with SQLiteStore(app.db_path) as store:
                events = ActionRepository(store).list_action_events("act-needs")
            override_events = [
                event for event in events
                if event.event_type is ActionEventType.USER_OVERRIDE
                and event.origin is ActionOrigin.USER
            ]
            self.assertEqual(len(override_events), 1)

            cancelled = app.cancel("act-wait")
            self.assertTrue(cancelled["ok"])
            self.assertEqual(cancelled["status"], "cancelled")
            self.assertEqual(app.action_detail("act-wait")["status"], "cancelled")
        finally:
            temp.cleanup()

    def test_missing_action_mutation_is_not_found(self):
        app, temp = self._app()
        try:
            result = app.complete("no-such-action")
            self.assertFalse(result["ok"])
            self.assertEqual(result["status"], "not_found")
        finally:
            temp.cleanup()


if __name__ == "__main__":
    unittest.main()
