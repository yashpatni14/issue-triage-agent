"""SQLite storage. Each accepted delivery is also a job waiting for the worker."""

import sqlite3
from contextlib import closing
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS deliveries (
    delivery_id  TEXT PRIMARY KEY,
    repo         TEXT NOT NULL,
    issue_number INTEGER NOT NULL,
    title        TEXT NOT NULL,
    body         TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'pending',
    received_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
)
"""


def init_db(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(SCHEMA)


def pending_deliveries(path: Path) -> list[tuple[str, int]]:
    with closing(sqlite3.connect(path)) as db:
        return db.execute(
            "SELECT delivery_id, issue_number FROM deliveries "
            "WHERE status = 'pending' ORDER BY received_at"
        ).fetchall()


def set_status(path: Path, delivery_id: str, status: str) -> None:
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "UPDATE deliveries SET status = ? WHERE delivery_id = ?", (status, delivery_id)
        )


def save_delivery(
    path: Path, delivery_id: str, repo: str, issue_number: int, title: str, body: str
) -> bool:
    """Return True if new, False if this delivery was already stored."""
    # The primary key makes the duplicate check and the insert one atomic step.
    with closing(sqlite3.connect(path)) as db, db:
        cursor = db.execute(
            "INSERT OR IGNORE INTO deliveries "
            "(delivery_id, repo, issue_number, title, body) VALUES (?, ?, ?, ?, ?)",
            (delivery_id, repo, issue_number, title, body),
        )
        return cursor.rowcount == 1
