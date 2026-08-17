"""JSON loader for synthetic and local-only H4 Action dogfood cases."""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from typing import Any

from evaluation.action_dogfood.models import (
    AnnotationStatus,
    DogfoodCase,
    ExpectedAction,
    HumanDecisionProvenance,
)
from evaluation.action_dogfood.validator import DogfoodValidationError, validate_case, validate_dataset
from models.action import (
    Action,
    ActionLifecycleState,
    ActionProvenance,
    EvidenceReference,
    EvidenceReferenceKind,
    HydrationCompletenessInput,
    TransitionRecommendationKind,
)
from models.normalized_email import MessageDirection, NormalizedEmail
from models.action_semantics import NextStepOwner


SCHEMA_VERSION = 1
SCHEMA_VERSION_V2 = 2


def _text(record: dict[str, Any], field: str, *, optional: bool = False):
    value = record.get(field)
    if optional and value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise DogfoodValidationError(f"{field} must be non-empty text.")
    return value.strip()


def _deadline(value, field: str):
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != {"value", "precision"}:
        raise DogfoodValidationError(f"{field} must be null or {{value, precision}}.")
    raw_value = value.get("value")
    precision = value.get("precision")
    if not isinstance(raw_value, str) or not raw_value.strip():
        raise DogfoodValidationError(f"{field}.value must be non-empty text.")
    if precision == "date":
        try:
            return date.fromisoformat(raw_value)
        except ValueError as exc:
            raise DogfoodValidationError(f"{field} contains an invalid date.") from exc
    if precision == "datetime":
        try:
            parsed = datetime.fromisoformat(raw_value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise DogfoodValidationError(f"{field} contains an invalid datetime.") from exc
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise DogfoodValidationError(f"{field} datetime must be timezone-aware.")
        return parsed
    raise DogfoodValidationError(f"{field}.precision must be date or datetime.")


def _evidence(record: dict[str, Any], conversation_id: str) -> tuple[EvidenceReference, ...]:
    values = record.get("supporting_evidence", [])
    if not isinstance(values, list):
        raise DogfoodValidationError("supporting_evidence must be a list.")
    result = []
    for item in values:
        if not isinstance(item, str) or not item.strip():
            raise DogfoodValidationError("supporting_evidence IDs must be non-empty text.")
        result.append(EvidenceReference(item.strip(), EvidenceReferenceKind.MESSAGE, conversation_id))
    return tuple(result)


def _message(record: dict[str, Any], case_conversation_id: str) -> NormalizedEmail:
    if not isinstance(record, dict):
        raise DogfoodValidationError("Each message must be an object.")
    if record.get("conversation_id") != case_conversation_id:
        raise DogfoodValidationError("Every message must declare the case Conversation ID.")
    received_at = _deadline({"value": record.get("received_at"), "precision": "datetime"}, "received_at")
    try:
        return NormalizedEmail(
            id=_text(record, "id"),
            account=_text(record, "account"),
            provider=_text(record, "provider"),
            from_name=record.get("from_name", ""),
            from_email=_text(record, "from_email"),
            to=record.get("to", []),
            subject=record.get("subject", ""),
            received_at=received_at,
            body=record.get("body", ""),
            has_attachments=record.get("has_attachments", False),
            thread_id=record.get("thread_id"),
            labels=record.get("labels", []),
            direction=MessageDirection(record.get("direction", "unknown")),
            rfc_message_id=record.get("rfc_message_id"),
            in_reply_to=record.get("in_reply_to"),
            references=record.get("references", []),
            provider_conversation_id=record.get("provider_conversation_id"),
        )
    except (TypeError, ValueError) as exc:
        raise DogfoodValidationError(f"Invalid normalized message {record.get('id')!r}.") from exc


def _action(record: dict[str, Any], conversation_id: str) -> Action:
    if not isinstance(record, dict):
        raise DogfoodValidationError("Each initial Action must be an object.")
    if record.get("conversation_id") != conversation_id:
        raise DogfoodValidationError("Initial Action conversation_id must match the case.")
    try:
        return Action(
            action_id=_text(record, "action_id"),
            conversation_id=conversation_id,
            lifecycle_state=ActionLifecycleState(record.get("lifecycle_state")),
            goal=_text(record, "goal"),
            resolution_description=_text(record, "resolution_description", optional=True),
            due_at=_deadline(record.get("due_at"), "initial Action due_at"),
            created_at=_deadline({"value": record.get("created_at"), "precision": "datetime"}, "created_at"),
            updated_at=_deadline({"value": record.get("updated_at"), "precision": "datetime"}, "updated_at"),
            supporting_evidence=_evidence(record, conversation_id),
        )
    except (TypeError, ValueError) as exc:
        raise DogfoodValidationError(f"Invalid initial Action {record.get('action_id')!r}.") from exc


def _expected(record: dict[str, Any]) -> ExpectedAction:
    if not isinstance(record, dict):
        raise DogfoodValidationError("Each expected Action must be an object.")
    try:
        return ExpectedAction(
            expected_action_id=_text(record, "expected_action_id"),
            goal=_text(record, "goal"),
            resolution_description=_text(record, "resolution_description", optional=True),
            expected_lifecycle_state=(
                None if record.get("expected_lifecycle_state") is None
                else ActionLifecycleState(record["expected_lifecycle_state"])
            ),
            expected_deadline=_deadline(record.get("expected_deadline"), "expected_deadline"),
            supporting_evidence_ids=tuple(record.get("supporting_evidence_ids", [])),
            match_kind=TransitionRecommendationKind(record.get("match_kind")),
            initial_action_ref=record.get("initial_action_ref"),
            notes=record.get("notes"),
        )
    except (TypeError, ValueError) as exc:
        raise DogfoodValidationError(f"Invalid expected Action {record.get('expected_action_id')!r}.") from exc


_V2_EXPECTED_REQUIRED = frozenset({
    "expected_action_id", "goal", "resolution_condition", "lifecycle",
    "next_step_owner", "supporting_evidence_ids", "rationale",
})
_V2_EXPECTED_ALLOWED = _V2_EXPECTED_REQUIRED | frozenset({
    "expected_deadline", "match_kind", "initial_action_ref", "notes",
})


def _expected_v2(record: dict[str, Any]) -> ExpectedAction:
    if not isinstance(record, dict):
        raise DogfoodValidationError("Each expected Action must be an object.")
    missing = sorted(_V2_EXPECTED_REQUIRED - set(record))
    if missing:
        raise DogfoodValidationError(f"v2 expected Action is missing {missing[0]}.")
    unknown = sorted(set(record) - _V2_EXPECTED_ALLOWED)
    if unknown:
        raise DogfoodValidationError(f"v2 expected Action has unsupported field {unknown[0]}.")
    evidence = record.get("supporting_evidence_ids")
    if not isinstance(evidence, list):
        raise DogfoodValidationError("v2 supporting_evidence_ids must be a list.")
    try:
        lifecycle = ActionLifecycleState(record["lifecycle"])
        owner = NextStepOwner(record["next_step_owner"])
        match_kind = TransitionRecommendationKind(record.get("match_kind", "new_action"))
        return ExpectedAction(
            expected_action_id=_text(record, "expected_action_id"),
            goal=_text(record, "goal"),
            resolution_description=_text(record, "resolution_condition"),
            expected_lifecycle_state=lifecycle,
            expected_deadline=_deadline(record.get("expected_deadline"), "expected_deadline"),
            supporting_evidence_ids=tuple(evidence),
            match_kind=match_kind,
            initial_action_ref=record.get("initial_action_ref"),
            notes=record.get("notes"),
            resolution_condition=_text(record, "resolution_condition"),
            next_step_owner=owner,
            rationale=_text(record, "rationale"),
        )
    except (TypeError, ValueError) as exc:
        raise DogfoodValidationError(
            f"Invalid v2 expected Action {record.get('expected_action_id')!r}."
        ) from exc


def _hydration(record: Any) -> HydrationCompletenessInput | None:
    if record is None:
        return None
    if not isinstance(record, dict):
        raise DogfoodValidationError("hydration must be an object or null.")
    observed = record.get("observed_at")
    if observed is not None:
        observed = _deadline({"value": observed, "precision": "datetime"}, "hydration.observed_at")
    try:
        return HydrationCompletenessInput(
            complete=record.get("complete"),
            chronology_complete=record.get("chronology_complete"),
            skipped_evidence_count=record.get("skipped_evidence_count"),
            observed_at=observed,
        )
    except (TypeError, ValueError) as exc:
        raise DogfoodValidationError("Invalid hydration completeness context.") from exc


def _case_from_v1(record: dict[str, Any]) -> DogfoodCase:
    if not isinstance(record, dict):
        raise DogfoodValidationError("Dogfood case must be an object.")
    if record.get("schema_version") != SCHEMA_VERSION:
        raise DogfoodValidationError(f"Unsupported dogfood schema version: {record.get('schema_version')!r}.")
    conversation_id = _text(record, "conversation_id")
    try:
        case = DogfoodCase(
            case_id=_text(record, "case_id"),
            description=_text(record, "description"),
            conversation_id=conversation_id,
            messages=tuple(_message(item, conversation_id) for item in record.get("messages", [])),
            initial_actions=tuple(_action(item, conversation_id) for item in record.get("initial_actions", [])),
            expected_actions=tuple(_expected(item) for item in record.get("expected_actions", [])),
            expected_match_kind=(
                None if record.get("expected_match_kind") is None
                else TransitionRecommendationKind(record["expected_match_kind"])
            ),
            expected_match_initial_action_ref=record.get("expected_match_initial_action_ref"),
            expected_match_reason=record.get("expected_match_reason"),
            safety_critical=record.get("safety_critical", False),
            notes=record.get("notes"),
            annotation_status=record.get("annotation_status", AnnotationStatus.LABELED),
            classification_context=record.get("classification_context"),
            hydration=_hydration(record.get("hydration")),
        )
    except (TypeError, ValueError) as exc:
        raise DogfoodValidationError(f"Invalid dogfood case {_text(record, 'case_id', optional=True)!r}.") from exc
    return validate_case(case)


_V2_CASE_REQUIRED = frozenset({
    "schema_version", "case_id", "description", "conversation_id", "annotation_status",
    "activation", "annotation_revision", "human_decision_provenance", "messages",
    "initial_actions", "expected_actions",
})
_V2_CASE_OPTIONAL = frozenset({
    "expected_match_kind", "expected_match_initial_action_ref", "expected_match_reason",
    "safety_critical", "notes", "classification_context", "hydration",
})
_V2_CASE_ALLOWED = _V2_CASE_REQUIRED | _V2_CASE_OPTIONAL


def _case_from_v2(record: dict[str, Any]) -> DogfoodCase:
    if not isinstance(record, dict):
        raise DogfoodValidationError("Dogfood case must be an object.")
    missing = sorted(_V2_CASE_REQUIRED - set(record))
    if missing:
        raise DogfoodValidationError(f"v2 case is missing {missing[0]}.")
    unknown = sorted(set(record) - _V2_CASE_ALLOWED)
    if unknown:
        raise DogfoodValidationError(f"v2 case has unsupported field {unknown[0]}.")
    if record.get("activation") not in {"active", "dormant"}:
        raise DogfoodValidationError("v2 activation must be 'active' or 'dormant'.")
    revision = record.get("annotation_revision")
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        raise DogfoodValidationError("v2 annotation_revision must be a positive integer.")
    provenance = record.get("human_decision_provenance")
    if not isinstance(provenance, dict) or set(provenance) != {"approved_by", "task_id", "rationale"}:
        raise DogfoodValidationError(
            "v2 human_decision_provenance must contain approved_by, task_id, and rationale."
        )
    try:
        typed_provenance = HumanDecisionProvenance(
            approved_by=provenance["approved_by"],
            task_id=provenance["task_id"],
            rationale=provenance["rationale"],
        )
        conversation_id = _text(record, "conversation_id")
        case = DogfoodCase(
            case_id=_text(record, "case_id"),
            description=_text(record, "description"),
            conversation_id=conversation_id,
            messages=tuple(_message(item, conversation_id) for item in record["messages"]),
            initial_actions=tuple(_action(item, conversation_id) for item in record["initial_actions"]),
            expected_actions=tuple(_expected_v2(item) for item in record["expected_actions"]),
            expected_match_kind=(
                None if record.get("expected_match_kind") is None
                else TransitionRecommendationKind(record["expected_match_kind"])
            ),
            expected_match_initial_action_ref=record.get("expected_match_initial_action_ref"),
            expected_match_reason=record.get("expected_match_reason"),
            safety_critical=record.get("safety_critical", False),
            notes=record.get("notes"),
            annotation_status=record["annotation_status"],
            classification_context=record.get("classification_context"),
            hydration=_hydration(record.get("hydration")),
            activation=record["activation"],
            annotation_revision=revision,
            human_decision_provenance=typed_provenance,
        )
    except (TypeError, ValueError) as exc:
        raise DogfoodValidationError(
            f"Invalid v2 dogfood case {record.get('case_id')!r}."
        ) from exc
    return validate_case(case)


def _case_from_record(record: dict[str, Any]) -> DogfoodCase:
    version = record.get("schema_version") if isinstance(record, dict) else None
    if version == SCHEMA_VERSION:
        return _case_from_v1(record)
    if version == SCHEMA_VERSION_V2:
        return _case_from_v2(record)
    raise DogfoodValidationError(f"Unsupported dogfood schema version: {version!r}.")


def load_case(path: str | Path, *, require_labeled: bool = False) -> DogfoodCase:
    path = Path(path)
    try:
        with path.open("r", encoding="utf-8") as handle:
            record = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        raise DogfoodValidationError(f"Unable to read dogfood case: {path}.") from exc
    case = _case_from_record(record)
    return validate_case(case, require_labeled=require_labeled)


def load_dataset(path: str | Path, *, require_labeled: bool = False) -> tuple[DogfoodCase, ...]:
    """Load one JSON case or every JSON file in a directory."""
    path = Path(path)
    if path.is_file():
        return (load_case(path, require_labeled=require_labeled),)
    if not path.is_dir():
        raise DogfoodValidationError(f"Dogfood dataset path does not exist: {path}.")
    files = sorted(path.glob("*.json"))
    if not files:
        raise DogfoodValidationError(f"Dogfood dataset directory contains no JSON cases: {path}.")
    return validate_dataset(
        (load_case(item, require_labeled=require_labeled) for item in files),
        require_labeled=require_labeled,
    )


def _deadline_record(value):
    if value is None:
        return None
    if type(value) is date:
        return {"value": value.isoformat(), "precision": "date"}
    if type(value) is datetime:
        return {"value": value.isoformat().replace("+00:00", "Z"), "precision": "datetime"}
    raise DogfoodValidationError("Cannot serialize an invalid deadline value.")


def _message_record(message: NormalizedEmail, conversation_id: str) -> dict[str, Any]:
    return {
        "conversation_id": conversation_id,
        "id": message.id,
        "account": message.account,
        "provider": message.provider,
        "from_name": message.from_name,
        "from_email": message.from_email,
        "to": list(message.to),
        "subject": message.subject,
        "received_at": message.received_at.isoformat().replace("+00:00", "Z"),
        "body": message.body,
        "has_attachments": message.has_attachments,
        "thread_id": message.thread_id,
        "labels": list(message.labels),
        "direction": message.direction.value,
        "rfc_message_id": message.rfc_message_id,
        "in_reply_to": message.in_reply_to,
        "references": list(message.references),
        "provider_conversation_id": message.provider_conversation_id,
    }


def _action_record(action: Action) -> dict[str, Any]:
    return {
        "action_id": action.action_id,
        "conversation_id": action.conversation_id,
        "lifecycle_state": action.lifecycle_state.value,
        "goal": action.goal,
        "resolution_description": action.resolution_description,
        "due_at": _deadline_record(action.due_at),
        "created_at": action.created_at.isoformat().replace("+00:00", "Z"),
        "updated_at": action.updated_at.isoformat().replace("+00:00", "Z"),
        "supporting_evidence": [item.reference_id for item in action.supporting_evidence],
    }


def case_to_record(case: DogfoodCase) -> dict[str, Any]:
    """Serialize a validated case using the stable D1 JSON contract."""
    validate_case(case)
    if any(
        value is not None
        for value in (case.activation, case.annotation_revision, case.human_decision_provenance)
    ):
        provenance = case.human_decision_provenance
        assert provenance is not None
        return {
            "schema_version": SCHEMA_VERSION_V2,
            "case_id": case.case_id,
            "description": case.description,
            "conversation_id": case.conversation_id,
            "annotation_status": case.annotation_status,
            "activation": case.activation,
            "annotation_revision": case.annotation_revision,
            "human_decision_provenance": {
                "approved_by": provenance.approved_by,
                "task_id": provenance.task_id,
                "rationale": provenance.rationale,
            },
            "messages": [_message_record(item, case.conversation_id) for item in case.messages],
            "initial_actions": [_action_record(item) for item in case.initial_actions],
            "expected_actions": [
                {
                    "expected_action_id": item.expected_action_id,
                    "goal": item.goal,
                    "resolution_condition": item.canonical_resolution_condition,
                    "lifecycle": item.expected_lifecycle_state.value,
                    "next_step_owner": item.next_step_owner.value,
                    "expected_deadline": _deadline_record(item.expected_deadline),
                    "supporting_evidence_ids": list(item.supporting_evidence_ids),
                    "match_kind": item.match_kind.value,
                    "initial_action_ref": item.initial_action_ref,
                    "notes": item.notes,
                    "rationale": item.rationale,
                }
                for item in case.expected_actions
            ],
            "expected_match_kind": case.expected_match_kind.value if case.expected_match_kind else None,
            "expected_match_initial_action_ref": case.expected_match_initial_action_ref,
            "expected_match_reason": case.expected_match_reason,
            "safety_critical": case.safety_critical,
            "notes": case.notes,
            "classification_context": case.classification_context,
            "hydration": (
                None if case.hydration is None else {
                    "complete": case.hydration.complete,
                    "chronology_complete": case.hydration.chronology_complete,
                    "skipped_evidence_count": case.hydration.skipped_evidence_count,
                    "observed_at": (
                        case.hydration.observed_at.isoformat().replace("+00:00", "Z")
                        if case.hydration.observed_at else None
                    ),
                }
            ),
        }
    return {
        "schema_version": SCHEMA_VERSION,
        "case_id": case.case_id,
        "description": case.description,
        "conversation_id": case.conversation_id,
        "annotation_status": case.annotation_status,
        "messages": [_message_record(item, case.conversation_id) for item in case.messages],
        "initial_actions": [_action_record(item) for item in case.initial_actions],
        "expected_actions": [
            {
                "expected_action_id": item.expected_action_id,
                "goal": item.goal,
                "resolution_description": item.resolution_description,
                "expected_lifecycle_state": (
                    item.expected_lifecycle_state.value if item.expected_lifecycle_state else None
                ),
                "expected_deadline": _deadline_record(item.expected_deadline),
                "supporting_evidence_ids": list(item.supporting_evidence_ids),
                "match_kind": item.match_kind.value,
                "initial_action_ref": item.initial_action_ref,
                "notes": item.notes,
            }
            for item in case.expected_actions
        ],
        "expected_match_kind": case.expected_match_kind.value if case.expected_match_kind else None,
        "expected_match_initial_action_ref": case.expected_match_initial_action_ref,
        "expected_match_reason": case.expected_match_reason,
        "safety_critical": case.safety_critical,
        "notes": case.notes,
        "classification_context": case.classification_context,
        "hydration": (
            None if case.hydration is None else {
                "complete": case.hydration.complete,
                "chronology_complete": case.hydration.chronology_complete,
                "skipped_evidence_count": case.hydration.skipped_evidence_count,
                "observed_at": (
                    case.hydration.observed_at.isoformat().replace("+00:00", "Z")
                    if case.hydration.observed_at else None
                ),
            }
        ),
    }
