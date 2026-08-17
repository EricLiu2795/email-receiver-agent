from dataclasses import fields
from datetime import datetime, timezone
from pathlib import Path
import sys
import unittest


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from models.action import Action, ActionLifecycleState
from llm.action_semantics import ACTION_ACTIVATION_SCHEMA, PROCESS_DISCOVERY_INSTRUCTIONS
from models.action_semantics import (
    ActionSemanticsValidationError,
    ActivationAssessment,
    ActivationReasonCode,
    IdentityMatchKind,
    IdentityResolutionReasonCode,
    LifecycleReasonCode,
    MaterializationOperation,
    MaterializationReasonCode,
    NextStepOwner,
    ProcessAssessment,
    ProcessIdentityMatch,
    ProcessIdentityResolution,
    ProcessTerminalStatus,
    ReplyCompleteness,
)
from services.action_semantics import (
    decide_materialization,
    decide_materializations,
    derive_lifecycle,
    evaluate_activation,
    resolve_process_identities,
    should_activate,
    validate_activation_evidence_scope,
    validate_identity_evidence_scope,
    validate_process_evidence_scope,
)


NOW = datetime(2026, 8, 13, 8, tzinfo=timezone.utc)


def activation(**overrides):
    values = {
        "message_requires_user_action": False,
        "material_user_risk_present": False,
        "meaningful_user_process_initiation": False,
        "supporting_evidence_ids": ("m1",),
        "reason_codes": (ActivationReasonCode.INFORMATIONAL_ONLY,),
    }
    values.update(overrides)
    return ActivationAssessment(**values)


def process(local_process_id="p1", **overrides):
    values = {
        "local_process_id": local_process_id,
        "goal": f"Finish process {local_process_id}.",
        "resolution_condition": f"Process {local_process_id} has reached its outcome.",
        "terminal_status": ProcessTerminalStatus.ACTIVE,
        "next_step_owner": NextStepOwner.USER,
        "reply_completeness": ReplyCompleteness.NOT_APPLICABLE,
        "unresolved_requirements": ("Complete the requested step.",),
        "supporting_evidence_ids": (f"m-{local_process_id}",),
    }
    values.update(overrides)
    return ProcessAssessment(**values)


def action(
    action_id="a1",
    conversation_id="c1",
    state=ActionLifecycleState.NEEDS_USER_ACTION,
):
    return Action(
        action_id,
        conversation_id,
        state,
        "Finish the existing process.",
        "The existing process reaches its outcome.",
        created_at=NOW,
        updated_at=NOW,
    )


def identity(
    local_process_id="p1",
    kind=IdentityMatchKind.NEW_ACTION,
    target=None,
    reason=IdentityResolutionReasonCode.NEW_ACTION,
):
    return ProcessIdentityResolution(
        local_process_id,
        kind,
        reason,
        target_action_id=target,
        supporting_evidence_ids=(f"m-{local_process_id}",),
    )


