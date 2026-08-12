from datetime import date, datetime, timezone
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

import run_mvp as run_mvp_module
from connectors.hydration import ConversationHydrationResult
from models.action import (
    Action,
    ActionLifecycleState,
    HydrationCompletenessInput,
)
from models.classification import ClassificationResult
from models.normalized_email import MessageDirection, NormalizedEmail
from personal_agent.action_service import PersonalActionResultStatus, PersonalActionService
from services.action_interpretation import ActionInterpretationService
from services.action_lifecycle import ActionLifecycleOutcome, ActionLifecycleOutcomeStatus, ActionLifecycleService
from services.email_agent_run import EmailAgentRunService
from storage.action_repository import ActionRepository
from storage.migrations.runner import CURRENT_SCHEMA_VERSION
from storage.sqlite_store import SQLiteStore


UTC = timezone.utc
NOW = datetime(2026, 8, 12, 12, tzinfo=UTC)


def message(message_id="m1", direction=MessageDirection.INBOUND, body="Please send availability."):
    return NormalizedEmail(
        id=message_id,
        account="acct",
        provider="fake",
        from_name="Recruiter" if direction is MessageDirection.INBOUND else "User",
        from_email="recruiter@example.test" if direction is MessageDirection.INBOUND else "user@example.test",
        to=["user@example.test"] if direction is MessageDirection.INBOUND else ["recruiter@example.test"],
        subject="Interview scheduling",
        received_at=NOW,
        body=body,
        has_attachments=False,
        direction=direction,
        provider_conversation_id="provider-conversation-1",
        rfc_message_id=f"<{message_id}@example.test>",
    )


def response(kind="new_action", **overrides):
    value = {
        "recommendation_id": "recommendation-1",
        "kind": kind,
        "target_action_id": None,
        "proposed_state": "needs_user_action" if kind != "no_confident_match" else None,
        "reason": "The supplied evidence supports this interpretation.",
        "reason_code": "test_evidence",
        "confidence": 0.95,
        "supporting_evidence_ids": ["m1"] if kind != "no_confident_match" else [],
        "explicit_user_obligation_present": kind == "new_action",
        "explicit_inbound_obligation_present": kind == "new_action",
        "substantive_user_response_present": False,
        "explicit_resolution_evidence_present": False,
        "explicit_cancellation_evidence_present": False,
        "action_goal": "Reach a confirmed interview time." if kind == "new_action" else None,
        "resolution_description": "The interview time is confirmed." if kind == "new_action" else None,
        "due_date_operation": None,
        "due_at": None,
        "due_at_precision": None,
    }
    value.update(overrides)
    return value


class FakeStructuredModel:
    model_id = "fake-action-model"

    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def generate_interpretation(self, request):
        self.requests.append(request)
        value = self.responses[min(len(self.requests) - 1, len(self.responses) - 1)]
        return value(request) if callable(value) else value


class Classifier:
    def classify_email(self, email):
        return ClassificationResult(
            "high", True, "Reply requested.", "test", "Reply.",
            True, "Scheduling can change.", "Reach a confirmed interview time.",
        )


class HydrationProvider:
    provider_name = "fake"

    def __init__(self, messages, complete=True, skipped=0):
        self.messages = messages
        self.complete = complete
        self.skipped = skipped

    def fetch_conversation(self, account, provider_conversation_id):
        return ConversationHydrationResult(
            list(self.messages), complete=self.complete, skipped_message_count=self.skipped
        )


