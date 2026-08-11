from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile
import unittest


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from personal_agent.models import OutgoingMessage
from personal_agent.providers.weixin_ilink import (
    IlinkConfigurationError,
    IlinkHttpClient,
    IlinkSessionError,
    IlinkStateStore,
    PersonalWeixinIlinkProvider,
    login_with_qr,
)
from personal_agent.router import MessageRouter
from personal_agent.chat_agent import MockChatAgent
from personal_agent.service import EmailAgentService
from personal_agent.service_runner import PersonalAgentRuntime
from personal_agent.storage import PersonalChatStore
from personal_agent import run_weixin_ilink
from run_mvp import run_mvp


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self.payload = payload
        self.status_code = status_code

    def json(self):
        return self.payload


class FakeSession:
    def __init__(self, responses=None):
        self.responses = list(responses or [])
        self.posts = []
        self.gets = []
        self.closed = False

    def post(self, url, **kwargs):
        self.posts.append((url, kwargs))
        return self.responses.pop(0)

    def get(self, url, **kwargs):
        self.gets.append((url, kwargs))
        return self.responses.pop(0)

    def close(self):
        self.closed = True


class FakeIlinkClient:
    def __init__(self, updates=None, send_response=None):
        self.updates = list(updates or [])
        self.send_response = send_response or {}
        self.sent = []
        self.closed = False

    def get_updates(self, cursor, token, timeout):
        if self.updates:
            return self.updates.pop(0)
        return {"get_updates_buf": cursor, "msgs": []}

    def send_text(self, recipient_id, text, context_token, token):
        self.sent.append((recipient_id, text, context_token, token))
        return self.send_response

    class Session:
        def close(self):
            pass

    session = Session()


def credentials_state(path, owner="owner-1", context_token="ctx-1"):
    IlinkStateStore(path).save(
        {
            "bot_token": "bot-token",
            "bot_id": "bot-id",
            "ilink_user_id": "owner-1",
            "base_url": "https://ilinkai.weixin.qq.com",
            "owner_id": owner,
            "context_tokens": {owner: context_token} if context_token else {},
            "get_updates_buf": "cursor-1",
            "seen_message_ids": [],
        }
    )


