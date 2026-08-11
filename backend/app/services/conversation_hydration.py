"""Selective conversation hydration orchestration.

This layer coordinates application evidence persistence and provider-neutral
hydration capabilities.  It deliberately contains no Gmail API calls and no
classification or action-state behavior for hydrated sibling messages.
"""

from dataclasses import dataclass
import logging

from connectors.hydration import (
    ConversationHydrationError,
    ConversationHydrationUnsupportedError,
    require_conversation_hydration,
)
from storage.sqlite_store import SQLiteStore


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class HydrationOutcome:
    conversation_id: str
    status: str
    messages_persisted: int = 0
    complete: bool | None = None
    skipped_message_count: int = 0
    error_category: str | None = None


class ConversationHydrationService:
    """Hydrate tracked evidence once per conversation in one application run."""

    def __init__(self, store: SQLiteStore, providers: dict[str, object] | None = None):
        self.store = store
        self.providers = providers or {}
        self._attempted: set[str] = set()

    def hydrate_conversation(self, conversation_id: str) -> HydrationOutcome:
        if conversation_id in self._attempted:
            return HydrationOutcome(conversation_id, "already_attempted")
        # Mark before calling the provider so a provider failure cannot cause
        # duplicate paid/network requests within the same normal run.
        self._attempted.add(conversation_id)
        conversation = self.store.get_conversation(conversation_id)
        if conversation is None:
            logger.info("conversation_hydration_skipped category=missing_conversation")
            return HydrationOutcome(conversation_id, "missing_conversation")

        source = next(
            (message for message in conversation.messages
             if message.provider_conversation_id),
            None,
        )
        if source is None:
            logger.info(
                "conversation_hydration_skipped category=missing_provider_conversation_id"
            )
            return HydrationOutcome(conversation_id, "missing_provider_conversation_id")

        provider = self.providers.get(source.provider)
        if provider is None:
            logger.info(
                "conversation_hydration_skipped provider=%s category=unsupported",
                source.provider,
            )
            return HydrationOutcome(conversation_id, "unsupported")
        try:
            # The registry may hold a per-account factory so credentials remain
            # scoped to the account that supplied the provider hint.
            if callable(provider) and not hasattr(provider, "fetch_conversation"):
                provider = provider(source.account)
            capability = require_conversation_hydration(provider)
            result = capability.fetch_conversation(
                source.account, source.provider_conversation_id
            )
            complete = getattr(result, "complete", True)
            skipped = int(getattr(result, "skipped_message_count", 0) or 0)
            count = 0
            for email in result:
                self.store.upsert_email(email)
                count += 1
            return HydrationOutcome(
                conversation_id,
                "hydrated",
                messages_persisted=count,
                complete=bool(complete),
                skipped_message_count=skipped,
            )
        except ConversationHydrationUnsupportedError:
            logger.info(
                "conversation_hydration_skipped provider=%s category=unsupported",
                source.provider,
            )
            return HydrationOutcome(conversation_id, "unsupported")
        except ConversationHydrationError as exc:
            category = getattr(exc, "category", exc.__class__.__name__.lower())
            logger.warning(
                "conversation_hydration_failed provider=%s category=%s",
                source.provider, category,
            )
            return HydrationOutcome(
                conversation_id, "failed", error_category=str(category)
            )
        except Exception as exc:
            category = exc.__class__.__name__.lower()
            logger.warning(
                "conversation_hydration_failed provider=%s category=%s",
                source.provider, category,
            )
            return HydrationOutcome(
                conversation_id, "failed", error_category=category
            )

    def refresh_tracked_conversations(self) -> list[HydrationOutcome]:
        return [
            self.hydrate_conversation(conversation_id)
            for conversation_id in self.store.list_tracked_conversation_ids()
        ]
