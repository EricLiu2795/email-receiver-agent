"""Text-only Tencent iLink provider for the personal-agent experiment.

This module intentionally owns all iLink-specific state.  Routers and services
see only ``IncomingMessage`` and ``OutgoingMessage`` values.  It does not
implement media, groups, typing, scheduling, or automatic re-authentication.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import time
import uuid

import requests

from personal_agent.models import IncomingMessage, OutgoingMessage
from personal_agent.providers.base import PersonalMessagingError


QR_BASE_URL = "https://ilinkai.weixin.qq.com"
DEFAULT_BOT_TYPE = "3"
DEFAULT_LONG_POLL_SECONDS = 35
DEFAULT_REQUEST_TIMEOUT_SECONDS = 20
MAX_SEEN_MESSAGE_IDS = 1000
STALE_CONTEXT_CODES = {-14, -2}


class IlinkError(PersonalMessagingError):
    """Base class for sanitized iLink failures."""


class IlinkConfigurationError(IlinkError):
    """Credentials or provider configuration are missing/invalid."""


class IlinkTransportError(IlinkError):
    """An HTTP/network operation failed without exposing response contents."""


class IlinkProtocolError(IlinkError):
    """The iLink response was malformed or reported a provider error."""


class IlinkSessionError(IlinkError):
    """The bot session or a conversation context token is stale."""


@dataclass(frozen=True)
class IlinkCredentials:
    bot_token: str
    bot_id: str
    ilink_user_id: str
    base_url: str

    def __post_init__(self):
        for field_name in ("bot_token", "bot_id", "ilink_user_id", "base_url"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise IlinkConfigurationError(f"iLink credential field '{field_name}' is missing.")


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


class IlinkStateStore:
    """Atomic JSON storage for credentials and provider-owned runtime state."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def load(self) -> dict:
        if not self.path.exists():
            return {}
        try:
            with self.path.open("r", encoding="utf-8") as handle:
                value = json.load(handle)
        except (OSError, json.JSONDecodeError) as exc:
            raise IlinkConfigurationError("iLink credential state could not be read.") from exc
        if not isinstance(value, dict):
            raise IlinkConfigurationError("iLink credential state must be a JSON object.")
        return value

    def save(self, state: dict) -> None:
        if not isinstance(state, dict):
            raise IlinkConfigurationError("iLink credential state must be a JSON object.")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.path.parent,
                prefix=f".{self.path.name}.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                temporary_path = Path(handle.name)
                json.dump(state, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.chmod(temporary_path, 0o600)
            except OSError:
                # Best-effort permissions; Windows may not support POSIX modes.
                pass
            os.replace(temporary_path, self.path)
            temporary_path = None
        except (OSError, TypeError, ValueError) as exc:
            raise IlinkConfigurationError("iLink credential state could not be saved.") from exc
        finally:
            if temporary_path is not None:
                try:
                    temporary_path.unlink(missing_ok=True)
                except OSError:
                    pass

    def clear(self) -> None:
        try:
            self.path.unlink(missing_ok=True)
        except OSError as exc:
            raise IlinkConfigurationError("iLink credential state could not be cleared.") from exc

    def unbind_owner(self) -> None:
        """Clear only the owner/context binding; retain QR credentials."""
        state = self.load()
        state.pop("owner_id", None)
        state["context_tokens"] = {}
        self.save(state)

    def save_login(self, credentials: IlinkCredentials) -> None:
        previous = self.load()
        state = {
            "bot_token": credentials.bot_token,
            "bot_id": credentials.bot_id,
            "ilink_user_id": credentials.ilink_user_id,
            "base_url": credentials.base_url.rstrip("/"),
            # Preserve explicit owner binding across a re-login, but discard
            # conversation tokens/cursors tied to the old bot session.
            "owner_id": previous.get("owner_id"),
            "context_tokens": {},
            "get_updates_buf": "",
            "seen_message_ids": [],
            "saved_at": _now_utc().isoformat(),
        }
        self.save(state)


class IlinkHttpClient:
    """Small requests-based client for the current Tencent iLink JSON API."""

    def __init__(self, base_url: str = QR_BASE_URL, session=None, timeout_seconds: int = DEFAULT_REQUEST_TIMEOUT_SECONDS):
        if not isinstance(base_url, str) or not base_url.strip():
            raise IlinkConfigurationError("iLink base URL must be non-empty.")
        self.base_url = base_url.rstrip("/")
        self.session = session or requests.Session()
        self.timeout_seconds = timeout_seconds

    @staticmethod
    def _random_uin() -> str:
        value = str(int.from_bytes(os.urandom(4), "big"))
        return base64.b64encode(value.encode("ascii")).decode("ascii")

    def _headers(self, token: str | None = None) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "AuthorizationType": "ilink_bot_token",
            "X-WECHAT-UIN": self._random_uin(),
            "iLink-App-Id": "bot",
            "iLink-App-ClientVersion": "131072",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    @staticmethod
    def _json_response(response, operation: str) -> dict:
        status_code = getattr(response, "status_code", 200)
        if status_code >= 400:
            raise IlinkTransportError(f"iLink {operation} returned HTTP {status_code}.")
        try:
            payload = response.json()
        except (ValueError, json.JSONDecodeError) as exc:
            raise IlinkProtocolError(f"iLink {operation} returned invalid JSON.") from exc
        if not isinstance(payload, dict):
            raise IlinkProtocolError(f"iLink {operation} returned a non-object response.")
        return payload

    def _post(self, endpoint: str, body: dict, token: str | None = None, timeout: int | None = None) -> dict:
        try:
            response = self.session.post(
                f"{self.base_url}/{endpoint.lstrip('/')}",
                json=body,
                headers=self._headers(token),
                timeout=timeout or self.timeout_seconds,
            )
            return self._json_response(response, endpoint)
        except IlinkError:
            raise
        except Exception as exc:
            raise IlinkTransportError(
                f"iLink {endpoint} request failed ({type(exc).__name__})."
            ) from exc

    def _get(self, endpoint: str, token: str | None = None, timeout: int | None = None) -> dict:
        try:
            response = self.session.get(
                f"{self.base_url}/{endpoint.lstrip('/')}",
                headers=self._headers(token),
                timeout=timeout or self.timeout_seconds,
            )
            return self._json_response(response, endpoint)
        except IlinkError:
            raise
        except Exception as exc:
            raise IlinkTransportError(
                f"iLink {endpoint} request failed ({type(exc).__name__})."
            ) from exc

    def fetch_qr_code(self, local_tokens: list[str] | None = None, bot_type: str = DEFAULT_BOT_TYPE) -> dict:
        payload = self._post(
            f"ilink/bot/get_bot_qrcode?bot_type={bot_type}",
            {"local_token_list": [item for item in (local_tokens or []) if item]},
        )
        if not payload.get("qrcode") or not payload.get("qrcode_img_content"):
            raise IlinkProtocolError("iLink QR response did not contain a QR value and link.")
        return payload

    def poll_qr_status(self, qrcode: str, verify_code: str | None = None, timeout: int = DEFAULT_LONG_POLL_SECONDS) -> dict:
        if not qrcode:
            raise IlinkConfigurationError("iLink QR value is missing.")
        endpoint = f"ilink/bot/get_qrcode_status?qrcode={requests.utils.quote(qrcode)}"
        if verify_code:
            endpoint += f"&verify_code={requests.utils.quote(verify_code)}"
        return self._get(endpoint, timeout=timeout)

    def get_updates(self, cursor: str, token: str, timeout: int = DEFAULT_LONG_POLL_SECONDS) -> dict:
        return self._post(
            "ilink/bot/getupdates",
            {"get_updates_buf": cursor or ""},
            token=token,
            timeout=timeout + 5,
        )

    def send_text(self, recipient_id: str, text: str, context_token: str, token: str) -> dict:
        return self._post(
            "ilink/bot/sendmessage",
            {
                "msg": {
                    "from_user_id": "",
                    "to_user_id": recipient_id,
                    "client_id": uuid.uuid4().hex[:16],
                    "message_type": 2,
                    "message_state": 2,
                    "item_list": [{"type": 1, "text_item": {"text": text}}],
                    "context_token": context_token,
                }
            },
            token=token,
        )


def _credentials_from_state(state: dict) -> IlinkCredentials:
    try:
        return IlinkCredentials(
            bot_token=state["bot_token"],
            bot_id=state["bot_id"],
            ilink_user_id=state["ilink_user_id"],
            base_url=state["base_url"],
        )
    except (KeyError, TypeError, IlinkError) as exc:
        raise IlinkConfigurationError("iLink credentials are missing or invalid.") from exc


class PersonalWeixinIlinkProvider:
    """Single-owner, text-only implementation of PersonalMessagingProvider."""

    provider_name = "wechat_ilink"

    def __init__(
        self,
        credentials_path: str | Path,
        allowed_contact: str | None = None,
        bind_owner: bool = False,
        client: IlinkHttpClient | None = None,
        state_store: IlinkStateStore | None = None,
        poll_timeout_seconds: int = DEFAULT_LONG_POLL_SECONDS,
    ):
        self.state_store = state_store or IlinkStateStore(credentials_path)
        self.poll_timeout_seconds = poll_timeout_seconds
        self._closed = False
        state = self.state_store.load()
        self.credentials = _credentials_from_state(state)
        # Login may discover a region-specific API base URL. Reuse it for
        # subsequent receive/send calls unless a test or caller injects a
        # client explicitly.
        self.client = client or IlinkHttpClient(base_url=self.credentials.base_url)
        persisted_owner = state.get("owner_id")
        configured_owner = allowed_contact.strip() if isinstance(allowed_contact, str) and allowed_contact.strip() else None
        if persisted_owner and configured_owner and persisted_owner != configured_owner:
            raise IlinkConfigurationError("Configured iLink owner does not match persisted owner binding.")
        self.owner_id = persisted_owner or configured_owner
        self.bind_owner = bool(bind_owner)
        if not self.owner_id and not self.bind_owner:
            raise IlinkConfigurationError(
                "An iLink owner is required; pass an allowed contact or use explicit bind-owner mode."
            )
        if configured_owner and not persisted_owner:
            state["owner_id"] = configured_owner
            state.setdefault("context_tokens", {})
            state.setdefault("seen_message_ids", [])
            state.setdefault("get_updates_buf", "")
            self.state_store.save(state)

    def close(self) -> None:
        self._closed = True
        close = getattr(self.client.session, "close", None)
        if callable(close):
            close()

    @staticmethod
    def _text_from_message(raw_message: dict) -> str:
        parts = []
        for item in raw_message.get("item_list") or []:
            if not isinstance(item, dict) or item.get("type") != 1:
                continue
            text_item = item.get("text_item")
            if isinstance(text_item, dict) and isinstance(text_item.get("text"), str):
                parts.append(text_item["text"])
        return "\n".join(part for part in parts if part)

    @staticmethod
    def _timestamp(raw_message: dict) -> datetime:
        value = raw_message.get("create_time_ms")
        if isinstance(value, (int, float)) and value > 0:
            return datetime.fromtimestamp(value / 1000, tz=timezone.utc)
        return _now_utc()

    @staticmethod
    def _response_error(payload: dict, operation: str) -> tuple[int | None, str | None]:
        ret = payload.get("ret")
        errcode = payload.get("errcode")
        code = errcode if isinstance(errcode, int) else ret if isinstance(ret, int) else None
        if code in (None, 0):
            return None, None
        return code, operation

    def _load_state(self) -> dict:
        state = self.state_store.load()
        if not isinstance(state.get("context_tokens"), dict):
            state["context_tokens"] = {}
        if not isinstance(state.get("seen_message_ids"), list):
            state["seen_message_ids"] = []
        if not isinstance(state.get("get_updates_buf"), str):
            state["get_updates_buf"] = ""
        return state

    def receive(self) -> list[IncomingMessage]:
        if self._closed:
            return []
        state = self._load_state()
        payload = self.client.get_updates(
            state.get("get_updates_buf", ""),
            self.credentials.bot_token,
            timeout=self.poll_timeout_seconds,
        )
        code, operation = self._response_error(payload, "getUpdates")
        if code is not None:
            if code in STALE_CONTEXT_CODES:
                raise IlinkSessionError("iLink bot session is stale; run the QR login command again.")
            raise IlinkProtocolError(f"iLink getUpdates rejected the request (code={code}).")

        cursor = payload.get("get_updates_buf")
        if isinstance(cursor, str):
            state["get_updates_buf"] = cursor
        seen = [str(item) for item in state.get("seen_message_ids", []) if item]
        seen_set = set(seen)
        responses = []

        for raw_message in payload.get("msgs") or []:
            if not isinstance(raw_message, dict):
                continue
            raw_id = raw_message.get("message_id") or raw_message.get("seq")
            if raw_id is None:
                continue
            message_id = str(raw_id)
            if message_id in seen_set:
                continue
            seen_set.add(message_id)
            seen.append(message_id)
            if raw_message.get("message_type") != 1:
                continue
            peer_id = raw_message.get("from_user_id")
            if not isinstance(peer_id, str) or not peer_id.strip():
                continue
            peer_id = peer_id.strip()
            if self.owner_id is None:
                if not self.bind_owner:
                    continue
                self.owner_id = peer_id
                state["owner_id"] = peer_id
            if peer_id != self.owner_id:
                continue
            context_token = raw_message.get("context_token")
            if isinstance(context_token, str) and context_token:
                state["context_tokens"][peer_id] = context_token
            text = self._text_from_message(raw_message)
            if not text:
                continue
            responses.append(
                IncomingMessage(
                    message_id=message_id,
                    conversation_id=peer_id,
                    sender_id=peer_id,
                    text=text,
                    timestamp=self._timestamp(raw_message),
                    provider=self.provider_name,
                )
            )

        state["seen_message_ids"] = seen[-MAX_SEEN_MESSAGE_IDS:]
        self.state_store.save(state)
        return responses

    def send(self, message: OutgoingMessage) -> None:
        if self._closed:
            raise IlinkTransportError("iLink provider is closed.")
        if not self.owner_id or message.recipient_id != self.owner_id:
            raise IlinkConfigurationError("iLink provider refused a non-owner recipient.")
        state = self._load_state()
        context_token = state["context_tokens"].get(message.recipient_id)
        if not isinstance(context_token, str) or not context_token:
            raise IlinkSessionError(
                "No current iLink context token exists for the owner; receive a message first."
            )
        payload = self.client.send_text(
            message.recipient_id,
            message.text,
            context_token,
            self.credentials.bot_token,
        )
        code, _ = self._response_error(payload, "sendMessage")
        if code is None:
            return
        if code in STALE_CONTEXT_CODES:
            state["context_tokens"].pop(message.recipient_id, None)
            self.state_store.save(state)
            raise IlinkSessionError(
                "iLink conversation context is stale; receive a fresh owner message before sending again."
            )
        raise IlinkProtocolError(f"iLink sendMessage rejected the request (code={code}).")


def login_with_qr(
    client: IlinkHttpClient,
    state_store: IlinkStateStore,
    timeout_seconds: int = 480,
    max_refreshes: int = 3,
    input_function=input,
    output_function=print,
) -> IlinkCredentials:
    """Run explicit interactive QR login; never runs during normal app startup."""

    state = state_store.load()
    local_tokens = [state.get("bot_token")] if state.get("bot_token") else []
    qr_refreshes = 0
    qr_response = client.fetch_qr_code(local_tokens)
    qrcode = qr_response["qrcode"]
    output_function("Scan this iLink QR link with the intended secondary WeChat account:")
    output_function(qr_response["qrcode_img_content"])
    deadline = time.monotonic() + timeout_seconds
    verify_code = None
    while time.monotonic() < deadline:
        status = client.poll_qr_status(qrcode, verify_code=verify_code)
        status_name = status.get("status")
        if status_name == "confirmed":
            try:
                ilink_user_id = status["ilink_user_id"]
                if not isinstance(ilink_user_id, str) or not ilink_user_id.strip():
                    raise IlinkProtocolError("iLink login confirmation omitted the owner identifier.")
                credentials = IlinkCredentials(
                    bot_token=status["bot_token"],
                    bot_id=status["ilink_bot_id"],
                    ilink_user_id=ilink_user_id,
                    base_url=status.get("baseurl") or client.base_url,
                )
            except (KeyError, IlinkError) as exc:
                raise IlinkProtocolError("iLink login confirmation omitted required credentials.") from exc
            state_store.save_login(credentials)
            output_function(f"iLink login complete for bot_id={credentials.bot_id}.")
            return credentials
        if status_name == "need_verifycode":
            verify_code = input_function("Enter the verification code shown in WeChat: ").strip()
            continue
        if status_name in {"expired", "verify_code_blocked"}:
            qr_refreshes += 1
            if qr_refreshes > max_refreshes:
                raise IlinkSessionError("iLink QR login expired too many times.")
            qr_response = client.fetch_qr_code(local_tokens)
            qrcode = qr_response["qrcode"]
            verify_code = None
            output_function("The QR code was refreshed. Scan this link:")
            output_function(qr_response["qrcode_img_content"])
            continue
        if status_name == "binded_redirect":
            raise IlinkSessionError("This iLink bot is already bound to another runtime.")
        time.sleep(1)
    raise IlinkSessionError("iLink QR login timed out.")
