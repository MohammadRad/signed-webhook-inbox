"""Atomic receipt registration; no webhook payload is persisted."""

from contextlib import contextmanager
from pathlib import Path
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS receipts (
    event_id TEXT PRIMARY KEY NOT NULL,
    event_type TEXT NOT NULL,
    body_digest TEXT NOT NULL,
    received_at INTEGER NOT NULL
)
"""


class ReceiptStore:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def connect(self):
        connection = sqlite3.connect(self.path, timeout=5)
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute(SCHEMA)

    def register(self, event_id: str, event_type: str, body_digest: str,
                 received_at: int) -> str:
        # The unique key and transaction serialize concurrent deliveries.
        with self.connect() as db:
            cursor = db.execute(
                """INSERT INTO receipts (event_id, event_type, body_digest, received_at)
                   VALUES (?, ?, ?, ?) ON CONFLICT(event_id) DO NOTHING""",
                (event_id, event_type, body_digest, received_at),
            )
            if cursor.rowcount == 1:
                return "accepted"
            row = db.execute(
                "SELECT body_digest FROM receipts WHERE event_id = ?", (event_id,)
            ).fetchone()
            return "duplicate" if row[0] == body_digest else "conflict"

    def recent(self, limit: int = 20) -> list[dict]:
        with self.connect() as db:
            db.row_factory = sqlite3.Row
            rows = db.execute(
                """SELECT event_id, event_type, received_at FROM receipts
                   ORDER BY received_at DESC, event_id LIMIT ?""", (limit,)
            ).fetchall()
            return [dict(row) for row in rows]

    def prune(self, before: int) -> int:
        with self.connect() as db:
            return db.execute("DELETE FROM receipts WHERE received_at < ?", (before,)).rowcount
