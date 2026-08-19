"""Strict interpretation boundary for the staged H4-D3A semantic pipeline.

Provider clients return plain mappings.  This module is the application-owned
conformance boundary that converts them into provider-neutral semantic facts.
Validation failures are sanitized but retain the stage and exact field path;
they never fall back to legacy classification or authorize mutation.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timezone
from enum import Enum
from typing import Any

from llm.action_semantics import (
    ACTION_ACTIVATION_INSTRUCTIONS,
    MAX_EVIDENCE_IDS,
    MAX_MATCHES,
    MAX_PROCESSES,
    MAX_TEXT_CHARS,
    MAX_UNRESOLVED_REQUIREMENTS,
    ActionActivationRequest,
    ActionIdentityRequest,
    ProcessDiscoveryRequest,
)
from models.action import Action, HydrationCompletenessInput
from models.action_semantics import (
    ActivationAssessment,
    ActivationReasonCode,
    IdentityMatchKind,
    NextStepOwner,
    ProcessAssessment,
    ProcessIdentityMatch,
    ProcessTerminalStatus,
    ReplyCompleteness,
)
from models.normalized_email import NormalizedEmail
from services.action_semantics import (
    validate_activation_evidence_scope,
    validate_identity_evidence_scope,
    validate_process_evidence_scope,
)


class ActionSemanticsStage(str, Enum):
    ACTIVATION = "activation"
    PROCESS_DISCOVERY = "process_discovery"
    IDENTITY_MATCHING = "identity_matching"


@dataclass(frozen=True)
class ActionSemanticsDiagnostic:
    """Sanitized field-level failure metadata safe for runtime reporting.

    ``expected_constraint`` and ``observed_summary`` preserve why a value
    failed (allowed enum values, required keys, or observed type) without
    exposing credentials or private evidence bodies.
    """

    stage: ActionSemanticsStage
    category: str
    field_path: str | None = None
    expected_constraint: str | None = None
    observed_summary: str | None = None

    def __post_init__(self):
        object.__setattr__(self, "stage", ActionSemanticsStage(self.stage))
        if not isinstance(self.category, str) or not self.category.strip():
            raise ValueError("Diagnostic category must be non-empty text.")
        object.__setattr__(self, "category", self.category.strip())
        for name in ("field_path", "expected_constraint", "observed_summary"):
            value = getattr(self, name)
            if value is not None:
                if not isinstance(value, str) or not value.strip():
                    raise ValueError(f"Diagnostic {name} must be non-empty text or None.")
                object.__setattr__(self, name, value.strip())


class ActionSemanticsInterpretationError(ValueError):
    """Safe failure raised at a precise D3 model/application boundary."""

    def __init__(self, diagnostic: ActionSemanticsDiagnostic):
        self.diagnostic = diagnostic
        self.category = diagnostic.category
        suffix = f" field={diagnostic.field_path}" if diagnostic.field_path else ""
        super().__init__(f"{diagnostic.stage.value}:{diagnostic.category}{suffix}")


class ActionSemanticsInterpreter:
    """Build bounded stage requests and validate authoritative D3 facts."""

    def __init__(self, model):
        for method in (
            "generate_action_activation",
            "generate_process_discovery",
            "generate_action_identity",
        ):
            if not hasattr(model, method):
                raise TypeError(f"model must implement {method}.")
        self.model = model

    def assess_activation(
        self,
        conversation_id: str,
        message: NormalizedEmail,
    ) -> ActivationAssessment:
        stage = ActionSemanticsStage.ACTIVATION
        request = ActionActivationRequest(conversation_id, _message_payload(message))
        raw = self._call(stage, self.model.generate_action_activation, request)
        return self._validate_activation(raw, (message.id,))

    def assess_activation_window(
        self,
        conversation_id: str,
        messages: tuple[NormalizedEmail, ...],
        instructions: str | None = None,
    ) -> ActivationAssessment:
        """Experimental window-aware activation over a bounded evidence sequence.

        Uses the same strict output validation and evidence-scope rule as the
        single-message path; only the supplied evidence window differs.  The
        caller supplies the experimental window instruction explicitly.

        """
        stage = ActionSemanticsStage.ACTIVATION
        request = ActionActivationRequest(
            conversation_id,
            None,
            instructions or ACTION_ACTIVATION_INSTRUCTIONS,
            messages=tuple(_message_payload(item) for item in messages),
        )
        raw = self._call(stage, self.model.generate_action_activation, request)
        return self._validate_activation(raw, tuple(message.id for message in messages))

    @staticmethod
    def _validate_activation(raw, scope_ids) -> ActivationAssessment:
        stage = ActionSemanticsStage.ACTIVATION
        _exact_keys(
            raw,
            {
                "message_requires_user_action",
                "material_user_risk_present",
                "meaningful_user_process_initiation",
                "supporting_evidence_ids",
                "reason_codes",
            },
            stage,
            "activation",
        )
        requires = _boolean(raw["message_requires_user_action"], stage, "activation.message_requires_user_action")
        risk = _boolean(raw["material_user_risk_present"], stage, "activation.material_user_risk_present")
        initiation = _boolean(
            raw["meaningful_user_process_initiation"],
            stage,
            "activation.meaningful_user_process_initiation",
        )
        evidence = _text_list(
            raw["supporting_evidence_ids"],
            stage,
            "activation.supporting_evidence_ids",
            max_items=MAX_EVIDENCE_IDS,
            max_chars=512,
        )
        codes = _enum_list(
            raw["reason_codes"],
            ActivationReasonCode,
            stage,
            "activation.reason_codes",
            max_items=len(ActivationReasonCode),
        )
        if (requires or risk or initiation) and not evidence:
            _invalid(stage, "activation.supporting_evidence_ids")
        assessment = ActivationAssessment(requires, risk, initiation, evidence, codes)
        try:
            return validate_activation_evidence_scope(assessment, tuple(scope_ids))
        except ValueError:
            _invalid(stage, "activation.supporting_evidence_ids", "unknown_evidence")

    def discover_processes(
        self,
        conversation_id: str,
        messages: tuple[NormalizedEmail, ...],
        hydration: HydrationCompletenessInput | None,
    ) -> tuple[ProcessAssessment, ...]:
        stage = ActionSemanticsStage.PROCESS_DISCOVERY
        request = ProcessDiscoveryRequest(
            conversation_id,
            tuple(_message_payload(item) for item in messages),
            _hydration_payload(hydration),
        )
        raw = self._call(stage, self.model.generate_process_discovery, request)
        _exact_keys(raw, {"processes"}, stage, "process_discovery")
        rows = _object_list(raw["processes"], stage, "process_discovery.processes", MAX_PROCESSES)
        processes: list[ProcessAssessment] = []
        expected = {
            "local_process_id",
            "goal",
            "resolution_condition",
            "terminal_status",
            "next_step_owner",
            "reply_completeness",
            "unresolved_requirements",
            "supporting_evidence_ids",
        }
        for index, row in enumerate(rows):
            path = f"process_discovery.processes[{index}]"
            _exact_keys(row, expected, stage, path)
            process = ProcessAssessment(
                local_process_id=_text(row["local_process_id"], stage, f"{path}.local_process_id", 128),
                goal=_text(row["goal"], stage, f"{path}.goal", MAX_TEXT_CHARS),
                resolution_condition=_text(
                    row["resolution_condition"], stage, f"{path}.resolution_condition", MAX_TEXT_CHARS
                ),
                terminal_status=_enum(
                    row["terminal_status"], ProcessTerminalStatus, stage, f"{path}.terminal_status"
                ),
                next_step_owner=_enum(
                    row["next_step_owner"], NextStepOwner, stage, f"{path}.next_step_owner"
                ),
                reply_completeness=_enum(
                    row["reply_completeness"], ReplyCompleteness, stage, f"{path}.reply_completeness"
                ),
                unresolved_requirements=_text_list(
                    row["unresolved_requirements"],
                    stage,
                    f"{path}.unresolved_requirements",
                    max_items=MAX_UNRESOLVED_REQUIREMENTS,
                    max_chars=MAX_TEXT_CHARS,
                ),
                supporting_evidence_ids=_text_list(
                    row["supporting_evidence_ids"],
                    stage,
                    f"{path}.supporting_evidence_ids",
                    max_items=MAX_EVIDENCE_IDS,
                    max_chars=512,
                ),
            )
            processes.append(process)
        process_ids = [item.local_process_id for item in processes]
        if len(process_ids) != len(set(process_ids)):
            _invalid(stage, "process_discovery.processes[].local_process_id", "duplicate_value")
        try:
            return validate_process_evidence_scope(
                tuple(processes), tuple(message.id for message in messages)
            )
        except ValueError:
            _invalid(
                stage,
                "process_discovery.processes[].supporting_evidence_ids",
                "unknown_evidence",
            )

    def match_identities(
        self,
        conversation_id: str,
        messages: tuple[NormalizedEmail, ...],
        processes: tuple[ProcessAssessment, ...],
        existing_actions: tuple[Action, ...],
        hydration: HydrationCompletenessInput | None,
    ) -> tuple[ProcessIdentityMatch, ...]:
        stage = ActionSemanticsStage.IDENTITY_MATCHING
        if not existing_actions:
            raise ValueError("Identity matching must be skipped when no existing Actions exist.")
        request = ActionIdentityRequest(
            conversation_id=conversation_id,
            messages=tuple(_message_payload(item) for item in messages),
            processes=tuple(_process_payload(item) for item in processes),
            existing_actions=tuple(_action_payload(item) for item in existing_actions),
            hydration=_hydration_payload(hydration),
        )
        raw = self._call(stage, self.model.generate_action_identity, request)
        _exact_keys(raw, {"matches"}, stage, "identity_matching")
        rows = _object_list(raw["matches"], stage, "identity_matching.matches", MAX_MATCHES)
        expected = {
            "local_process_id",
            "kind",
            "target_action_id",
            "supporting_evidence_ids",
            "reason_code",
        }
        process_ids = {item.local_process_id for item in processes}
        action_ids = {item.action_id for item in existing_actions}
        matches: list[ProcessIdentityMatch] = []
        for index, row in enumerate(rows):
            path = f"identity_matching.matches[{index}]"
            _exact_keys(row, expected, stage, path)
            local_id = _text(row["local_process_id"], stage, f"{path}.local_process_id", 128)
            if local_id not in process_ids:
                _invalid(stage, f"{path}.local_process_id", "unknown_process")
            kind = _enum(row["kind"], IdentityMatchKind, stage, f"{path}.kind")
            target = _optional_text(row["target_action_id"], stage, f"{path}.target_action_id", 256)
            reason_code = _optional_text(
                row["reason_code"], stage, f"{path}.reason_code", 128
            )
            evidence = _text_list(
                row["supporting_evidence_ids"],
                stage,
                f"{path}.supporting_evidence_ids",
                max_items=MAX_EVIDENCE_IDS,
                max_chars=512,
            )
            if kind is IdentityMatchKind.EXISTING_ACTION and target not in action_ids:
                _invalid(stage, f"{path}.target_action_id", "unknown_action")
            if kind is not IdentityMatchKind.EXISTING_ACTION and target is not None:
                _invalid(stage, f"{path}.target_action_id")
            matches.append(
                ProcessIdentityMatch(
                    local_id,
                    kind,
                    target,
                    evidence,
                    reason_code,
                )
            )
        returned_ids = [item.local_process_id for item in matches]
        if len(returned_ids) != len(set(returned_ids)):
            _invalid(stage, "identity_matching.matches[].local_process_id", "duplicate_value")
        if set(returned_ids) != process_ids:
            _invalid(stage, "identity_matching.matches", "incomplete_process_coverage")
        try:
            return validate_identity_evidence_scope(
                tuple(matches), tuple(message.id for message in messages)
            )
        except ValueError:
            _invalid(
                stage,
                "identity_matching.matches[].supporting_evidence_ids",
                "unknown_evidence",
            )

    @staticmethod
    def _call(stage, method, request):
        try:
            raw = method(request)
        except ActionSemanticsInterpretationError:
            raise
        except Exception as exc:
            category = getattr(exc, "category", None) or "model_failure"
            raise ActionSemanticsInterpretationError(
                ActionSemanticsDiagnostic(stage, str(category))
            ) from exc
        if not isinstance(raw, Mapping):
            _invalid(stage, stage.value, "invalid_object")
        return raw


def _message_payload(message: NormalizedEmail) -> dict[str, Any]:
    if not isinstance(message, NormalizedEmail):
        raise TypeError("Message evidence must be NormalizedEmail.")
    return {
        "evidence_id": message.id,
        "direction": message.direction.value,
        "sender": message.from_email,
        "recipients": list(message.to),
        "subject": message.subject,
        "body": message.body,
        "received_at": message.received_at.isoformat(),
        "rfc_message_id": message.rfc_message_id,
        "in_reply_to": message.in_reply_to,
        "references": list(message.references),
    }


def _hydration_payload(value: HydrationCompletenessInput | None) -> dict[str, Any] | None:
    if value is None:
        return None
    return {
        "complete": value.complete,
        "chronology_complete": value.chronology_complete,
        "skipped_evidence_count": value.skipped_evidence_count,
        "observed_at": value.observed_at.isoformat() if value.observed_at else None,
    }


def _action_payload(action: Action) -> dict[str, Any]:
    due = None
    if isinstance(action.due_at, datetime):
        due = {"value": action.due_at.astimezone(timezone.utc).isoformat(), "precision": "datetime"}
    elif isinstance(action.due_at, date):
        due = {"value": action.due_at.isoformat(), "precision": "date"}
    return {
        "action_id": action.action_id,
        "conversation_id": action.conversation_id,
        "lifecycle_state": action.lifecycle_state.value,
        "goal": action.goal,
        "resolution_condition": action.resolution_condition,
        "due": due,
    }


def _process_payload(process: ProcessAssessment) -> dict[str, Any]:
    return {
        "local_process_id": process.local_process_id,
        "goal": process.goal,
        "resolution_condition": process.resolution_condition,
        "terminal_status": process.terminal_status.value,
        "next_step_owner": process.next_step_owner.value,
        "reply_completeness": process.reply_completeness.value,
        "unresolved_requirements": list(process.unresolved_requirements),
        "supporting_evidence_ids": list(process.supporting_evidence_ids),
    }


def _exact_keys(value, expected, stage, path):
    if not isinstance(value, Mapping):
        _invalid(stage, path, "invalid_object")
    actual = set(value)
    missing = sorted(expected - actual)
    if missing:
        _invalid(stage, f"{path}.{missing[0]}", "missing_field",
                 expected=",".join(sorted(expected)))
    unexpected = sorted(actual - expected)
    if unexpected:
        _invalid(stage, f"{path}.{unexpected[0]}", "unexpected_field",
                 expected=",".join(sorted(expected)), observed=unexpected[0])


def _object_list(value, stage, path, max_items):
    if not isinstance(value, list) or len(value) > max_items:
        _invalid(stage, path, "type_error", expected="array", observed=f"type={type(value).__name__}")
    for index, item in enumerate(value):
        if not isinstance(item, Mapping):
            _invalid(stage, f"{path}[{index}]", "invalid_object")
    return value


def _boolean(value, stage, path):
    if not isinstance(value, bool):
        _invalid(stage, path, "type_error", expected="boolean", observed=f"type={type(value).__name__}")
    return value


def _text(value, stage, path, max_chars):
    if not isinstance(value, str) or not value.strip() or len(value) > max_chars:
        _invalid(stage, path, "type_error", expected=f"non-empty string <= {max_chars}",
                 observed=f"type={type(value).__name__} len={len(value) if isinstance(value, str) else 'n/a'}")
    return value.strip()


def _optional_text(value, stage, path, max_chars):
    if value is None:
        return None
    return _text(value, stage, path, max_chars)


def _text_list(value, stage, path, *, max_items, max_chars):
    if not isinstance(value, list) or len(value) > max_items:
        _invalid(stage, path, "type_error", expected=f"array of strings <= {max_items}",
                 observed=f"type={type(value).__name__}")
    normalized = tuple(
        _text(item, stage, f"{path}[{index}]", max_chars)
        for index, item in enumerate(value)
    )
    if len(normalized) != len(set(normalized)):
        _invalid(stage, path, "duplicate_value", expected="unique items")
    return normalized


def _enum(value, enum_type, stage, path):
    try:
        return enum_type(value)
    except (TypeError, ValueError):
        _invalid(stage, path, "enum_error",
                 expected=",".join(item.value for item in enum_type),
                 observed=repr(value)[:120])


def _enum_list(value, enum_type, stage, path, *, max_items):
    if not isinstance(value, list) or len(value) > max_items:
        _invalid(stage, path, "type_error", expected=f"array <= {max_items}",
                 observed=f"type={type(value).__name__}")
    normalized = tuple(
        _enum(item, enum_type, stage, f"{path}[{index}]")
        for index, item in enumerate(value)
    )
    if len(normalized) != len(set(normalized)):
        _invalid(stage, path, "duplicate_value", expected="unique items")
    return normalized


def _invalid(stage, field_path, category="response_validation", expected=None, observed=None):
    raise ActionSemanticsInterpretationError(
        ActionSemanticsDiagnostic(stage, category, field_path, expected, observed)
    )


__all__ = [
    "ActionSemanticsDiagnostic",
    "ActionSemanticsInterpretationError",
    "ActionSemanticsInterpreter",
    "ActionSemanticsStage",
]