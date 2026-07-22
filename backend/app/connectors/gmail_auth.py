"""Local OAuth credential handling for the Gmail connector."""

import logging
import os
from pathlib import Path
import tempfile

from config import GMAIL_CREDENTIALS_PATH, GMAIL_TOKEN_PATH


SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
logger = logging.getLogger(__name__)


class GmailAuthError(RuntimeError):
    """Raised when Gmail authentication cannot complete."""


class GmailAuthConfigurationError(GmailAuthError):
    """Raised when local Gmail OAuth client configuration is unusable."""


class GmailTokenPersistenceError(GmailAuthError):
    """Raised when credentials cannot be safely written to the token file."""


def _load_credentials_from_file(token_path):
    from google.oauth2.credentials import Credentials

    return Credentials.from_authorized_user_file(token_path, SCOPES)


def _create_refresh_request():
    from google.auth.transport.requests import Request

    return Request()


def _create_installed_app_flow(credentials_path):
    from google_auth_oauthlib.flow import InstalledAppFlow

    return InstalledAppFlow.from_client_secrets_file(credentials_path, SCOPES)


def _validate_client_credentials_path(credentials_path):
    if not credentials_path.is_file():
        raise GmailAuthConfigurationError(
            "Gmail OAuth client credential file is missing or is not a regular file."
        )


def persist_gmail_token(credentials, token_path):
    """Atomically persist credentials without exposing token contents in errors or logs."""
    token_path = Path(token_path)
    temporary_path = None

    try:
        serialized_credentials = credentials.to_json()
        if not isinstance(serialized_credentials, str):
            raise TypeError("Credential serialization did not return text.")

        token_path.parent.mkdir(parents=True, exist_ok=True)
        file_descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{token_path.name}.", suffix=".tmp", dir=token_path.parent, text=True
        )
        temporary_path = Path(temporary_name)
        with os.fdopen(file_descriptor, "w", encoding="utf-8") as token_file:
            token_file.write(serialized_credentials)
            token_file.flush()
            os.fsync(token_file.fileno())

        # Best-effort only: POSIX permissions are not uniformly available on Windows.
        try:
            os.chmod(temporary_path, 0o600)
        except OSError:
            pass

        os.replace(temporary_path, token_path)
        temporary_path = None
        try:
            os.chmod(token_path, 0o600)
        except OSError:
            pass
    except Exception as exc:
        raise GmailTokenPersistenceError("Unable to persist Gmail OAuth token safely.") from exc
    finally:
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                pass


def _is_valid_credentials(credentials):
    return bool(getattr(credentials, "valid", False))


def _has_refreshable_token(credentials):
    return bool(
        getattr(credentials, "expired", False)
        and isinstance(getattr(credentials, "refresh_token", None), str)
        and getattr(credentials, "refresh_token", "")
    )


def get_gmail_credentials(
    credentials_path=GMAIL_CREDENTIALS_PATH,
    token_path=GMAIL_TOKEN_PATH,
    credential_loader=None,
    request_factory=None,
    flow_factory=None,
    token_writer=None,
):
    """Reuse, refresh, or interactively obtain Gmail credentials.

    A malformed/unusable saved token and a failed refresh both fall back to the
    installed-app OAuth flow. Token persistence failures remain actionable errors.
    """
    credentials_path = Path(credentials_path)
    token_path = Path(token_path)
    credential_loader = credential_loader or _load_credentials_from_file
    request_factory = request_factory or _create_refresh_request
    flow_factory = flow_factory or _create_installed_app_flow
    token_writer = token_writer or persist_gmail_token
    credentials = None

    if token_path.exists():
        try:
            credentials = credential_loader(token_path)
        except Exception:
            logger.warning("provider=gmail auth_stage=token_load category=token_unusable")

    if _is_valid_credentials(credentials):
        logger.info("provider=gmail auth_stage=token_reuse")
        return credentials

    if _has_refreshable_token(credentials):
        try:
            credentials.refresh(request_factory())
            if not _is_valid_credentials(credentials):
                raise GmailAuthError("Refreshed Gmail credentials are not valid.")
            token_writer(credentials, token_path)
            logger.info("provider=gmail auth_stage=token_refresh")
            return credentials
        except GmailTokenPersistenceError:
            raise
        except Exception:
            logger.warning("provider=gmail auth_stage=token_refresh category=refresh_failed")
            credentials = None
    elif credentials is not None:
        logger.warning("provider=gmail auth_stage=token_load category=token_unusable")

    _validate_client_credentials_path(credentials_path)
    try:
        flow = flow_factory(credentials_path)
        credentials = flow.run_local_server(port=0)
        if not _is_valid_credentials(credentials):
            raise GmailAuthError("Interactive Gmail OAuth did not return valid credentials.")
        token_writer(credentials, token_path)
        logger.info("provider=gmail auth_stage=interactive_oauth")
        return credentials
    except GmailTokenPersistenceError:
        raise
    except GmailAuthError:
        raise
    except Exception as exc:
        raise GmailAuthError("Gmail interactive OAuth flow failed.") from exc
