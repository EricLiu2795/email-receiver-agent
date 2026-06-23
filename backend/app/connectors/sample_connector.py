import json
from config import SAMPLE_EMAILS_PATH
def load_emails():
    with open(SAMPLE_EMAILS_PATH, "r", encoding="utf-8") as file:
        emails = json.load(file)
    return emails