import json
from googleapiclient.discovery import build
from connectors.gmail_auth import get_gmail_credentials

def load_gmail_emails(max_results=5):
    creds = get_gmail_credentials()
    service = build("gmail", "v1", credentials=creds)

    result = service.users().messages().list(
        userId="me",
        maxResults=max_results
    ).execute()

    messages = result.get("messages", [])

    emails = []

    for message_summary in messages:
        message_id = message_summary["id"]

        full_message = service.users().messages().get(
            userId="me",
            id=message_id,
            format="metadata"
        ).execute()

        email = convert_gmail_message_to_email(full_message)
        emails.append(email)

    return emails
def get_header(headers, name):
    for header in headers:
        if header["name"].lower() == name.lower():
            return header["value"]
    return ""

def convert_gmail_message_to_email(message):
    headers = message["payload"]["headers"]
    from_header = get_header(headers, "From")
    to_header = get_header(headers, "To")
    subject = get_header(headers, "Subject")
    date = get_header(headers, "Date")
    return {
            "id": message["id"],
            "account": "jhu_gmail",
            "provider": "gmail",
            "from_name": from_header,
            "from_email": from_header,
            "to": to_header,
            "subject": subject,
            "received_at": date,
            "body": message.get("snippet", ""),
            "labels": message.get("labelIds", []),
            "has_attachments": False
    }