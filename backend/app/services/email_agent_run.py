"""Reusable Email Agent run orchestration.

This service owns the existing H3B execution sequence.  It deliberately does
not own delivery-channel construction or CLI presentation; callers receive a
typed digest/run result and may deliver it through any channel.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
from uuid import uuid4

from classifiers.rule_classifier import classify_email as classify_with_rules
from config import resolve_database_path
from connectors.email_loader import get_connector_loader, get_hydration_provider_factories
from digest.digest_generator import build_digest, render_digest_text
from llm.structured_classifier import StructuredLLMClassifier
from models.digest import Digest
from models.normalized_email import MessageDirection
from services.conversation_hydration import ConversationHydrationService
from services.action_lifecycle import (
    ActionLifecycleOutcome,
    ActionLifecycleOutcomeStatus,
    ActionLifecycleService,
)
from storage.sqlite_store import SQLiteStore
from storage.tracking_policy import apply_tracking_recommendation


@dataclass(frozen=True)
class EmailAgentRunResult:
    """Application result returned after one complete non-delivery run."""

    run_id: str
    ingested_count: int
    classified_count: int
    fallback_count: int
    digest: Digest
    rendered_text: str
    database_counts: dict[str, int]
    database_path: str
    provider: str
    model_id: str
    hydration_attempts: int
    hydration_successes: int
    action_lifecycle_enabled: bool = False
    action_lifecycle_outcomes: tuple[ActionLifecycleOutcome, ...] = ()

    def to_summary(
        self,
        delivery_channel: str,
        delivery_status: str,
        database_counts: dict[str, int] | None = None,
    ) -> dict[str, object]:
        """Preserve the dictionary shape historically returned by run_mvp."""
        return {
            "run_id": self.run_id,
            "ingested_count": self.ingested_count,
            "classified_count": self.classified_count,
            "fallback_count": self.fallback_count,
            "digest_total": self.digest.total_count,
            "action_required_count": self.digest.action_required_count,
            "delivery_channel": delivery_channel,
            "delivery_status": delivery_status,
            "database_counts": database_counts if database_counts is not None else self.database_counts,
            "database_path": self.database_path,
            "provider": self.provider,
            "model_id": self.model_id,
            "hydration_attempts": self.hydration_attempts,
            "hydration_successes": self.hydration_successes,
            "action_lifecycle_enabled": self.action_lifecycle_enabled,
            "action_lifecycle_statuses": [
                outcome.status.value for outcome in self.action_lifecycle_outcomes
            ],
        }


class EmailAgentRunService:
    """Run one existing H3B Inbox Agent cycle without CLI concerns."""

    def __init__(
        self,
        *,
        connector_name: str = "sample",
        db_path: str | Path | None = None,
        classifier: StructuredLLMClassifier,
        provider_name: str,
        model_id: str,
        loader: Callable[[], list] | None = None,
        hydration_providers: dict[str, object] | None = None,
        action_lifecycle_factory: Callable[[SQLiteStore], ActionLifecycleService] | None = None,
    ):
        self.connector_name = connector_name
        self.db_path = resolve_database_path(db_path)
        self.classifier = classifier
        self.provider_name = provider_name
        self.model_id = model_id
        self.loader = loader or get_connector_loader(connector_name)
        self.hydration_providers = hydration_providers
        self.action_lifecycle_factory = action_lifecycle_factory

    @staticmethod
    def _new_run_id() -> str:
        return f"mvp_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}_{uuid4().hex[:8]}"

    def run(self, run_id: str | None = None) -> EmailAgentRunResult:
        """Execute the current ingestion/classification/tracking sequence."""
        ingested_emails = self.loader()
        run_id = run_id or self._new_run_id()
        classified_count = 0
        fallback_count = 0

        with SQLiteStore(self.db_path) as store:
            hydration_providers = self.hydration_providers
            if hydration_providers is None:
                hydration_providers = get_hydration_provider_factories(self.connector_name)
            hydration_service = ConversationHydrationService(store, hydration_providers)
            hydration_outcomes = []
            candidate_conversation_ids = set()
            classification_context: dict[str, dict[str, bool]] = {}

            for email in ingested_emails:
                if store.classification_exists(email):
                    continue
                store.upsert_email(email)
                conversation_id = store.conversation_id_for_email(email)
                if conversation_id is not None:
                    candidate_conversation_ids.add(conversation_id)
                if email.direction is MessageDirection.OUTBOUND:
                    # Outbound messages remain conversation evidence and do
                    # not enter the legacy inbound classification/action path.
                    continue
                try:
                    classification = self.classifier.classify_email(email)
                    classification_provider = self.provider_name
                except Exception:
                    classification = classify_with_rules(email)
                    classification_provider = "rule_fallback"
                    fallback_count += 1
                store.upsert_classification(
                    email,
                    classification,
                    classification_provider,
                    self.model_id,
                    write_legacy_action_state=self.action_lifecycle_factory is None,
                )
                classified_count += 1
                if conversation_id is not None:
                    classification_context.setdefault(conversation_id, {})[email.id] = (
                        classification.requires_action
                    )
                if apply_tracking_recommendation(store, conversation_id, classification):
                    hydration_outcomes.append(
                        hydration_service.hydrate_conversation(conversation_id)
                    )

            # Preserve H3B's refresh-after-normal-processing ordering and
            # once-per-run conversation deduplication.
            hydration_outcomes.extend(
                hydration_service.refresh_tracked_conversations()
            )

            lifecycle_outcomes = []
            if self.action_lifecycle_factory is not None:
                candidate_conversation_ids.update(
                    outcome.conversation_id for outcome in hydration_outcomes
                )
                try:
                    lifecycle_service = self.action_lifecycle_factory(store)
                except Exception as exc:
                    lifecycle_service = None
                    for conversation_id in sorted(candidate_conversation_ids):
                        lifecycle_outcomes.append(
                            ActionLifecycleOutcome(
                                conversation_id,
                                ActionLifecycleOutcomeStatus.INTERPRETATION_FAILED,
                                error_category=exc.__class__.__name__.lower(),
                            )
                        )
                if lifecycle_service is not None:
                    for hydration_outcome in hydration_outcomes:
                        try:
                            lifecycle_service.persist_hydration_outcome(hydration_outcome)
                        except Exception as exc:
                            lifecycle_outcomes.append(
                                ActionLifecycleOutcome(
                                    hydration_outcome.conversation_id,
                                    ActionLifecycleOutcomeStatus.PERSISTENCE_FAILED,
                                    error_category=exc.__class__.__name__.lower(),
                                )
                            )
                    for conversation_id in sorted(candidate_conversation_ids):
                        try:
                            lifecycle_result = lifecycle_service.process_conversation(
                                conversation_id,
                                classification_context.get(conversation_id),
                            )
                            if isinstance(lifecycle_result, ActionLifecycleOutcome):
                                lifecycle_outcomes.append(lifecycle_result)
                            elif isinstance(lifecycle_result, (tuple, list)) and all(
                                isinstance(item, ActionLifecycleOutcome)
                                for item in lifecycle_result
                            ):
                                # D3 genuinely returns 0..N per-process outcomes;
                                # legacy lifecycle services still return one.
                                lifecycle_outcomes.extend(lifecycle_result)
                            else:
                                raise TypeError(
                                    "Action lifecycle processing returned an invalid outcome."
                                )
                        except Exception as exc:
                            lifecycle_outcomes.append(
                                ActionLifecycleOutcome(
                                    conversation_id,
                                    ActionLifecycleOutcomeStatus.INTERPRETATION_FAILED,
                                    error_category=exc.__class__.__name__.lower(),
                                )
                            )

            digest = build_digest(store.load_classified_buckets())
            rendered_text = render_digest_text(digest)
            store.record_digest(run_id, digest, rendered_text)
            counts = store.table_counts()

        return EmailAgentRunResult(
            run_id=run_id,
            ingested_count=len(ingested_emails),
            classified_count=classified_count,
            fallback_count=fallback_count,
            digest=digest,
            rendered_text=rendered_text,
            database_counts=counts,
            database_path=str(self.db_path),
            provider=self.provider_name,
            model_id=self.model_id,
            hydration_attempts=sum(
                outcome.status != "already_attempted"
                for outcome in hydration_outcomes
            ),
            hydration_successes=sum(
                outcome.status == "hydrated" for outcome in hydration_outcomes
            ),
            action_lifecycle_enabled=self.action_lifecycle_factory is not None,
            action_lifecycle_outcomes=tuple(lifecycle_outcomes),
        )
