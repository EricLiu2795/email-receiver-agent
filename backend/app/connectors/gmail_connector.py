from config import GMAIL_ACCOUNT_NAME, GMAIL_MAX_RESULTS, GMAIL_QUERY
from connectors.hydration import (
    ConversationHydrationConfigurationError,
    ConversationHydrationError,
    ConversationHydrationResult,
)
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


class GmailConversationHydrationError(ConversationHydrationError):
    """Raised when Gmail cannot fetch or normalize a requested conversation."""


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


class GmailConversationHydrationProvider:
    """Optional Gmail implementation of the provider-neutral hydration contract.

    This class performs one ``threads.get`` request and returns normalized
    evidence only. It has no SQLite, classification, or digest side effects.
    """

    provider_name = "gmail"

    def __init__(self, account_name=None, service=None):
        self.account_name = account_name or GMAIL_ACCOUNT_NAME
        if not isinstance(self.account_name, str) or not self.account_name.strip():
            raise ConversationHydrationConfigurationError(
                "Gmail hydration requires an account identity."
            )
        self.account_name = self.account_name.strip()
        if service is None and self.account_name != GMAIL_ACCOUNT_NAME:
            raise ConversationHydrationConfigurationError(
                "Gmail hydration account is not the configured authenticated account."
            )
        try:
            self.service = service if service is not None else _get_gmail_service()
        except Exception as exc:
            raise GmailConversationHydrationError(
                "Unable to create the Gmail service for conversation hydration."
            ) from exc

    def fetch_conversation(self, account, provider_conversation_id):
        if not isinstance(account, str) or not account.strip():
            raise ConversationHydrationConfigurationError(
                "Gmail hydration requires an account identity."
            )
        if account.strip() != self.account_name:
            raise ConversationHydrationConfigurationError(
                "Gmail hydration account does not match the configured provider context."
            )
        if not isinstance(provider_conversation_id, str) or not provider_conversation_id.strip():
            raise ConversationHydrationConfigurationError(
                "A provider conversation identifier is required for Gmail hydration."
            )

        try:
            response = self.service.users().threads().get(
                userId="me",
                id=provider_conversation_id.strip(),
                format="full",
            ).execute()
        except Exception as exc:
            raise GmailConversationHydrationError(
                "Gmail conversation request failed."
            ) from exc

        if not isinstance(response, dict) or not isinstance(response.get("messages"), list):
            raise GmailConversationHydrationError(
                "Gmail conversation response did not contain a message list."
            )

        normalized = []
        skipped_message_count = 0
        for raw_message in response["messages"]:
            message_id = raw_message.get("id") if isinstance(raw_message, dict) else None
            try:
                email = _convert_gmail_message_to_email(raw_message, self.account_name)
            except Exception:
                skipped_message_count += 1
                logger.warning(
                    "provider=gmail category=conversation_message_normalization_failed message_id=%s",
                    message_id if isinstance(message_id, str) else "unavailable",
                )
                continue
            # Gmail normally includes threadId on each message. If a mocked or
            # older response omits it, the requested provider hint is still
            # trustworthy and may be filled without inventing a new identity.
            if email.provider_conversation_id is None:
                email.provider_conversation_id = provider_conversation_id.strip()
                email.thread_id = provider_conversation_id.strip()
            normalized.append(email)

        if not normalized:
            raise GmailConversationHydrationError(
                "Gmail conversation contained no usable normalized messages."
            )
        normalized.sort(key=lambda email: (email.received_at, email.id))
        return ConversationHydrationResult(
            normalized,
            complete=skipped_message_count == 0,
            skipped_message_count=skipped_message_count,
        )


# Descriptive alias for callers that prefer the shorter provider name.
GmailConversationProvider = GmailConversationHydrationProvider

def convert_gmail_message_to_email(message):
    return _convert_gmail_message_to_email(message, GMAIL_ACCOUNT_NAME)

def decode_base64url(data):
    """Backward-compatible alias for the safe Gmail body decoder."""
    return decode_gmail_body(data)

def extract_plain_text_body(payload):
    """Backward-compatible alias returning the preferred Gmail body."""
    return extract_preferred_body(payload)
