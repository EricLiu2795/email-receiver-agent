from pathlib import Path
import os
from dotenv import load_dotenv


APP_DIR = Path(__file__).resolve().parent
BACKEND_DIR = APP_DIR.parent
DATA_DIR = BACKEND_DIR/"data"
PROJECT_ROOT = BACKEND_DIR.parent
ENV_PATH = PROJECT_ROOT / ".env"
CREDENTIALS_PATH = PROJECT_ROOT / "credentials" / "gmail_credentials.json"
TOKEN_PATH = PROJECT_ROOT / "credentials" / "gmail_token.json"
CREDENTIALS_DIR = PROJECT_ROOT / "credentials"
GMAIL_CREDENTIALS_PATH = CREDENTIALS_DIR / "gmail_credentials.json"
GMAIL_TOKEN_PATH = CREDENTIALS_DIR / "gmail_token.json"
SAMPLE_EMAILS_PATH = DATA_DIR/"sample_emails.json"
STATE_PATH = DATA_DIR/"state.json"
GMAIL_ACCOUNT_NAME = os.getenv("GMAIL_ACCOUNT_NAME", "gmail")
GMAIL_MAX_RESULTS = int(os.getenv("GMAIL_MAX_RESULTS", "5"))
GMAIL_QUERY = os.getenv("GMAIL_QUERY", "in:inbox newer_than:2d")

load_dotenv(ENV_PATH)
raw_connectors = os.getenv("ENABLED_CONNECTORS", "sample")
ENABLED_CONNECTORS = [
    connector.strip()
    for connector in raw_connectors.split(",")
    if connector.strip()
]