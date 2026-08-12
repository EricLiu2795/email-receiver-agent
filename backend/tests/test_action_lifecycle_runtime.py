from dataclasses import replace
from datetime import date, datetime, timezone
from pathlib import Path
import sys
import tempfile
import unittest


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from connectors.hydration import ConversationHydrationResult
from models.action import (
    Action,
    ActionLifecycleState,
    ActionOrigin,
    ActionProvenance,
    DueDateOperation,
    DueDateUpdate,
    EvidenceReference,
    EvidenceReferenceKind,
    HydrationCompletenessInput,
    TransitionRecommendation,
    TransitionRecommendationKind,
    UserOverride,
    UserOverrideType,
)
from models.classification import ClassificationResult
from models.normalized_email import MessageDirection, NormalizedEmail
from services.action_interpretation import ActionInterpretationResult
from services.action_lifecycle import (
    ActionLifecycleOutcomeStatus,
    ActionLifecycleService,
    REPLAY_KEY_METADATA,
    create_configured_action_lifecycle_service,
)
from services.action_transition_policy import ActionEvidenceFacts
from services.conversation_hydration import HydrationOutcome
from services.email_agent_run import EmailAgentRunService
from storage.action_repository import ActionRepository
from storage.sqlite_store import SQLiteStore


UTC = timezone.utc
NOW = datetime(2026, 4, 1, 12, tzinfo=UTC)


def message(message_id="m1", direction=MessageDirection.INBOUND, body="Please reply."):
    return NormalizedEmail(
        id=message_id,
        account="acct",
        provider="fake",
        from_name="Recruiter" if direction is MessageDirection.INBOUND else "User",
        from_email="recruiter@example.test" if direction is MessageDirection.INBOUND else "user@example.test",
        to=["user@example.test"] if direction is MessageDirection.INBOUND else ["recruiter@example.test"],
        subject="Interview",
        received_at=NOW,
        body=body,
        has_attachments=False,
        direction=direction,
        provider_conversation_id="provider-conversation-1",
        rfc_message_id=f"<{message_id}@example.test>",
    )


def recommendation(
    conversation_id,
    *,
    kind=TransitionRecommendationKind.NEW_ACTION,
    target=None,
    state=ActionLifecycleState.NEEDS_USER_ACTION,
    evidence_id="m1",
    due=None,
    facts=None,
    goal="Reach a confirmed interview time.",
):
    evidence = (
        EvidenceReference(evidence_id, EvidenceReferenceKind.MESSAGE, conversation_id),
    )
    return ActionInterpretationResult(
        recommendation=TransitionRecommendation(
            recommendation_id="recommendation-1",
            kind=kind,
            target_action_id=target,
            proposed_state=state,
            provenance=ActionProvenance("Evidence supports this recommendation.", "test"),
            supporting_evidence=evidence,
            due_date_update=due,
            confidence=0.9,
        ),
        evidence=facts or ActionEvidenceFacts(
            explicit_user_obligation_present=True,
            explicit_inbound_obligation_present=True,
        ),
        action_goal=goal,
        resolution_description="Interview time is confirmed.",
    )