class ActivationSemanticsTests(unittest.TestCase):
    def test_reason_codes_are_bounded_and_no_confidence_enters_contract(self):
        self.assertEqual(
            {item.value for item in ActivationReasonCode},
            {
                "user_action_required",
                "material_user_risk",
                "user_process_initiation",
                "passive_notification",
                "informational_only",
                "unclear",
            },
        )
        self.assertNotIn("confidence", {item.name for item in fields(ActivationAssessment)})
        with self.assertRaises(ActionSemanticsValidationError):
            activation(reason_codes=("unbounded_reason",))
        with self.assertRaises(ActionSemanticsValidationError):
            activation(reason_codes=(
                ActivationReasonCode.INFORMATIONAL_ONLY,
                ActivationReasonCode.INFORMATIONAL_ONLY,
            ))
        self.assertTrue(
            ACTION_ACTIVATION_SCHEMA["properties"]["reason_codes"]["uniqueItems"]
        )

    def test_each_strong_fact_activates_discovery(self):
        fact_names = (
            "message_requires_user_action",
            "material_user_risk_present",
            "meaningful_user_process_initiation",
        )
        for fact_name in fact_names:
            with self.subTest(fact_name=fact_name):
                decision = evaluate_activation(activation(**{fact_name: True}), 0)
                self.assertTrue(decision.activate)
                self.assertTrue(decision.strong_fact_present)
                self.assertFalse(decision.meaningful_depth_present)

    def test_depth_is_diagnostic_and_never_authorizes_discovery(self):
        shallow = evaluate_activation(activation(), 1)
        deep = evaluate_activation(activation(), 2)
        self.assertFalse(shallow.activate)
        self.assertFalse(deep.activate)
        self.assertFalse(deep.strong_fact_present)
        self.assertTrue(deep.meaningful_depth_present)
        self.assertFalse(should_activate(activation(), 3))

    def test_reason_metadata_alone_does_not_activate_and_count_is_strict(self):
        assessed = activation(reason_codes=(ActivationReasonCode.UNCLEAR,))
        self.assertFalse(evaluate_activation(assessed, 0).activate)
        for invalid in (True, -1, 1.5, "2"):
            with self.subTest(invalid=invalid), self.assertRaises(
                ActionSemanticsValidationError
            ):
                evaluate_activation(assessed, invalid)

    def test_activation_evidence_must_be_conversation_scoped(self):
        assessed = activation()
        self.assertIs(
            validate_activation_evidence_scope(assessed, ("m1", "m2")),
            assessed,
        )
        with self.assertRaises(ActionSemanticsValidationError):
            validate_activation_evidence_scope(activation(), ("m2",))


class ProcessContractTests(unittest.TestCase):
    def test_process_contract_has_required_complete_fields_and_exact_enums(self):
        assessed = process()
        self.assertEqual(assessed.goal, "Finish process p1.")
        self.assertEqual(
            {item.value for item in ProcessTerminalStatus},
            {"active", "completed", "cancelled", "unclear"},
        )
        self.assertEqual(
            {item.value for item in NextStepOwner},
            {"user", "other_party", "external_event", "none", "unclear"},
        )
        self.assertEqual(
            {item.value for item in ReplyCompleteness},
            {"not_applicable", "complete", "partial", "irrelevant", "unclear"},
        )
        self.assertNotIn("confidence", {item.name for item in fields(ProcessAssessment)})
        for field_name in ("local_process_id", "goal", "resolution_condition"):
            with self.subTest(field_name=field_name), self.assertRaises(
                ActionSemanticsValidationError
            ):
                process(**{field_name: " "})
        with self.assertRaises(ActionSemanticsValidationError):
            process(supporting_evidence_ids=())

    def test_discovery_accepts_zero_to_many_and_strictly_scopes_evidence(self):
        self.assertEqual(validate_process_evidence_scope((), ("m1",)), ())
        processes = (
            process("p1", supporting_evidence_ids=("m1",)),
            process("p2", supporting_evidence_ids=("m2",)),
        )
        self.assertEqual(
            validate_process_evidence_scope(processes, ("m1", "m2")), processes
        )
        with self.assertRaises(ActionSemanticsValidationError):
            validate_process_evidence_scope(processes, ("m1",))
        with self.assertRaises(ActionSemanticsValidationError):
            validate_process_evidence_scope((processes[0], processes[0]), ("m1",))

    def test_identity_evidence_is_scoped_separately(self):
        match = ProcessIdentityMatch(
            "p1", IdentityMatchKind.NEW_ACTION,
            supporting_evidence_ids=("m1",), reason_code="distinct_process",
        )
        self.assertEqual(match.reason_code, "distinct_process")
        self.assertEqual(validate_identity_evidence_scope((match,), ("m1",)), (match,))
        with self.assertRaises(ActionSemanticsValidationError):
            validate_identity_evidence_scope((match,), ("m2",))


