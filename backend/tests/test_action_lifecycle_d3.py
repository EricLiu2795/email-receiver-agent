from datetime import datetime, timezone
from pathlib import Path
import sys
import tempfile
import unittest


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from models.action import Action, ActionLifecycleState, HydrationCompletenessInput
from models.action_semantics import (
    ActivationAssessment,
    ActivationReasonCode,
    IdentityMatchKind,
    IdentityResolutionReasonCode,
    NextStepOwner,
    ProcessAssessment,
    ProcessIdentityMatch,
    ProcessIdentityResolution,
    ProcessTerminalStatus,
    ReplyCompleteness,
)
from models.normalized_email import MessageDirection, NormalizedEmail
from services.action_lifecycle import ActionLifecycleOutcomeStatus
from services.action_lifecycle_d3 import (
    D3ActionLifecycleService,
    _replay_key,
    create_configured_d3_action_lifecycle_service,
)
from services.action_semantics import decide_materialization
from services.action_semantics_interpretation import ActionSemanticsInterpreter
from storage.action_repository import ActionRepository
from storage.sqlite_store import SQLiteStore


UTC = timezone.utc
NOW = datetime(2026, 8, 13, 8, tzinfo=UTC)


def message(
    message_id="m1",
    *,
    direction=MessageDirection.INBOUND,
    body="Please act.",
    subject="Process update",
):
    return NormalizedEmail(
        id=message_id,
        account="acct",
        provider="fake",
        from_name="Other",
        from_email="other@example.test",
        to=["user@example.test"],
        subject=subject,
        received_at=NOW,
        body=body,
        has_attachments=False,
        direction=direction,
        provider_conversation_id="provider-conversation",
        rfc_message_id=f"<{message_id}@example.test>",
    )


def process(process_id="p1", *, owner=NextStepOwner.USER, terminal=ProcessTerminalStatus.ACTIVE, evidence=("m1",)):
    return ProcessAssessment(
        process_id,
        f"Reach durable outcome {process_id}.",
        f"Durable outcome {process_id} is confirmed.",
        terminal,
        owner,
        ReplyCompleteness.NOT_APPLICABLE,
        () if terminal is not ProcessTerminalStatus.ACTIVE else ("Outcome unresolved.",),
        evidence,
    )


def canonical_process(process_id, *, evidence=("m1",)):
    return ProcessAssessment(
        process_id,
        "Reach the same durable outcome.",
        "The same durable outcome is confirmed.",
        ProcessTerminalStatus.ACTIVE,
        NextStepOwner.USER,
        ReplyCompleteness.NOT_APPLICABLE,
        ("Outcome remains unresolved.",),
        evidence,
    )


class FakeD3Interpreter:
    def __init__(self, *, activation=None, processes=(), matches=()):
        self.activation = activation or ActivationAssessment(
            True,
            False,
            False,
            ("m1",),
            (ActivationReasonCode.USER_ACTION_REQUIRED,),
        )
        self.processes = tuple(processes)
        self.matches = tuple(matches)
        self.activation_calls = self.discovery_calls = self.identity_calls = 0

    def assess_activation(self, conversation_id, item):
        self.activation_calls += 1
        return self.activation

    def discover_processes(self, conversation_id, messages, hydration):
        self.discovery_calls += 1
        return self.processes

    def match_identities(self, conversation_id, messages, processes, actions, hydration):
        self.identity_calls += 1
        return self.matches


