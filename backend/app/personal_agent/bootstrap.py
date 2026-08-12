"""Shared composition for the personal-agent application runtime."""

from dataclasses import dataclass
from pathlib import Path

from config import resolve_database_path
from personal_agent.chat_agent import ChatAgent, MockChatAgent
from personal_agent.action_service import PersonalActionService
from personal_agent.router import MessageRouter
from personal_agent.service import EmailAgentService
from personal_agent.service_runner import PersonalAgentRuntime
from personal_agent.storage import PersonalChatStore
from storage.sqlite_store import SQLiteStore


@dataclass
class PersonalAgentRuntimeBundle:
    runtime: PersonalAgentRuntime
    chat_store: PersonalChatStore
    database_path: Path


def build_personal_agent_runtime(
    provider,
    db_path: str | Path | None = None,
    allowed_contact: str | None = None,
    chat_agent: ChatAgent | None = None,
) -> PersonalAgentRuntimeBundle:
    """Initialize the shared Inbox/chat stores and compose the router/runtime."""
    database_path = resolve_database_path(db_path)
    # Ensure both application tables and chat history tables exist before the
    # listener starts. This does not alter existing persistence semantics.
    with SQLiteStore(database_path):
        pass
    chat_store = PersonalChatStore(database_path).initialize()
    owner = allowed_contact or getattr(provider, "owner_id", None)
    if not isinstance(owner, str) or not owner.strip():
        chat_store.close()
        raise ValueError("An iLink owner or explicit personal-agent contact is required.")
    router = MessageRouter(
        owner.strip(),
        EmailAgentService(database_path),
        chat_agent or MockChatAgent(),
        chat_store,
        PersonalActionService(database_path),
    )
    return PersonalAgentRuntimeBundle(
        runtime=PersonalAgentRuntime(provider, router),
        chat_store=chat_store,
        database_path=database_path,
    )