class LifecycleSemanticsTests(unittest.TestCase):
    def test_process_ownership_facts_cover_unresolved_other_owned_and_partial_user_return(self):
        other_owned = process(
            next_step_owner=NextStepOwner.OTHER_PARTY,
            unresolved_requirements=("Other party must provide the answer.",),
        )
        self.assertEqual(
            derive_lifecycle(other_owned).lifecycle_state,
            ActionLifecycleState.WAITING_FOR_OTHER_PARTY,
        )
        partial_user = process(
            next_step_owner=NextStepOwner.USER,
            reply_completeness=ReplyCompleteness.PARTIAL,
            unresolved_requirements=("User must answer the unanswered requirement.",),
        )
        self.assertEqual(
            derive_lifecycle(partial_user).lifecycle_state,
            ActionLifecycleState.NEEDS_USER_ACTION,
        )

    def test_process_discovery_instructions_freeze_ownership_and_durable_outcome_rules(self):
        required_phrases = (
            "necessary advancing step",
            "unresolved != needs_user_action",
            "optional",
            "could-follow-up",
            "partial reply",
            "passive acknowledgment alone",
            "model emits facts only",
            "no lifecycle authority",
            "durable user goal",
            "observable condition",
            "BAD goal",
            "GOOD goal",
            "BAD resolution",
            "GOOD",
            "requisition",
            'BAD goal: "send maintenance a reply"',
            'GOOD goal: "restore reliable control of the room light"',
            'BAD goal: "job application"',
            'GOOD goal: "reach a final outcome for requisition <identifier>"',
            "brittle lexical blacklists",
            "real process exists",
            "resolution condition is not satisfied",
            "explicitly terminated",
            "genuinely insufficient",
            "not unclear terminality",
        )
        for phrase in required_phrases:
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, PROCESS_DISCOVERY_INSTRUCTIONS)

    def test_terminal_status_deterministically_wins(self):
        for terminal, expected_state, expected_reason in (
            (
                ProcessTerminalStatus.COMPLETED,
                ActionLifecycleState.COMPLETED,
                LifecycleReasonCode.COMPLETED,
            ),
            (
                ProcessTerminalStatus.CANCELLED,
                ActionLifecycleState.CANCELLED,
                LifecycleReasonCode.CANCELLED,
            ),
        ):
            for owner in NextStepOwner:
                with self.subTest(terminal=terminal, owner=owner):
                    decision = derive_lifecycle(
                        process(terminal_status=terminal, next_step_owner=owner)
                    )
                    self.assertEqual(decision.lifecycle_state, expected_state)
                    self.assertEqual(decision.reason_code, expected_reason)

    def test_active_owner_maps_to_needs_user_or_waiting(self):
        expectations = {
            NextStepOwner.USER: ActionLifecycleState.NEEDS_USER_ACTION,
            NextStepOwner.OTHER_PARTY: ActionLifecycleState.WAITING_FOR_OTHER_PARTY,
            NextStepOwner.EXTERNAL_EVENT: ActionLifecycleState.WAITING_FOR_OTHER_PARTY,
        }
        for owner, expected in expectations.items():
            with self.subTest(owner=owner):
                self.assertEqual(
                    derive_lifecycle(process(next_step_owner=owner)).lifecycle_state,
                    expected,
                )

    def test_unclear_terminal_or_missing_owner_defers(self):
        for assessed in (
            process(terminal_status=ProcessTerminalStatus.UNCLEAR),
            process(next_step_owner=NextStepOwner.NONE),
            process(next_step_owner=NextStepOwner.UNCLEAR),
        ):
            with self.subTest(assessed=assessed):
                decision = derive_lifecycle(assessed)
                self.assertTrue(decision.deferred)
                self.assertIsNone(decision.lifecycle_state)

    def test_terminal_status_contract_maps_active_and_unclear_safely(self):
        for label, owner in (
            ("Codespaces deadline", NextStepOwner.USER),
            ("unresolved maintenance repair", NextStepOwner.OTHER_PARTY),
            ("partial BGE reply", NextStepOwner.USER),
            ("latent passive application process", NextStepOwner.OTHER_PARTY),
        ):
            with self.subTest(label=label):
                decision = derive_lifecycle(
                    process(terminal_status=ProcessTerminalStatus.ACTIVE, next_step_owner=owner)
                )
                self.assertFalse(decision.deferred)
        self.assertEqual(
            derive_lifecycle(
                process(terminal_status=ProcessTerminalStatus.COMPLETED)
            ).lifecycle_state,
            ActionLifecycleState.COMPLETED,
        )
        self.assertTrue(
            derive_lifecycle(
                process(terminal_status=ProcessTerminalStatus.UNCLEAR)
            ).deferred
        )


