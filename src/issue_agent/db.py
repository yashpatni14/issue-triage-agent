"""SQLite storage for webhook deliveries and approved triage memories."""

import json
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
);

CREATE TABLE IF NOT EXISTS approved_memories (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    repo          TEXT NOT NULL,
    issue_number  INTEGER NOT NULL,
    run_id        TEXT NOT NULL,
    issue_title   TEXT NOT NULL,
    issue_body    TEXT NOT NULL,
    final_labels  TEXT NOT NULL,
    final_reply   TEXT NOT NULL,
    embedding     TEXT NOT NULL,
    created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (repo, issue_number, run_id)
);

CREATE TABLE IF NOT EXISTS memory_edits (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    memory_id       INTEGER NOT NULL UNIQUE,
    original_labels TEXT NOT NULL,
    final_labels    TEXT NOT NULL,
    original_reply  TEXT NOT NULL,
    final_reply     TEXT NOT NULL,
    created_at      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (memory_id)
        REFERENCES approved_memories(id)
        ON DELETE CASCADE
);
"""


def init_db(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA foreign_keys = ON")
        db.executescript(SCHEMA)


def pending_deliveries(path: Path) -> list[tuple[str, int]]:
    with closing(sqlite3.connect(path)) as db:
        return db.execute(
            "SELECT delivery_id, issue_number FROM deliveries "
            "WHERE status = 'pending' ORDER BY received_at"
        ).fetchall()


def set_status(path: Path, delivery_id: str, status: str) -> None:
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "UPDATE deliveries SET status = ? WHERE delivery_id = ?",
            (status, delivery_id),
        )


def save_delivery(
    path: Path, delivery_id: str, repo: str, issue_number: int, title: str, body: str
) -> bool:
    """Return True if new, False if this delivery was already stored."""
    with closing(sqlite3.connect(path)) as db, db:
        cursor = db.execute(
            "INSERT OR IGNORE INTO deliveries "
            "(delivery_id, repo, issue_number, title, body) VALUES (?, ?, ?, ?, ?)",
            (delivery_id, repo, issue_number, title, body),
        )
        return cursor.rowcount == 1


def save_approved_memory(
    path: Path,
    *,
    repo: str,
    issue_number: int,
    run_id: str,
    issue_title: str,
    issue_body: str,
    final_labels: list[str],
    final_reply: str,
    embedding: list[float],
    original_labels: list[str] | None = None,
    original_reply: str | None = None,
) -> int:
    """Save a successfully posted outcome and its human edit, if any.

    The unique repository/issue/run key makes retries idempotent.
    The memory and optional edit are committed in one transaction.
    Returns the approved memory's database ID.
    """
    labels_json = json.dumps(final_labels)
    embedding_json = json.dumps(embedding)

    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA foreign_keys = ON")
        with db:
            db.execute(
                """
                INSERT OR IGNORE INTO approved_memories (
                    repo, issue_number, run_id, issue_title, issue_body,
                    final_labels, final_reply, embedding
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    repo,
                    issue_number,
                    run_id,
                    issue_title,
                    issue_body,
                    labels_json,
                    final_reply,
                    embedding_json,
                ),
            )

            row = db.execute(
                """
                SELECT id FROM approved_memories
                WHERE repo = ? AND issue_number = ? AND run_id = ?
                """,
                (repo, issue_number, run_id),
            ).fetchone()

            if row is None:
                raise RuntimeError("Approved memory could not be saved.")

            memory_id = row[0]

            was_edited = (
                original_labels is not None
                and original_reply is not None
                and (
                    original_labels != final_labels
                    or original_reply != final_reply
                )
            )

            if was_edited:
                db.execute(
                    """
                    INSERT OR IGNORE INTO memory_edits (
                        memory_id, original_labels, final_labels,
                        original_reply, final_reply
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        memory_id,
                        json.dumps(original_labels),
                        labels_json,
                        original_reply,
                        final_reply,
                    ),
                )

    return memory_id