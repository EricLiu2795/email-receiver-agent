from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

import config
from personal_agent.bootstrap import build_personal_agent_runtime
from personal_agent.providers.mock import MockPersonalMessagingProvider
from personal_agent.providers.weixin_ilink import IlinkStateStore
from personal_agent import run_weixin_ilink
from run_mvp import run_mvp


class StubProvider:
    provider_name = "stub"

    def __init__(self, receive_interrupt=False):
        self.owner_id = "ilink-owner"
        self.receive_interrupt = receive_interrupt
        self.sent = []
        self.closed = False

    def receive(self):
        if self.receive_interrupt:
            raise KeyboardInterrupt
        return []

    def send(self, message):
        self.sent.append(message)

    def close(self):
        self.closed = True


class PersonalAgentBaselineTests(unittest.TestCase):
    def test_database_resolution_precedence(self):
        with tempfile.TemporaryDirectory() as temp:
            explicit = Path(temp) / "explicit.sqlite3"
            with patch.object(config, "INBOX_DB_PATH", "configured.sqlite3"), patch.object(
                config, "PROJECT_ROOT", Path(temp)
            ), patch.object(config, "DEFAULT_DATABASE_PATH", Path(temp) / "default.sqlite3"):
                self.assertEqual(config.resolve_database_path(explicit), explicit)
                self.assertEqual(config.resolve_database_path(), Path(temp) / "configured.sqlite3")
            with patch.object(config, "INBOX_DB_PATH", ""), patch.object(
                config, "DEFAULT_DATABASE_PATH", Path(temp) / "default.sqlite3"
            ):
                self.assertEqual(config.resolve_database_path(), Path(temp) / "default.sqlite3")

    def test_run_mvp_and_personal_runtime_share_canonical_database(self):
        with tempfile.TemporaryDirectory() as temp:
            database = Path(temp) / "nested" / "inbox_agent.sqlite3"
            output = Path(temp) / "pack.md"
            with patch.object(config, "INBOX_DB_PATH", ""), patch.object(
                config, "DEFAULT_DATABASE_PATH", database
            ):
                summary = run_mvp("sample", None, "file", output)
                self.assertEqual(Path(summary["database_path"]), database)
                provider = MockPersonalMessagingProvider()
                bundle = build_personal_agent_runtime(provider, allowed_contact="owner")
                try:
                    self.assertEqual(bundle.database_path, database)
                    tables = {
                        row[0]
                        for row in bundle.chat_store.connection.execute(
                            "SELECT name FROM sqlite_master WHERE type='table'"
                        ).fetchall()
                    }
                    self.assertTrue({"emails", "classifications", "chat_messages"}.issubset(tables))
                finally:
                    bundle.chat_store.close()

    def test_listener_without_db_path_uses_resolved_database(self):
        with tempfile.TemporaryDirectory() as temp:
            database = Path(temp) / "default.sqlite3"
            provider = StubProvider(receive_interrupt=True)
            with patch.object(config, "INBOX_DB_PATH", ""), patch.object(
                config, "DEFAULT_DATABASE_PATH", database
            ), patch.object(run_weixin_ilink, "_provider", return_value=provider):
                result = run_weixin_ilink.main(
                    ["--mode", "listen", "--credentials-path", str(Path(temp) / "credentials.json")]
                )
            self.assertEqual(result, 0)
            self.assertTrue(database.exists())
            self.assertTrue(provider.closed)

    def test_proactive_without_db_path_uses_resolved_database(self):
        with tempfile.TemporaryDirectory() as temp:
            database = Path(temp) / "default.sqlite3"
            provider = StubProvider()
            with patch.object(config, "INBOX_DB_PATH", ""), patch.object(
                config, "DEFAULT_DATABASE_PATH", database
            ), patch.object(run_weixin_ilink, "_provider", return_value=provider):
                result = run_weixin_ilink.main(
                    ["--mode", "proactive", "--credentials-path", str(Path(temp) / "credentials.json")]
                )
            self.assertEqual(result, 0)
            self.assertTrue(database.exists())
            self.assertEqual(len(provider.sent), 1)

    def test_status_is_local_and_redacts_credentials_and_owner(self):
        with tempfile.TemporaryDirectory() as temp:
            credentials = Path(temp) / "credentials.json"
            IlinkStateStore(credentials).save(
                {
                    "bot_token": "bot-secret",
                    "bot_id": "bot-id-secret",
                    "ilink_user_id": "scanner-secret",
                    "base_url": "https://api.example",
                    "owner_id": "owner-secret",
                    "context_tokens": {"owner-secret": "context-secret"},
                    "get_updates_buf": "cursor-secret",
                }
            )
            output = StringIO()
            with redirect_stdout(output):
                result = run_weixin_ilink.main(
                    [
                        "--mode",
                        "status",
                        "--credentials-path",
                        str(credentials),
                        "--db-path",
                        str(Path(temp) / "missing.sqlite3"),
                    ]
                )
            rendered = output.getvalue()
            self.assertEqual(result, 0)
            for secret in ("bot-secret", "bot-id-secret", "scanner-secret", "owner-secret", "context-secret", "cursor-secret"):
                self.assertNotIn(secret, rendered)
            self.assertIn("iLink credentials: present", rendered)
            self.assertIn("owner bound: yes", rendered)
            self.assertIn("database exists: no", rendered)

    def test_default_credential_path_is_centralized_and_deterministic(self):
        self.assertEqual(run_weixin_ilink.DEFAULT_CREDENTIALS_PATH, config.PERSONAL_WECHAT_CREDENTIALS_PATH)


if __name__ == "__main__":
    unittest.main()
