"""Whitelist-first deterministic command router."""

from datetime import datetime, timezone
import hashlib

from personal_agent.chat_agent import ChatAgent
from personal_agent.models import IncomingMessage, OutgoingMessage
from personal_agent.service import EmailAgentService
from personal_agent.storage import PersonalChatStore


HELP_TEXT = "Commands: /help, /today, /update, /action. /waiting is not implemented yet. Other text uses the chat path."


class MessageRouter:
    def __init__(self, allowed_contact: str, email_service: EmailAgentService, chat_agent: ChatAgent, chat_store: PersonalChatStore):
        if not isinstance(allowed_contact, str) or not allowed_contact.strip():
            raise ValueError("PERSONAL_WECHAT_ALLOWED_CONTACT must be configured for routing.")
        self.allowed_contact = allowed_contact.strip()
        self.email_service = email_service
        self.chat_agent = chat_agent
        self.chat_store = chat_store

    def _authorized(self, message: IncomingMessage) -> bool:
        return message.sender_id == self.allowed_contact or message.conversation_id == self.allowed_contact

    def _response(self, incoming: IncomingMessage, text: str) -> OutgoingMessage:
        return OutgoingMessage(
            conversation_id=incoming.conversation_id,
            recipient_id=incoming.sender_id,
            text=text,
            timestamp=datetime.now(timezone.utc),
            provider=incoming.provider,
        )

    def route(self, incoming: IncomingMessage) -> OutgoingMessage | None:
        if not self._authorized(incoming):
            return None
        self.chat_store.save_incoming(incoming)
        command = incoming.text.strip().lower()
        if command == "/help":
            response_text = HELP_TEXT
        elif command in {"/today", "/update"}:
            response_text = self.email_service.get_today_update()
        elif command == "/action":
            response_text = self.email_service.get_action_items()
        elif command == "/waiting":
            response_text = "Waiting-state lifecycle is not implemented yet."
        else:
            response_text = self.chat_agent.respond(incoming.text, incoming.conversation_id)
        return self._response(incoming, response_text)

    def save_outgoing(self, incoming: IncomingMessage, outgoing: OutgoingMessage):
        message_id = hashlib.sha256(
            f"{incoming.message_id}|outbound|{outgoing.text}".encode("utf-8")
        ).hexdigest()[:24]
        self.chat_store.save_outgoing(outgoing, message_id)

