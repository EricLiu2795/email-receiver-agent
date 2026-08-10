"""Runtime loop and proactive-send helpers for the side experiment."""

from datetime import datetime, timezone

from personal_agent.models import OutgoingMessage
from personal_agent.router import MessageRouter


class PersonalAgentRuntime:
    def __init__(self, provider, router: MessageRouter):
        self.provider = provider
        self.router = router

    def process_pending(self) -> list[OutgoingMessage]:
        responses = []
        for incoming in self.provider.receive():
            outgoing = self.router.route(incoming)
            if outgoing is None:
                continue
            self.provider.send(outgoing)
            self.router.save_outgoing(incoming, outgoing)
            responses.append(outgoing)
        return responses

    def send_proactive_update(self) -> OutgoingMessage:
        recipient = self.router.allowed_contact
        text = self.router.email_service.get_today_update()
        outgoing = OutgoingMessage(
            conversation_id=recipient,
            recipient_id=recipient,
            text=text,
            timestamp=datetime.now(timezone.utc),
            provider=self.provider.provider_name,
        )
        self.provider.send(outgoing)
        self.router.chat_store.save_outgoing(outgoing, f"proactive-{int(outgoing.timestamp.timestamp())}")
        return outgoing

