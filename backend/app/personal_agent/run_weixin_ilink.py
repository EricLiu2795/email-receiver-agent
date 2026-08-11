"""Explicit commands for the personal Tencent iLink spike.

Nothing in normal Inbox Agent startup imports or invokes this module.  Every
mode is deliberately manual because QR login and outbound personal messages
are external side effects.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sqlite3
import sys
import time

from config import (
    PERSONAL_WECHAT_CREDENTIALS_PATH,
    resolve_database_path,
)
from personal_agent.bootstrap import build_personal_agent_runtime
from personal_agent.providers.weixin_ilink import (
    IlinkError,
    IlinkHttpClient,
    IlinkStateStore,
    PersonalWeixinIlinkProvider,
    QR_BASE_URL,
    login_with_qr,
)


DEFAULT_CREDENTIALS_PATH = PERSONAL_WECHAT_CREDENTIALS_PATH


def _category(error: Exception) -> str:
    return {
        "IlinkConfigurationError": "configuration",
        "IlinkSessionError": "session",
        "IlinkTransportError": "transport",
        "IlinkProtocolError": "protocol",
    }.get(type(error).__name__, "ilink_error")


def _provider(arguments) -> PersonalWeixinIlinkProvider:
    allowed = arguments.allowed_contact or None
    return PersonalWeixinIlinkProvider(
        credentials_path=arguments.credentials_path,
        allowed_contact=allowed,
        bind_owner=arguments.mode == "bind-owner",
        poll_timeout_seconds=arguments.poll_timeout,
    )


def _status(arguments) -> int:
    state_store = IlinkStateStore(arguments.credentials_path)
    try:
        state = state_store.load()
    except IlinkError as exc:
        print(f"iLink status failed: category={_category(exc)}", file=sys.stderr)
        return 1

    required_credentials = ("bot_token", "bot_id", "ilink_user_id", "base_url")
    credentials_present = all(isinstance(state.get(key), str) and state[key] for key in required_credentials)
    context_tokens = state.get("context_tokens")
    context_available = isinstance(context_tokens, dict) and any(
        isinstance(value, str) and value for value in context_tokens.values()
    )
    database_path = resolve_database_path(arguments.db_path)
    database_exists = database_path.is_file()
    inbox_initialized = False
    chat_initialized = False
    if database_exists:
        try:
            with sqlite3.connect(database_path) as connection:
                tables = {
                    row[0]
                    for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
            inbox_initialized = {"emails", "classifications"}.issubset(tables)
            chat_initialized = "chat_messages" in tables
        except sqlite3.DatabaseError:
            pass
    print(f"iLink credentials: {'present' if credentials_present else 'absent'}")
    print(f"owner bound: {'yes' if state.get('owner_id') else 'no'}")
    print(f"context available: {'yes' if context_available else 'no'}")
    print(f"update cursor: {'present' if state.get('get_updates_buf') else 'absent'}")
    print(f"database path: {database_path}")
    print(f"database exists: {'yes' if database_exists else 'no'}")
    print(f"inbox store initialized: {'yes' if inbox_initialized else 'no'}")
    print(f"chat store initialized: {'yes' if chat_initialized else 'no'}")
    return 0


def _login(arguments) -> int:
    client = IlinkHttpClient(
        base_url=arguments.base_url or QR_BASE_URL,
        timeout_seconds=arguments.request_timeout,
    )
    try:
        login_with_qr(
            client,
            IlinkStateStore(arguments.credentials_path),
            timeout_seconds=arguments.login_timeout,
        )
    except KeyboardInterrupt:
        print("iLink QR login cancelled.", file=sys.stderr)
        return 130
    except IlinkError as exc:
        print(f"iLink login failed: category={_category(exc)}", file=sys.stderr)
        return 1
    return 0


def _run_provider_mode(arguments) -> int:
    provider = None
    chat_store = None
    try:
        provider = _provider(arguments)
        if arguments.mode == "bind-owner":
            if provider.owner_id:
                print("An iLink owner is already bound; unbind it first to rebind.", file=sys.stderr)
                return 1
            # The first eligible inbound message binds the owner and is not
            # answered. The user can then start listen mode for /help.
            provider.receive()
            if not provider.owner_id:
                print("No inbound iLink user message arrived; owner binding was not changed.", file=sys.stderr)
                return 1
            print("iLink owner binding complete; identifier is stored locally.")
            return 0

        bundle = build_personal_agent_runtime(provider=provider, db_path=arguments.db_path)
        chat_store = bundle.chat_store
        runtime = bundle.runtime

        if arguments.mode == "proactive":
            outgoing = runtime.send_proactive_update()
            print(f"iLink proactive update sent to the bound owner ({len(outgoing.text)} characters).")
            return 0

        print(f"iLink listener running\ndatabase: {bundle.database_path}\nowner: bound\nCtrl+C to stop.")
        while True:
            responses = runtime.process_pending()
            if responses:
                print(f"iLink processed {len(responses)} message(s).")
            # getUpdates is long-polling; this only prevents a tight loop on
            # an immediately empty response.
            if not responses:
                time.sleep(0.05)
    except KeyboardInterrupt:
        print("iLink listener stopped.")
        return 0
    except IlinkError as exc:
        print(f"iLink run failed: category={_category(exc)}", file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        print(f"iLink run failed: category={type(exc).__name__.lower()}", file=sys.stderr)
        return 1
    finally:
        if chat_store is not None:
            chat_store.close()
        if provider is not None:
            provider.close()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Explicit personal WeChat iLink spike commands.")
    parser.add_argument(
        "--mode",
        required=True,
        choices=("login", "bind-owner", "unbind-owner", "listen", "proactive", "status", "clear"),
    )
    parser.add_argument("--credentials-path", default=str(DEFAULT_CREDENTIALS_PATH))
    parser.add_argument("--allowed-contact", help="Configured owner identity; never logged by the app.")
    parser.add_argument("--db-path", help="Existing Inbox Agent SQLite database for listen/proactive.")
    parser.add_argument("--base-url", default=QR_BASE_URL, help=argparse.SUPPRESS)
    parser.add_argument("--request-timeout", type=int, default=20, help=argparse.SUPPRESS)
    parser.add_argument("--login-timeout", type=int, default=480, help=argparse.SUPPRESS)
    parser.add_argument("--poll-timeout", type=int, default=35, help=argparse.SUPPRESS)
    arguments = parser.parse_args(argv)
    arguments.credentials_path = Path(arguments.credentials_path)

    if arguments.mode == "login":
        print("iLink QR login is explicitly live and requires the intended secondary account.")
        return _login(arguments)
    if arguments.mode == "clear":
        try:
            IlinkStateStore(arguments.credentials_path).clear()
        except IlinkError as exc:
            print(f"iLink credential clear failed: category={_category(exc)}", file=sys.stderr)
            return 1
        print("iLink credentials and provider state cleared.")
        return 0
    if arguments.mode == "unbind-owner":
        try:
            IlinkStateStore(arguments.credentials_path).unbind_owner()
        except IlinkError as exc:
            print(f"iLink owner unbind failed: category={_category(exc)}", file=sys.stderr)
            return 1
        print("iLink owner binding and conversation contexts cleared; QR credentials preserved.")
        return 0
    if arguments.mode == "status":
        return _status(arguments)
    return _run_provider_mode(arguments)


if __name__ == "__main__":
    raise SystemExit(main())
