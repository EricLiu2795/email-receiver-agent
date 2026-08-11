"""Typed deterministic classification results."""

from dataclasses import dataclass, field

from models.normalized_email import NormalizedEmail


class ClassificationValidationError(ValueError):
    """Raised when a classification result violates the baseline contract."""


@dataclass(frozen=True)
class ClassificationResult:
    priority: str
    requires_action: bool
    reason: str
    matched_rule: str | None
    suggested_action: str | None
    should_track_conversation: bool = False
    tracking_reason: str | None = None
    tracking_goal: str | None = None

    def __post_init__(self):
        if self.priority not in {"high", "medium", "low"}:
            raise ClassificationValidationError("Classification priority must be high, medium, or low.")
        if not isinstance(self.requires_action, bool):
            raise ClassificationValidationError("Classification requires_action must be Boolean.")
        if not isinstance(self.reason, str) or not self.reason:
            raise ClassificationValidationError("Classification reason must be non-empty text.")
        if self.matched_rule is not None and not isinstance(self.matched_rule, str):
            raise ClassificationValidationError("Classification matched_rule must be text or None.")
        if self.suggested_action is not None and not isinstance(self.suggested_action, str):
            raise ClassificationValidationError("Classification suggested_action must be text or None.")
        if not isinstance(self.should_track_conversation, bool):
            raise ClassificationValidationError(
                "Classification should_track_conversation must be Boolean."
            )
        for field_name in ("tracking_reason", "tracking_goal"):
            value = getattr(self, field_name)
            if value is not None and not isinstance(value, str):
                raise ClassificationValidationError(
                    f"Classification {field_name} must be text or None."
                )


@dataclass(frozen=True)
class ClassifiedEmail:
    email: NormalizedEmail
    classification: ClassificationResult


@dataclass
class ClassificationBuckets:
    high: list[ClassifiedEmail] = field(default_factory=list)
    medium: list[ClassifiedEmail] = field(default_factory=list)
    low: list[ClassifiedEmail] = field(default_factory=list)
