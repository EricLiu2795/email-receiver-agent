from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from delivery.providers import DeliveryResult, WeComWebhookDeliveryProvider
from run_mvp import run_mvp


class FakeResponse:
    def __init__(self, payload=None):
        self.payload = payload or {"errcode": 0, "errmsg": "ok"}

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class FakeSession:
    def __init__(self):
        self.calls = []

    def post(self, url, json, timeout):
        self.calls.append((url, json, timeout))
        return FakeResponse()


class MvpTests(unittest.TestCase):
    def test_sample_mvp_persists_classifications_digest_and_file_delivery(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "mvp.sqlite3"
            output_path = Path(directory) / "action_pack.md"
            summary = run_mvp("sample", db_path, "file", output_path)
            self.assertEqual(summary["ingested_count"], 10)
            self.assertEqual(summary["classified_count"], 10)
            self.assertEqual(summary["delivery_status"], "delivered")
            self.assertTrue(output_path.is_file())
            self.assertIn("Action required:", output_path.read_text(encoding="utf-8"))
            connection = sqlite3.connect(db_path)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM emails").fetchone()[0], 10)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM classifications").fetchone()[0], 10)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM digest_runs").fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM delivery_attempts").fetchone()[0], 1)
            provider, model = connection.execute(
                "SELECT provider, model_id FROM classifications LIMIT 1"
            ).fetchone()
            self.assertEqual((provider, model), ("kimi_offline_replay", "kimi-k2.6"))
            connection.close()

    def test_second_run_uses_persisted_classifications(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "mvp.sqlite3"
            first = run_mvp("sample", db_path, "file", Path(directory) / "one.md")
            second = run_mvp("sample", db_path, "file", Path(directory) / "two.md")
            self.assertEqual(first["classified_count"], 10)
            self.assertEqual(second["classified_count"], 0)
            self.assertEqual(second["digest_total"], 10)

    def test_wecom_adapter_uses_official_webhook_payload_without_logging_secret(self):
        session = FakeSession()
        provider = WeComWebhookDeliveryProvider("https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=secret", session)
        result = provider.deliver(None, "Action Pack", "run-1")
        self.assertIsInstance(result, DeliveryResult)
        self.assertEqual(result.status, "delivered")
        url, payload, timeout = session.calls[0]
        self.assertIn("key=secret", url)
        self.assertEqual(payload, {"msgtype": "text", "text": {"content": "Action Pack"}})
        self.assertEqual(timeout, 15)


if __name__ == "__main__":
    unittest.main()