class IdentitySemanticsTests(unittest.TestCase):
    def test_no_existing_action_shortcuts_all_discovered_processes_to_new(self):
        processes = (
            process("p1"),
            process("p2", next_step_owner=NextStepOwner.OTHER_PARTY),
            process("p3", terminal_status=ProcessTerminalStatus.COMPLETED),
        )
        resolved = resolve_process_identities(
            processes,
            (),
            conversation_id="c1",
        )
        self.assertEqual(
            [item.kind for item in resolved],
            [IdentityMatchKind.NEW_ACTION] * 3,
        )
        self.assertTrue(
            all(
                item.reason_code is IdentityResolutionReasonCode.NO_EXISTING_ACTIONS
                for item in resolved
            )
        )

    def test_terminal_actions_are_not_automatic_identity_candidates(self):
        for terminal in (ActionLifecycleState.COMPLETED, ActionLifecycleState.CANCELLED):
            with self.subTest(terminal=terminal):
                resolved = resolve_process_identities(
                    (process(),),
                    (action(state=terminal),),
                    conversation_id="c1",
                )
                self.assertEqual(resolved[0].kind, IdentityMatchKind.NEW_ACTION)
                self.assertEqual(
                    resolved[0].reason_code,
                    IdentityResolutionReasonCode.NO_EXISTING_ACTIONS,
                )

    def test_valid_existing_target_and_new_process_remain_independent(self):
        processes = (process("p1"), process("p2"))
        matches = (
            ProcessIdentityMatch("p1", IdentityMatchKind.EXISTING_ACTION, "a1"),
            ProcessIdentityMatch("p2", IdentityMatchKind.NEW_ACTION),
        )
        resolved = resolve_process_identities(
            processes, (action(),), matches, conversation_id="c1"
        )
        self.assertEqual(
            [(item.kind, item.target_action_id) for item in resolved],
            [
                (IdentityMatchKind.EXISTING_ACTION, "a1"),
                (IdentityMatchKind.NEW_ACTION, None),
            ],
        )

    def test_invalid_target_scope_missing_match_and_ambiguous_match_defer(self):
        candidate = action("candidate")
        cases = (
            (
                ProcessIdentityMatch("p1", IdentityMatchKind.EXISTING_ACTION, "missing"),
                (candidate,),
                IdentityMatchKind.DEFER,
                IdentityResolutionReasonCode.TARGET_ACTION_NOT_FOUND,
            ),
            (
                ProcessIdentityMatch("p1", IdentityMatchKind.EXISTING_ACTION, "foreign"),
                (action("foreign", "c2"),),
                IdentityMatchKind.DEFER,
                IdentityResolutionReasonCode.TARGET_CONVERSATION_MISMATCH,
            ),
            (
                ProcessIdentityMatch("p1", IdentityMatchKind.AMBIGUOUS_MATCH),
                (candidate,),
                IdentityMatchKind.AMBIGUOUS_MATCH,
                IdentityResolutionReasonCode.AMBIGUOUS_MATCH,
            ),
        )
        for match, actions, expected_kind, expected_reason in cases:
            with self.subTest(expected_reason=expected_reason):
                result = resolve_process_identities(
                    (process(),), actions, (match,), conversation_id="c1"
                )[0]
                self.assertEqual(result.kind, expected_kind)
                self.assertEqual(result.reason_code, expected_reason)
        missing = resolve_process_identities(
            (process(),), (candidate,), (), conversation_id="c1"
        )[0]
        self.assertEqual(
            (missing.kind, missing.reason_code),
            (
                IdentityMatchKind.DEFER,
                IdentityResolutionReasonCode.MISSING_IDENTITY_MATCH,
            ),
        )

    def test_two_processes_cannot_map_to_the_same_existing_action(self):
        resolved = resolve_process_identities(
            (process("p1"), process("p2")),
            (action(),),
            (
                ProcessIdentityMatch("p1", IdentityMatchKind.EXISTING_ACTION, "a1"),
                ProcessIdentityMatch("p2", IdentityMatchKind.EXISTING_ACTION, "a1"),
            ),
            conversation_id="c1",
        )
        self.assertTrue(all(item.kind is IdentityMatchKind.DEFER for item in resolved))
        self.assertTrue(
            all(
                item.reason_code is IdentityResolutionReasonCode.IDENTITY_COLLISION
                for item in resolved
            )
        )
        self.assertTrue(all(item.target_action_id is None for item in resolved))

    def test_identity_contract_rejects_invalid_shapes_and_unknown_processes(self):
        with self.assertRaises(ActionSemanticsValidationError):
            ProcessIdentityMatch("p1", IdentityMatchKind.EXISTING_ACTION)
        with self.assertRaises(ActionSemanticsValidationError):
            ProcessIdentityMatch("p1", IdentityMatchKind.NEW_ACTION, "a1")
        with self.assertRaises(ActionSemanticsValidationError):
            ProcessIdentityMatch("p1", IdentityMatchKind.NEW_ACTION, reason_code=" ")
        with self.assertRaises(ActionSemanticsValidationError):
            resolve_process_identities(
                (process(),),
                (action(),),
                (ProcessIdentityMatch("unknown", IdentityMatchKind.NEW_ACTION),),
                conversation_id="c1",
            )


