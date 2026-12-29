"""A small local vector index stored in SQLite."""

import json
import math
import sqlite3
from contextlib import closing
from pathlib import Path

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS files (path TEXT PRIMARY KEY, content TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS chunks (kind TEXT NOT NULL, ref TEXT NOT NULL, "
    "text TEXT NOT NULL, vector TEXT NOT NULL)",
)


def split_text(text: str, lines: int = 40, overlap: int = 10, max_chars: int = 2000) -> list[str]:
    """Split into overlapping line windows, so code near a boundary keeps context."""
    rows = text.splitlines()
    chunks = []
    for start in range(0, max(len(rows), 1), lines - overlap):
        chunk = "\n".join(rows[start : start + lines])[:max_chars]
        if chunk.strip():
            chunks.append(chunk)
        if start + lines >= len(rows):
            break
    return chunks


def cosine(a: list[float], b: list[float]) -> float:
    norm = math.hypot(*a) * math.hypot(*b)
    return sum(x * y for x, y in zip(a, b)) / norm if norm else 0.0


def _connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    for statement in SCHEMA:
        db.execute(statement)
    return db


def rebuild(path: Path, files: dict[str, str], issues: list[dict], embedder) -> int:
    records = [
        ("code", name, f"{name}\n{chunk}")
        for name, content in files.items()
        for chunk in split_text(content)
    ]
    records += [
        ("issue", str(i["number"]), f"{i['title']}\n{i['body'] or ''}"[:2000]) for i in issues
    ]
    # Embed first: if this fails, the previous index stays as it was.
    vectors = embedder.documents([text for _, _, text in records]) if records else []

    with closing(_connect(path)) as db, db:
        db.execute("DELETE FROM files")
        db.execute("DELETE FROM chunks")
        db.executemany("INSERT INTO files VALUES (?, ?)", files.items())
        db.executemany(
            "INSERT INTO chunks VALUES (?, ?, ?, ?)",
            [(*record, json.dumps(v)) for record, v in zip(records, vectors)],
        )
    return len(records)


def search(path: Path, kind: str, query: str, embedder, k: int = 3, exclude: str = "") -> list[dict]:
    with closing(_connect(path)) as db:
        rows = db.execute(
            "SELECT ref, text, vector FROM chunks WHERE kind = ? AND ref != ?", (kind, exclude)
        ).fetchall()
    if not rows:
        return []
    target = embedder.query(query)
    scored = [
        {"ref": ref, "text": text, "score": round(cosine(target, json.loads(vector)), 3)}
        for ref, text, vector in rows
    ]
    return sorted(scored, key=lambda item: item["score"], reverse=True)[:k]

def search_approved_memories(
    path: Path,
    repo: str,
    issue_number: int,
    query: str,
    embedder,
    k: int = 3,
) -> list[dict]:
    """Find similar human-approved outcomes within one repository.

    The current issue is excluded so it cannot retrieve its own answer.
    Approved memories are stored separately from chunks, so rebuild()
    does not delete them.
    """
    if k <= 0:
        return []

    with closing(_connect(path)) as db:
        rows = db.execute(
            """
            SELECT id, issue_number, issue_title, issue_body,
                   final_labels, final_reply, embedding
            FROM approved_memories
            WHERE repo = ? AND issue_number != ?
            """,
            (repo, issue_number),
        ).fetchall()

    if not rows:
        return []

    target = embedder.query(query)
    scored = []

    for row in rows:
        memory_id, number, title, body, labels, reply, vector_json = row
        stored_vector = json.loads(vector_json)

        if len(target) != len(stored_vector):
            raise ValueError(
                "Query and stored memory embeddings have different dimensions."
            )

        scored.append(
            {
                "memory_id": memory_id,
                "issue_number": number,
                "issue_title": title,
                "issue_body": body,
                "final_labels": json.loads(labels),
                "final_reply": reply,
                "score": round(cosine(target, stored_vector), 3),
            }
        )

    return sorted(
        scored,
        key=lambda item: item["score"],
        reverse=True,
    )[:k]


def read_file(path: Path, name: str) -> str | None:
    """Only indexed files can be read: the name is a database key, not a disk path."""
    with closing(_connect(path)) as db:
        row = db.execute("SELECT content FROM files WHERE path = ?", (name,)).fetchone()
    return row[0] if row else None
