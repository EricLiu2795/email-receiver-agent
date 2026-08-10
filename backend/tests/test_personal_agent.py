from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from personal_agent.chat_agent import MockChatAgent
from personal_agent.models import IncomingMessage
from personal_agent.providers.mock import MockPersonalMessagingProvider
from personal_agent.providers.wechat_desktop import PersonalWeChatDesktopProvider
from personal_agent.router import MessageRouter
from personal_agent.run_demo import main as demo_main
from personal_agent.service import EmailAgentService
from personal_agent.service_runner import PersonalAgentRuntime
from personal_agent.storage import PersonalChatStore
from run_mvp import run_mvp


class FakeDesktopClient:
    def __init__(self):
        self.listened = []
        self.sent = []

    def AddListenChat(self, who):
        self.listened.append(who)

    def GetListenMessage(self):
        class Message:
            sender = "main-account"
            content = "/help"
        return {"main-account": [Message()]}

    def SendMsg(self, text, who):
        self.sent.append((text, who))


class PersonalAgentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "inbox.sqlite3"
        run_mvp("sample", self.db_path, "file", Path(self.temp.name) / "pack.md")

    def tearDown(self):
        self.temp.cleanup()

    def _runtime(self, allowed="main-account"):
        provider = MockPersonalMessagingProvider()
        chat_agent = MockChatAgent("mock open-ended response")
        chat_store = PersonalChatStore(self.db_path).initialize()
        router = MessageRouter(allowed, EmailAgentService(self.db_path), chat_agent, chat_store)
        return provider, chat_agent, chat_store, PersonalAgentRuntime(provider, router)

    def test_update_command_uses_email_service_and_bypasses_chat_agent(self):
        provider, chat_agent, chat_store, runtime = self._runtime()
        provider.push_incoming(provider.make_incoming("/update", "main-account"))
        responses = runtime.process_pending()
        self.assertEqual(len(responses), 1)
        self.assertIn("Email Digest", responses[0].text)
        self.assertEqual(chat_agent.calls, [])
        self.assertEqual(chat_store.count(), 2)
        chat_store.close()

    def test_open_ended_text_uses_chat_agent(self):
        provider, chat_agent, chat_store, runtime = self._runtime()
        provider.push_incoming(provider.make_incoming("最近怎么样", "main-account"))
        responses = runtime.process_pending()
        self.assertEqual(responses[0].text, "mock open-ended response")
        self.assertEqual(len(chat_agent.calls), 1)
        chat_store.close()

    def test_unauthorized_contact_is_ignored_without_response(self):
        provider, chat_agent, chat_store, runtime = self._runtime()
        provider.push_incoming(provider.make_incoming("/update", "stranger"))
        self.assertEqual(runtime.process_pending(), [])
        self.assertEqual(provider.sent, [])
        self.assertEqual(chat_agent.calls, [])
        self.assertEqual(chat_store.count(), 0)
        chat_store.close()

    def test_help_and_waiting_are_deterministic(self):
        provider, chat_agent, chat_store, runtime = self._runtime()
        provider.push_incoming(provider.make_incoming("/help", "main-account"))
        provider.push_incoming(provider.make_incoming("/waiting", "main-account"))
        responses = runtime.process_pending()
        self.assertIn("/update", responses[0].text)
        self.assertIn("not implemented", responses[1].text)
        self.assertEqual(chat_agent.calls, [])
        chat_store.close()

    def test_proactive_send_uses_same_provider_and_history(self):
        provider, _chat_agent, chat_store, runtime = self._runtime()
        outgoing = runtime.send_proactive_update()
        self.assertEqual(outgoing.recipient_id, "main-account")
        self.assertEqual(len(provider.sent), 1)
        self.assertEqual(chat_store.count(), 1)
        chat_store.close()

    def test_desktop_adapter_normalizes_messages_and_enforces_recipient(self):
        client = FakeDesktopClient()
        provider = PersonalWeChatDesktopProvider("main-account", client=client)
        incoming = provider.receive()
        self.assertEqual(client.listened, ["main-account"])
        self.assertEqual((incoming[0].sender_id, incoming[0].text), ("main-account", "/help"))
        from personal_agent.models import OutgoingMessage
        provider.send(OutgoingMessage("main-account", "main-account", "hello", incoming[0].timestamp, "wechat_desktop"))
        self.assertEqual(client.sent, [("hello", "main-account")])
        with self.assertRaises(Exception):
            provider.send(OutgoingMessage("other", "other", "hello", incoming[0].timestamp, "wechat_desktop"))

    def test_demo_entrypoint_processes_mock_update(self):
        result = demo_main(["--db-path", str(self.db_path), "--allowed-contact", "main-account", "--message", "/action"])
        self.assertEqual(result, 0)


if __name__ == "__main__":
    unittest.main()

