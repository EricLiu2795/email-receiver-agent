"""Explicit registry for versioned synthetic evaluation datasets."""

from dataclasses import dataclass
import hashlib
from pathlib import Path

from evaluation.dataset_loader import load_evaluation_cases
from evaluation.models import ClassificationEvaluationCase


DATA_DIR = Path(__file__).resolve().parents[2] / "data"


@dataclass(frozen=True)
class DatasetSpec:
    name: str
    version: str
    path: Path
    is_holdout: bool = False


DATASET_REGISTRY = {
    "dev_v1": DatasetSpec(
        name="dev",
        version="v1",
        path=DATA_DIR / "classification_evaluation_cases.json",
        is_holdout=False,
    ),
    "holdout_v1": DatasetSpec(
        name="holdout",
        version="v1",
        path=DATA_DIR / "classification_holdout_cases_v1.json",
        is_holdout=True,
    ),
}


class DatasetRegistryError(ValueError):
    """Raised when a requested registered dataset is unavailable."""


@dataclass(frozen=True)
class DatasetMetadata:
    dataset_name: str
    dataset_version: str
    path: str
    case_count: int
    content_hash: str
    is_holdout: bool


def get_dataset_spec(dataset_key: str) -> DatasetSpec:
    try:
        return DATASET_REGISTRY[dataset_key]
    except KeyError as exc:
        supported = ", ".join(sorted(DATASET_REGISTRY))
        raise DatasetRegistryError(
            f"Unknown evaluation dataset {dataset_key!r}. Supported datasets: {supported}."
        ) from exc


def load_registered_dataset(dataset_key: str) -> tuple[DatasetSpec, list[ClassificationEvaluationCase]]:
    spec = get_dataset_spec(dataset_key)
    if not spec.path.is_file():
        raise DatasetRegistryError(f"Registered evaluation dataset is missing: {dataset_key}.")
    try:
        cases = load_evaluation_cases(spec.path)
    except Exception as exc:
        raise DatasetRegistryError(f"Registered evaluation dataset is invalid: {dataset_key}.") from exc
    return spec, cases


def get_dataset_metadata(dataset_key: str) -> DatasetMetadata:
    spec, cases = load_registered_dataset(dataset_key)
    digest = hashlib.sha256(spec.path.read_bytes()).hexdigest()
    return DatasetMetadata(
        dataset_name=spec.name,
        dataset_version=spec.version,
        path=str(spec.path),
        case_count=len(cases),
        content_hash=digest,
        is_holdout=spec.is_holdout,
    )

