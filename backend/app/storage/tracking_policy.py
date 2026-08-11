"""Application-owned policy for applying classifier tracking advice."""

from models.classification import ClassificationResult
from storage.sqlite_store import SQLiteStore


def apply_tracking_recommendation(
    store: SQLiteStore,
    conversation_id: str | None,
    classification: ClassificationResult,
) -> bool:
    """Apply a positive recommendation while keeping tracking monotonic.

    A false recommendation never untracks an existing conversation.  The
    classifier advises; this policy and the store own the operational state.
    """
    if conversation_id is None:
        return False
    if classification.should_track_conversation:
        store.track_conversation(
            conversation_id,
            tracking_reason=classification.tracking_reason,
            tracking_goal=classification.tracking_goal,
        )
    return store.is_tracked_conversation(conversation_id)
