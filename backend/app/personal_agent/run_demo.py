"""Offline mock demo for the personal WeChat side experiment."""

import argparse
from pathlib import Path
import sys

from personal_agent.chat_agent import MockChatAgent
from personal_agent.providers.mock import MockPersonalMessagingProvider
from personal_agent.router import MessageRouter
from personal_agent.service import EmailAgentService
from personal_agent.service_runner import PersonalAgentRuntime
from personal_agent.storage import PersonalChatStore


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Run the offline personal-agent mock transport demo.")
    parser.add_argument("--db-path", required=True, help="SQLite database containing persisted Inbox Agent results.")
    parser.add_argument("--allowed-contact", required=True, help="Non-secret local identity of the main WeChat account.")
    parser.add_argument("--message", default="/update", help="One incoming mock message.")
    parser.add_argument("--sender-id", help="Incoming sender identity; defaults to --allowed-contact.")
    parser.add_argument("--proactive", action="store_true", help="Send a proactive persisted Action Pack instead of processing an incoming message.")
    arguments = parser.parse_args(argv)

    provider = MockPersonalMessagingProvider()
    with PersonalChatStore(arguments.db_path) as chat_store:
        router = MessageRouter(
            arguments.allowed_contact,
            EmailAgentService(arguments.db_path),
            MockChatAgent(),
            chat_store,
        )
        runtime = PersonalAgentRuntime(provider, router)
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
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
