"""JSON loader for synthetic and local-only H4 Action dogfood cases."""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from typing import Any

from evaluation.action_dogfood.models import DogfoodCase, ExpectedAction
from evaluation.action_dogfood.validator import DogfoodValidationError, validate_case, validate_dataset
from models.action import (
    Action,
    ActionLifecycleState,
    ActionProvenance,
    EvidenceReference,
    EvidenceReferenceKind,
    TransitionRecommendationKind,
)
from models.normalized_email import MessageDirection, NormalizedEmail


SCHEMA_VERSION = 1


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


def _case_from_record(record: dict[str, Any]) -> DogfoodCase:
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
        )
    except (TypeError, ValueError) as exc:
        raise DogfoodValidationError(f"Invalid dogfood case {_text(record, 'case_id', optional=True)!r}.") from exc
    return validate_case(case)


def load_case(path: str | Path) -> DogfoodCase:
    path = Path(path)
    try:
        with path.open("r", encoding="utf-8") as handle:
            record = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        raise DogfoodValidationError(f"Unable to read dogfood case: {path}.") from exc
    return _case_from_record(record)


def load_dataset(path: str | Path) -> tuple[DogfoodCase, ...]:
    """Load one JSON case or every JSON file in a directory."""
    path = Path(path)
    if path.is_file():
        return (load_case(path),)
    if not path.is_dir():
        raise DogfoodValidationError(f"Dogfood dataset path does not exist: {path}.")
    files = sorted(path.glob("*.json"))
    if not files:
        raise DogfoodValidationError(f"Dogfood dataset directory contains no JSON cases: {path}.")
    return validate_dataset(load_case(item) for item in files)
