"""List and preview persisted Conversations for local H4 dogfood selection."""

from __future__ import annotations

import argparse
from datetime import datetime

from evaluation.action_dogfood.storage import DogfoodSQLiteReader


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True)
    parser.add_argument("--conversation-id")
    parser.add_argument("--min-messages", type=int)
    parser.add_argument("--max-messages", type=int)
    parser.add_argument("--has-inbound", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--has-outbound", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--hydration-status")
    parser.add_argument("--since")
    parser.add_argument("--until")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--preview-body-chars", type=int, default=240)
    return parser


def _parse_time(value: str | None):
    return None if value is None else datetime.fromisoformat(value.replace("Z", "+00:00"))


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    with DogfoodSQLiteReader(args.database) as reader:
        print(f"Database: {reader.path}")
        summaries = reader.summaries(
            min_messages=args.min_messages, max_messages=args.max_messages,
            has_inbound=args.has_inbound, has_outbound=args.has_outbound,
            hydration_status=args.hydration_status, since=_parse_time(args.since),
            until=_parse_time(args.until), limit=args.limit,
        )
        print("CONVERSATION\tMSGS\tIN\tOUT\tLAST ACTIVITY\tSUBJECT\tHYDRATION\tACTIVE")
        for item in summaries:
            print(f"{item.conversation_id}\t{item.message_count}\t{item.inbound_count}\t{item.outbound_count}\t"
                  f"{item.last_activity.isoformat() if item.last_activity else '-'}\t"
                  f"{item.representative_subject or '-'}\t{item.hydration_status or 'unknown'}\t{item.active_action_count}")
        if args.conversation_id:
            messages = reader.conversation_messages(args.conversation_id)
            if not messages:
                raise SystemExit(f"Conversation not found or has no evidence: {args.conversation_id}")
            print(f"\nPreview: {args.conversation_id}")
            for message in messages:
                body = message.body
                if len(body) > args.preview_body_chars:
                    body = body[:args.preview_body_chars] + "…"
                print(f"[{message.direction.value.upper()}] {message.received_at.isoformat()}")
                print(f"Subject: {message.subject}")
                print(body)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
