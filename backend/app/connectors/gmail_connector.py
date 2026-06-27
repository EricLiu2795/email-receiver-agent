from email.utils import parseaddr
from googleapiclient.discovery import build
from connectors.gmail_auth import get_gmail_credentials
from config import GMAIL_ACCOUNT_NAME, GMAIL_MAX_RESULTS, GMAIL_QUERY
import base64

def load_gmail_emails(max_results=GMAIL_MAX_RESULTS):
    creds = get_gmail_credentials()
    service = build("gmail", "v1", credentials=creds)

    result = service.users().messages().list(
        userId="me",
        maxResults=max_results,
        q=GMAIL_QUERY
    ).execute()

    messages = result.get("messages", [])

    emails = []

    for message_summary in messages:
        message_id = message_summary["id"]

        full_message = service.users().messages().get(
            userId="me",
            id=message_id,
            format="full"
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
    from_name, from_email = parseaddr(from_header)
    to_header = get_header(headers, "To")
    subject = get_header(headers, "Subject")
    date = get_header(headers, "Date")
    payload = message.get("payload", {})
    if not from_name:
        from_name = from_email
    body = extract_plain_text_body(message.get("payload", {}))

    if not body:
        body = message.get("snippet", "")
    return {
            "id": message["id"],
            "account": GMAIL_ACCOUNT_NAME ,
            "provider": "gmail",
            "from_name": from_name,
            "from_email": from_email,
            "to": to_header,
            "subject": subject,
            "received_at": date,
            "body": body,
            "labels": message.get("labelIds", []),
            "has_attachments": has_attachment(payload)
    }

def decode_base64url(data):
    if not data:
        return ""

    decoded_bytes = base64.urlsafe_b64decode(data)
    return decoded_bytes.decode("utf-8", errors="replace")

def extract_plain_text_body(payload):
    mime_type = payload.get("mimeType", "")
    body_data = payload.get("body", {}).get("data")

    if mime_type == "text/plain" and body_data:
        return decode_base64url(body_data)

    for part in payload.get("parts", []):
        part_mime_type = part.get("mimeType", "")
        part_body_data = part.get("body", {}).get("data")

        if part_mime_type == "text/plain" and part_body_data:
            return decode_base64url(part_body_data)

    return ""

def has_attachment(payload):
    if not payload:
        return False

    parts = payload.get("parts", [])

    for part in parts:
        filename = part.get("filename", "")

        if filename:
            return True

    return False