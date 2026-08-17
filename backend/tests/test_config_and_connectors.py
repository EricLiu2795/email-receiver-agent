import importlib
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))


def clear_app_modules():
    for module_name in list(sys.modules):
        if module_name == "config" or module_name.startswith("connectors"):
            sys.modules.pop(module_name)


class ConfigAndConnectorTests(unittest.TestCase):
    def tearDown(self):
        clear_app_modules()

    def import_config(self, environment=None, dotenv_values=None):
        clear_app_modules()
        environment = environment or {}
        dotenv_values = dotenv_values or {}

        def fake_load_dotenv(_path):
            for name, value in dotenv_values.items():
                os.environ.setdefault(name, value)
            return True

        with patch.dict(os.environ, environment, clear=True):
            with patch("dotenv.load_dotenv", side_effect=fake_load_dotenv):
                return importlib.import_module("config")

    def import_loader(self, environment):
        self.import_config(environment)
        return importlib.import_module("connectors.email_loader")

    def test_dotenv_values_are_loaded_before_gmail_configuration(self):
        config = self.import_config(
            dotenv_values={
                "ENABLED_CONNECTORS": "gmail",
                "GMAIL_ACCOUNT_NAME": "test-account",
                "GMAIL_MAX_RESULTS": "7",
                "GMAIL_QUERY": "label:inbox",
            }
        )

        self.assertEqual(config.ENABLED_CONNECTORS, ["gmail"])
        self.assertEqual(config.GMAIL_ACCOUNT_NAME, "test-account")
        self.assertEqual(config.GMAIL_MAX_RESULTS, 7)
        self.assertEqual(config.GMAIL_QUERY, "label:inbox")

    def test_sample_only_loads_sample_without_importing_gmail(self):
        loader = self.import_loader({"ENABLED_CONNECTORS": "sample"})

        emails = loader.load_emails()

        self.assertEqual(len(emails), 10)
        self.assertNotIn("connectors.gmail_connector", sys.modules)
        self.assertNotIn("connectors.gmail_auth", sys.modules)

    def test_unknown_connector_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Unsupported connector.*imap"):
            self.import_config({"ENABLED_CONNECTORS": "sample, IMAP"})

    def test_invalid_gmail_max_results_is_rejected_when_gmail_enabled(self):
        for value in ("0", "-1", "not-a-number"):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "GMAIL_MAX_RESULTS must be a positive integer"):
                    self.import_config(
                        {"ENABLED_CONNECTORS": "gmail", "GMAIL_MAX_RESULTS": value}
                    )

    def test_invalid_gmail_max_results_is_ignored_when_gmail_disabled(self):
        config = self.import_config(
            {"ENABLED_CONNECTORS": "sample", "GMAIL_MAX_RESULTS": "not-a-number"}
        )

        self.assertEqual(config.ENABLED_CONNECTORS, ["sample"])
        self.assertIsNone(config.GMAIL_MAX_RESULTS)

    def test_llm_provider_and_credentials_load_while_shadow_mode_is_disabled(self):
        config = self.import_config(
            {"LLM_SHADOW_MODE": "false", "LLM_MAX_BODY_CHARS": "not-a-number"},
            dotenv_values={
                "LLM_PROVIDER": " OpenAI ",
                "OPENAI_API_KEY": "test-openai-key",
                "OPENAI_MODEL_ID": "gpt-5-nano",
                "GEMINI_API_KEY": "test-gemini-key",
                "GEMINI_MODEL_ID": "gemini-test",
                "MOONSHOT_API_KEY": "test-moonshot-key",
                "KIMI_BASE_URL": "https://api.moonshot.cn/v1",
                "KIMI_MODEL_ID": "kimi-k2.6",
                "KIMI_REASONING_EFFORT": "low",
            },
        )
        self.assertFalse(config.LLM_SHADOW_MODE)
        self.assertIsNone(config.LLM_MAX_BODY_CHARS)
        self.assertEqual(config.LLM_PROVIDER, "openai")
        self.assertEqual(config.OPENAI_API_KEY, "test-openai-key")
        self.assertEqual(config.OPENAI_MODEL_ID, "gpt-5-nano")
        self.assertEqual(config.GEMINI_API_KEY, "test-gemini-key")
        self.assertEqual(config.GEMINI_MODEL_ID, "gemini-test")
        self.assertEqual(config.MOONSHOT_API_KEY, "test-moonshot-key")
        self.assertEqual(config.KIMI_BASE_URL, "https://api.moonshot.cn/v1")
        self.assertEqual(config.KIMI_MODEL_ID, "kimi-k2.6")
        self.assertEqual(config.KIMI_REASONING_EFFORT, "low")

    def test_action_lifecycle_d3_rollout_is_separately_opt_in(self):
        default = self.import_config({})
        self.assertFalse(default.ACTION_LIFECYCLE_ENABLED)
        self.assertFalse(default.ACTION_LIFECYCLE_D3_ENABLED)

        d3 = self.import_config(
            {
                "ACTION_LIFECYCLE_ENABLED": "false",
                "ACTION_LIFECYCLE_D3_ENABLED": "true",
            }
        )
        self.assertFalse(d3.ACTION_LIFECYCLE_ENABLED)
        self.assertTrue(d3.ACTION_LIFECYCLE_D3_ENABLED)

    def test_invalid_action_lifecycle_d3_flag_fails_configuration(self):
        with self.assertRaisesRegex(
            ValueError, "ACTION_LIFECYCLE_D3_ENABLED must be true or false"
        ):
            self.import_config({"ACTION_LIFECYCLE_D3_ENABLED": "sometimes"})

    def test_environment_values_take_precedence_over_dotenv_values(self):
        config = self.import_config(
            {"OPENAI_MODEL_ID": "environment-model"},
            dotenv_values={"OPENAI_MODEL_ID": "dotenv-model"},
        )
        self.assertEqual(config.OPENAI_MODEL_ID, "environment-model")

    def test_shadow_mode_does_not_validate_provider_or_provider_credentials(self):
        config = self.import_config({"LLM_SHADOW_MODE": "true", "LLM_PROVIDER": "unknown"})
        self.assertEqual(config.LLM_PROVIDER, "unknown")
        self.assertEqual(config.LLM_MODEL_ID, "structured-model")
        self.assertIsNotNone(config.LLM_MAX_BODY_CHARS)

    def test_outlook_selection_fails_explicitly(self):
        loader = self.import_loader({"ENABLED_CONNECTORS": "outlook"})

        with self.assertRaisesRegex(NotImplementedError, "Outlook connector is not implemented"):
            loader.load_emails()


if __name__ == "__main__":
    unittest.main()
