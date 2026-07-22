from pathlib import Path
import os
import sys
import tempfile
import unittest
from unittest.mock import patch


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from connectors.gmail_auth import (
    GmailAuthConfigurationError,
    GmailAuthError,
    GmailTokenPersistenceError,
    get_gmail_credentials,
    persist_gmail_token,
)


class FakeCredentials:
    def __init__(self, valid=False, expired=False, refresh_token=None, serialized="token-data"):
        self.valid = valid
        self.expired = expired
        self.refresh_token = refresh_token
        self.serialized = serialized
        self.refresh_calls = []

    def refresh(self, request):
        self.refresh_calls.append(request)
        self.valid = True
        self.expired = False

    def to_json(self):
        return self.serialized


class FailingRefreshCredentials(FakeCredentials):
    def refresh(self, request):
        raise RuntimeError("refresh failed")


class FakeFlow:
    def __init__(self, credentials):
        self.credentials = credentials
        self.calls = []

    def run_local_server(self, port):
        self.calls.append(port)
        return self.credentials


class GmailAuthTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.directory = Path(self.temporary_directory.name)
        self.credentials_path = self.directory / "client.json"
        self.token_path = self.directory / "tokens" / "gmail_token.json"

    def tearDown(self):
        self.temporary_directory.cleanup()

    def create_client_file(self):
        self.credentials_path.write_text("{}", encoding="utf-8")

    def test_valid_unexpired_token_is_reused(self):
        self.token_path.parent.mkdir()
        self.token_path.write_text("saved", encoding="utf-8")
        credentials = FakeCredentials(valid=True)
        loader_calls = []

        result = get_gmail_credentials(
            self.credentials_path,
            self.token_path,
            credential_loader=lambda path: loader_calls.append(path) or credentials,
            flow_factory=lambda _path: self.fail("interactive flow should not run"),
        )

        self.assertIs(result, credentials)
        self.assertEqual(loader_calls, [self.token_path])

    def test_expired_refreshable_token_is_refreshed_and_persisted(self):
        self.token_path.parent.mkdir()
        self.token_path.write_text("saved", encoding="utf-8")
        credentials = FakeCredentials(expired=True, refresh_token="refresh")
        persisted = []

        result = get_gmail_credentials(
            self.credentials_path,
            self.token_path,
            credential_loader=lambda _path: credentials,
            request_factory=lambda: "request",
            token_writer=lambda value, path: persisted.append((value, path)),
        )

        self.assertIs(result, credentials)
        self.assertEqual(credentials.refresh_calls, ["request"])
        self.assertEqual(persisted, [(credentials, self.token_path)])

    def test_missing_token_uses_injected_interactive_flow_and_creates_parent_directory(self):
        self.create_client_file()
        credentials = FakeCredentials(valid=True)
        flow = FakeFlow(credentials)

        result = get_gmail_credentials(
            self.credentials_path,
            self.token_path,
            flow_factory=lambda _path: flow,
        )

        self.assertIs(result, credentials)
        self.assertEqual(flow.calls, [0])
        self.assertTrue(self.token_path.is_file())

    def test_malformed_token_falls_back_to_interactive_flow(self):
        self.token_path.parent.mkdir()
        self.token_path.write_text("broken", encoding="utf-8")
        self.create_client_file()
        flow = FakeFlow(FakeCredentials(valid=True))

        with self.assertLogs("connectors.gmail_auth", level="WARNING") as logs:
            result = get_gmail_credentials(
                self.credentials_path,
                self.token_path,
                credential_loader=lambda _path: (_ for _ in ()).throw(ValueError("bad json")),
                flow_factory=lambda _path: flow,
            )

        self.assertIs(result, flow.credentials)
        self.assertIn("auth_stage=token_load category=token_unusable", "\n".join(logs.output))

    def test_token_object_missing_expected_fields_falls_back_to_interactive_flow(self):
        self.token_path.parent.mkdir()
        self.token_path.write_text("saved", encoding="utf-8")
        self.create_client_file()
        flow = FakeFlow(FakeCredentials(valid=True))

        with self.assertLogs("connectors.gmail_auth", level="WARNING") as logs:
            result = get_gmail_credentials(
                self.credentials_path,
                self.token_path,
                credential_loader=lambda _path: object(),
                flow_factory=lambda _path: flow,
            )

        self.assertIs(result, flow.credentials)
        self.assertIn("auth_stage=token_load category=token_unusable", "\n".join(logs.output))

    def test_missing_client_file_fails_before_interactive_flow(self):
        flow_called = False

        def flow_factory(_path):
            nonlocal flow_called
            flow_called = True

        with self.assertRaisesRegex(GmailAuthConfigurationError, "client credential file"):
            get_gmail_credentials(
                self.credentials_path,
                self.token_path,
                flow_factory=flow_factory,
            )
        self.assertFalse(flow_called)

    def test_token_persistence_uses_atomic_replacement(self):
        self.token_path.parent.mkdir()
        self.token_path.write_text("old-token", encoding="utf-8")
        credentials = FakeCredentials(valid=True, serialized="new-token")

        with patch("connectors.gmail_auth.os.replace", wraps=os.replace) as replace:
            persist_gmail_token(credentials, self.token_path)

        self.assertTrue(replace.called)
        self.assertEqual(self.token_path.read_text(encoding="utf-8"), "new-token")
        self.assertFalse(list(self.token_path.parent.glob("*.tmp")))

    def test_persistence_failure_is_sanitized(self):
        credentials = FakeCredentials(valid=True)
        with patch("connectors.gmail_auth.tempfile.mkstemp", side_effect=OSError("disk error")):
            with self.assertRaisesRegex(GmailTokenPersistenceError, "Unable to persist Gmail OAuth token safely"):
                persist_gmail_token(credentials, self.token_path)

    def test_refresh_failure_falls_back_to_interactive_flow(self):
        self.token_path.parent.mkdir()
        self.token_path.write_text("saved", encoding="utf-8")
        self.create_client_file()
        flow = FakeFlow(FakeCredentials(valid=True))

        with self.assertLogs("connectors.gmail_auth", level="WARNING") as logs:
            result = get_gmail_credentials(
                self.credentials_path,
                self.token_path,
                credential_loader=lambda _path: FailingRefreshCredentials(expired=True, refresh_token="refresh"),
                request_factory=lambda: "request",
                flow_factory=lambda _path: flow,
            )

        self.assertIs(result, flow.credentials)
        self.assertIn("auth_stage=token_refresh category=refresh_failed", "\n".join(logs.output))

    def test_interactive_flow_failure_is_a_clear_auth_error(self):
        self.create_client_file()
        with self.assertRaisesRegex(GmailAuthError, "interactive OAuth flow failed"):
            get_gmail_credentials(
                self.credentials_path,
                self.token_path,
                flow_factory=lambda _path: (_ for _ in ()).throw(RuntimeError("flow failed")),
            )


if __name__ == "__main__":
    unittest.main()
