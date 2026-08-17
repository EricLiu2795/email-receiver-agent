"""Opt-in runtime composition for H4-D3A Action semantics.

The service is a bounded code-orchestrated pipeline, not an autonomous agent:

activation facts -> pure activation policy -> 0..N process discovery ->
conditional identity matching -> pure lifecycle/materialization policy ->
atomic repository mutations.

The legacy Action lifecycle service remains available behind its existing
feature flag.  This D3 service is wired only by the separate D3 opt-in flag.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from typing import Callable
from uuid import uuid4

from models.action import (
    Action,
    ActionEvent,
    ActionEventType,
    ActionOrigin,
    ActionProvenance,
    EvidenceReference,
    EvidenceReferenceKind,
    HydrationCompletenessInput,
    PolicyDecisionType,
    is_active_state,
)
from models.action_semantics import (
    IdentityMatchKind,
    MaterializationOperation,
    MaterializationReasonCode,
    ProcessAssessment,
    ProcessIdentityResolution,
)
from services.action_lifecycle import (
    ActionLifecycleOutcome,
    ActionLifecycleOutcomeStatus,
    ActionLifecycleService,
)
from services.action_semantics import (
    decide_materialization,
    decide_materializations,
    evaluate_activation,
    resolve_process_identities,
)
from services.action_semantics_interpretation import (
    ActionSemanticsInterpretationError,
    ActionSemanticsInterpreter,
)
from storage.action_repository import ActionRepository
from storage.sqlite_store import SQLiteStore


D3_REPLAY_KEY_METADATA = "d3_runtime_replay_key"
D3_POLICY_VERSION = "h4-d3a-v1"


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _action_id() -> str:
    return f"action_{uuid4().hex}"


def _event_id() -> str:
    return f"action_event_{uuid4().hex}"


class D3ActionLifecycleService(ActionLifecycleService):
    """Run the authoritative D3 stages and materialize every safe process."""

    def __init__(
        self,
        store: SQLiteStore,
        interpreter: ActionSemanticsInterpreter,
        *,
        repository: ActionRepository | None = None,
        clock: Callable[[], datetime] = _utc_now,
        action_id_factory: Callable[[], str] = _action_id,
        event_id_factory: Callable[[], str] = _event_id,
    ):
        if not isinstance(interpreter, ActionSemanticsInterpreter) and not all(
            hasattr(interpreter, name)
            for name in ("assess_activation", "discover_processes", "match_identities")
        ):
            raise TypeError("interpreter must implement the staged D3 interpretation boundary.")
        # Inherit the proven hydration and explicit-user-override paths.  The
        # overridden automatic path never calls the legacy interpreter/policy.
        super().__init__(
            store,
            interpreter,
            repository=repository,
            clock=clock,
            action_id_factory=action_id_factory,
            event_id_factory=event_id_factory,
        )

    def process_conversation(
        self,
        conversation_id: str,
        requires_action_by_message: dict[str, bool] | None = None,
    ) -> tuple[ActionLifecycleOutcome, ...]:
        """Process one Conversation into zero or many independent outcomes.

        ``requires_action_by_message`` is accepted only for compatibility with
        the email-run service.  It is intentionally never read: the legacy
        classifier is not authoritative for activation, discovery, identity,
        ownership, resolution, or materialization.
        """

        del requires_action_by_message
        conversation = self.store.get_conversation(conversation_id)
        if conversation is None:
            return (self._outcome(conversation_id, ActionLifecycleOutcomeStatus.NO_CHANGE),)
        try:
            all_actions = tuple(
                self.repository.list_actions_for_conversation(conversation_id)
            )
            active_actions = tuple(
                action for action in all_actions
                if is_active_state(action.lifecycle_state)
            )
            hydration_record = self.repository.get_hydration_status(conversation_id)
            hydration = (
                hydration_record.completeness
                if hydration_record is not None
                else HydrationCompletenessInput(None, None, None, None)
            )
        except Exception as exc:
            return (self._runtime_failure(
                conversation_id, ActionLifecycleOutcomeStatus.PERSISTENCE_FAILED, exc
            ),)

        messages = tuple(conversation.messages)
        meaningful_count = sum(_message_is_meaningful(item) for item in messages)

        # A materialized Action is already operationally active.  Otherwise a
        # multi-message Conversation activates deterministically without a
        # needless model call.  A single-message container gets the typed
        # message-level assessment.
        if not active_actions and meaningful_count < 2:
            if not messages:
                return (self._outcome(
                    conversation_id,
                    ActionLifecycleOutcomeStatus.DORMANT,
                    reason_code="no_message_evidence",
                ),)
            try:
                meaningful_messages = tuple(
                    item for item in messages if _message_is_meaningful(item)
                )
                assessment = self.interpreter.assess_activation(
                    conversation_id,
                    meaningful_messages[-1] if meaningful_messages else messages[-1],
                )
                activation = evaluate_activation(assessment, meaningful_count)
            except Exception as exc:
                return (self._interpretation_failure(conversation_id, exc),)
            if not activation.activate:
                return (self._outcome(
                    conversation_id,
                    ActionLifecycleOutcomeStatus.DORMANT,
                    reason_code="activation_policy_dormant",
                    stage="activation",
                ),)

        try:
            processes = self.interpreter.discover_processes(
                conversation_id, messages, hydration
            )
        except Exception as exc:
            return (self._interpretation_failure(conversation_id, exc),)
        if not processes:
            return (self._outcome(
                conversation_id,
                ActionLifecycleOutcomeStatus.NO_PROCESS,
                reason_code="process_discovery_empty",
                stage="process_discovery",
            ),)

        try:
            proposed_matches = (
                self.interpreter.match_identities(
                    conversation_id,
                    messages,
                    processes,
                    active_actions,
                    hydration,
                )
                if active_actions
                else ()
            )
            identities = resolve_process_identities(
                processes,
                active_actions,
                proposed_matches,
                conversation_id=conversation_id,
                conversation_evidence_ids=tuple(item.id for item in messages),
            )
            decisions = decide_materializations(
                processes,
                identities,
                all_actions,
                conversation_id=conversation_id,
            )
        except Exception as exc:
            return (self._interpretation_failure(conversation_id, exc),)

        identities_by_id = {item.local_process_id: item for item in identities}
        replay_occurrences = _replay_occurrences(processes)
        conversation_evidence_ids = tuple(item.id for item in messages)
        outcomes = []
        for process, decision in zip(processes, decisions):
            identity = identities_by_id[process.local_process_id]
            # Preserve the pre-D3 automatic-completion safeguard.  Cancellation
            # already requires an explicit semantic terminal assessment; only
            # completion additionally requires complete chronology.
            if (
                decision.mutation_authorized
                and decision.resulting_state is not None
                and decision.resulting_state.value == "completed"
                and identity.kind is IdentityMatchKind.EXISTING_ACTION
                and not (hydration.complete is True and hydration.chronology_complete is True)
            ):
                outcomes.append(self._outcome(
                    conversation_id,
                    ActionLifecycleOutcomeStatus.DEFERRED,
                    action_id=identity.target_action_id,
                    policy_decision=PolicyDecisionType.DEFER,
                    local_process_id=process.local_process_id,
                    reason_code="complete_chronology_required",
                    stage="materialization",
                ))
                continue
            outcomes.append(
                self._apply_process_decision(
                    conversation_id,
                    process,
                    identity,
                    decision,
                    conversation_evidence_ids=conversation_evidence_ids,
                    occurrence_index=replay_occurrences[process.local_process_id],
                )
            )
        return tuple(outcomes)

    def _apply_process_decision(
        self,
        conversation_id: str,
        process: ProcessAssessment,
        identity: ProcessIdentityResolution,
        decision,
        *,
        conversation_evidence_ids: tuple[str, ...],
        occurrence_index: int,
    ) -> ActionLifecycleOutcome:
        if not decision.mutation_authorized:
            if decision.reason_code is MaterializationReasonCode.RESOLVED_BEFORE_MATERIALIZATION:
                status = ActionLifecycleOutcomeStatus.RESOLVED_BEFORE_MATERIALIZATION
            elif decision.operation is MaterializationOperation.DEFER:
                status = ActionLifecycleOutcomeStatus.DEFERRED
            else:
                status = ActionLifecycleOutcomeStatus.NO_CHANGE
            return self._outcome(
                conversation_id,
                status,
                action_id=decision.target_action_id,
                policy_decision=(
                    PolicyDecisionType.DEFER
                    if decision.operation is MaterializationOperation.DEFER
                    else None
                ),
                local_process_id=process.local_process_id,
                reason_code=decision.reason_code.value,
                stage="materialization",
            )

        try:
            # Re-read immediately before applying so a preceding process or a
            # user mutation observed on this connection is re-evaluated.
            current_actions = tuple(
                self.repository.list_actions_for_conversation(conversation_id)
            )
            refreshed = decide_materialization(
                process,
                identity,
                current_actions,
                conversation_id=conversation_id,
            )
            if not refreshed.mutation_authorized:
                return self._outcome(
                    conversation_id,
                    ActionLifecycleOutcomeStatus.DEFERRED
                    if refreshed.operation is MaterializationOperation.DEFER
                    else ActionLifecycleOutcomeStatus.NO_CHANGE,
                    action_id=refreshed.target_action_id,
                    policy_decision=(
                        PolicyDecisionType.DEFER
                        if refreshed.operation is MaterializationOperation.DEFER
                        else None
                    ),
                    local_process_id=process.local_process_id,
                    reason_code=refreshed.reason_code.value,
                    stage="materialization",
                )
            decision = refreshed
            replay_key = _replay_key(
                conversation_id,
                process,
                identity,
                decision,
                conversation_evidence_ids=conversation_evidence_ids,
                occurrence_index=occurrence_index,
            )
            committed_action_id = self._committed_action_id(replay_key, current_actions)
            if committed_action_id is not None:
                return self._outcome(
                    conversation_id,
                    ActionLifecycleOutcomeStatus.NO_CHANGE,
                    action_id=committed_action_id,
                    policy_decision=PolicyDecisionType.ALLOW,
                    local_process_id=process.local_process_id,
                    reason_code="replay_already_committed",
                    stage="materialization",
                )
            now = self._now()
            evidence = tuple(
                EvidenceReference(
                    evidence_id,
                    EvidenceReferenceKind.MESSAGE,
                    conversation_id,
                )
                for evidence_id in process.supporting_evidence_ids
            )
            provenance = ActionProvenance(
                reason=f"D3 materialization policy: {decision.reason_code.value}.",
                reason_code=decision.reason_code.value,
                metadata={
                    "policy": D3_POLICY_VERSION,
                    "local_process_id": process.local_process_id,
                    "terminal_status": process.terminal_status.value,
                    "next_step_owner": process.next_step_owner.value,
                    "reply_completeness": process.reply_completeness.value,
                    "unresolved_requirement_count": str(len(process.unresolved_requirements)),
                    D3_REPLAY_KEY_METADATA: replay_key,
                },
            )
            if decision.operation is MaterializationOperation.CREATE:
                action = Action(
                    action_id=self.action_id_factory(),
                    conversation_id=conversation_id,
                    lifecycle_state=decision.resulting_state,
                    goal=process.goal,
                    resolution_description=process.resolution_condition,
                    created_at=now,
                    updated_at=now,
                    supporting_evidence=evidence,
                )
                event = ActionEvent(
                    event_id=self.event_id_factory(),
                    action_id=action.action_id,
                    conversation_id=conversation_id,
                    event_type=ActionEventType.CREATED,
                    occurred_at=now,
                    origin=ActionOrigin.MODEL_PLUS_APPLICATION_POLICY,
                    provenance=provenance,
                    resulting_state=action.lifecycle_state,
                    supporting_evidence=evidence,
                )
                self.repository.create_action_with_event(action, event)
                return self._outcome(
                    conversation_id,
                    ActionLifecycleOutcomeStatus.CREATED,
                    action_id=action.action_id,
                    policy_decision=PolicyDecisionType.ALLOW,
                    local_process_id=process.local_process_id,
                    reason_code=decision.reason_code.value,
                    stage="materialization",
                )

            current = next(
                (item for item in current_actions if item.action_id == decision.target_action_id),
                None,
            )
            if current is None:
                return self._outcome(
                    conversation_id,
                    ActionLifecycleOutcomeStatus.DEFERRED,
                    policy_decision=PolicyDecisionType.DEFER,
                    local_process_id=process.local_process_id,
                    reason_code="target_action_not_found",
                    stage="materialization",
                )
            merged_evidence = self._merge_evidence(current.supporting_evidence, evidence)
            updated = Action(
                action_id=current.action_id,
                conversation_id=current.conversation_id,
                lifecycle_state=decision.resulting_state,
                goal=current.goal,
                resolution_description=current.resolution_description,
                due_at=current.due_at,
                created_at=current.created_at,
                updated_at=now,
                supporting_evidence=merged_evidence,
            )
            event = ActionEvent(
                event_id=self.event_id_factory(),
                action_id=current.action_id,
                conversation_id=current.conversation_id,
                event_type=ActionEventType.STATE_TRANSITIONED,
                occurred_at=now,
                origin=ActionOrigin.MODEL_PLUS_APPLICATION_POLICY,
                provenance=provenance,
                previous_state=current.lifecycle_state,
                resulting_state=updated.lifecycle_state,
                supporting_evidence=evidence,
            )
            self.repository.update_action_with_event(updated, event)
            return self._outcome(
                conversation_id,
                ActionLifecycleOutcomeStatus.UPDATED,
                action_id=current.action_id,
                policy_decision=PolicyDecisionType.ALLOW,
                local_process_id=process.local_process_id,
                reason_code=decision.reason_code.value,
                stage="materialization",
            )
        except Exception as exc:
            return self._runtime_failure(
                conversation_id,
                ActionLifecycleOutcomeStatus.PERSISTENCE_FAILED,
                exc,
                action_id=identity.target_action_id,
                local_process_id=process.local_process_id,
                stage="materialization",
            )

    def _committed_action_id(
        self, replay_key: str, actions: tuple[Action, ...]
    ) -> str | None:
        for action in actions:
            for event in self.repository.list_action_events(action.action_id):
                if event.provenance.metadata.get(D3_REPLAY_KEY_METADATA) == replay_key:
                    return action.action_id
        return None

    @classmethod
    def _interpretation_failure(cls, conversation_id, exc):
        diagnostic = getattr(exc, "diagnostic", None)
        return cls._outcome(
            conversation_id,
            ActionLifecycleOutcomeStatus.INTERPRETATION_FAILED,
            error_category=(
                getattr(diagnostic, "category", None)
                or getattr(exc, "category", None)
                or exc.__class__.__name__.lower()
            ),
            stage=(
                getattr(getattr(diagnostic, "stage", None), "value", None)
                if diagnostic is not None
                else None
            ),
            field_path=getattr(diagnostic, "field_path", None),
        )

    @classmethod
    def _runtime_failure(
        cls,
        conversation_id,
        status,
        exc,
        *,
        action_id=None,
        local_process_id=None,
        stage=None,
    ):
        return cls._outcome(
            conversation_id,
            status,
            action_id=action_id,
            error_category=getattr(exc, "category", exc.__class__.__name__.lower()),
            local_process_id=local_process_id,
            stage=stage,
        )

    @staticmethod
    def _outcome(
        conversation_id,
        status,
        *,
        action_id=None,
        policy_decision=None,
        error_category=None,
        local_process_id=None,
        reason_code=None,
        stage=None,
        field_path=None,
    ):
        return ActionLifecycleOutcome(
            conversation_id=conversation_id,
            status=status,
            action_id=action_id,
            policy_decision=policy_decision,
            error_category=error_category,
            local_process_id=local_process_id,
            reason_code=reason_code,
            stage=stage,
            field_path=field_path,
        )


def _message_is_meaningful(message) -> bool:
    return bool(message.subject.strip() or message.body.strip())


def _replay_key(
    conversation_id,
    process,
    identity,
    decision,
    *,
    conversation_evidence_ids=(),
    occurrence_index: int = 0,
) -> str:
    """Fingerprint one materialization without ephemeral model identifiers."""

    payload = {
        "conversation_id": conversation_id,
        "evidence_snapshot": tuple(conversation_evidence_ids),
        "operation": decision.operation.value,
        "target_action_id": identity.target_action_id,
        "resulting_state": decision.resulting_state.value,
        "goal": process.goal,
        "resolution_condition": process.resolution_condition,
        "terminal_status": process.terminal_status.value,
        "next_step_owner": process.next_step_owner.value,
        "reply_completeness": process.reply_completeness.value,
        "unresolved_requirements": tuple(sorted(process.unresolved_requirements)),
        "supporting_evidence_ids": tuple(sorted(process.supporting_evidence_ids)),
        "occurrence_index": occurrence_index,
        "policy": D3_POLICY_VERSION,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _replay_occurrences(processes) -> dict[str, int]:
    """Assign deterministic occurrence indexes to duplicate semantic facts."""

    canonical = {
        process.local_process_id: _process_fingerprint(process)
        for process in processes
    }
    counters: dict[str, int] = {}
    result: dict[str, int] = {}
    for local_id, fingerprint in sorted(canonical.items(), key=lambda item: (item[1], item[0])):
        result[local_id] = counters.get(fingerprint, 0)
        counters[fingerprint] = result[local_id] + 1
    return result


def _process_fingerprint(process) -> str:
    payload = {
        "goal": process.goal,
        "resolution_condition": process.resolution_condition,
        "terminal_status": process.terminal_status.value,
        "next_step_owner": process.next_step_owner.value,
        "reply_completeness": process.reply_completeness.value,
        "unresolved_requirements": tuple(sorted(process.unresolved_requirements)),
        "supporting_evidence_ids": tuple(sorted(process.supporting_evidence_ids)),
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def create_configured_d3_action_lifecycle_service(
    store: SQLiteStore,
    *,
    provider: str | None = None,
    model_client=None,
    **service_kwargs,
) -> D3ActionLifecycleService:
    """Compose D3 dependencies without calling a provider during construction."""

    from llm.action_semantics import create_action_semantics_model

    model = create_action_semantics_model(provider, client=model_client)
    return D3ActionLifecycleService(
        store,
        ActionSemanticsInterpreter(model),
        **service_kwargs,
    )


__all__ = [
    "D3ActionLifecycleService",
    "D3_POLICY_VERSION",
    "D3_REPLAY_KEY_METADATA",
    "create_configured_d3_action_lifecycle_service",
]
