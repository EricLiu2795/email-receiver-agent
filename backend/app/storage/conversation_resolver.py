"""Conservative provider-neutral conversation assignment."""

from datetime import datetime, timezone
from uuid import uuid4
import sqlite3

from models.normalized_email import NormalizedEmail


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _new_conversation(connection: sqlite3.Connection) -> str:
    conversation_id = f"conv_{uuid4().hex}"
    now = _utc_now()
    connection.execute(
        "INSERT INTO conversations(conversation_id, created_at, updated_at) VALUES (?, ?, ?)",
        (conversation_id, now, now),
    )
    return conversation_id

def _candidate_keys(connection, email_key, email: NormalizedEmail, values, field):
    values = [value for value in values if isinstance(value, str) and value.strip()]
    if not values:
        return []
    placeholders = ", ".join("?" for _ in values)
    rows = connection.execute(
        f"SELECT email_key FROM emails WHERE provider = ? AND account = ? "
        f"AND email_key <> ? AND {field} IN ({placeholders}) ORDER BY email_key",
        (email.provider, email.account, email_key, *values),
    ).fetchall()
    return [row[0] for row in rows]


def resolve_email_conversation(
    connection: sqlite3.Connection,
    email_key: str,
    email: NormalizedEmail,
) -> str:
    """Assign an email to one internal conversation and return its ID.

    Reply-header evidence has precedence over a provider conversation hint.
    No subject or participant heuristic is used; false splits are preferred to
    unsafe merges while the History Layer is being established.
    """
    current = connection.execute(
        "SELECT conversation_id FROM conversation_memberships WHERE email_key = ?",
        (email_key,),
    ).fetchone()
    if current is not None:
        return current[0]

    reply_values = []
    if email.in_reply_to:
        reply_values.append(email.in_reply_to)
    reply_values.extend(email.references)
    candidate_keys = _candidate_keys(
        connection, email_key, email, reply_values, "rfc_message_id"
    )
    assignment_method = "reply_header" if candidate_keys else None
    if not candidate_keys and email.provider_conversation_id:
        candidate_keys = _candidate_keys(
            connection,
            email_key,
            email,
            [email.provider_conversation_id],
            "provider_conversation_id",
        )
        assignment_method = "provider_hint" if candidate_keys else None

    conversation_id = None
    if candidate_keys:
        placeholders = ", ".join("?" for _ in candidate_keys)
        row = connection.execute(
            f"SELECT conversation_id FROM conversation_memberships "
            f"WHERE email_key IN ({placeholders}) ORDER BY email_key LIMIT 1",
            tuple(candidate_keys),
        ).fetchone()
        if row is not None:
            conversation_id = row[0]
    if conversation_id is None:
        conversation_id = _new_conversation(connection)

    assigned_at = _utc_now()
    # If an older candidate had no membership, assigning it now preserves the
    # same evidence-based grouping without merging by subject or name.
    for candidate_key in (*candidate_keys, email_key):
        connection.execute(
            """
            INSERT OR IGNORE INTO conversation_memberships(
                email_key, conversation_id, assignment_method, assigned_at
            ) VALUES (?, ?, ?, ?)
            """,
            (candidate_key, conversation_id, assignment_method or "new", assigned_at),
        )
    connection.execute(
        "UPDATE conversations SET updated_at = ? WHERE conversation_id = ?",
        (assigned_at, conversation_id),
    )
    return conversation_id
