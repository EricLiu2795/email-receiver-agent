"""Temporary bridge from typed classification to the legacy digest dictionary format."""

from models.classification import ClassifiedEmail


def to_legacy_digest_dict(classified_email: ClassifiedEmail):
    email = classified_email.email
    classification = classified_email.classification
    digest_email = email.to_pipeline_dict()
    digest_email.update(
        {
            "priority": classification.priority,
            "Priority": classification.priority.title(),
            "reason": classification.reason,
            "matched_keyword": classification.matched_rule,
            "suggested_action": classification.suggested_action,
        }
    )
    return digest_email
