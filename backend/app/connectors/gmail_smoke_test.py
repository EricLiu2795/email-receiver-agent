import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1]
sys.path.append(str(APP_DIR))
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

from config import GMAIL_CREDENTIALS_PATH, GMAIL_TOKEN_PATH

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]

def get_gmail_credentials():
    creds = None
    if GMAIL_TOKEN_PATH.exists():
        creds = Credentials.from_authorized_user_file(
            GMAIL_TOKEN_PATH,
            SCOPES
        )
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(
                GMAIL_CREDENTIALS_PATH,
                SCOPES
            )
            creds = flow.run_local_server(port = 0)

        with open(GMAIL_TOKEN_PATH, "w", encoding="utf-8") as token_file:
            token_file.write(creds.to_json())

    return creds

def list_recent_messages(service, max_results=5):
    result = service.users().messages().list(
        userId="me",
        maxResults=max_results
    ).execute()

    messages = result.get("messages", [])

    if not messages:
        print("No Gmail messages found.")
        return

    for message in messages:
        message_id = message["id"]

        full_message = service.users().messages().get(
            userId="me",
            id=message_id,
            format="metadata"
        ).execute()

        print("Message ID:", message_id)
        print("Snippet:", full_message.get("snippet", ""))
        print("-" * 60)
        
def main():
    creds = get_gmail_credentials()

    if not creds or not creds.valid:
        print("Gmail authentication failed.")
        return

    print("Gmail authentication succeeded.")

    service = build("gmail", "v1", credentials=creds)
    list_recent_messages(service, max_results=5)

    
if __name__ == "__main__":
    main()