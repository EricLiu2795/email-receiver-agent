"""Offline mock demo for the personal WeChat side experiment."""

import argparse
from pathlib import Path
import sys

from personal_agent.bootstrap import build_personal_agent_runtime
from personal_agent.chat_agent import MockChatAgent
from personal_agent.providers.mock import MockPersonalMessagingProvider


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Run the offline personal-agent mock transport demo.")
    parser.add_argument("--db-path", help="Optional SQLite path override; defaults to the canonical Inbox database.")
    parser.add_argument("--allowed-contact", required=True, help="Non-secret local identity of the main WeChat account.")
    parser.add_argument("--message", default="/update", help="One incoming mock message.")
    parser.add_argument("--sender-id", help="Incoming sender identity; defaults to --allowed-contact.")
    parser.add_argument("--proactive", action="store_true", help="Send a proactive persisted Action Pack instead of processing an incoming message.")
    arguments = parser.parse_args(argv)

    provider = MockPersonalMessagingProvider()
    bundle = build_personal_agent_runtime(
        provider=provider,
        db_path=arguments.db_path,
        allowed_contact=arguments.allowed_contact,
        chat_agent=MockChatAgent(),
    )
    try:
        runtime = bundle.runtime
        chat_store = bundle.chat_store
        if arguments.proactive:
            outgoing = runtime.send_proactive_update()
            print(f"proactive_sent recipient={outgoing.recipient_id} chars={len(outgoing.text)}")
            return 0
        incoming = provider.make_incoming(
            arguments.message,
            arguments.sender_id or arguments.allowed_contact,
            conversation_id=arguments.sender_id or arguments.allowed_contact,
        )
        provider.push_incoming(incoming)
        responses = runtime.process_pending()
        for response in responses:
            print("--- mock outbound response ---")
            print(response.text)
        print(f"responses={len(responses)} chat_messages={chat_store.count()}")
    finally:
        bundle.chat_store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
