"""Loader for synthetic, already-normalized classifier evaluation cases."""

import json
from pathlib import Path

from evaluation.models import ClassificationEvaluationCase
from models.email_timestamps import parse_sample_received_at
from models.normalized_email import NormalizedEmail, normalize_recipients


DEFAULT_DATASET_PATH = Path(__file__).resolve().parents[2] / "data" / "classification_evaluation_cases.json"


class EvaluationDatasetError(ValueError):
    """Raised when the local synthetic evaluation dataset is malformed."""


def _case_from_record(record):
    if not isinstance(record, dict):
        raise EvaluationDatasetError("Evaluation case must be an object.")
    email_record = record.get("email")
    if not isinstance(email_record, dict):
        raise EvaluationDatasetError("Evaluation case must include an email object.")
    try:
        email = NormalizedEmail(
            id=email_record.get("id"), account=email_record.get("account"),
            provider=email_record.get("provider"), from_name=email_record.get("from_name", ""),
            from_email=email_record.get("from_email", ""), to=normalize_recipients(email_record.get("to")),
            subject=email_record.get("subject", ""),
            received_at=parse_sample_received_at(email_record.get("received_at")),
            body=email_record.get("body", ""), labels=email_record.get("labels", []),
            has_attachments=email_record.get("has_attachments", False),
            thread_id=email_record.get("thread_id"),
        )
        return ClassificationEvaluationCase(
            case_id=record.get("case_id"), email=email,
            expected_priority=record.get("expected_priority"),
            expected_requires_action=record.get("expected_requires_action"),
            expected_matched_category=record.get("expected_matched_category"), notes=record.get("notes"),
        )
    except (TypeError, ValueError) as exc:
        raise EvaluationDatasetError("Evaluation case has invalid normalized fields.") from exc


def load_evaluation_cases(path=DEFAULT_DATASET_PATH):
    path = Path(path)
    try:
        with path.open("r", encoding="utf-8") as dataset_file:
            records = json.load(dataset_file)
    except (OSError, json.JSONDecodeError) as exc:
        raise EvaluationDatasetError("Unable to read evaluation dataset.") from exc
    if not isinstance(records, list):
        raise EvaluationDatasetError("Evaluation dataset must be a JSON array.")

    cases = []
    for index, record in enumerate(records):
        try:
            cases.append(_case_from_record(record))
        except EvaluationDatasetError as exc:
            raise EvaluationDatasetError(f"Invalid evaluation case at index {index}.") from exc
    return cases
