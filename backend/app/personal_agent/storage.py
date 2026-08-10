"""SQLite conversation history seam for the personal-agent experiment."""

from pathlib import Path
import sqlite3

from personal_agent.models import IncomingMessage, OutgoingMessage


class PersonalChatStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.connection = None

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(self.path)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute(
            """
            CREATE TABLE IF NOT EXISTS chat_messages (
                message_id TEXT PRIMARY KEY,
                conversation_id TEXT NOT NULL,
                direction TEXT NOT NULL,
                sender_id TEXT NOT NULL,
                role TEXT NOT NULL,
                text TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                provider TEXT NOT NULL
            )
            """
        )
        self.connection.commit()
        return self

    def close(self):
        if self.connection is not None:
            self.connection.close()
            self.connection = None

    def __enter__(self):
        return self.initialize()

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()

    def _connection(self):
        if self.connection is None:
            raise RuntimeError("PersonalChatStore must be initialized before use.")
        return self.connection

    def save_incoming(self, message: IncomingMessage):
        self._connection().execute(
            """
            INSERT OR IGNORE INTO chat_messages(
                message_id, conversation_id, direction, sender_id, role, text, timestamp, provider
            ) VALUES (?, ?, 'inbound', ?, 'user', ?, ?, ?)
            """,
            (message.message_id, message.conversation_id, message.sender_id, message.text, message.timestamp.isoformat(), message.provider),
        )
        self._connection().commit()

    def save_outgoing(self, message: OutgoingMessage, message_id: str):
        self._connection().execute(
            """
            INSERT OR IGNORE INTO chat_messages(
                message_id, conversation_id, direction, sender_id, role, text, timestamp, provider
            ) VALUES (?, ?, 'outbound', ?, 'assistant', ?, ?, ?)
            """,
            (message_id, message.conversation_id, message.recipient_id, message.text, message.timestamp.isoformat(), message.provider),
        )
        self._connection().commit()

    def list_messages(self, conversation_id: str):
        rows = self._connection().execute(
            "SELECT * FROM chat_messages WHERE conversation_id = ? ORDER BY timestamp, message_id",
            (conversation_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def count(self) -> int:
        return self._connection().execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0]
