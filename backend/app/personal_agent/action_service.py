"""Provider-neutral Personal Agent projection and Action commands."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Callable

from models.action import (
    Action,
    ActionLifecycleState,
    ActionOrigin,
    ActionProvenance,
    UserOverride,
    UserOverrideType,
)
from services.action_lifecycle import (
    ActionLifecycleOutcome,
    ActionLifecycleOutcomeStatus,
    ActionLifecycleService,
)
from storage.action_repository import ActionRepository
from storage.sqlite_store import SQLiteStore


class PersonalActionResultStatus(str, Enum):
    """Typed outcomes exposed to the channel-neutral Personal Agent boundary."""

    LIST_SUCCESS = "list_success"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    NOT_FOUND = "not_found"
    REJECTED = "rejected"
    NO_CHANGE = "no_change"
    PERSISTENCE_FAILED = "persistence_failed"


@dataclass(frozen=True)
class PersonalActionProjection:
    """The compact, truthful user-facing projection of one persisted Action."""

    action_id: str
    goal: str
    lifecycle_state: ActionLifecycleState
    due_at: date | datetime | None
    resolution_description: str | None = None


@dataclass(frozen=True)
class PersonalActionResult:
    status: PersonalActionResultStatus
    actions: tuple[PersonalActionProjection, ...] = ()
    action_id: str | None = None
    outcome: ActionLifecycleOutcome | None = None
    error_category: str | None = None


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class PersonalActionService:
    """Application boundary for H4 Action reads and explicit user commands.

    This service owns projection ordering and command translation only.  It
    never writes Action tables directly; mutations go through the accepted
    ActionLifecycleService and its policy/repository boundaries.
    """

    def __init__(
        self,
        db_path: str | Path,
        *,
        lifecycle_factory: Callable[[SQLiteStore], ActionLifecycleService] | None = None,
        clock: Callable[[], datetime] = _utc_now,
    ):
        self.db_path = Path(db_path)
        self._clock = clock
        self._lifecycle_factory = lifecycle_factory or (
            lambda store: ActionLifecycleService(store, None, clock=self._clock)
        )

    def list_active_actions(self) -> PersonalActionResult:
        try:
            with SQLiteStore(self.db_path) as store:
                actions = ActionRepository(store).list_active_actions()
        except Exception as exc:
            return PersonalActionResult(
                PersonalActionResultStatus.PERSISTENCE_FAILED,
                error_category=exc.__class__.__name__.lower(),
            )
        ordered = sorted(actions, key=self._ordering_key)
        return PersonalActionResult(
            PersonalActionResultStatus.LIST_SUCCESS,
            actions=tuple(self._project(action) for action in ordered),
        )

    def render_active_actions(self) -> str:
        result = self.list_active_actions()
        if result.status is not PersonalActionResultStatus.LIST_SUCCESS:
            return "Unable to load persisted Actions right now."
        if not result.actions:
            return "No active Actions are currently persisted."
        lines = [f"Actions: {len(result.actions)}"]
        for index, action in enumerate(result.actions, start=1):
            lines.append(f"{index}. [{action.lifecycle_state.value}] {action.goal}")
            if action.due_at is not None:
                lines.append(f"   Due: {self._format_due(action.due_at)}")
            lines.append(f"   ID: {action.action_id}")
        return "\n".join(lines)

    def complete_action(self, action_id: str) -> PersonalActionResult:
        return self._apply_override(action_id, UserOverrideType.MARK_COMPLETED)

    def cancel_action(self, action_id: str) -> PersonalActionResult:
        return self._apply_override(action_id, UserOverrideType.CANCEL_ACTION)

    def _apply_override(self, action_id: str, override_type: UserOverrideType) -> PersonalActionResult:
        if not isinstance(action_id, str) or not action_id.strip():
            return PersonalActionResult(PersonalActionResultStatus.NOT_FOUND, action_id=action_id)
        action_id = action_id.strip()
        try:
            with SQLiteStore(self.db_path) as store:
                repository = ActionRepository(store)
                current = repository.get_action(action_id)
                if current is None:
                    return PersonalActionResult(
                        PersonalActionResultStatus.NOT_FOUND, action_id=action_id
                    )
                resulting_state = (
                    ActionLifecycleState.COMPLETED
                    if override_type is UserOverrideType.MARK_COMPLETED
                    else ActionLifecycleState.CANCELLED
                )
                override = UserOverride(
                    override_type=override_type,
                    occurred_at=self._clock(),
                    action_id=current.action_id,
                    resulting_state=resulting_state,
                    reason=ActionProvenance(
                        "Explicit Personal Agent user command.",
                        "personal_agent_user_override",
                        {"command": override_type.value},
                    ),
                )
                lifecycle = self._lifecycle_factory(store)
                outcome = lifecycle.apply_user_override(override)
        except Exception as exc:
            return PersonalActionResult(
                PersonalActionResultStatus.PERSISTENCE_FAILED,
                action_id=action_id,
                error_category=exc.__class__.__name__.lower(),
            )
        return self._map_outcome(outcome, action_id, resulting_state)

    @staticmethod
    def _map_outcome(
        outcome: ActionLifecycleOutcome,
        action_id: str,
        resulting_state: ActionLifecycleState,
    ) -> PersonalActionResult:
        if outcome.status is ActionLifecycleOutcomeStatus.UPDATED:
            status = (
                PersonalActionResultStatus.COMPLETED
                if resulting_state is ActionLifecycleState.COMPLETED
                else PersonalActionResultStatus.CANCELLED
            )
        elif outcome.status is ActionLifecycleOutcomeStatus.NO_CHANGE:
            status = PersonalActionResultStatus.NO_CHANGE
        elif outcome.status is ActionLifecycleOutcomeStatus.PERSISTENCE_FAILED:
            status = PersonalActionResultStatus.PERSISTENCE_FAILED
        else:
            status = PersonalActionResultStatus.REJECTED
        return PersonalActionResult(status, action_id=action_id, outcome=outcome)

    @staticmethod
    def _project(action: Action) -> PersonalActionProjection:
        return PersonalActionProjection(
            action_id=action.action_id,
            goal=action.goal,
            lifecycle_state=action.lifecycle_state,
            due_at=action.due_at,
            resolution_description=action.resolution_description,
        )

    @staticmethod
    def _ordering_key(action: Action):
        state_order = {
            ActionLifecycleState.NEEDS_USER_ACTION: 0,
            ActionLifecycleState.WAITING_FOR_OTHER_PARTY: 1,
        }
        due_missing = action.due_at is None
        due_value = action.due_at.isoformat() if action.due_at is not None else ""
        return (
            state_order.get(action.lifecycle_state, 99),
            due_missing,
            due_value,
            action.created_at.isoformat(),
            action.action_id,
        )

    @staticmethod
    def _format_due(value: date | datetime) -> str:
        # Action normalizes aware datetimes to UTC while preserving date-only
        # values as date objects; formatting never fabricates a time.
        return value.isoformat()


__all__ = [
    "PersonalActionProjection",
    "PersonalActionResult",
    "PersonalActionResultStatus",
    "PersonalActionService",
]
