"""Offline tests for the explicit Assistant retrieval HTTP seam."""

from http.client import HTTPConnection
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from api.personal_action_api import PersonalActionApiApp, make_server  # noqa: E402
from test_personal_action_api import _seed  # noqa: E402


class AssistantApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / "assistant.sqlite3"
        _seed(self.db)
        self.app = PersonalActionApiApp(self.db)

    def tearDown(self):
        self.temp.cleanup()

    def test_explicit_operations_return_action_views_and_provenance(self):
        listed = self.app.assistant_query({
            "operation": "list_actions",
            "state": "needs_user_action",
        })
        self.assertEqual([item["id"] for item in listed["matches"]], ["act-needs"])
        self.assertEqual(listed["provenance"][0]["sourceType"], "action")

        detail = self.app.assistant_query({"operation": "get_action", "action_id": "act-needs"})
        self.assertEqual(detail["action"]["goal"], "Preserve uncommitted cloud work")

        history = self.app.assistant_query({
            "operation": "get_action_history",
            "action_id": "act-needs",
        })
        self.assertEqual(history["history"][0]["eventType"], "created")
        self.assertEqual(history["history"][0]["provenance"]["sourceType"], "action_event")

        search = self.app.assistant_query({"operation": "search_evidence", "query": "Codespace"})
        self.assertEqual([item["messageId"] for item in search["evidence"]], ["ev-1"])
        self.assertEqual(
            {item["id"] for item in search["matches"]},
            {"act-needs", "act-wait", "act-done"},
        )
        self.assertEqual(search["evidence"][0]["provenance"]["sourceType"], "email")

    def test_post_assistant_query_is_bounded_and_errors_are_safe(self):
        server = make_server(self.app, "127.0.0.1", 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            connection = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
            body = json.dumps({
                "operation": "list_actions",
                "state": "waiting_for_other_party",
                "limit": 1,
            })
            connection.request("POST", "/api/assistant/query", body, {"Content-Type": "application/json"})
            response = connection.getresponse()
            payload = json.loads(response.read())
            self.assertEqual(response.status, 200)
            self.assertEqual([item["id"] for item in payload["matches"]], ["act-wait"])

            invalid = json.dumps({"operation": "list_actions", "state": "not-a-state"})
            connection.request("POST", "/api/assistant/query", invalid, {"Content-Type": "application/json"})
            response = connection.getresponse()
            self.assertEqual(response.status, 400)
            self.assertIn("lifecycle", json.loads(response.read())["error"].lower())
            connection.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)


if __name__ == "__main__":
    unittest.main()
