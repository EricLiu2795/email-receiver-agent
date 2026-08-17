"""Runtime composition for the H4 Action lifecycle.

This application service coordinates accepted interpretation, policy, and
persistence boundaries.  It contains no email-semantic rules and no SQL.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
import hashlib
import json
from typing import Callable
from uuid import uuid4

from models.action import (
    Action,
    ActionEvent,
    ActionEventType,
    ActionLifecycleState,
    ActionOperationType,
    ActionOrigin,
    ActionProvenance,
    DueDateOperation,
    EvidenceReference,
    HydrationCompletenessInput,
    PolicyDecision,
    PolicyDecisionType,
    TransitionRecommendation,
    TransitionRecommendationKind,
    UserOverride,
)
from services.action_interpretation import (
    ActionInterpretationService,
    ConversationEvidencePack,
)
from services.action_transition_policy import (
    ActionEvidenceFacts,
    ActionPolicyContext,
    ActionPolicyInput,
    evaluate_action_transition,
)
from services.conversation_hydration import HydrationOutcome
from storage.action_repository import ActionRepository
from storage.sqlite_store import SQLiteStore


REPLAY_KEY_METADATA = "runtime_replay_key"


class ActionLifecycleOutcomeStatus(str, Enum):
    CREATED = "created"
    UPDATED = "updated"
    DEFERRED = "deferred"
    REJECTED = "rejected"
    NO_MATCH = "no_match"
    INTERPRETATION_FAILED = "interpretation_failed"
    POLICY_FAILED = "policy_failed"
    PERSISTENCE_FAILED = "persistence_failed"
    NO_CHANGE = "no_change"
    DORMANT = "dormant"
    NO_PROCESS = "no_process"
    RESOLVED_BEFORE_MATERIALIZATION = "resolved_before_materialization"


@dataclass(frozen=True)
class ActionLifecycleOutcome:
    conversation_id: str
    status: ActionLifecycleOutcomeStatus
    action_id: str | None = None
    policy_decision: PolicyDecisionType | None = None
    error_category: str | None = None
    local_process_id: str | None = None
    reason_code: str | None = None
    stage: str | None = None
    field_path: str | None = None


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _action_id() -> str:
    return f"action_{uuid4().hex}"


def _event_id() -> str:
    return f"action_event_{uuid4().hex}"


def _due_payload(update):
    if update is None:
        return None
    value = update.due_at
    if isinstance(value, datetime):
        encoded = value.astimezone(timezone.utc).isoformat()
    elif value is not None:
        encoded = value.isoformat()
    else:
        encoded = None
    return {"operation": update.operation.value, "value": encoded}


class ActionLifecycleService:
    """Compose interpretation, policy, and atomic Action persistence."""

    def __init__(
        self,
        store: SQLiteStore,
        interpreter: ActionInterpretationService | None = None,
        *,
        repository: ActionRepository | None = None,
        policy_evaluator: Callable[[ActionPolicyInput], PolicyDecision] = evaluate_action_transition,
        clock: Callable[[], datetime] = _utc_now,
        action_id_factory: Callable[[], str] = _action_id,
        event_id_factory: Callable[[], str] = _event_id,
    ):
        self.store = store
        self.interpreter = interpreter
        self.repository = repository or ActionRepository(store)
        self.policy_evaluator = policy_evaluator
        self.clock = clock
        self.action_id_factory = action_id_factory
        self.event_id_factory = event_id_factory

    def persist_hydration_outcome(self, outcome: HydrationOutcome) -> bool:
        """Persist one meaningful current hydration result; return whether stored."""
        if outcome.status in {"already_attempted", "missing_conversation"}:
            return False
        status = {
            "hydrated": "complete" if outcome.complete is True else "incomplete",
            "unsupported": "unsupported",
            "missing_provider_conversation_id": "missing_reference",
            "failed": "failed",
        }.get(outcome.status, "unknown")
        completeness = HydrationCompletenessInput(
            complete=outcome.complete if outcome.status == "hydrated" else None,
            chronology_complete=outcome.complete if outcome.status == "hydrated" else None,
            skipped_evidence_count=(
                outcome.skipped_message_count if outcome.status == "hydrated" else None
            ),
            observed_at=self._now(),
        )
        self.repository.upsert_hydration_status(
            outcome.conversation_id, completeness, status=status
        )
        return True

    def process_conversation(
        self,
        conversation_id: str,
        requires_action_by_message: dict[str, bool] | None = None,
    ) -> ActionLifecycleOutcome:
        conversation = self.store.get_conversation(conversation_id)
        if conversation is None:
            return ActionLifecycleOutcome(conversation_id, ActionLifecycleOutcomeStatus.NO_CHANGE)
        try:
            all_actions = self.repository.list_actions_for_conversation(conversation_id)
            active = self.repository.list_active_actions_for_conversation(conversation_id)
            active_ids = {action.action_id for action in active}
            terminal = tuple(action for action in all_actions if action.action_id not in active_ids)
            hydration_record = self.repository.get_hydration_status(conversation_id)
            pack = ConversationEvidencePack(
                conversation_id=conversation_id,
                messages=conversation.messages,
                active_actions=tuple(active),
                terminal_actions=terminal,
                requires_action_by_message=requires_action_by_message or {},
                hydration=hydration_record.completeness if hydration_record else None,
            )
        except Exception as exc:
            return self._failure(conversation_id, ActionLifecycleOutcomeStatus.PERSISTENCE_FAILED, exc)

        try:
            if self.interpreter is None:
                return self._failure(
                    conversation_id,
                    ActionLifecycleOutcomeStatus.INTERPRETATION_FAILED,
                    RuntimeError("Action interpretation is unavailable."),
                )
            interpretation = self.interpreter.interpret(pack)
        except Exception as exc:
            return self._failure(
                conversation_id, ActionLifecycleOutcomeStatus.INTERPRETATION_FAILED, exc
            )
        if interpretation.safe_failure:
            return ActionLifecycleOutcome(
                conversation_id,
                ActionLifecycleOutcomeStatus.INTERPRETATION_FAILED,
                error_category=interpretation.error_category,
            )

        current = None
        if interpretation.recommendation.target_action_id is not None:
            current = next(
                (item for item in all_actions if item.action_id == interpretation.recommendation.target_action_id),
                None,
            )
        policy_hydration = (
            hydration_record.completeness
            if hydration_record is not None
            else HydrationCompletenessInput(None, None, None, None)
        )
        policy_input = ActionPolicyInput(
            context=ActionPolicyContext(
                current_action=current,
                conversation_id=conversation_id,
                available_actions=tuple(all_actions),
            ),
            recommendation=interpretation.recommendation,
            evidence=interpretation.evidence,
            hydration=policy_hydration,
        )
        try:
            decision = self.policy_evaluator(policy_input)
        except Exception as exc:
            return self._failure(conversation_id, ActionLifecycleOutcomeStatus.POLICY_FAILED, exc)

        if interpretation.recommendation.kind is TransitionRecommendationKind.NO_CONFIDENT_MATCH:
            return ActionLifecycleOutcome(
                conversation_id,
                ActionLifecycleOutcomeStatus.NO_MATCH,
                policy_decision=decision.decision,
            )
        if decision.decision is PolicyDecisionType.DEFER:
            return ActionLifecycleOutcome(
                conversation_id,
                ActionLifecycleOutcomeStatus.DEFERRED,
                action_id=interpretation.recommendation.target_action_id,
                policy_decision=decision.decision,
            )
        if decision.decision is PolicyDecisionType.REJECT or not decision.mutation_authorized:
            return ActionLifecycleOutcome(
                conversation_id,
                ActionLifecycleOutcomeStatus.REJECTED,
                action_id=interpretation.recommendation.target_action_id,
                policy_decision=decision.decision,
            )
        return self._apply_decision(
            conversation_id,
            decision,
            interpretation.action_goal,
            interpretation.resolution_description,
            current,
            all_actions,
        )

    def apply_user_override(self, override: UserOverride) -> ActionLifecycleOutcome:
        """Apply explicit user authority through H4B4 without model interpretation."""
        if override.action_id is None:
            raise ValueError("A mutation UserOverride must identify an Action.")
        try:
            current = self.repository.get_action(override.action_id)
            if current is None:
                return ActionLifecycleOutcome(
                    "unknown", ActionLifecycleOutcomeStatus.REJECTED,
                    action_id=override.action_id,
                )
            all_actions = self.repository.list_actions_for_conversation(current.conversation_id)
            hydration_record = self.repository.get_hydration_status(current.conversation_id)
        except Exception as exc:
            return self._failure("unknown", ActionLifecycleOutcomeStatus.PERSISTENCE_FAILED, exc)
        try:
            recommendation = TransitionRecommendation(
                recommendation_id=override.recommendation_id or f"user-override-{self.event_id_factory()}",
                kind=TransitionRecommendationKind.NO_CONFIDENT_MATCH,
                provenance=override.reason or ActionProvenance("Explicit user override."),
                origin=ActionOrigin.USER,
            )
            policy_input = ActionPolicyInput(
                context=ActionPolicyContext(
                    current_action=current,
                    conversation_id=current.conversation_id,
                    available_actions=tuple(all_actions),
                ),
                recommendation=recommendation,
                evidence=ActionEvidenceFacts(),
                hydration=(
                    hydration_record.completeness
                    if hydration_record else HydrationCompletenessInput(None, None, None, None)
                ),
                user_override=override,
            )
            decision = self.policy_evaluator(policy_input)
        except Exception as exc:
            return self._failure(
                current.conversation_id, ActionLifecycleOutcomeStatus.POLICY_FAILED, exc,
                current.action_id,
            )
        if decision.decision is not PolicyDecisionType.ALLOW or not decision.mutation_authorized:
            status = (
                ActionLifecycleOutcomeStatus.DEFERRED
                if decision.decision is PolicyDecisionType.DEFER
                else ActionLifecycleOutcomeStatus.REJECTED
            )
            return ActionLifecycleOutcome(
                current.conversation_id, status, current.action_id, decision.decision
            )
        return self._apply_decision(
            current.conversation_id,
            decision,
            None,
            None,
            current,
            all_actions,
            user_override=override,
        )

    def _apply_decision(
        self,
        conversation_id: str,
        decision: PolicyDecision,
        action_goal: str | None,
        resolution_description: str | None,
        current: Action | None,
        all_actions: list[Action],
        user_override: UserOverride | None = None,
    ) -> ActionLifecycleOutcome:
        try:
            replay_key = self._replay_key(conversation_id, decision, current)
            if self._was_committed(replay_key, all_actions):
                return ActionLifecycleOutcome(
                    conversation_id,
                    ActionLifecycleOutcomeStatus.NO_CHANGE,
                    action_id=current.action_id if current else None,
                    policy_decision=decision.decision,
                )
            now = user_override.occurred_at if user_override is not None else self._now()
            provenance = user_override.reason if user_override and user_override.reason else decision.provenance
            provenance_metadata = {
                **dict(provenance.metadata),
                REPLAY_KEY_METADATA: replay_key,
            }
            if decision.recommendation_id is not None:
                provenance_metadata["recommendation_id"] = decision.recommendation_id
            provenance = ActionProvenance(
                provenance.reason,
                provenance.reason_code,
                provenance_metadata,
            )
            if decision.operation.kind is ActionOperationType.CREATE:
                if not action_goal:
                    return ActionLifecycleOutcome(
                        conversation_id,
                        ActionLifecycleOutcomeStatus.INTERPRETATION_FAILED,
                        error_category="missing_action_goal",
                    )
                action = Action(
                    action_id=self.action_id_factory(),
                    conversation_id=conversation_id,
                    lifecycle_state=decision.operation.resulting_state,
                    goal=action_goal,
                    resolution_description=resolution_description,
                    due_at=self._apply_due(None, decision.due_date_update),
                    created_at=now,
                    updated_at=now,
                    supporting_evidence=decision.supporting_evidence,
                )
                event = ActionEvent(
                    event_id=self.event_id_factory(),
                    action_id=action.action_id,
                    conversation_id=conversation_id,
                    event_type=ActionEventType.CREATED,
                    occurred_at=now,
                    origin=decision.origin,
                    provenance=provenance,
                    resulting_state=action.lifecycle_state,
                    supporting_evidence=decision.supporting_evidence,
                    due_date_update=decision.due_date_update,
                )
                self.repository.create_action_with_event(action, event)
                return ActionLifecycleOutcome(
                    conversation_id,
                    ActionLifecycleOutcomeStatus.CREATED,
                    action.action_id,
                    decision.decision,
                )

            if current is None:
                return ActionLifecycleOutcome(
                    conversation_id,
                    ActionLifecycleOutcomeStatus.REJECTED,
                    policy_decision=PolicyDecisionType.REJECT,
                )
            new_state = decision.operation.resulting_state or current.lifecycle_state
            new_due = self._apply_due(current.due_at, decision.due_date_update)
            if new_state == current.lifecycle_state and new_due == current.due_at:
                return ActionLifecycleOutcome(
                    conversation_id,
                    ActionLifecycleOutcomeStatus.NO_CHANGE,
                    current.action_id,
                    decision.decision,
                )
            evidence = self._merge_evidence(current.supporting_evidence, decision.supporting_evidence)
            updated = Action(
                action_id=current.action_id,
                conversation_id=current.conversation_id,
                lifecycle_state=new_state,
                goal=current.goal,
                resolution_description=current.resolution_description,
                due_at=new_due,
                created_at=current.created_at,
                updated_at=now,
                supporting_evidence=evidence,
            )
            event_type = (
                ActionEventType.USER_OVERRIDE
                if user_override is not None
                else ActionEventType.DUE_DATE_UPDATED
                if new_state == current.lifecycle_state and decision.due_date_update is not None
                else ActionEventType.STATE_TRANSITIONED
            )
            event = ActionEvent(
                event_id=self.event_id_factory(),
                action_id=current.action_id,
                conversation_id=current.conversation_id,
                event_type=event_type,
                occurred_at=now,
                origin=decision.origin,
                provenance=provenance,
                previous_state=current.lifecycle_state,
                resulting_state=new_state,
                supporting_evidence=decision.supporting_evidence,
                due_date_update=decision.due_date_update,
            )
            self.repository.update_action_with_event(updated, event)
            return ActionLifecycleOutcome(
                conversation_id,
                ActionLifecycleOutcomeStatus.UPDATED,
                current.action_id,
                decision.decision,
            )
        except Exception as exc:
            return self._failure(
                conversation_id,
                ActionLifecycleOutcomeStatus.PERSISTENCE_FAILED,
                exc,
                current.action_id if current else None,
            )

    def _was_committed(self, replay_key: str, actions: list[Action]) -> bool:
        for action in actions:
            for event in self.repository.list_action_events(action.action_id):
                if event.provenance.metadata.get(REPLAY_KEY_METADATA) == replay_key:
                    return True
        return False

    @staticmethod
    def _replay_key(conversation_id: str, decision: PolicyDecision, current: Action | None) -> str:
        payload = {
            "conversation_id": conversation_id,
            "operation": decision.operation.kind.value,
            "target_action_id": current.action_id if current else None,
            "resulting_state": (
                decision.operation.resulting_state.value
                if decision.operation.resulting_state else None
            ),
            "due": _due_payload(decision.due_date_update),
            "evidence": sorted(
                (item.reference_id, item.kind.value, item.conversation_id)
                for item in decision.supporting_evidence
            ),
            "origin": decision.origin.value,
        }
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    @staticmethod
    def _apply_due(current, update):
        if update is None:
            return current
        return None if update.operation is DueDateOperation.CLEAR else update.due_at

    @staticmethod
    def _merge_evidence(existing, incoming) -> tuple[EvidenceReference, ...]:
        merged = list(existing)
        seen = {(item.reference_id, item.kind, item.conversation_id) for item in merged}
        for item in incoming:
            key = (item.reference_id, item.kind, item.conversation_id)
            if key not in seen:
                merged.append(item)
                seen.add(key)
        return tuple(merged)

    def _now(self) -> datetime:
        value = self.clock()
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Action lifecycle clock must return a timezone-aware datetime.")
        return value

    @staticmethod
    def _failure(conversation_id, status, exc, action_id=None):
        category = getattr(exc, "category", exc.__class__.__name__.lower())
        return ActionLifecycleOutcome(
            conversation_id,
            status,
            action_id=action_id,
            error_category=str(category),
        )


def create_configured_action_lifecycle_service(
    store: SQLiteStore,
    *,
    provider: str | None = None,
    model_client=None,
    **service_kwargs,
) -> ActionLifecycleService:
    """Compose production dependencies using the accepted LLM provider factory."""
    from llm.action_interpretation import create_action_interpretation_model

    model = create_action_interpretation_model(provider, client=model_client)
    return ActionLifecycleService(
        store,
        ActionInterpretationService(model),
        **service_kwargs,
    )


__all__ = [
    "ActionLifecycleOutcome",
    "ActionLifecycleOutcomeStatus",
    "ActionLifecycleService",
    "REPLAY_KEY_METADATA",
    "create_configured_action_lifecycle_service",
]
