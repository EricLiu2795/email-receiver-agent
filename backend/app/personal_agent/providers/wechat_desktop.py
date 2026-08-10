"""Optional wxauto4 desktop adapter; imported only when explicitly selected."""

from datetime import datetime, timezone
import hashlib

from personal_agent.models import IncomingMessage, OutgoingMessage
from personal_agent.providers.base import PersonalMessagingError


class PersonalWeChatDesktopProvider:
    """Experimental Windows UI-automation provider for the secondary account.

    wxauto4 is intentionally not a required dependency of the email agent. The
    adapter is lazy and only attempts import/desktop initialization when a user
    explicitly constructs it.
    """

    provider_name = "wechat_desktop"

    def __init__(self, allowed_contact: str, client=None):
        if not isinstance(allowed_contact, str) or not allowed_contact.strip():
            raise PersonalMessagingError("An allowed WeChat contact is required.")
        self.allowed_contact = allowed_contact.strip()
        if client is not None:
            self._client = client
            return
        try:
            from wxauto4 import WeChat
        except ImportError as exc:
            raise PersonalMessagingError("wxauto4 is not installed for desktop WeChat transport.") from exc
        try:
            self._client = WeChat()
        except Exception as exc:
            raise PersonalMessagingError("WeChat desktop client could not be initialized.") from exc

    @staticmethod
    def _content(message):
        return getattr(message, "content", None) or getattr(message, "text", None) or ""

    def receive(self) -> list[IncomingMessage]:
        try:
            if hasattr(self._client, "AddListenChat"):
                self._client.AddListenChat(self.allowed_contact)
            raw_messages = self._client.GetListenMessage() if hasattr(self._client, "GetListenMessage") else self._client.GetAllMessage()
        except Exception as exc:
            raise PersonalMessagingError("WeChat desktop receive operation failed.") from exc
        normalized = []
        if isinstance(raw_messages, dict):
            entries = []
            for chat, messages in raw_messages.items():
                entries.extend((chat, item) for item in (messages or []))
        else:
            entries = [(self.allowed_contact, item) for item in (raw_messages or [])]
        for chat_name, raw in entries:
            text = self._content(raw)
            if not text:
                continue
            sender = getattr(raw, "sender", None) or chat_name
            timestamp = getattr(raw, "time", None)
            if not isinstance(timestamp, datetime):
                timestamp = datetime.now(timezone.utc)
            message_id = hashlib.sha256(f"{chat_name}|{sender}|{timestamp.isoformat()}|{text}".encode()).hexdigest()[:24]
            normalized.append(IncomingMessage(message_id, str(chat_name), str(sender), text, timestamp, self.provider_name))
        return normalized

    def send(self, message: OutgoingMessage) -> None:
        if message.recipient_id != self.allowed_contact:
            raise PersonalMessagingError("Desktop provider refused a non-whitelisted recipient.")
        try:
            self._client.SendMsg(message.text, who=self.allowed_contact)
        except Exception as exc:
            raise PersonalMessagingError("WeChat desktop send operation failed.") from exc