class D3RuntimeTests(unittest.TestCase):
    def database(self, messages=(message(),)):
        temporary = tempfile.TemporaryDirectory()
        store = SQLiteStore(Path(temporary.name) / "d3.sqlite3").initialize()
        for item in messages:
            store.upsert_email(item)
        conversation_id = store.conversation_id_for_email(messages[0])
        return temporary, store, conversation_id

    def service(self, store, interpreter):
        ids = iter(f"generated-{index}" for index in range(20))
        return D3ActionLifecycleService(
            store,
            interpreter,
            clock=lambda: NOW,
            action_id_factory=lambda: next(ids),
            event_id_factory=lambda: next(ids),
        )

    def test_passive_single_message_is_dormant_and_discovery_is_skipped(self):
        temporary, store, conversation_id = self.database()
        try:
            interpreter = FakeD3Interpreter(
                activation=ActivationAssessment(
                    False,
                    False,
                    False,
                    ("m1",),
                    (ActivationReasonCode.PASSIVE_NOTIFICATION,),
                ),
                processes=(process(),),
            )
            outcomes = self.service(store, interpreter).process_conversation(
                conversation_id, {"m1": True}
            )
            self.assertEqual(outcomes[0].status, ActionLifecycleOutcomeStatus.DORMANT)
            self.assertEqual((interpreter.activation_calls, interpreter.discovery_calls), (1, 0))
            self.assertEqual(ActionRepository(store).list_actions_for_conversation(conversation_id), [])
        finally:
            store.close()
            temporary.cleanup()

    def test_activation_can_discover_zero_processes_without_creating_action(self):
        temporary, store, conversation_id = self.database()
        try:
            interpreter = FakeD3Interpreter(processes=())
            outcome = self.service(store, interpreter).process_conversation(conversation_id)[0]
            self.assertEqual(outcome.status, ActionLifecycleOutcomeStatus.NO_PROCESS)
            self.assertEqual(interpreter.discovery_calls, 1)
            self.assertEqual(ActionRepository(store).list_actions_for_conversation(conversation_id), [])
        finally:
            store.close()
            temporary.cleanup()

    def test_multi_message_depth_does_not_bypass_activation_model_call(self):
        temporary, store, conversation_id = self.database((message(), message("m2")))
        try:
            interpreter = FakeD3Interpreter(
                activation=ActivationAssessment(
                    False, False, False, ("m1",),
                    (ActivationReasonCode.PASSIVE_NOTIFICATION,),
                ),
                processes=(),
            )
            outcome = self.service(store, interpreter).process_conversation(conversation_id)[0]
            self.assertEqual(outcome.status, ActionLifecycleOutcomeStatus.DORMANT)
            self.assertEqual((interpreter.activation_calls, interpreter.discovery_calls), (1, 0))
        finally:
            store.close()
            temporary.cleanup()

    def test_one_meaningful_message_followed_by_blank_evidence_assesses_meaningful_message(self):
        temporary, store, conversation_id = self.database((
            message("m1", body="Please provide the required document."),
            message("m2", body="", subject=""),
        ))
        try:
            interpreter = FakeD3Interpreter(processes=())
            outcome = self.service(store, interpreter).process_conversation(conversation_id)[0]
            self.assertEqual(outcome.status, ActionLifecycleOutcomeStatus.NO_PROCESS)
            self.assertEqual(interpreter.activation_calls, 1)
            self.assertEqual(interpreter.discovery_calls, 1)
        finally:
            store.close()
            temporary.cleanup()

    def test_semantic_activation_examples_are_not_depth_authorized(self):
        examples = (
            ("application_thread", False, ActivationReasonCode.PASSIVE_NOTIFICATION),
            ("maintenance_required_followup", False, ActivationReasonCode.INFORMATIONAL_ONLY),
            ("light_switch_request", True, ActivationReasonCode.USER_PROCESS_INITIATION),
            ("Codespaces deadline", True, ActivationReasonCode.MATERIAL_USER_RISK),
        )
        for label, expected_active, reason in examples:
            with self.subTest(label=label):
                temporary, store, conversation_id = self.database((message(), message("m2")))
                try:
                    interpreter = FakeD3Interpreter(
                        activation=ActivationAssessment(
                            False,
                            reason is ActivationReasonCode.MATERIAL_USER_RISK,
                            reason is ActivationReasonCode.USER_PROCESS_INITIATION,
                            ("m1",),
                            (reason,),
                        ),
                        processes=(process(),),
                    )
                    outcome = self.service(store, interpreter).process_conversation(conversation_id)[0]
                    expected_status = (
                        ActionLifecycleOutcomeStatus.CREATED
                        if expected_active else ActionLifecycleOutcomeStatus.DORMANT
                    )
                    self.assertEqual(outcome.status, expected_status)
                    self.assertEqual(interpreter.activation_calls, 1)
                finally:
                    store.close()
                    temporary.cleanup()

    def test_zero_existing_actions_create_multiple_processes_and_skip_identity_call(self):
        temporary, store, conversation_id = self.database((message(), message("m2")))
        try:
            interpreter = FakeD3Interpreter(
                processes=(
                    process("p1", evidence=("m1",)),
                    process("p2", owner=NextStepOwner.OTHER_PARTY, evidence=("m2",)),
                )
            )
            outcomes = self.service(store, interpreter).process_conversation(conversation_id)
            actions = ActionRepository(store).list_actions_for_conversation(conversation_id)
            self.assertEqual([item.status for item in outcomes], [
                ActionLifecycleOutcomeStatus.CREATED,
                ActionLifecycleOutcomeStatus.CREATED,
            ])
            self.assertEqual(interpreter.identity_calls, 0)
            self.assertEqual(len(actions), 2)
            self.assertEqual(
                {item.lifecycle_state for item in actions},
                {
                    ActionLifecycleState.NEEDS_USER_ACTION,
                    ActionLifecycleState.WAITING_FOR_OTHER_PARTY,
                },
            )
            self.assertEqual(sum(len(ActionRepository(store).list_action_events(item.action_id)) for item in actions), 2)
        finally:
            store.close()
            temporary.cleanup()

    def test_terminal_process_before_materialization_is_diagnostic_only(self):
        temporary, store, conversation_id = self.database()
        try:
            interpreter = FakeD3Interpreter(
                processes=(process(terminal=ProcessTerminalStatus.COMPLETED),)
            )
            outcome = self.service(store, interpreter).process_conversation(conversation_id)[0]
            self.assertEqual(
                outcome.status,
                ActionLifecycleOutcomeStatus.RESOLVED_BEFORE_MATERIALIZATION,
            )
            self.assertEqual(ActionRepository(store).list_actions_for_conversation(conversation_id), [])
        finally:
            store.close()
            temporary.cleanup()

    def test_terminal_history_is_not_an_identity_candidate_for_new_active_process(self):
        temporary, store, conversation_id = self.database((message(), message("m2")))
        try:
            repository = ActionRepository(store)
            existing = Action(
                "a1",
                conversation_id,
                ActionLifecycleState.WAITING_FOR_OTHER_PARTY,
                "Reach the existing outcome.",
                "The existing outcome is confirmed.",
                created_at=NOW,
                updated_at=NOW,
            )
            repository.create_action(existing)
            repository.upsert_hydration_status(
                conversation_id, HydrationCompletenessInput(True, True, 0, NOW)
            )
            match = ProcessIdentityMatch(
                "p1", IdentityMatchKind.EXISTING_ACTION, "a1", ("m1", "m2")
            )
            completed = process(
                terminal=ProcessTerminalStatus.COMPLETED,
                evidence=("m1", "m2"),
            )
            outcome = self.service(
                store, FakeD3Interpreter(processes=(completed,), matches=(match,))
            ).process_conversation(conversation_id)[0]
            self.assertEqual(outcome.status, ActionLifecycleOutcomeStatus.UPDATED)
            self.assertEqual(
                repository.get_action("a1").lifecycle_state,
                ActionLifecycleState.COMPLETED,
            )

            repository.create_action(Action(
                "cancelled-a1",
                conversation_id,
                ActionLifecycleState.CANCELLED,
                "A separately cancelled historical outcome.",
                "The separate outcome is cancelled.",
                created_at=NOW,
                updated_at=NOW,
            ))
            active_again = process(evidence=("m1", "m2"))
            blocked = self.service(
                store, FakeD3Interpreter(processes=(active_again,), matches=(match,))
            ).process_conversation(conversation_id)[0]
            self.assertEqual(blocked.status, ActionLifecycleOutcomeStatus.CREATED)
            self.assertEqual(blocked.reason_code, "new_action_authorized")
            self.assertEqual(
                repository.get_action("a1").lifecycle_state,
                ActionLifecycleState.COMPLETED,
            )
            self.assertEqual(len(repository.list_action_events("a1")), 1)
            self.assertEqual(
                repository.get_action("cancelled-a1").lifecycle_state,
                ActionLifecycleState.CANCELLED,
            )
            self.assertEqual(len(repository.list_action_events("cancelled-a1")), 0)
            self.assertEqual(len(repository.list_actions_for_conversation(conversation_id)), 3)
        finally:
            store.close()
            temporary.cleanup()

    def test_replay_changed_local_id_is_idempotent_and_key_excludes_local_id(self):
        temporary, store, conversation_id = self.database()
        try:
            first = self.service(
                store,
                FakeD3Interpreter(processes=(canonical_process("old"),)),
            ).process_conversation(conversation_id)[0]
            self.assertEqual(first.status, ActionLifecycleOutcomeStatus.CREATED)
            second = self.service(
                store,
                FakeD3Interpreter(
                    processes=(canonical_process("new"),),
                    matches=(ProcessIdentityMatch("new", IdentityMatchKind.NEW_ACTION, None, ("m1",)),),
                ),
            ).process_conversation(conversation_id)[0]
            self.assertEqual(second.reason_code, "replay_already_committed")
            repository = ActionRepository(store)
            self.assertEqual(len(repository.list_actions_for_conversation(conversation_id)), 1)
            old_process, new_process = canonical_process("old"), canonical_process("new")
            old_identity = ProcessIdentityResolution(
                "old", IdentityMatchKind.NEW_ACTION,
                IdentityResolutionReasonCode.NEW_ACTION,
                supporting_evidence_ids=("m1",),
            )
            new_identity = ProcessIdentityResolution(
                "new", IdentityMatchKind.NEW_ACTION,
                IdentityResolutionReasonCode.NEW_ACTION,
                supporting_evidence_ids=("m1",),
            )
            old_decision = decide_materialization(old_process, old_identity, (), conversation_id=conversation_id)
            new_decision = decide_materialization(new_process, new_identity, (), conversation_id=conversation_id)
            self.assertEqual(
                _replay_key(conversation_id, old_process, old_identity, old_decision),
                _replay_key(conversation_id, new_process, new_identity, new_decision),
            )
        finally:
            store.close()
            temporary.cleanup()

    def test_replay_duplicate_canonical_processes_preserve_batch_multiplicity(self):
        temporary, store, conversation_id = self.database()
        try:
            first = self.service(
                store,
                FakeD3Interpreter(processes=(canonical_process("p1"), canonical_process("p2"))),
            ).process_conversation(conversation_id)
            self.assertEqual(
                [item.status for item in first],
                [ActionLifecycleOutcomeStatus.CREATED] * 2,
            )
            retry = self.service(
                store,
                FakeD3Interpreter(
                    processes=(canonical_process("x"), canonical_process("y")),
                    matches=(
                        ProcessIdentityMatch("x", IdentityMatchKind.NEW_ACTION, None, ("m1",)),
                        ProcessIdentityMatch("y", IdentityMatchKind.NEW_ACTION, None, ("m1",)),
                    ),
                ),
            ).process_conversation(conversation_id)
            self.assertEqual(
                [item.reason_code for item in retry],
                ["replay_already_committed"] * 2,
            )
            self.assertEqual(len(ActionRepository(store).list_actions_for_conversation(conversation_id)), 2)
        finally:
            store.close()
            temporary.cleanup()

    def test_replay_distinct_processes_do_not_collapse(self):
        temporary, store, conversation_id = self.database((message(), message("m2")))
        try:
            distinct = (
                process("p1", evidence=("m1",)),
                ProcessAssessment(
                    "p2", "Reach a separate durable outcome.",
                    "The separate outcome is confirmed.", ProcessTerminalStatus.ACTIVE,
                    NextStepOwner.OTHER_PARTY, ReplyCompleteness.NOT_APPLICABLE,
                    ("Other party response remains unresolved.",), ("m2",),
                ),
            )
            outcomes = self.service(store, FakeD3Interpreter(processes=distinct)).process_conversation(conversation_id)
            self.assertEqual([item.status for item in outcomes], [ActionLifecycleOutcomeStatus.CREATED] * 2)
            self.assertEqual(len(ActionRepository(store).list_actions_for_conversation(conversation_id)), 2)
        finally:
            store.close()
            temporary.cleanup()

    def test_two_identity_matches_cannot_collapse_into_one_existing_action(self):
        temporary, store, conversation_id = self.database((message(), message("m2")))
        try:
            repository = ActionRepository(store)
            repository.create_action(Action(
                "a1",
                conversation_id,
                ActionLifecycleState.NEEDS_USER_ACTION,
                "Reach one existing outcome.",
                "The outcome is confirmed.",
                created_at=NOW,
                updated_at=NOW,
            ))
            interpreter = FakeD3Interpreter(
                processes=(
                    process("p1", evidence=("m1",)),
                    process("p2", evidence=("m2",)),
                ),
                matches=(
                    ProcessIdentityMatch("p1", IdentityMatchKind.EXISTING_ACTION, "a1", ("m1",)),
                    ProcessIdentityMatch("p2", IdentityMatchKind.EXISTING_ACTION, "a1", ("m2",)),
                ),
            )
            outcomes = self.service(store, interpreter).process_conversation(conversation_id)
            self.assertEqual(
                [item.status for item in outcomes],
                [ActionLifecycleOutcomeStatus.DEFERRED] * 2,
            )
            self.assertEqual(repository.list_action_events("a1"), [])
        finally:
            store.close()
            temporary.cleanup()

    def test_existing_action_match_transitions_from_waiting_after_partial_reply(self):
        temporary, store, conversation_id = self.database((message(), message("m2")))
        try:
            repository = ActionRepository(store)
            existing = Action(
                "a1",
                conversation_id,
                ActionLifecycleState.WAITING_FOR_OTHER_PARTY,
                "Obtain answers to A, B, and C.",
                "All necessary answers are obtained.",
                created_at=NOW,
                updated_at=NOW,
            )
            repository.create_action(existing)
            assessed = ProcessAssessment(
                "p1",
                existing.goal,
                existing.resolution_description,
                ProcessTerminalStatus.ACTIVE,
                NextStepOwner.USER,
                ReplyCompleteness.PARTIAL,
                ("Answer A remains missing; follow-up is necessary.",),
                ("m1", "m2"),
            )
            interpreter = FakeD3Interpreter(
                processes=(assessed,),
                matches=(
                    ProcessIdentityMatch(
                        "p1",
                        IdentityMatchKind.EXISTING_ACTION,
                        "a1",
                        ("m1", "m2"),
                        "same durable answer-gathering process",
                    ),
                ),
            )
            outcome = self.service(store, interpreter).process_conversation(conversation_id)[0]
            self.assertEqual(outcome.status, ActionLifecycleOutcomeStatus.UPDATED)
            self.assertEqual(
                repository.get_action("a1").lifecycle_state,
                ActionLifecycleState.NEEDS_USER_ACTION,
            )
            self.assertEqual(len(repository.list_action_events("a1")), 1)
        finally:
            store.close()
            temporary.cleanup()

    def test_provider_conformance_error_preserves_field_diagnostic_without_mutation(self):
        temporary, store, conversation_id = self.database()
        try:
            class RawModel:
                def generate_action_activation(self, request):
                    return {
                        "message_requires_user_action": False,
                        "material_user_risk_present": False,
                        "meaningful_user_process_initiation": False,
                        "supporting_evidence_ids": ["m1"],
                        "reason_codes": ["informational_only"],
                    }

                def generate_process_discovery(self, request):
                    return {"processes": [{
                        "local_process_id": "p1",
                        "goal": "Reach the outcome.",
                        "resolution_condition": "Outcome reached.",
                        "terminal_status": "active",
                        "next_step_owner": "user",
                        "reply_completeness": "not_applicable",
                        "unresolved_requirements": [],
                        "supporting_evidence_ids": ["m1"],
                        "confidence": "high",
                    }]}

                def generate_action_identity(self, request):
                    raise AssertionError("No identity call is expected.")

            # Force discovery via a valid strong activation assessment.
            model = RawModel()
            model.generate_action_activation = lambda request: {
                "message_requires_user_action": True,
                "material_user_risk_present": False,
                "meaningful_user_process_initiation": False,
                "supporting_evidence_ids": ["m1"],
                "reason_codes": ["user_action_required"],
            }
            outcome = self.service(
                store, ActionSemanticsInterpreter(model)
            ).process_conversation(conversation_id)[0]
            self.assertEqual(outcome.status, ActionLifecycleOutcomeStatus.INTERPRETATION_FAILED)
            self.assertEqual(outcome.stage, "process_discovery")
            self.assertEqual(outcome.field_path, "process_discovery.processes[0].confidence")
            self.assertEqual(ActionRepository(store).list_actions_for_conversation(conversation_id), [])
        finally:
            store.close()
            temporary.cleanup()

    def test_raw_active_terminal_status_materializes_through_policy(self):
        temporary, store, conversation_id = self.database()
        try:
            class RawModel:
                def generate_action_activation(self, request):
                    return {
                        "message_requires_user_action": True,
                        "material_user_risk_present": False,
                        "meaningful_user_process_initiation": False,
                        "supporting_evidence_ids": ["m1"],
                        "reason_codes": ["user_action_required"],
                    }

                def generate_process_discovery(self, request):
                    return {"processes": [{
                        "local_process_id": "raw-active",
                        "goal": "Restore reliable control of the room light.",
                        "resolution_condition": "The room light operates reliably.",
                        "terminal_status": "active",
                        "next_step_owner": "user",
                        "reply_completeness": "not_applicable",
                        "unresolved_requirements": ["Replace the faulty switch."],
                        "supporting_evidence_ids": ["m1"],
                    }]}

                def generate_action_identity(self, request):
                    raise AssertionError("No identity call is expected without candidates.")

            outcome = self.service(store, ActionSemanticsInterpreter(RawModel())).process_conversation(
                conversation_id
            )[0]
            actions = ActionRepository(store).list_actions_for_conversation(conversation_id)
            self.assertEqual(outcome.status, ActionLifecycleOutcomeStatus.CREATED)
            self.assertEqual(len(actions), 1)
            self.assertEqual(actions[0].lifecycle_state, ActionLifecycleState.NEEDS_USER_ACTION)
            self.assertEqual(actions[0].goal, "Restore reliable control of the room light.")
        finally:
            store.close()
            temporary.cleanup()

    def test_raw_unclear_terminal_status_defers_without_mutation(self):
        temporary, store, conversation_id = self.database()
        try:
            class RawModel:
                def generate_action_activation(self, request):
                    return {
                        "message_requires_user_action": True,
                        "material_user_risk_present": False,
                        "meaningful_user_process_initiation": False,
                        "supporting_evidence_ids": ["m1"],
                        "reason_codes": ["user_action_required"],
                    }

                def generate_process_discovery(self, request):
                    return {"processes": [{
                        "local_process_id": "raw-unclear",
                        "goal": "Resolve the uncertain process.",
                        "resolution_condition": "The process outcome is confirmed.",
                        "terminal_status": "unclear",
                        "next_step_owner": "user",
                        "reply_completeness": "unclear",
                        "unresolved_requirements": ["Clarify the evidence."],
                        "supporting_evidence_ids": ["m1"],
                    }]}

                def generate_action_identity(self, request):
                    raise AssertionError("No identity call is expected without candidates.")

            outcome = self.service(store, ActionSemanticsInterpreter(RawModel())).process_conversation(
                conversation_id
            )[0]
            self.assertEqual(outcome.status, ActionLifecycleOutcomeStatus.DEFERRED)
            self.assertEqual(ActionRepository(store).list_actions_for_conversation(conversation_id), [])
        finally:
            store.close()
            temporary.cleanup()

    def test_raw_duplicate_activation_reason_codes_fail_before_discovery(self):
        temporary, store, conversation_id = self.database()
        try:
            class RawModel:
                def generate_action_activation(self, request):
                    return {
                        "message_requires_user_action": True,
                        "material_user_risk_present": False,
                        "meaningful_user_process_initiation": False,
                        "supporting_evidence_ids": ["m1"],
                        "reason_codes": ["user_action_required", "user_action_required"],
                    }

                def generate_process_discovery(self, request):
                    raise AssertionError("Discovery must not run after activation validation fails.")

                def generate_action_identity(self, request):
                    raise AssertionError("Identity must not run after activation validation fails.")

            outcome = self.service(store, ActionSemanticsInterpreter(RawModel())).process_conversation(
                conversation_id
            )[0]
            self.assertEqual(outcome.status, ActionLifecycleOutcomeStatus.INTERPRETATION_FAILED)
            self.assertEqual(outcome.stage, "activation")
            self.assertEqual(outcome.field_path, "activation.reason_codes")
            self.assertEqual(ActionRepository(store).list_actions_for_conversation(conversation_id), [])
        finally:
            store.close()
            temporary.cleanup()

    def test_configured_composition_is_lazy_and_accepts_injected_client(self):
        temporary, store, _conversation_id = self.database()
        try:
            class Client:
                model_id = "fake-d3"

                def generate_action_activation(self, request):
                    raise AssertionError("Construction must not call a model.")

                def generate_process_discovery(self, request):
                    raise AssertionError("Construction must not call a model.")

                def generate_action_identity(self, request):
                    raise AssertionError("Construction must not call a model.")

            service = create_configured_d3_action_lifecycle_service(
                store, model_client=Client(), clock=lambda: NOW
            )
            self.assertIsInstance(service, D3ActionLifecycleService)
            self.assertEqual(service.interpreter.model.model_id, "fake-d3")
        finally:
            store.close()
            temporary.cleanup()


if __name__ == "__main__":
    unittest.main()
