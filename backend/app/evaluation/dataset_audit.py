"""Offline quality audit for synthetic evaluation datasets."""

from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from difflib import SequenceMatcher
import json
import re

from evaluation.registry import DATASET_REGISTRY, load_registered_dataset


LEXICAL_DIAGNOSTIC_PHRASES = (
    "please", "confirm", "approve", "reply", "submit", "urgent", "deadline",
    "no action", "no response", "no reply", "nothing is needed", "update only",
    "weekly", "newsletter", "digest", "optional",
)


@dataclass(frozen=True)
class NearDuplicate:
    left_case_id: str
    right_case_id: str
    similarity: float


@dataclass(frozen=True)
class DatasetAudit:
    dataset_key: str
    case_count: int
    priority_distribution: dict[str, int]
    action_distribution: dict[str, int]
    category_distribution: dict[str, int]
    duplicate_ids: tuple[str, ...]
    exact_subject_duplicates: tuple[str, ...]
    exact_body_duplicates: tuple[str, ...]
    near_duplicates: tuple[NearDuplicate, ...]
    subject_length: dict[str, float | int]
    body_length: dict[str, float | int]
    lexical_by_label: dict[str, dict[str, int]]
    explicit_action_by_label: dict[str, int]
    explicit_no_action_by_label: dict[str, int]
    explicit_action_cases: tuple[str, ...]
    explicit_no_action_cases: tuple[str, ...]


def _length_stats(values: list[int]) -> dict[str, float | int]:
    if not values:
        return {"min": 0, "max": 0, "mean": 0.0}
    return {"min": min(values), "max": max(values), "mean": sum(values) / len(values)}


def _duplicate_values(values: list[str]) -> tuple[str, ...]:
    counts = Counter(values)
    return tuple(sorted(value for value, count in counts.items() if count > 1))


def audit_dataset(dataset_key: str, near_duplicate_threshold: float = 0.78) -> DatasetAudit:
    _, cases = load_registered_dataset(dataset_key)
    subjects = [case.email.subject.strip().lower() for case in cases]
    bodies = [case.email.body.strip().lower() for case in cases]
    near_duplicates = []
    for index, left in enumerate(cases):
        left_text = f"{subjects[index]} {bodies[index]}"
        for right_index in range(index + 1, len(cases)):
            right = cases[right_index]
            right_text = f"{subjects[right_index]} {bodies[right_index]}"
            similarity = SequenceMatcher(None, left_text, right_text).ratio()
            if similarity >= near_duplicate_threshold:
                near_duplicates.append(NearDuplicate(left.case_id, right.case_id, round(similarity, 3)))

    lexical_by_label: dict[str, dict[str, int]] = defaultdict(dict)
    explicit_action_cases = []
    explicit_no_action_cases = []
    explicit_action_by_label: dict[str, int] = Counter()
    explicit_no_action_by_label: dict[str, int] = Counter()
    for case in cases:
        text = f"{case.email.subject} {case.email.body}".lower()
        label_counts = lexical_by_label[case.expected_priority]
        for phrase in LEXICAL_DIAGNOSTIC_PHRASES:
            if phrase in text:
                label_counts[phrase] = label_counts.get(phrase, 0) + 1
        if re.search(r"\b(please|must|need to|send|submit|confirm|approve|reply|choose|sign)\b", text):
            explicit_action_cases.append(case.case_id)
            explicit_action_by_label[case.expected_priority] += 1
        if re.search(r"no (action|response|reply)|nothing (is )?needed|no task|no further steps", text):
            explicit_no_action_cases.append(case.case_id)
            explicit_no_action_by_label[case.expected_priority] += 1

    return DatasetAudit(
        dataset_key=dataset_key,
        case_count=len(cases),
        priority_distribution=dict(Counter(case.expected_priority for case in cases)),
        action_distribution=dict(Counter(str(case.expected_requires_action).lower() for case in cases)),
        category_distribution=dict(Counter(
            case.expected_matched_category or "unlabeled" for case in cases
        )),
        duplicate_ids=_duplicate_values([case.case_id for case in cases]),
        exact_subject_duplicates=_duplicate_values(subjects),
        exact_body_duplicates=_duplicate_values(bodies),
        near_duplicates=tuple(sorted(near_duplicates, key=lambda item: (-item.similarity, item.left_case_id, item.right_case_id))),
        subject_length=_length_stats([len(case.email.subject) for case in cases]),
        body_length=_length_stats([len(case.email.body) for case in cases]),
        lexical_by_label={label: dict(values) for label, values in sorted(lexical_by_label.items())},
        explicit_action_by_label=dict(sorted(explicit_action_by_label.items())),
        explicit_no_action_by_label=dict(sorted(explicit_no_action_by_label.items())),
        explicit_action_cases=tuple(explicit_action_cases),
        explicit_no_action_cases=tuple(explicit_no_action_cases),
    )


