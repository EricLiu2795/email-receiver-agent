from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
BACKEND_DIR = APP_DIR.parent
DATA_DIR = BACKEND_DIR/"data"

SAMPLE_EMAILS_PATH = DATA_DIR/"sample_emails.json"
STATE_PATH = DATA_DIR/"state.json"