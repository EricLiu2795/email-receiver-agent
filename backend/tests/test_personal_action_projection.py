from datetime import date, datetime, timezone
from pathlib import Path
import sys
import tempfile
import unittest

APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from models.action import Action, ActionLifecycleState, ActionOrigin, ActionProvenance
from models.classification import ClassificationResult
from models.normalized_email import NormalizedEmail
from personal_agent.action_service import (
    PersonalActionResultStatus,
    PersonalActionService,
)
from personal_agent.chat_agent import MockChatAgent
from personal_agent.models import IncomingMessage
from personal_agent.router import MessageRouter
from personal_agent.service import EmailAgentService
from personal_agent.storage import PersonalChatStore
from storage.action_repository import ActionRepository
from storage.sqlite_store import SQLiteStore


UTC = timezone.utc
NOW = datetime(2026, 8, 12, 12, tzinfo=UTC)


def email(message_id="m1"):
    return NormalizedEmail(
        id=message_id,
        account="acct",
        provider="fake",
        from_name="Recruiter",
        from_email="recruiter@example.test",
        to=["user@example.test"],
        subject="Interview",
        received_at=NOW,
        body="Please reply.",
        has_attachments=False,
        provider_conversation_id="provider-thread",
    )


class PersonalActionProjectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "actions.sqlite3"
        self.store = SQLiteStore(self.db_path).initialize()
        self.store.upsert_email(email())
        self.conversation_id = self.store.conversation_id_for_email(email())
        self.repository = ActionRepository(self.store)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def action(self, action_id, state=ActionLifecycleState.NEEDS_USER_ACTION, due_at=None):
        action = Action(
            action_id=action_id,
            conversation_id=self.conversation_id,
            lifecycle_state=state,
            goal=f"Goal {action_id}",
            resolution_description="A clear resolution.",
            due_at=due_at,
            created_at=NOW,
            updated_at=NOW,
        )
        self.repository.create_action(action)
        return action

    def router(self):
        chat_store = PersonalChatStore(self.db_path).initialize()
        return MessageRouter(
            "owner",
            EmailAgentService(self.db_path),
            MockChatAgent(),
            chat_store,
        ), chat_store

    def send(self, router, text):
        return router.route(
            IncomingMessage("msg-" + text.replace(" ", "-"), "owner", "owner", text, NOW, "fake")
        )

    def test_action_projection_uses_persisted_h4_actions_and_keeps_multiple_distinct(self):
        self.action("action-needs", due_at=date(2026, 8, 15))
        self.action("action-waiting", ActionLifecycleState.WAITING_FOR_OTHER_PARTY)
        self.action("action-done", ActionLifecycleState.COMPLETED)
        router, chat_store = self.router()
        try:
            text = self.send(router, "/action").text
        finally:
            chat_store.close()
        self.assertIn("Actions: 2", text)
        self.assertIn("action-needs", text)
        self.assertIn("action-waiting", text)
        self.assertNotIn("action-done", text)
        self.assertIn("Due: 2026-08-15", text)
        self.assertNotIn("00:00", text)

    def test_requires_action_and_legacy_action_state_are_not_projection_sources(self):
        classification = ClassificationResult(
            priority="high", requires_action=True, reason="request", matched_rule="test",
            suggested_action="reply", should_track_conversation=False,
        )
        self.store.upsert_classification(email(), classification, "test", "test-model")
        self.assertTrue(self.store.connection.execute("SELECT 1 FROM action_state").fetchone())
        service = PersonalActionService(self.db_path)
        result = service.list_active_actions()
        self.assertEqual(result.status, PersonalActionResultStatus.LIST_SUCCESS)
        self.assertEqual(result.actions, ())

    def test_datetime_deadline_is_rendered_with_truthful_precision(self):
        self.action("action-datetime", due_at=datetime(2026, 8, 15, 16, 30, tzinfo=UTC))
        text = PersonalActionService(self.db_path).render_active_actions()
        self.assertIn("Due: 2026-08-15T16:30:00+00:00", text)

    def test_active_h4_action_survives_false_message_action_signal(self):
        self.action("action-still-active")
        classification = ClassificationResult(
            priority="medium", requires_action=False, reason="informational", matched_rule="test",
            suggested_action=None, should_track_conversation=False,
        )
        self.store.upsert_classification(email(), classification, "test", "test-model")
        result = PersonalActionService(self.db_path).list_active_actions()
        self.assertEqual([item.action_id for item in result.actions], ["action-still-active"])

    def test_complete_uses_model_free_lifecycle_override_and_records_user_event(self):
        action = self.action("action-complete")
        service = PersonalActionService(self.db_path, clock=lambda: NOW)
        result = service.complete_action(action.action_id)
        self.assertEqual(result.status, PersonalActionResultStatus.COMPLETED)
        updated = self.repository.get_action(action.action_id)
        self.assertEqual(updated.lifecycle_state, ActionLifecycleState.COMPLETED)
        events = self.repository.list_action_events(action.action_id)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].origin, ActionOrigin.USER)

    def test_cancel_does_not_blacklist_conversation_and_unknown_id_is_safe(self):
        action = self.action("action-cancel")
        service = PersonalActionService(self.db_path, clock=lambda: NOW)
        result = service.cancel_action(action.action_id)
        self.assertEqual(result.status, PersonalActionResultStatus.CANCELLED)
        self.action("action-later")
        self.assertEqual(len(service.list_active_actions().actions), 1)
        missing = service.complete_action("missing-action")
        self.assertEqual(missing.status, PersonalActionResultStatus.NOT_FOUND)

    def test_terminal_action_command_preserves_policy_rejection(self):
        action = self.action("action-terminal", ActionLifecycleState.COMPLETED)
        service = PersonalActionService(self.db_path, clock=lambda: NOW)
        result = service.cancel_action(action.action_id)
        self.assertEqual(result.status, PersonalActionResultStatus.REJECTED)
        self.assertEqual(self.repository.list_action_events(action.action_id), [])

    def test_router_commands_are_explicit_and_model_free(self):
        action = self.action("action-router")
        router, chat_store = self.router()
        try:
            response = self.send(router, f"/action complete {action.action_id}")
            self.assertIn("completed", response.text)
            usage = self.send(router, "/action complete")
            self.assertIn("Usage:", usage.text)
        finally:
            chat_store.close()


if __name__ == "__main__":
    unittest.main()