def audit_registered_datasets() -> dict[str, DatasetAudit]:
    return {dataset_key: audit_dataset(dataset_key) for dataset_key in DATASET_REGISTRY}


def audit_cross_dataset_overlap() -> dict[str, list[str]]:
    datasets = {
        key: load_registered_dataset(key)[1] for key in DATASET_REGISTRY
    }
    dev = datasets["dev_v1"]
    holdout = datasets["holdout_v1"]
    dev_ids = {case.case_id for case in dev}
    holdout_ids = {case.case_id for case in holdout}
    dev_subjects = {case.email.subject.strip().lower() for case in dev}
    holdout_subjects = {case.email.subject.strip().lower() for case in holdout}
    dev_bodies = {case.email.body.strip().lower() for case in dev}
    holdout_bodies = {case.email.body.strip().lower() for case in holdout}
    near_duplicates = []
    for left in dev:
        left_text = f"{left.email.subject} {left.email.body}".lower()
        for right in holdout:
            right_text = f"{right.email.subject} {right.email.body}".lower()
            similarity = SequenceMatcher(None, left_text, right_text).ratio()
            if similarity >= 0.78:
                near_duplicates.append(asdict(NearDuplicate(left.case_id, right.case_id, round(similarity, 3))))
    return {
        "id_overlap": sorted(dev_ids & holdout_ids),
        "subject_overlap": sorted(dev_subjects & holdout_subjects),
        "body_overlap": sorted(dev_bodies & holdout_bodies),
        "near_duplicate_candidates": sorted(near_duplicates, key=lambda item: (-item["similarity"], item["left_case_id"], item["right_case_id"])),
    }


def render_audit_report(audits: dict[str, DatasetAudit], overlap: dict[str, list[str]]) -> str:
    lines = ["# Synthetic Dataset Quality Audit", ""]
    for key, audit in audits.items():
        lines.extend([
            f"## {key}",
            f"- Cases: {audit.case_count}",
            f"- Priority distribution: {audit.priority_distribution}",
            f"- requires_action distribution: {audit.action_distribution}",
            f"- Category distribution: {audit.category_distribution}",
            f"- Duplicate IDs: {list(audit.duplicate_ids) or 'none'}",
            f"- Exact subject duplicates: {list(audit.exact_subject_duplicates) or 'none'}",
            f"- Exact body duplicates: {list(audit.exact_body_duplicates) or 'none'}",
            f"- Near-duplicate candidates (threshold 0.78): {[asdict(item) for item in audit.near_duplicates] or 'none'}",
            f"- Subject length statistics: {audit.subject_length}",
            f"- Body length statistics: {audit.body_length}",
            f"- Lexical diagnostics by label: {audit.lexical_by_label}",
            f"- Explicit action-language cases by label: {audit.explicit_action_by_label}",
            f"- Explicit no-action-language cases by label: {audit.explicit_no_action_by_label}",
            f"- Explicit action-language case IDs: {list(audit.explicit_action_cases) or 'none'}",
            f"- Explicit no-action-language case IDs: {list(audit.explicit_no_action_cases) or 'none'}",
            "",
        ])
    lines.extend([
        "## Cross-dataset overlap",
        f"- ID overlap: {overlap['id_overlap'] or 'none'}",
        f"- Exact subject overlap: {overlap['subject_overlap'] or 'none'}",
        f"- Exact body overlap: {overlap['body_overlap'] or 'none'}",
        f"- Cross-dataset near-duplicate candidates (threshold 0.78): {overlap['near_duplicate_candidates'] or 'none'}",
        "",
        "Lexical diagnostics are descriptive only; they do not alter labels or datasets.",
    ])
    return "\n".join(lines) + "\n"


def main() -> int:
    audits = audit_registered_datasets()
    print(render_audit_report(audits, audit_cross_dataset_overlap()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
