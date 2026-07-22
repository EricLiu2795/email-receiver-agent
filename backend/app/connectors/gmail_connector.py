from config import GMAIL_ACCOUNT_NAME, GMAIL_MAX_RESULTS, GMAIL_QUERY
from connectors.gmail_parser import (
    convert_gmail_message_to_email as _convert_gmail_message_to_email,
    decode_gmail_body,
    extract_preferred_body,
    has_attachment,
)
import logging


logger = logging.getLogger(__name__)


class GmailConnectorError(RuntimeError):
    """Raised when Gmail cannot list messages for the current connector run."""


def _get_gmail_service():
    from connectors.gmail_auth import get_gmail_credentials
    from googleapiclient.discovery import build

    creds = get_gmail_credentials()
    return build("gmail", "v1", credentials=creds)


def _list_messages_page(service, max_results, page_token=None):
    request_arguments = {
        "userId": "me",
        "maxResults": max_results,
        "q": GMAIL_QUERY,
    }
    if page_token:
        request_arguments["pageToken"] = page_token

    try:
        result = service.users().messages().list(**request_arguments).execute()
    except Exception as exc:
        raise GmailConnectorError("Gmail list request failed.") from exc

    if not isinstance(result, dict):
        raise GmailConnectorError("Gmail list request returned an invalid response.")
    return result


def _get_message_id(message_reference):
    if not isinstance(message_reference, dict):
        return None

    message_id = message_reference.get("id")
    if isinstance(message_id, str) and message_id:
        return message_id
    return None


def load_gmail_emails(max_results=GMAIL_MAX_RESULTS, service=None):
    """Load up to ``max_results`` Gmail message references across list pages.

    The limit caps both full-message fetch attempts and normalized emails returned,
    so a failed message can reduce the returned count but never causes more than
    the configured number of detail requests in one run.
    """
    if not isinstance(max_results, int) or max_results <= 0:
        raise GmailConnectorError("Gmail max_results must be a positive integer.")

    if service is None:
        try:
            service = _get_gmail_service()
        except Exception as exc:
            raise GmailConnectorError("Unable to create Gmail service.") from exc

    emails = []
    detail_requests = 0
    page_token = None
    requested_page_tokens = set()

    while detail_requests < max_results:
        if page_token is not None:
            if page_token in requested_page_tokens:
                logger.warning(
                    "provider=gmail category=repeated_page_token"
                )
                break
            requested_page_tokens.add(page_token)

        remaining = max_results - detail_requests
        result = _list_messages_page(service, remaining, page_token)
        messages = result.get("messages", [])
        if not isinstance(messages, list):
            raise GmailConnectorError("Gmail list request returned invalid messages.")

        for message_reference in messages:
            if detail_requests >= max_results:
                break

            message_id = _get_message_id(message_reference)
            if message_id is None:
                logger.warning("provider=gmail category=missing_message_id")
                continue

            detail_requests += 1
            try:
                full_message = service.users().messages().get(
                    userId="me",
                    id=message_id,
                    format="full",
                ).execute()
            except Exception:
                logger.warning(
                    "provider=gmail message_id=%s category=message_fetch_failed",
                    message_id,
                )
                continue

            try:
                email = convert_gmail_message_to_email(full_message)
            except Exception:
                logger.warning(
                    "provider=gmail message_id=%s category=message_normalization_failed",
                    message_id,
                )
                continue

            emails.append(email)

        next_page_token = result.get("nextPageToken")
        if not isinstance(next_page_token, str) or not next_page_token:
            break
        page_token = next_page_token

    return emails

def convert_gmail_message_to_email(message):
    return _convert_gmail_message_to_email(message, GMAIL_ACCOUNT_NAME)

def decode_base64url(data):
    """Backward-compatible alias for the safe Gmail body decoder."""
    return decode_gmail_body(data)

def extract_plain_text_body(payload):
    """Backward-compatible alias returning the preferred Gmail body."""
    return extract_preferred_body(payload)
