"""Provider-neutral optional conversation hydration capability."""

from typing import Protocol, runtime_checkable

from models.normalized_email import NormalizedEmail


class ConversationHydrationResult(list):
    """List-compatible hydration result with completeness diagnostics."""

    def __init__(
        self,
        messages: list[NormalizedEmail],
        *,
        complete: bool = True,
        skipped_message_count: int = 0,
    ):
        super().__init__(messages)
        self.complete = bool(complete)
        self.skipped_message_count = int(skipped_message_count)


class ConversationHydrationError(RuntimeError):
    """Base error for a requested conversation hydration operation."""


class ConversationHydrationUnsupportedError(ConversationHydrationError):
    """The selected provider does not expose conversation hydration."""


class ConversationHydrationConfigurationError(ConversationHydrationError):
    """The provider/account/conversation reference is not usable."""


@runtime_checkable
class ConversationHydrationProvider(Protocol):
    """Optional capability implemented by providers that can fetch history."""

    provider_name: str

    def fetch_conversation(
        self,
        account: str,
        provider_conversation_id: str,
    ) -> list[NormalizedEmail]:
        """Fetch and normalize one provider-side conversation."""


def require_conversation_hydration(provider) -> ConversationHydrationProvider:
    """Return a provider capability or fail explicitly without provider checks."""
    if not isinstance(provider, ConversationHydrationProvider):
        raise ConversationHydrationUnsupportedError(
            "The selected email provider does not support conversation hydration."
        )
    return provider
