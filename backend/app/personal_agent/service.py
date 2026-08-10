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
        with SQLiteStore(self.db_path) as store:
            buckets = store.load_classified_buckets()
            action_items = [item for item in buckets.high + buckets.medium if item.classification.requires_action]
            if not action_items:
                return "No unresolved action items are currently persisted."
            lines = [f"Action items: {len(action_items)}"]
            for index, item in enumerate(action_items, start=1):
                lines.append(f"{index}. [{item.classification.priority}] {item.email.subject}")
                if item.classification.suggested_action:
                    lines.append(f"   Suggested action: {item.classification.suggested_action}")
            return "\n".join(lines)

