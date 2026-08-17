"""Local Inbox Operations Agent vertical slice.

The default path is offline and safe: it uses the sample connector plus an
injected Kimi-shaped replay client. ``--live-kimi`` explicitly enables the real
Kimi K2.6 adapter and may incur provider usage.
"""

import argparse
from pathlib import Path
import sys

from classifiers.rule_classifier import classify_email as classify_with_rules
from config import (
    ACTION_LIFECYCLE_D3_ENABLED,
    ACTION_LIFECYCLE_ENABLED,
    DATA_DIR,
    DEFAULT_DATABASE_PATH,
)
from delivery.providers import (
    ConsoleDeliveryProvider,
    DeliveryError,
    FileDeliveryProvider,
    WeComWebhookDeliveryProvider,
)
from llm.kimi_client import KimiStructuredModelClient
from llm.structured_classifier import StructuredLLMClassifier
from models.normalized_email import NormalizedEmail
from storage.sqlite_store import SQLiteStore
from services.email_agent_run import EmailAgentRunService
from services.action_lifecycle import create_configured_action_lifecycle_service
from services.action_lifecycle_d3 import create_configured_d3_action_lifecycle_service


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


def _configured_action_lifecycle_factory():
    """Build H4 dependencies lazily only when explicit configuration enables them."""
    if ACTION_LIFECYCLE_D3_ENABLED:
        return lambda store: create_configured_d3_action_lifecycle_service(store)
    if not ACTION_LIFECYCLE_ENABLED:
        return None
    return lambda store: create_configured_action_lifecycle_service(store)


def run_mvp(
    connector_name: str = "sample",
    db_path: str | Path | None = None,
    delivery_channel: str = "console",
    output_file: str | Path | None = None,
    webhook_url: str | None = None,
    live_kimi: bool = False,
    hydration_providers: dict[str, object] | None = None,
    action_lifecycle_factory=None,
):
    classifier, provider_name, model_id = _make_classifier(live_kimi)
    if action_lifecycle_factory is None:
        action_lifecycle_factory = _configured_action_lifecycle_factory()
    run_result = EmailAgentRunService(
        connector_name=connector_name,
        db_path=db_path,
        classifier=classifier,
        provider_name=provider_name,
        model_id=model_id,
        hydration_providers=hydration_providers,
        action_lifecycle_factory=action_lifecycle_factory,
    ).run()

    # Delivery remains an entrypoint concern: the reusable run service returns
    # the digest and never depends on a particular output channel.
    delivery = _make_delivery(
        delivery_channel,
        str(output_file) if output_file else None,
        webhook_url,
    )
    try:
        delivery_result = delivery.deliver(
            run_result.digest,
            run_result.rendered_text,
            run_result.run_id,
        )
        with SQLiteStore(run_result.database_path) as store:
            store.record_delivery(run_result.run_id, delivery_result.channel, delivery_result.status)
            counts = store.table_counts()
    except DeliveryError as exc:
        with SQLiteStore(run_result.database_path) as store:
            store.record_delivery(run_result.run_id, delivery.channel, "failed", exc.category)
        raise

    return run_result.to_summary(
        delivery_result.channel,
        delivery_result.status,
        database_counts=counts,
    )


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
    print(
        "Action lifecycle: "
        f"enabled={summary['action_lifecycle_enabled']} "
        f"outcomes={summary['action_lifecycle_statuses']}"
    )
    print(f"SQLite records: {summary['database_counts']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
