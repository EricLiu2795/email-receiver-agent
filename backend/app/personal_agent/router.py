"""Whitelist-first deterministic command router."""

from datetime import datetime, timezone
import hashlib

from personal_agent.chat_agent import ChatAgent
from personal_agent.action_service import PersonalActionResultStatus, PersonalActionService
from personal_agent.models import IncomingMessage, OutgoingMessage
from personal_agent.service import EmailAgentService
from personal_agent.storage import PersonalChatStore


HELP_TEXT = "Commands: /help, /today, /update, /action, /action complete <action_id>, /action cancel <action_id>. /waiting is not implemented yet. Other text uses the chat path."


class MessageRouter:
    def __init__(
        self,
        allowed_contact: str,
        email_service: EmailAgentService,
        chat_agent: ChatAgent,
        chat_store: PersonalChatStore,
        action_service: PersonalActionService | None = None,
    ):
        if not isinstance(allowed_contact, str) or not allowed_contact.strip():
            raise ValueError("A personal-agent owner/contact must be configured for routing.")
        self.allowed_contact = allowed_contact.strip()
        self.email_service = email_service
        self.chat_agent = chat_agent
        self.chat_store = chat_store
        self.action_service = action_service or PersonalActionService(email_service.db_path)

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
        raw_command = incoming.text.strip()
        command = raw_command.lower()
        if command == "/help":
            response_text = HELP_TEXT
        elif command in {"/today", "/update"}:
            response_text = self.email_service.get_today_update()
        elif command == "/action":
            response_text = self.action_service.render_active_actions()
        elif command.startswith("/action complete "):
            response_text = self._render_action_mutation(
                self.action_service.complete_action(self._action_id(raw_command, "complete")),
                "completed",
            )
        elif command.startswith("/action cancel "):
            response_text = self._render_action_mutation(
                self.action_service.cancel_action(self._action_id(raw_command, "cancel")),
                "cancelled",
            )
        elif command in {"/action complete", "/action cancel"}:
            response_text = "Usage: /action complete <action_id> or /action cancel <action_id>."
        elif command.startswith("/action "):
            response_text = "Usage: /action, /action complete <action_id>, /action cancel <action_id>."
        elif command == "/waiting":
            response_text = "Waiting-state lifecycle is not implemented yet."
        else:
            response_text = self.chat_agent.respond(incoming.text, incoming.conversation_id)
        return self._response(incoming, response_text)

    @staticmethod
    def _action_id(raw_command: str, verb: str) -> str:
        parts = raw_command.split()
        if len(parts) != 3 or parts[0].lower() != "/action" or parts[1].lower() != verb:
            return ""
        return parts[2]

    @staticmethod
    def _render_action_mutation(result, verb: str) -> str:
        if result.status is PersonalActionResultStatus.COMPLETED:
            return f"Action {result.action_id} completed."
        if result.status is PersonalActionResultStatus.CANCELLED:
            return f"Action {result.action_id} cancelled."
        if result.status is PersonalActionResultStatus.NOT_FOUND:
            if not result.action_id:
                return "Usage: /action complete <action_id> or /action cancel <action_id>."
            return f"Action {result.action_id or '(missing)'} was not found."
        if result.status is PersonalActionResultStatus.NO_CHANGE:
            return f"Action {result.action_id} is already in the requested state."
        if result.status is PersonalActionResultStatus.REJECTED:
            return f"Action {result.action_id} could not be {verb}."
        return "Unable to update that Action right now."

    def save_outgoing(self, incoming: IncomingMessage, outgoing: OutgoingMessage):
        message_id = hashlib.sha256(
            f"{incoming.message_id}|outbound|{outgoing.text}".encode("utf-8")
        ).hexdigest()[:24]
        self.chat_store.save_outgoing(outgoing, message_id)