class WeixinIlinkTests(unittest.TestCase):
    def test_http_client_uses_i_link_endpoints_and_sanitized_headers(self):
        session = FakeSession(
            [
                FakeResponse({"qrcode": "qr", "qrcode_img_content": "https://qr"}),
                FakeResponse({"status": "wait"}),
                FakeResponse({"get_updates_buf": "next", "msgs": []}),
                FakeResponse({"ret": 0}),
            ]
        )
        client = IlinkHttpClient("https://ilink.example/v1", session=session)
        self.assertEqual(client.fetch_qr_code(["old-token"])['qrcode'], "qr")
        client.poll_qr_status("qr")
        client.get_updates("cursor", "secret-token", timeout=2)
        client.send_text("owner", "hello", "ctx", "secret-token")
        self.assertIn("/ilink/bot/getupdates", session.posts[1][0])
        self.assertIn("/ilink/bot/sendmessage", session.posts[2][0])
        self.assertNotIn("secret-token", session.posts[1][0])
        self.assertNotIn("secret-token", repr(session.posts[1][1]["json"]))
        self.assertEqual(session.posts[2][1]["headers"]["Authorization"], "Bearer secret-token")

    def test_state_store_atomic_round_trip_and_clear(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "nested" / "ilink.json"
            store = IlinkStateStore(path)
            store.save({"bot_token": "secret", "owner_id": "owner"})
            self.assertEqual(store.load()["owner_id"], "owner")
            self.assertFalse(list(path.parent.glob("*.tmp")))
            store.clear()
            self.assertFalse(path.exists())

    def test_qr_login_persists_confirmed_credentials_without_fallback_owner(self):
        class LoginClient:
            base_url = "https://ilinkai.weixin.qq.com"

            def fetch_qr_code(self, local_tokens):
                return {"qrcode": "qr", "qrcode_img_content": "qr-image"}

            def poll_qr_status(self, qrcode, verify_code=None):
                return {
                    "status": "confirmed",
                    "bot_token": "bot-secret",
                    "ilink_bot_id": "bot-id",
                    "ilink_user_id": "owner-id",
                    "baseurl": "https://api.example",
                }

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "credentials.json"
            output = []
            credentials = login_with_qr(LoginClient(), IlinkStateStore(path), output_function=output.append)
            self.assertEqual(credentials.ilink_user_id, "owner-id")
            state = IlinkStateStore(path).load()
            self.assertEqual(state["bot_token"], "bot-secret")
            self.assertNotIn("bot-secret", "\n".join(output))

    def test_receive_normalizes_text_updates_cursor_and_context(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "credentials.json"
            credentials_state(path)
            client = FakeIlinkClient(
                updates=[
                    {
                        "get_updates_buf": "cursor-2",
                        "msgs": [
                            {
                                "message_id": "m1",
                                "from_user_id": "owner-1",
                                "message_type": 1,
                                "create_time_ms": 1700000000000,
                                "context_token": "ctx-2",
                                "item_list": [{"type": 1, "text_item": {"text": "/help"}}],
                            }
                        ],
                    }
                ]
            )
            provider = PersonalWeixinIlinkProvider(path, client=client)
            incoming = provider.receive()
            self.assertEqual(incoming[0].text, "/help")
            self.assertEqual(incoming[0].sender_id, "owner-1")
            state = IlinkStateStore(path).load()
            self.assertEqual(state["get_updates_buf"], "cursor-2")
            self.assertEqual(state["context_tokens"]["owner-1"], "ctx-2")
            self.assertEqual(provider.receive(), [])

    def test_bind_owner_accepts_first_text_from_first_peer_and_persists_binding(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "credentials.json"
            credentials_state(path, owner=None, context_token=None)
            client = FakeIlinkClient(
                updates=[
                    {
                        "msgs": [
                            {
                                "message_id": "m1",
                                "from_user_id": "first-peer",
                                "message_type": 1,
                                "context_token": "ctx",
                                "item_list": [{"type": 1, "text_item": {"text": "hello"}}],
                            }
                        ]
                    }
                ]
            )
            provider = PersonalWeixinIlinkProvider(path, bind_owner=True, client=client)
            result = provider.receive()
            self.assertEqual(provider.owner_id, "first-peer")
            self.assertEqual(IlinkStateStore(path).load()["owner_id"], "first-peer")
            self.assertEqual(result[0].sender_id, "first-peer")

    def test_unbound_i_link_requires_an_i_link_owner(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "credentials.json"
            credentials_state(path, owner=None, context_token=None)
            arguments = SimpleNamespace(
                credentials_path=path,
                allowed_contact=None,
                mode="listen",
                poll_timeout=1,
            )
            with self.assertRaises(IlinkConfigurationError):
                run_weixin_ilink._provider(arguments)
            self.assertIsNone(IlinkStateStore(path).load().get("owner_id"))

    def test_unbind_owner_preserves_qr_credentials_but_clears_context(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "credentials.json"
            credentials_state(path)
            before = IlinkStateStore(path).load()
            IlinkStateStore(path).unbind_owner()
            after = IlinkStateStore(path).load()
            self.assertNotIn("owner_id", after)
            self.assertEqual(after["context_tokens"], {})
            for key in ("bot_token", "bot_id", "ilink_user_id", "base_url", "get_updates_buf", "seen_message_ids"):
                self.assertEqual(after[key], before[key])

    def test_bind_owner_does_not_claim_success_when_owner_already_exists(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "credentials.json"
            credentials_state(path)
            arguments = SimpleNamespace(
                credentials_path=path,
                allowed_contact=None,
                mode="bind-owner",
                poll_timeout=1,
            )
            self.assertEqual(run_weixin_ilink._run_provider_mode(arguments), 1)

    def test_unauthorized_messages_are_ignored_and_send_requires_owner_context(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "credentials.json"
            credentials_state(path)
            client = FakeIlinkClient(
                updates=[
                    {
                        "msgs": [
                            {
                                "message_id": "stranger-message",
                                "from_user_id": "stranger",
                                "message_type": 1,
                                "context_token": "bad",
                                "item_list": [{"type": 1, "text_item": {"text": "/update"}}],
                            }
                        ]
                    }
                ]
            )
            provider = PersonalWeixinIlinkProvider(path, client=client)
            self.assertEqual(provider.receive(), [])
            provider.send(OutgoingMessage("owner-1", "owner-1", "hello", datetime.now(timezone.utc), "wechat_ilink"))
            self.assertEqual(client.sent[0][2], "ctx-1")

            IlinkStateStore(path).save({**IlinkStateStore(path).load(), "context_tokens": {}})
            with self.assertRaises(IlinkSessionError):
                provider.send(OutgoingMessage("owner-1", "owner-1", "hello", datetime.now(timezone.utc), "wechat_ilink"))

    def test_stale_send_invalidates_context_token(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "credentials.json"
            credentials_state(path)
            client = FakeIlinkClient(send_response={"ret": -2})
            provider = PersonalWeixinIlinkProvider(path, client=client)
            with self.assertRaises(IlinkSessionError):
                provider.send(OutgoingMessage("owner-1", "owner-1", "hello", datetime.now(timezone.utc), "wechat_ilink"))
            self.assertEqual(IlinkStateStore(path).load()["context_tokens"], {})

    def test_get_updates_stale_session_is_not_silently_accepted(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "credentials.json"
            credentials_state(path)
            provider = PersonalWeixinIlinkProvider(path, client=FakeIlinkClient(updates=[{"ret": -14}]))
            with self.assertRaises(IlinkSessionError):
                provider.receive()

    def test_runtime_routes_help_through_existing_router_and_sends_i_link_reply(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            db_path = root / "inbox.sqlite3"
            run_mvp("sample", db_path, "file", root / "pack.md")
            credentials_path = root / "credentials.json"
            credentials_state(credentials_path)
            client = FakeIlinkClient(
                updates=[
                    {
                        "msgs": [
                            {
                                "message_id": "m-help",
                                "from_user_id": "owner-1",
                                "message_type": 1,
                                "context_token": "ctx-live",
                                "item_list": [{"type": 1, "text_item": {"text": "/help"}}],
                            }
                        ]
                    }
                ]
            )
            provider = PersonalWeixinIlinkProvider(credentials_path, client=client)
            chat_store = PersonalChatStore(db_path).initialize()
            chat_agent = MockChatAgent()
            router = MessageRouter("owner-1", EmailAgentService(db_path), chat_agent, chat_store)
            responses = PersonalAgentRuntime(provider, router).process_pending()
            self.assertEqual(len(responses), 1)
            self.assertIn("/update", responses[0].text)
            self.assertEqual(chat_agent.calls, [])
            self.assertEqual(client.sent[0][0], "owner-1")
            self.assertEqual(client.sent[0][2], "ctx-live")
            chat_store.close()

    def test_non_owner_message_never_enters_existing_router(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            db_path = root / "inbox.sqlite3"
            run_mvp("sample", db_path, "file", root / "pack.md")
            credentials_path = root / "credentials.json"
            credentials_state(credentials_path)
            client = FakeIlinkClient(
                updates=[
                    {
                        "msgs": [
                            {
                                "message_id": "m-stranger",
                                "from_user_id": "not-owner",
                                "message_type": 1,
                                "context_token": "stranger-context",
                                "item_list": [{"type": 1, "text_item": {"text": "/help"}}],
                            }
                        ]
                    }
                ]
            )
            provider = PersonalWeixinIlinkProvider(credentials_path, client=client)
            chat_store = PersonalChatStore(db_path).initialize()
            router = MessageRouter("owner-1", EmailAgentService(db_path), MockChatAgent(), chat_store)
            responses = PersonalAgentRuntime(provider, router).process_pending()
            self.assertEqual(responses, [])
            self.assertEqual(chat_store.count(), 0)
            self.assertEqual(client.sent, [])
            self.assertEqual(IlinkStateStore(credentials_path).load()["context_tokens"], {"owner-1": "ctx-1"})
            chat_store.close()


if __name__ == "__main__":
    unittest.main()
