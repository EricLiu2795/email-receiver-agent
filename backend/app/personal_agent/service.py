"""Inbox Agent service boundary consumed by personal-agent routing."""

from digest.digest_generator import build_digest, render_digest_text
from storage.sqlite_store import SQLiteStore


class EmailAgentService:
    def __init__(self, db_path):
        self.db_path = db_path

    def get_digest(self) -> str:
        with SQLiteStore(self.db_path) as store:
            digest = build_digest(store.load_classified_buckets())
            return render_digest_text(digest)

    def get_today_update(self) -> str:
        return self.get_digest()

    def get_action_items(self) -> str:
        # Keep this compatibility method aligned with the Personal Agent's
        # H4 projection boundary.  The durable Action service, not a
        # per-message classification signal, is the authority for /action.
        from personal_agent.action_service import PersonalActionService

        return PersonalActionService(self.db_path).render_active_actions()

