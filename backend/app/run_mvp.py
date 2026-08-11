"""Local Inbox Operations Agent vertical slice.

The default path is offline and safe: it uses the sample connector plus an
injected Kimi-shaped replay client. ``--live-kimi`` explicitly enables the real
Kimi K2.6 adapter and may incur provider usage.
"""

import argparse
from datetime import datetime, timezone
from pathlib import Path
import sys
from uuid import uuid4

from classifiers.rule_classifier import classify_email as classify_with_rules
from config import DATA_DIR, DEFAULT_DATABASE_PATH, resolve_database_path
from connectors.email_loader import get_connector_loader, get_hydration_provider_factories
from delivery.providers import (
    ConsoleDeliveryProvider,
    DeliveryError,
    FileDeliveryProvider,
    WeComWebhookDeliveryProvider,
)
from digest.digest_generator import build_digest, render_digest_text
from llm.kimi_client import KimiStructuredModelClient
from llm.structured_classifier import StructuredLLMClassifier
from models.normalized_email import MessageDirection, NormalizedEmail
from storage.sqlite_store import SQLiteStore
from storage.tracking_policy import apply_tracking_recommendation
from services.conversation_hydration import ConversationHydrationService


DEFAULT_DB_PATH = DEFAULT_DATABASE_PATH
DEFAULT_FILE_PATH = DATA_DIR / "action_pack.md"


class OfflineKimiReplayClient:
    """Dependency-free transport for deterministic local demonstrations.

    It exercises the same request/validation boundary as Kimi K2.6 without
    pretending to make a network request. The real adapter is selected only by
    the explicit ``--live-kimi`` flag.
    """

    model_id = "kimi-k2.6"

    def generate_classification(self, request, timeout_seconds=None):
        email = NormalizedEmail(
            id="offline-replay",
            account="offline-replay",
            provider="kimi-replay",
            from_name=request.sender_name,
            from_email=request.sender_email,
            to=["local@example.test"],
            subject=request.subject,
            received_at=request.received_at,
            body=request.body_excerpt,
            has_attachments=request.has_attachments,
        )
        result = classify_with_rules(email)
        return {
            "priority": result.priority,
            "requires_action": result.requires_action,
            "reason": result.reason,
            "suggested_action": result.suggested_action,
            "matched_rule": result.matched_rule,
            "should_track_conversation": result.should_track_conversation,
            "tracking_reason": result.tracking_reason,
            "tracking_goal": result.tracking_goal,
        }


def _make_classifier(live_kimi: bool):
    if live_kimi:
        client = KimiStructuredModelClient(model_id="kimi-k2.6")
        return StructuredLLMClassifier(client, "kimi-k2.6", max_body_chars=4000), "kimi", "kimi-k2.6"
    client = OfflineKimiReplayClient()
    return StructuredLLMClassifier(client, client.model_id, max_body_chars=4000), "kimi_offline_replay", client.model_id


def _make_delivery(channel: str, output_file: str | None, webhook_url: str | None):
    if channel == "console":
        return ConsoleDeliveryProvider()
    if channel == "file":
        return FileDeliveryProvider(output_file or DEFAULT_FILE_PATH)
    if channel == "wecom":
        return WeComWebhookDeliveryProvider(webhook_url or "")
    raise ValueError(f"Unsupported delivery channel: {channel}")