class H4EndToEndTests(unittest.TestCase):
    def lifecycle(self, store, model, ids=None):
        ids = ids if ids is not None else iter(("action-e2e", "event-created", "event-next"))
        return ActionLifecycleService(
            store,
            ActionInterpretationService(model),
            clock=lambda: NOW,
            action_id_factory=lambda: next(ids),
            event_id_factory=lambda: next(ids),
        )

    def test_config_disabled_and_enabled_normal_entrypoint_wiring(self):
        with tempfile.TemporaryDirectory() as directory:
            disabled_db = Path(directory) / "disabled.sqlite3"
            with patch.object(run_mvp_module, "ACTION_LIFECYCLE_ENABLED", False), patch.object(
                run_mvp_module, "create_configured_action_lifecycle_service"
            ) as configured:
                summary = run_mvp_module.run_mvp(
                    "sample", disabled_db, "file", Path(directory) / "disabled.md"
                )
            configured.assert_not_called()
            self.assertFalse(summary["action_lifecycle_enabled"])
            self.assertEqual(summary["action_lifecycle_statuses"], [])

            class NoChangeLifecycle:
                def persist_hydration_outcome(self, outcome):
                    return False

                def process_conversation(self, conversation_id, context=None):
                    return ActionLifecycleOutcome(
                        conversation_id, ActionLifecycleOutcomeStatus.NO_CHANGE
                    )

            enabled_db = Path(directory) / "enabled.sqlite3"
            with patch.object(run_mvp_module, "ACTION_LIFECYCLE_ENABLED", True), patch.object(
                run_mvp_module,
                "create_configured_action_lifecycle_service",
                side_effect=lambda store: NoChangeLifecycle(),
            ) as configured:
                summary = run_mvp_module.run_mvp(
                    "sample", enabled_db, "file", Path(directory) / "enabled.md"
                )
            self.assertTrue(configured.called)
            self.assertTrue(summary["action_lifecycle_enabled"])
            self.assertIn("no_change", summary["action_lifecycle_statuses"])
            connection = sqlite3.connect(enabled_db)
            try:
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM action_state").fetchone()[0], 0)
            finally:
                connection.close()

    def test_configured_dependency_failure_is_observable_and_digest_survives(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "failure.sqlite3"
            with patch.object(run_mvp_module, "ACTION_LIFECYCLE_ENABLED", True), patch.object(
                run_mvp_module,
                "create_configured_action_lifecycle_service",
                side_effect=RuntimeError("model configuration unavailable"),
            ):
                summary = run_mvp_module.run_mvp(
                    "sample", path, "file", Path(directory) / "failure.md"
                )
            self.assertEqual(summary["digest_total"], 10)
            self.assertTrue(summary["action_lifecycle_enabled"])
            self.assertIn("interpretation_failed", summary["action_lifecycle_statuses"])
            connection = sqlite3.connect(path)
            try:
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM actions").fetchone()[0], 0)
            finally:
                connection.close()

    def test_new_action_restart_projection_deadline_and_user_override(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "durable.sqlite3"
            trigger = message()
            model = FakeStructuredModel([
                response(
                    due_date_operation="set",
                    due_at="2026-08-20",
                    due_at_precision="date",
                )
            ])
            ids = iter(("action-e2e", "event-created"))
            result = EmailAgentRunService(
                db_path=path,
                classifier=Classifier(),
                provider_name="fake-classifier",
                model_id="fake-classifier",
                loader=lambda: [trigger],
                hydration_providers={"fake": HydrationProvider([trigger])},
                action_lifecycle_factory=lambda store: self.lifecycle(store, model, ids),
            ).run("e2e-run")
            self.assertEqual(result.action_lifecycle_outcomes[-1].status, ActionLifecycleOutcomeStatus.CREATED)

            # Reconstruct every persistence/application service after the run.
            with SQLiteStore(path) as reopened:
                repository = ActionRepository(reopened)
                conversation_id = reopened.conversation_id_for_email(trigger)
                action = repository.get_action("action-e2e")
                events = repository.list_action_events("action-e2e")
                hydration = repository.get_hydration_status(conversation_id)
                self.assertEqual(action.conversation_id, conversation_id)
                self.assertEqual(action.lifecycle_state, ActionLifecycleState.NEEDS_USER_ACTION)
                self.assertEqual(action.goal, "Reach a confirmed interview time.")
                self.assertIs(type(action.due_at), date)
                self.assertEqual(len(events), 1)
                self.assertEqual(events[0].supporting_evidence[0].reference_id, "m1")
                self.assertTrue(hydration.completeness.complete)
                self.assertEqual(CURRENT_SCHEMA_VERSION, 5)
                self.assertIsNotNone(reopened.connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='action_state'"
                ).fetchone())
                self.assertEqual(reopened.connection.execute("SELECT COUNT(*) FROM action_state").fetchone()[0], 0)

            projection = PersonalActionService(path, clock=lambda: NOW)
            rendered = projection.render_active_actions()
            self.assertIn("action-e2e", rendered)
            self.assertIn("Due: 2026-08-20", rendered)
            self.assertNotIn("00:00", rendered)
            completed = projection.complete_action("action-e2e")
            self.assertEqual(completed.status, PersonalActionResultStatus.COMPLETED)
            self.assertNotIn("action-e2e", projection.render_active_actions())
            with SQLiteStore(path) as reopened:
                events = ActionRepository(reopened).list_action_events("action-e2e")
                self.assertEqual(len(events), 2)
                self.assertIn("user", {event.origin.value for event in events})

    def test_waiting_defer_completion_no_match_replay_and_distinct_action(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "transitions.sqlite3"
            inbound = message()
            outbound = message("m2", MessageDirection.OUTBOUND, "Tuesday afternoon works.")
            with SQLiteStore(path) as store:
                store.upsert_email(inbound)
                store.upsert_email(outbound)
                conversation_id = store.conversation_id_for_email(inbound)
                repository = ActionRepository(store)
                existing = Action(
                    "action-existing", conversation_id,
                    ActionLifecycleState.NEEDS_USER_ACTION,
                    "Send interview availability.",
                    created_at=NOW, updated_at=NOW,
                )
                repository.create_action(existing)

                waiting_response = response(
                    "existing_action",
                    recommendation_id="waiting-1",
                    target_action_id=existing.action_id,
                    proposed_state="waiting_for_other_party",
                    supporting_evidence_ids=["m2"],
                    explicit_user_obligation_present=False,
                    explicit_inbound_obligation_present=False,
                    substantive_user_response_present=True,
                    action_goal=None,
                    resolution_description=None,
                )
                repository.upsert_hydration_status(
                    conversation_id, HydrationCompletenessInput(False, False, 1, NOW)
                )
                deferred = self.lifecycle(store, FakeStructuredModel([waiting_response])).process_conversation(conversation_id)
                self.assertEqual(deferred.status, ActionLifecycleOutcomeStatus.DEFERRED)
                self.assertEqual(repository.list_action_events(existing.action_id), [])
                self.assertIn("needs_user_action", PersonalActionService(path).render_active_actions())

                repository.upsert_hydration_status(
                    conversation_id, HydrationCompletenessInput(True, True, 0, NOW)
                )
                ids = iter(("event-waiting", "event-completed", "action-second", "event-second"))
                waiting = self.lifecycle(store, FakeStructuredModel([waiting_response]), ids).process_conversation(conversation_id)
                self.assertEqual(waiting.status, ActionLifecycleOutcomeStatus.UPDATED)
                self.assertIn("waiting_for_other_party", PersonalActionService(path).render_active_actions())

                completion_response = dict(
                    waiting_response,
                    recommendation_id="completion-1",
                    proposed_state="completed",
                    supporting_evidence_ids=["m1"],
                    substantive_user_response_present=False,
                    explicit_resolution_evidence_present=True,
                )
                completed = self.lifecycle(store, FakeStructuredModel([completion_response]), ids).process_conversation(conversation_id)
                self.assertEqual(completed.status, ActionLifecycleOutcomeStatus.UPDATED)
                self.assertNotIn("action-existing", PersonalActionService(path).render_active_actions())

                for action_id in ("action-ambiguous-a", "action-ambiguous-b"):
                    repository.create_action(Action(
                        action_id, conversation_id,
                        ActionLifecycleState.NEEDS_USER_ACTION,
                        f"Ambiguous candidate {action_id}.",
                        created_at=NOW, updated_at=NOW,
                    ))
                no_match_response = response("no_confident_match")
                no_match = self.lifecycle(store, FakeStructuredModel([no_match_response]), ids).process_conversation(conversation_id)
                self.assertEqual(no_match.status, ActionLifecycleOutcomeStatus.NO_MATCH)
                self.assertEqual(repository.list_action_events("action-ambiguous-a"), [])
                self.assertEqual(repository.list_action_events("action-ambiguous-b"), [])

                distinct = message("m3", body="Please also submit the form.")
                store.upsert_email(distinct)
                new_response = response(
                    recommendation_id="new-distinct",
                    supporting_evidence_ids=["m3"],
                    action_goal="Submit the requested form.",
                    resolution_description="The form is accepted.",
                )
                service = self.lifecycle(store, FakeStructuredModel([new_response]), ids)
                first = service.process_conversation(conversation_id)
                replay = service.process_conversation(conversation_id)
                self.assertEqual(first.status, ActionLifecycleOutcomeStatus.CREATED)
                self.assertEqual(replay.status, ActionLifecycleOutcomeStatus.NO_CHANGE)
                self.assertEqual(len(repository.list_actions_for_conversation(conversation_id)), 4)
                self.assertEqual(len(repository.list_action_events("action-second")), 1)

    def test_exact_datetime_and_model_free_cancellation_survive_full_path(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "datetime.sqlite3"
            with SQLiteStore(path) as store:
                store.upsert_email(message())
                conversation_id = store.conversation_id_for_email(message())
                exact = "2026-08-20T09:30:00+08:00"
                model = FakeStructuredModel([response(
                    due_date_operation="set",
                    due_at=exact,
                    due_at_precision="datetime",
                )])
                ids = iter(("action-datetime", "event-datetime"))
                outcome = self.lifecycle(store, model, ids).process_conversation(conversation_id)
                self.assertEqual(outcome.status, ActionLifecycleOutcomeStatus.CREATED)
                persisted = ActionRepository(store).get_action("action-datetime")
                self.assertIsInstance(persisted.due_at, datetime)
                self.assertEqual(persisted.due_at, datetime(2026, 8, 20, 1, 30, tzinfo=UTC))
            projection = PersonalActionService(path, clock=lambda: NOW)
            self.assertIn("2026-08-20T01:30:00+00:00", projection.render_active_actions())
            cancelled = projection.cancel_action("action-datetime")
            self.assertEqual(cancelled.status, PersonalActionResultStatus.CANCELLED)
            with SQLiteStore(path) as store:
                events = ActionRepository(store).list_action_events("action-datetime")
                self.assertIn("user", {event.origin.value for event in events})

    def test_interpreter_none_refuses_automatic_processing_without_mutation(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "no-interpreter.sqlite3"
            with SQLiteStore(path) as store:
                store.upsert_email(message())
                conversation_id = store.conversation_id_for_email(message())
                outcome = ActionLifecycleService(store, None).process_conversation(conversation_id)
                self.assertEqual(outcome.status, ActionLifecycleOutcomeStatus.INTERPRETATION_FAILED)
                repository = ActionRepository(store)
                self.assertEqual(repository.list_actions_for_conversation(conversation_id), [])
                self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM action_events").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
