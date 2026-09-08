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
DEFAULT_DATABASE_PATH = DATA_DIR / "inbox_agent.sqlite3"
PERSONAL_WECHAT_CREDENTIALS_PATH = CREDENTIALS_DIR / "personal_wechat_ilink.json"

load_dotenv(ENV_PATH)

SUPPORTED_CONNECTORS = {"sample", "gmail", "outlook"}
SUPPORTED_LLM_PROVIDERS = {"gemini", "kimi", "openai"}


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

# Provider settings are exposed after dotenv loading. Provider adapters validate
# their own credentials only when explicitly instantiated.
LLM_SHADOW_MODE = _parse_boolean(os.getenv("LLM_SHADOW_MODE", "false"), "LLM_SHADOW_MODE")
ACTION_LIFECYCLE_ENABLED = _parse_boolean(
    os.getenv("ACTION_LIFECYCLE_ENABLED", "false"), "ACTION_LIFECYCLE_ENABLED"
)
# H4-D3A is a separate, explicit rollout boundary.  Existing users who opted
# into the legacy lifecycle path are not silently moved to the new contracts.
ACTION_LIFECYCLE_D3_ENABLED = _parse_boolean(
    os.getenv("ACTION_LIFECYCLE_D3_ENABLED", "false"),
    "ACTION_LIFECYCLE_D3_ENABLED",
)
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "openai").strip().lower()
LLM_MODEL_ID = os.getenv("LLM_MODEL_ID", "structured-model").strip()
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
OPENAI_MODEL_ID = os.getenv("OPENAI_MODEL_ID")
# The conversational Assistant has its own model choice; classification defaults
# remain independent. Credentials are validated only for an agent request.
OPENAI_ASSISTANT_MODEL = os.getenv("OPENAI_ASSISTANT_MODEL", "gpt-5.6-sol").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
GEMINI_MODEL_ID = os.getenv("GEMINI_MODEL_ID")
MOONSHOT_API_KEY = os.getenv("MOONSHOT_API_KEY")
KIMI_BASE_URL = os.getenv("KIMI_BASE_URL", "https://api.moonshot.cn/v1")
KIMI_MODEL_ID = os.getenv("KIMI_MODEL_ID", "kimi-k2.6")
KIMI_REASONING_EFFORT = os.getenv("KIMI_REASONING_EFFORT", "low")
INBOX_DB_PATH = os.getenv("INBOX_DB_PATH", "").strip()

# Shadow mode controls automatic execution only. Its tuning values are only
# needed when normal application flow enables shadow classification.
LLM_MAX_BODY_CHARS = None
LLM_REQUEST_TIMEOUT_SECONDS = _parse_positive_int(
    os.getenv("LLM_REQUEST_TIMEOUT_SECONDS", "15"), "LLM_REQUEST_TIMEOUT_SECONDS"
)
if LLM_SHADOW_MODE:
    LLM_MAX_BODY_CHARS = _parse_positive_int(
        os.getenv("LLM_MAX_BODY_CHARS", "4000"), "LLM_MAX_BODY_CHARS"
    )

# Personal WeChat side experiment is opt-in and isolated from the Inbox Agent.
PERSONAL_AGENT_ENABLED = _parse_boolean(
    os.getenv("PERSONAL_AGENT_ENABLED", "false"), "PERSONAL_AGENT_ENABLED"
)


def resolve_database_path(explicit_cli_path=None) -> Path:
    """Resolve the one local SQLite path shared by Inbox and personal agents.

    Explicit CLI paths are intentionally useful for tests and isolated runs.
    A configured relative path is interpreted relative to the repository root;
    the built-in default is stable and repository-local.
    """
    if explicit_cli_path is not None and str(explicit_cli_path).strip():
        return Path(explicit_cli_path).expanduser()
    if INBOX_DB_PATH:
        configured = Path(INBOX_DB_PATH).expanduser()
        return configured if configured.is_absolute() else PROJECT_ROOT / configured
    return DEFAULT_DATABASE_PATH
