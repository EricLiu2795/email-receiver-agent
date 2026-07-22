from pathlib import Path
import os
from dotenv import load_dotenv

APP_DIR = Path(__file__).resolve().parent
BACKEND_DIR = APP_DIR.parent
DATA_DIR = BACKEND_DIR / "data"
PROJECT_ROOT = BACKEND_DIR.parent
ENV_PATH = PROJECT_ROOT / ".env"
CREDENTIALS_DIR = PROJECT_ROOT / "credentials"
GMAIL_CREDENTIALS_PATH = CREDENTIALS_DIR / "gmail_credentials.json"
GMAIL_TOKEN_PATH = CREDENTIALS_DIR / "gmail_token.json"
SAMPLE_EMAILS_PATH = DATA_DIR / "sample_emails.json"
STATE_PATH = DATA_DIR / "state.json"

load_dotenv(ENV_PATH)

SUPPORTED_CONNECTORS = {"sample", "gmail", "outlook"}


class ConfigurationError(ValueError):
    """Raised when the local connector configuration is invalid."""


def _parse_enabled_connectors(raw_connectors):
    connectors = []
    for connector in raw_connectors.split(","):
        normalized_connector = connector.strip().lower()
        if normalized_connector and normalized_connector not in connectors:
            connectors.append(normalized_connector)

    if not connectors:
        raise ConfigurationError("ENABLED_CONNECTORS must include at least one connector.")

    unknown_connectors = sorted(set(connectors) - SUPPORTED_CONNECTORS)
    if unknown_connectors:
        supported = ", ".join(sorted(SUPPORTED_CONNECTORS))
        unknown = ", ".join(unknown_connectors)
        raise ConfigurationError(
            f"Unsupported connector(s): {unknown}. Supported connectors: {supported}."
        )

    return connectors


def _parse_positive_int(value, variable_name):
    try:
        parsed_value = int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigurationError(f"{variable_name} must be a positive integer.") from exc

    if parsed_value <= 0:
        raise ConfigurationError(f"{variable_name} must be a positive integer.")

    return parsed_value


def _parse_boolean(value, variable_name):
    normalized_value = value.strip().lower()
    if normalized_value in {"true", "1", "yes"}:
        return True
    if normalized_value in {"false", "0", "no"}:
        return False
    raise ConfigurationError(f"{variable_name} must be true or false.")


ENABLED_CONNECTORS = _parse_enabled_connectors(os.getenv("ENABLED_CONNECTORS", "sample"))

# Gmail values are only required and validated when Gmail is enabled.
GMAIL_ACCOUNT_NAME = None
GMAIL_MAX_RESULTS = None
GMAIL_QUERY = None
if "gmail" in ENABLED_CONNECTORS:
    GMAIL_ACCOUNT_NAME = os.getenv("GMAIL_ACCOUNT_NAME", "gmail").strip()
    GMAIL_MAX_RESULTS = _parse_positive_int(
        os.getenv("GMAIL_MAX_RESULTS", "5"), "GMAIL_MAX_RESULTS"
    )
    GMAIL_QUERY = os.getenv("GMAIL_QUERY", "in:inbox newer_than:2d").strip()

# Shadow mode is disabled by default; its other values are not required otherwise.
LLM_SHADOW_MODE = _parse_boolean(os.getenv("LLM_SHADOW_MODE", "false"), "LLM_SHADOW_MODE")
LLM_MODEL_ID = None
LLM_MAX_BODY_CHARS = None
LLM_REQUEST_TIMEOUT_SECONDS = None
if LLM_SHADOW_MODE:
    LLM_MODEL_ID = os.getenv("LLM_MODEL_ID", "structured-model").strip()
    LLM_MAX_BODY_CHARS = _parse_positive_int(
        os.getenv("LLM_MAX_BODY_CHARS", "4000"), "LLM_MAX_BODY_CHARS"
    )
    LLM_REQUEST_TIMEOUT_SECONDS = _parse_positive_int(
        os.getenv("LLM_REQUEST_TIMEOUT_SECONDS", "15"), "LLM_REQUEST_TIMEOUT_SECONDS"
    )
