"""Local-only-friendly dogfood dataset contracts and validation."""

from evaluation.action_dogfood.loader import case_to_record, load_case, load_dataset
from evaluation.action_dogfood.models import (
    AnnotationStatus,
    DogfoodCase,
    ExpectedAction,
    HumanDecisionProvenance,
)
from evaluation.action_dogfood.scoring import (
    ConversationPrediction,
    PredictedAction,
    project_d3_predictions,
    project_prediction,
    project_predictions,
    score_conversation_prediction,
)
from evaluation.action_dogfood.validator import DogfoodValidationError, validate_case, validate_dataset

__all__ = [
    "DogfoodCase",
    "ExpectedAction",
    "HumanDecisionProvenance",
    "ConversationPrediction",
    "PredictedAction",
    "AnnotationStatus",
    "DogfoodValidationError",
    "load_case",
    "load_dataset",
    "case_to_record",
    "project_prediction",
    "project_predictions",
    "project_d3_predictions",
    "score_conversation_prediction",
    "validate_case",
    "validate_dataset",
]