def run_mvp(
    connector_name: str = "sample",
    db_path: str | Path | None = None,
    delivery_channel: str = "console",
    output_file: str | Path | None = None,
    webhook_url: str | None = None,
    live_kimi: bool = False,
    hydration_providers: dict[str, object] | None = None,
):
    db_path = resolve_database_path(db_path)
    loader = get_connector_loader(connector_name)
    ingested_emails = loader()
    classifier, provider_name, model_id = _make_classifier(live_kimi)
    classified_count = 0
    fallback_count = 0
    run_id = f"mvp_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}_{uuid4().hex[:8]}"

    with SQLiteStore(db_path) as store:
        if hydration_providers is None:
            hydration_providers = get_hydration_provider_factories(connector_name)
        hydration_service = ConversationHydrationService(store, hydration_providers)
        hydration_outcomes = []
        for email in ingested_emails:
            if store.classification_exists(email):
                continue
            store.upsert_email(email)
            if email.direction is MessageDirection.OUTBOUND:
                # Outbound messages are conversation evidence.  They are not
                # inbound work requests and therefore do not enter the
                # existing action/digest classification path.
                continue
            try:
                classification = classifier.classify_email(email)
                classification_provider = provider_name
            except Exception:
                classification = classify_with_rules(email)
                classification_provider = "rule_fallback"
                fallback_count += 1
            store.upsert_classification(email, classification, classification_provider, model_id)
            classified_count += 1
            conversation_id = store.conversation_id_for_email(email)
            if apply_tracking_recommendation(store, conversation_id, classification):
                hydration_outcomes.append(
                    hydration_service.hydrate_conversation(conversation_id)
                )

        hydration_outcomes.extend(hydration_service.refresh_tracked_conversations())

        buckets = store.load_classified_buckets()
        digest = build_digest(buckets)
        rendered_text = render_digest_text(digest)
        store.record_digest(run_id, digest, rendered_text)
        delivery = _make_delivery(delivery_channel, str(output_file) if output_file else None, webhook_url)
        try:
            delivery_result = delivery.deliver(digest, rendered_text, run_id)
            store.record_delivery(run_id, delivery_result.channel, delivery_result.status)
        except DeliveryError as exc:
            store.record_delivery(run_id, delivery.channel, "failed", exc.category)
            raise
        counts = store.table_counts()

    return {
        "run_id": run_id,
        "ingested_count": len(ingested_emails),
        "classified_count": classified_count,
        "fallback_count": fallback_count,
        "digest_total": digest.total_count,
        "action_required_count": digest.action_required_count,
        "delivery_channel": delivery.channel,
        "delivery_status": delivery_result.status,
        "database_counts": counts,
        "database_path": str(db_path),
        "provider": provider_name,
        "model_id": model_id,
        "hydration_attempts": sum(
            outcome.status != "already_attempted" for outcome in hydration_outcomes
        ),
        "hydration_successes": sum(
            outcome.status == "hydrated" for outcome in hydration_outcomes
        ),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Run the local Inbox Operations Agent MVP.")
    parser.add_argument("--connector", default="sample", choices=("sample", "gmail"))
    parser.add_argument("--db-path", help="Optional SQLite path override; defaults to the canonical Inbox database.")
    parser.add_argument("--delivery", default="console", choices=("console", "file", "wecom"))
    parser.add_argument("--output-file")
    parser.add_argument("--wecom-webhook")
    parser.add_argument("--live-kimi", action="store_true", help="Use the real Kimi K2.6 adapter; may incur API usage.")
    arguments = parser.parse_args(argv)
    if arguments.live_kimi:
        print("Live Kimi K2.6 classification explicitly enabled; provider usage may incur cost.", file=sys.stderr)
    try:
        summary = run_mvp(
            connector_name=arguments.connector,
            db_path=arguments.db_path,
            delivery_channel=arguments.delivery,
            output_file=arguments.output_file,
            webhook_url=arguments.wecom_webhook,
            live_kimi=arguments.live_kimi,
        )
    except Exception as exc:
        category = getattr(exc, "category", exc.__class__.__name__.lower())
        print(f"MVP failed: category={category}", file=sys.stderr)
        return 1
    print(
        "MVP complete: "
        f"run_id={summary['run_id']} ingested={summary['ingested_count']} "
        f"classified={summary['classified_count']} fallback={summary['fallback_count']} "
        f"digest_total={summary['digest_total']} action_required={summary['action_required_count']} "
        f"delivery={summary['delivery_channel']}:{summary['delivery_status']}"
    )
    print(f"SQLite records: {summary['database_counts']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