class FakeInterpreter:
    def __init__(self, results):
        self.results = list(results)
        self.packs = []

    def interpret(self, pack):
        self.packs.append(pack)
        result = self.results[min(len(self.packs) - 1, len(self.results) - 1)]
        return result(pack) if callable(result) else result


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.generated_id = 0

    def database(self):
        temporary = tempfile.TemporaryDirectory()
        store = SQLiteStore(Path(temporary.name) / "runtime.sqlite3").initialize()
        return temporary, store

    def setup_conversation(self, store, messages=(message(),)):
        for item in messages:
            store.upsert_email(item)
        return store.conversation_id_for_email(messages[0])

    def service(self, store, interpreter, **kwargs):
        def next_id():
            self.generated_id += 1
            return f"generated-{self.generated_id}"

        return ActionLifecycleService(
            store,
            interpreter,
            clock=lambda: NOW,
            action_id_factory=next_id,
            event_id_factory=next_id,
            **kwargs,
        )

    def create_existing(self, repository, conversation_id, state=ActionLifecycleState.NEEDS_USER_ACTION, action_id="action-existing"):
        action = Action(
            action_id=action_id,
            conversation_id=conversation_id,
            lifecycle_state=state,
            goal="Reach a confirmed interview time.",
            resolution_description="Interview time is confirmed.",
            created_at=NOW,
            updated_at=NOW,
        )
        repository.create_action(action)
        return action

    def test_new_action_is_atomic_and_replay_safe(self):
        temporary, store = self.database()
        try:
            conversation_id = self.setup_conversation(store)
            result = recommendation(conversation_id)
            interpreter = FakeInterpreter([result])
            service = self.service(store, interpreter)

            first = service.process_conversation(conversation_id, {"m1": True})
            second = service.process_conversation(conversation_id, {"m1": True})
            repository = ActionRepository(store)
            actions = repository.list_actions_for_conversation(conversation_id)
            events = repository.list_action_events(actions[0].action_id)

            self.assertEqual(first.status, ActionLifecycleOutcomeStatus.CREATED)
            self.assertEqual(second.status, ActionLifecycleOutcomeStatus.NO_CHANGE)
            self.assertEqual((len(actions), len(events)), (1, 1))
            self.assertEqual(actions[0].goal, "Reach a confirmed interview time.")
            self.assertEqual(events[0].origin, ActionOrigin.MODEL_PLUS_APPLICATION_POLICY)
            self.assertEqual(events[0].supporting_evidence[0].reference_id, "m1")
            self.assertIn(REPLAY_KEY_METADATA, events[0].provenance.metadata)
            self.assertEqual(
                events[0].provenance.metadata["recommendation_id"],
                "recommendation-1",
            )
        finally:
            store.close()
            temporary.cleanup()

    def test_existing_waiting_and_inbound_reactivation_follow_policy(self):
        temporary, store = self.database()
        try:
            outbound = message("m2", MessageDirection.OUTBOUND, "Tuesday afternoon works.")
            conversation_id = self.setup_conversation(store, (message(), outbound))
            repository = ActionRepository(store)
            existing = self.create_existing(repository, conversation_id)
            complete = HydrationCompletenessInput(True, True, 0, NOW)
            repository.upsert_hydration_status(conversation_id, complete)
            waiting = recommendation(
                conversation_id,
                kind=TransitionRecommendationKind.EXISTING_ACTION,
                target=existing.action_id,
                state=ActionLifecycleState.WAITING_FOR_OTHER_PARTY,
                evidence_id="m2",
                facts=ActionEvidenceFacts(substantive_user_response_present=True),
            )
            service = self.service(store, FakeInterpreter([waiting]))
            outcome = service.process_conversation(conversation_id)
            self.assertEqual(
                outcome.status,
                ActionLifecycleOutcomeStatus.UPDATED,
                outcome.error_category,
            )
            self.assertEqual(
                repository.get_action(existing.action_id).lifecycle_state,
                ActionLifecycleState.WAITING_FOR_OTHER_PARTY,
            )

            inbound = recommendation(
                conversation_id,
                kind=TransitionRecommendationKind.EXISTING_ACTION,
                target=existing.action_id,
                state=ActionLifecycleState.NEEDS_USER_ACTION,
                facts=ActionEvidenceFacts(explicit_inbound_obligation_present=True),
            )
            outcome = self.service(store, FakeInterpreter([inbound])).process_conversation(conversation_id)
            self.assertEqual(outcome.status, ActionLifecycleOutcomeStatus.UPDATED)
            self.assertEqual(len(repository.list_action_events(existing.action_id)), 2)
        finally:
            store.close()
            temporary.cleanup()

    def test_incomplete_waiting_and_unsafe_completion_defer_without_event(self):
        temporary, store = self.database()
        try:
            conversation_id = self.setup_conversation(store)
            repository = ActionRepository(store)
            existing = self.create_existing(repository, conversation_id)
            repository.upsert_hydration_status(
                conversation_id, HydrationCompletenessInput(False, False, 1, NOW)
            )
            waiting = recommendation(
                conversation_id,
                kind=TransitionRecommendationKind.EXISTING_ACTION,
                target=existing.action_id,
                state=ActionLifecycleState.WAITING_FOR_OTHER_PARTY,
                facts=ActionEvidenceFacts(substantive_user_response_present=True),
            )
            completion = recommendation(
                conversation_id,
                kind=TransitionRecommendationKind.EXISTING_ACTION,
                target=existing.action_id,
                state=ActionLifecycleState.COMPLETED,
                facts=ActionEvidenceFacts(explicit_resolution_evidence_present=True),
            )
            for result in (waiting, completion):
                outcome = self.service(store, FakeInterpreter([result])).process_conversation(conversation_id)
                self.assertEqual(outcome.status, ActionLifecycleOutcomeStatus.DEFERRED)
            self.assertEqual(repository.get_action(existing.action_id), existing)
            self.assertEqual(repository.list_action_events(existing.action_id), [])
        finally:
            store.close()
            temporary.cleanup()

    def test_complete_explicit_resolution_updates_and_preserves_goal(self):
        temporary, store = self.database()
        try:
            conversation_id = self.setup_conversation(store)
            repository = ActionRepository(store)
            existing = self.create_existing(repository, conversation_id)
            repository.upsert_hydration_status(
                conversation_id, HydrationCompletenessInput(True, True, 0, NOW)
            )
            completion = recommendation(
                conversation_id,
                kind=TransitionRecommendationKind.EXISTING_ACTION,
                target=existing.action_id,
                state=ActionLifecycleState.COMPLETED,
                facts=ActionEvidenceFacts(explicit_resolution_evidence_present=True),
                goal="Model-proposed replacement that must be ignored.",
            )
            outcome = self.service(store, FakeInterpreter([completion])).process_conversation(conversation_id)
            updated = repository.get_action(existing.action_id)
            self.assertEqual(outcome.status, ActionLifecycleOutcomeStatus.UPDATED)
            self.assertEqual(updated.lifecycle_state, ActionLifecycleState.COMPLETED)
            self.assertEqual(updated.goal, existing.goal)
            self.assertEqual(len(repository.list_action_events(existing.action_id)), 1)
        finally:
            store.close()
            temporary.cleanup()

    def test_no_match_safe_failure_and_reject_never_create_events(self):
        temporary, store = self.database()
        try:
            conversation_id = self.setup_conversation(store)
            no_match = ActionInterpretationResult(
                TransitionRecommendation(
                    "none", TransitionRecommendationKind.NO_CONFIDENT_MATCH,
                    ActionProvenance("Ambiguous evidence."),
                ),
                ActionEvidenceFacts(),
            )
            failure = replace(no_match, safe_failure=True, error_category="model_failure")
            rejected = recommendation(
                conversation_id,
                state=ActionLifecycleState.COMPLETED,
                facts=ActionEvidenceFacts(explicit_resolution_evidence_present=True),
            )
            expected = (
                (no_match, ActionLifecycleOutcomeStatus.NO_MATCH),
                (failure, ActionLifecycleOutcomeStatus.INTERPRETATION_FAILED),
                (rejected, ActionLifecycleOutcomeStatus.REJECTED),
            )
            for result, status in expected:
                outcome = self.service(store, FakeInterpreter([result])).process_conversation(conversation_id)
                self.assertEqual(outcome.status, status)
            self.assertEqual(ActionRepository(store).list_actions_for_conversation(conversation_id), [])
        finally:
            store.close()
            temporary.cleanup()

    def test_user_override_is_model_free_and_preserves_date_precision(self):
        temporary, store = self.database()
        try:
            conversation_id = self.setup_conversation(store)
            repository = ActionRepository(store)
            existing = self.create_existing(repository, conversation_id)

            class NeverInterpreter:
                def interpret(self, pack):
                    raise AssertionError("User override must not invoke interpretation.")

            service = self.service(store, NeverInterpreter())
            override = UserOverride(
                UserOverrideType.OVERRIDE_DUE_DATE,
                NOW,
                action_id=existing.action_id,
                due_date_update=DueDateUpdate(DueDateOperation.SET, date(2026, 4, 10)),
                reason=ActionProvenance("User supplied a date."),
            )
            outcome = service.apply_user_override(override)
            self.assertEqual(outcome.status, ActionLifecycleOutcomeStatus.UPDATED)
            self.assertIs(type(repository.get_action(existing.action_id).due_at), date)

            completed = UserOverride(
                UserOverrideType.MARK_COMPLETED,
                NOW,
                action_id=existing.action_id,
                resulting_state=ActionLifecycleState.COMPLETED,
            )
            outcome = service.apply_user_override(completed)
            self.assertEqual(outcome.status, ActionLifecycleOutcomeStatus.UPDATED)
            event = repository.list_action_events(existing.action_id)[-1]
            self.assertEqual((event.origin, event.event_type.value), (ActionOrigin.USER, "user_override"))

            cancellable = self.create_existing(
                repository, conversation_id, action_id="action-cancellable"
            )
            cancelled = UserOverride(
                UserOverrideType.CANCEL_ACTION,
                NOW,
                action_id=cancellable.action_id,
                resulting_state=ActionLifecycleState.CANCELLED,
            )
            outcome = service.apply_user_override(cancelled)
            self.assertEqual(outcome.status, ActionLifecycleOutcomeStatus.UPDATED)
            self.assertEqual(
                repository.get_action(cancellable.action_id).lifecycle_state,
                ActionLifecycleState.CANCELLED,
            )

            deadline_action = self.create_existing(
                repository, conversation_id, action_id="action-deadline"
            )
            exact_due = datetime(2026, 4, 11, 9, 30, tzinfo=timezone.utc)
            exact_override = UserOverride(
                UserOverrideType.OVERRIDE_DUE_DATE,
                NOW,
                action_id=deadline_action.action_id,
                due_date_update=DueDateUpdate(DueDateOperation.SET, exact_due),
            )
            service.apply_user_override(exact_override)
            self.assertEqual(repository.get_action(deadline_action.action_id).due_at, exact_due)
            clear_override = UserOverride(
                UserOverrideType.OVERRIDE_DUE_DATE,
                NOW,
                action_id=deadline_action.action_id,
                due_date_update=DueDateUpdate(DueDateOperation.CLEAR),
            )
            service.apply_user_override(clear_override)
            self.assertIsNone(repository.get_action(deadline_action.action_id).due_at)
        finally:
            store.close()
            temporary.cleanup()

    def test_multiple_actions_are_all_supplied_and_distinct_evidence_can_create_another(self):
        temporary, store = self.database()
        try:
            second_message = message("m2", body="Please also submit the document.")
            conversation_id = self.setup_conversation(store, (message(), second_message))
            repository = ActionRepository(store)
            self.create_existing(repository, conversation_id, action_id="action-one")
            self.create_existing(repository, conversation_id, action_id="action-two")
            interpreter = FakeInterpreter([recommendation(conversation_id, evidence_id="m2")])
            outcome = self.service(store, interpreter).process_conversation(conversation_id)
            self.assertEqual(outcome.status, ActionLifecycleOutcomeStatus.CREATED)
            self.assertEqual(len(interpreter.packs[0].active_actions), 2)
            self.assertEqual(len(repository.list_actions_for_conversation(conversation_id)), 3)
        finally:
            store.close()
            temporary.cleanup()

    def test_persistence_failure_is_structured_and_atomic(self):
        temporary, store = self.database()
        try:
            conversation_id = self.setup_conversation(store)
            real = ActionRepository(store)

            class FailingRepository:
                def __getattr__(self, name):
                    return getattr(real, name)

                def create_action_with_event(self, action, event):
                    raise RuntimeError("simulated atomic failure")

            service = self.service(
                store,
                FakeInterpreter([recommendation(conversation_id)]),
                repository=FailingRepository(),
            )
            outcome = service.process_conversation(conversation_id)
            self.assertEqual(outcome.status, ActionLifecycleOutcomeStatus.PERSISTENCE_FAILED)
            self.assertEqual(real.list_actions_for_conversation(conversation_id), [])
            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM action_events").fetchone()[0], 0)
        finally:
            store.close()
            temporary.cleanup()

    def test_email_run_persists_hydration_runs_lifecycle_and_skips_legacy_state(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "agent.sqlite3"
            trigger = message()

            class Classifier:
                def classify_email(self, email):
                    return ClassificationResult(
                        "high", True, "Reply requested.", "test", "Reply.",
                        True, "Scheduling continues.", "Confirm interview.",
                    )

            class Provider:
                provider_name = "fake"

                def fetch_conversation(self, account, provider_conversation_id):
                    return ConversationHydrationResult([trigger], complete=False, skipped_message_count=2)

            created_services = []

            def factory(store):
                conversation_id = store.conversation_id_for_email(trigger)
                interpreter = FakeInterpreter([recommendation(conversation_id)])
                service = self.service(store, interpreter)
                created_services.append(service)
                return service

            result = EmailAgentRunService(
                db_path=path,
                classifier=Classifier(),
                provider_name="fake-model",
                model_id="model",
                loader=lambda: [trigger],
                hydration_providers={"fake": Provider()},
                action_lifecycle_factory=factory,
            ).run("lifecycle-run")

            self.assertEqual(result.digest.total_count, 1)
            self.assertIn(
                ActionLifecycleOutcomeStatus.CREATED,
                {item.status for item in result.action_lifecycle_outcomes},
            )
            with SQLiteStore(path) as store:
                repository = ActionRepository(store)
                conversation_id = store.conversation_id_for_email(trigger)
                hydration = repository.get_hydration_status(conversation_id)
                self.assertFalse(hydration.completeness.complete)
                self.assertEqual(hydration.completeness.skipped_evidence_count, 2)
                self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM action_state").fetchone()[0], 0)
                self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM actions").fetchone()[0], 1)
                self.assertIsNotNone(
                    store.connection.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name='action_state'"
                    ).fetchone()
                )

    def test_lifecycle_exception_does_not_break_email_digest_run(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "agent.sqlite3"

            class Classifier:
                def classify_email(self, email):
                    return ClassificationResult("medium", False, "Update.", "test")

            class BrokenLifecycle:
                def persist_hydration_outcome(self, outcome):
                    return False

                def process_conversation(self, conversation_id, context=None):
                    raise RuntimeError("model unavailable")

            result = EmailAgentRunService(
                db_path=path,
                classifier=Classifier(),
                provider_name="fake",
                model_id="fake",
                loader=lambda: [message()],
                action_lifecycle_factory=lambda store: BrokenLifecycle(),
            ).run("isolated-failure")
            self.assertEqual(result.digest.total_count, 1)
            self.assertEqual(
                result.action_lifecycle_outcomes[-1].status,
                ActionLifecycleOutcomeStatus.INTERPRETATION_FAILED,
            )

    def test_configured_composition_accepts_injected_provider_client_without_live_calls(self):
        temporary, store = self.database()
        try:
            class Client:
                model_id = "configured-fake"

                def generate_interpretation(self, request):
                    raise AssertionError("Construction must not call the model.")

            service = create_configured_action_lifecycle_service(
                store,
                provider="kimi",
                model_client=Client(),
                clock=lambda: NOW,
            )
            self.assertIsInstance(service, ActionLifecycleService)
            self.assertEqual(service.interpreter.model.model_id, "configured-fake")
        finally:
            store.close()
            temporary.cleanup()


if __name__ == "__main__":
    unittest.main()