class MaterializationSemanticsTests(unittest.TestCase):
    def test_new_active_user_and_waiting_processes_are_legal_creations(self):
        for owner, expected in (
            (NextStepOwner.USER, ActionLifecycleState.NEEDS_USER_ACTION),
            (NextStepOwner.OTHER_PARTY, ActionLifecycleState.WAITING_FOR_OTHER_PARTY),
            (NextStepOwner.EXTERNAL_EVENT, ActionLifecycleState.WAITING_FOR_OTHER_PARTY),
        ):
            with self.subTest(owner=owner):
                assessed = process(next_step_owner=owner)
                decision = decide_materialization(
                    assessed, identity(), (), conversation_id="c1"
                )
                self.assertEqual(decision.operation, MaterializationOperation.CREATE)
                self.assertTrue(decision.mutation_authorized)
                self.assertEqual(decision.resulting_state, expected)

    def test_terminal_new_process_is_diagnostic_only_and_never_created(self):
        for terminal, expected in (
            (ProcessTerminalStatus.COMPLETED, ActionLifecycleState.COMPLETED),
            (ProcessTerminalStatus.CANCELLED, ActionLifecycleState.CANCELLED),
        ):
            with self.subTest(terminal=terminal):
                decision = decide_materialization(
                    process(terminal_status=terminal), identity(), (), conversation_id="c1"
                )
                self.assertEqual(decision.operation, MaterializationOperation.NO_MUTATION)
                self.assertFalse(decision.mutation_authorized)
                self.assertEqual(
                    decision.reason_code,
                    MaterializationReasonCode.RESOLVED_BEFORE_MATERIALIZATION,
                )
                self.assertEqual(decision.resulting_state, expected)

    def test_existing_active_action_can_terminalize(self):
        existing = action()
        existing_identity = identity(
            kind=IdentityMatchKind.EXISTING_ACTION,
            target="a1",
            reason=IdentityResolutionReasonCode.EXISTING_ACTION,
        )
        for terminal, expected in (
            (ProcessTerminalStatus.COMPLETED, ActionLifecycleState.COMPLETED),
            (ProcessTerminalStatus.CANCELLED, ActionLifecycleState.CANCELLED),
        ):
            with self.subTest(terminal=terminal):
                decision = decide_materialization(
                    process(terminal_status=terminal),
                    existing_identity,
                    (existing,),
                    conversation_id="c1",
                )
                self.assertEqual(decision.operation, MaterializationOperation.TRANSITION)
                self.assertTrue(decision.mutation_authorized)
                self.assertEqual(decision.resulting_state, expected)

    def test_terminal_action_reactivation_is_forbidden(self):
        existing_identity = identity(
            kind=IdentityMatchKind.EXISTING_ACTION,
            target="a1",
            reason=IdentityResolutionReasonCode.EXISTING_ACTION,
        )
        for terminal in (ActionLifecycleState.COMPLETED, ActionLifecycleState.CANCELLED):
            for owner in (
                NextStepOwner.USER,
                NextStepOwner.OTHER_PARTY,
                NextStepOwner.EXTERNAL_EVENT,
            ):
                with self.subTest(terminal=terminal, owner=owner):
                    decision = decide_materialization(
                        process(next_step_owner=owner),
                        existing_identity,
                        (action(state=terminal),),
                        conversation_id="c1",
                    )
                    self.assertFalse(decision.mutation_authorized)
                    self.assertEqual(
                        decision.reason_code,
                        MaterializationReasonCode.TERMINAL_REACTIVATION_FORBIDDEN,
                    )

    def test_ambiguous_identity_and_unclear_lifecycle_explicitly_defer(self):
        ambiguous = identity(
            kind=IdentityMatchKind.AMBIGUOUS_MATCH,
            reason=IdentityResolutionReasonCode.AMBIGUOUS_MATCH,
        )
        ambiguous_decision = decide_materialization(
            process(), ambiguous, (action(),), conversation_id="c1"
        )
        self.assertEqual(ambiguous_decision.operation, MaterializationOperation.DEFER)
        self.assertEqual(
            ambiguous_decision.reason_code,
            MaterializationReasonCode.AMBIGUOUS_IDENTITY,
        )
        unclear = decide_materialization(
            process(terminal_status=ProcessTerminalStatus.UNCLEAR),
            identity(),
            (),
            conversation_id="c1",
        )
        self.assertEqual(unclear.operation, MaterializationOperation.DEFER)
        self.assertEqual(
            unclear.reason_code, MaterializationReasonCode.LIFECYCLE_DEFERRED
        )

    def test_same_state_is_no_change_and_batch_requires_exact_coverage(self):
        existing_identity = identity(
            kind=IdentityMatchKind.EXISTING_ACTION,
            target="a1",
            reason=IdentityResolutionReasonCode.EXISTING_ACTION,
        )
        decision = decide_materialization(
            process(), existing_identity, (action(),), conversation_id="c1"
        )
        self.assertEqual(decision.operation, MaterializationOperation.NO_MUTATION)
        self.assertEqual(decision.reason_code, MaterializationReasonCode.ALREADY_CURRENT)
        with self.assertRaises(ActionSemanticsValidationError):
            decide_materializations(
                (process("p1"), process("p2")),
                (identity("p1"),),
                (),
                conversation_id="c1",
            )

    def test_materialization_revalidates_target_and_conversation(self):
        existing_identity = identity(
            kind=IdentityMatchKind.EXISTING_ACTION,
            target="a1",
            reason=IdentityResolutionReasonCode.EXISTING_ACTION,
        )
        missing = decide_materialization(
            process(), existing_identity, (), conversation_id="c1"
        )
        wrong_scope = decide_materialization(
            process(), existing_identity, (action(conversation_id="c2"),), conversation_id="c1"
        )
        self.assertEqual(
            missing.reason_code, MaterializationReasonCode.TARGET_ACTION_NOT_FOUND
        )
        self.assertEqual(
            wrong_scope.reason_code,
            MaterializationReasonCode.TARGET_CONVERSATION_MISMATCH,
        )

    def test_batch_materialization_rechecks_identity_collisions(self):
        processes = (process("p1"), process("p2"))
        identities = tuple(
            identity(
                local_process_id,
                kind=IdentityMatchKind.EXISTING_ACTION,
                target="a1",
                reason=IdentityResolutionReasonCode.EXISTING_ACTION,
            )
            for local_process_id in ("p1", "p2")
        )
        decisions = decide_materializations(
            processes,
            identities,
            (action(),),
            conversation_id="c1",
        )
        self.assertTrue(
            all(item.operation is MaterializationOperation.DEFER for item in decisions)
        )
        self.assertTrue(
            all(
                item.reason_code is MaterializationReasonCode.IDENTITY_COLLISION
                for item in decisions
            )
        )


if __name__ == "__main__":
    unittest.main()
