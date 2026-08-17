"""Bounded local seeder for the Personal Action Agent full-stack demo.

Creates a small set of SYNTHETIC Actions + evidence messages through the
legitimate repository/application path (ActionRepository.create_action_with_event
and SQLiteStore.upsert_email).  No Gmail, no model calls, no private data.

Usage:
    PYTHONPATH=backend/app python -m api.seed_demo_actions [--db PATH] [--reset]
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys

from models.action import (
    Action,
    ActionEvent,
    ActionEventType,
    ActionLifecycleState,
    ActionOrigin,
    ActionProvenance,
    EvidenceReference,
    EvidenceReferenceKind,
)
from models.normalized_email import MessageDirection, NormalizedEmail
from storage.action_repository import ActionRepository
from storage.sqlite_store import SQLiteStore


DEFAULT_DB_PATH = Path(__file__).resolve().parents[2] / "data" / "personal_action_demo.sqlite3"


def _email(message_id: str, provider: str, sender: str, subject: str, body: str, days_ago: int):
    return NormalizedEmail(
        id=message_id,
        account="demo",
        provider=provider,
        from_name=sender,
        from_email="noreply@example.test",
        to=["user@example.test"],
        subject=subject,
        received_at=datetime.now(timezone.utc) - timedelta(days=days_ago),
        body=body,
        has_attachments=False,
        direction=MessageDirection.INBOUND,
        rfc_message_id=f"<{message_id}>",
    )


def _action(action_id: str, conversation_id: str, state: ActionLifecycleState, goal: str,
            resolution: str, due_at, evidence: list[str], created_ago_days: int) -> tuple[Action, ActionEvent]:
    created_at = datetime.now(timezone.utc) - timedelta(days=created_ago_days)
    action = Action(
        action_id=action_id,
        conversation_id=conversation_id,
        lifecycle_state=state,
        goal=goal,
        resolution_description=resolution,
        due_at=due_at,
        created_at=created_at,
        updated_at=created_at,
        supporting_evidence=tuple(
            EvidenceReference(item, EvidenceReferenceKind.MESSAGE, conversation_id) for item in evidence
        ),
    )
    event = ActionEvent(
        event_id=f"{action_id}-created",
        action_id=action_id,
        conversation_id=conversation_id,
        event_type=ActionEventType.CREATED,
        occurred_at=created_at,
        origin=ActionOrigin.SYSTEM_OR_MIGRATION,
        provenance=ActionProvenance(
            "Local demo seed with synthetic evidence.",
            "local_demo_seed",
            {"seed": "personal-action-fullstack-demo"},
        ),
        resulting_state=state,
        supporting_evidence=action.supporting_evidence,
    )
    return action, event


def seed(db_path: str | Path, *, reset: bool = False) -> int:
    db_path = Path(db_path)
    with SQLiteStore(db_path) as store:
        repository = ActionRepository(store)
        existing = repository.list_all_actions()
        if existing and not reset:
            print(f"already_seeded actions={len(existing)} (use --reset to reseed)")
            return 0
        if reset:
            store.connection.execute("DELETE FROM action_events")
            store.connection.execute("DELETE FROM actions")
            store.connection.execute("DELETE FROM emails")
            store.connection.commit()

        now = datetime.now(timezone.utc)
        messages = [
            _email("ev-cloud", "github", "GitHub", "Codespace cleanup scheduled",
                   "Your cloud codespace is scheduled for automatic deletion. Uncommitted work has not been backed up.", 3),
            _email("ev-backup", "icloud", "Apple", "Backup sync stopped",
                   "Synchronization paused: destination storage is at capacity. Last successful backup several days ago.", 4),
            _email("ev-light", "email", "Maintenance", "First-floor light repair request",
                   "Reported that a first-floor light remains continuously on and cannot be switched normally; repair requested.", 2),
            _email("ev-lock", "email", "Building management", "Room lock password request",
                   "Requested a unique secure password for the room lock and asked how it can be applied.", 5),
            _email("ev-ceiling", "email", "Maintenance", "Ceiling repair scheduled",
                   "Maintenance confirmed the repair is underway: drywall closure, finishing, and painting are in progress.", 6),
        ]
        for message in messages:
            store.upsert_email(message)

        seeded = [
            _action("act-cloud", "demo-conv-1", ActionLifecycleState.NEEDS_USER_ACTION,
                    "Preserve uncommitted cloud development work",
                    "Work is committed, pushed, exported, or otherwise preserved before scheduled deletion.",
                    now + timedelta(days=2), ["ev-cloud"], 2),
            _action("act-backup", "demo-conv-2", ActionLifecycleState.NEEDS_USER_ACTION,
                    "Restore reliable cloud backup and synchronization",
                    "Storage returns within available capacity and backup/synchronization resumes.",
                    None, ["ev-backup"], 3),
            _action("act-light", "demo-conv-3", ActionLifecycleState.WAITING_FOR_OTHER_PARTY,
                    "Restore normal control of a first-floor light",
                    "The light can be switched normally and no longer remains continuously on.",
                    None, ["ev-light"], 2),
            _action("act-lock", "demo-conv-4", ActionLifecycleState.WAITING_FOR_OTHER_PARTY,
                    "Establish a unique secure room-lock password",
                    "The new password is successfully applied.",
                    None, ["ev-lock"], 5),
            _action("act-ceiling", "demo-conv-5", ActionLifecycleState.COMPLETED,
                    "Complete a damaged ceiling repair",
                    "Drywall closure, finishing, and painting are complete.",
                    None, ["ev-ceiling"], 6),
            _action("act-cancel", "demo-conv-6", ActionLifecycleState.CANCELLED,
                    "Reach a final outcome for a survey requisition",
                    "The requisition is explicitly withdrawn.",
                    None, ["ev-ceiling"], 7),
        ]
        conversation_ids = {item[0].conversation_id for item in seeded}
        for conversation_id in conversation_ids:
            store.connection.execute(
                """
                INSERT OR IGNORE INTO conversations(conversation_id, created_at, updated_at)
                VALUES (?, ?, ?)
                """,
                (conversation_id, now.isoformat().replace("+00:00", "Z"), now.isoformat().replace("+00:00", "Z")),
            )
        store.connection.commit()

        for action, event in seeded:
            repository.create_action_with_event(action, event)

    print(f"seeded_actions={len(seeded)} db={db_path}")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default=str(DEFAULT_DB_PATH))
    parser.add_argument("--reset", action="store_true")
    args = parser.parse_args(argv)
    return seed(args.db, reset=args.reset)


if __name__ == "__main__":
    sys.exit(main())