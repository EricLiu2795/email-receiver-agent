"""Manual Gmail diagnostic; it lists only a message count, never message content."""

import logging
from pathlib import Path
import sys


APP_DIR = Path(__file__).resolve().parents[1]
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from connectors.gmail_auth import GmailAuthError, get_gmail_credentials


logger = logging.getLogger(__name__)

def list_recent_messages(service, max_results=5):
    result = service.users().messages().list(
        userId="me",
        maxResults=max_results
    ).execute()

    messages = result.get("messages", [])

    logger.info("Gmail diagnostic listed %d message references.", len(messages))
    return len(messages)
        
def main():
    try:
        creds = get_gmail_credentials()
    except GmailAuthError:
        logger.error("Gmail diagnostic authentication failed.")
        return

    from googleapiclient.discovery import build

    service = build("gmail", "v1", credentials=creds)
    list_recent_messages(service, max_results=5)

    
if __name__ == "__main__":
    main()
