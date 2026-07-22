"""Non-production comparison of rule and LLM classifications."""

from dataclasses import dataclass

from classifiers.rule_classifier import classify_email as classify_with_rules
from llm.structured_classifier import (
    LLMClassificationError, LLMResponseValidationError, StructuredLLMClassifier,
)
from models.classification import ClassificationResult
from models.normalized_email import NormalizedEmail


@dataclass(frozen=True)
class ShadowClassificationComparison:
    email_id: str
    rule_result: ClassificationResult
    llm_result: ClassificationResult | None
    llm_error_category: str | None


def run_shadow_classification(
    email: NormalizedEmail, llm_classifier: StructuredLLMClassifier
) -> ShadowClassificationComparison:
    rule_result = classify_with_rules(email)
    try:
        return ShadowClassificationComparison(email.id, rule_result, llm_classifier.classify_email(email), None)
    except LLMResponseValidationError:
        return ShadowClassificationComparison(email.id, rule_result, None, "response_validation")
    except LLMClassificationError:
        return ShadowClassificationComparison(email.id, rule_result, None, "request_failure")
