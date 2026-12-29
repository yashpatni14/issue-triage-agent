import json
import sqlite3
import pytest

from issue_agent.db import init_db, save_approved_memory
from issue_agent.index import rebuild, search_approved_memories


def test_init_db_creates_memory_tables_and_is_idempotent(tmp_path):
    db_path = tmp_path / "app.db"

    init_db(db_path)
    init_db(db_path)

    with sqlite3.connect(db_path) as db:
        tables = {
            row[0]
            for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }

    assert "deliveries" in tables
    assert "approved_memories" in tables
    assert "memory_edits" in tables


def test_save_approved_memory_stores_final_outcome(tmp_path):
    db_path = tmp_path / "app.db"
    init_db(db_path)

    memory_id = save_approved_memory(
        db_path,
        repo="owner/sandbox",
        issue_number=12,
        run_id="run-123",
        issue_title="Login fails",
        issue_body="Login returns an error.",
        final_labels=["bug", "needs-investigation"],
        final_reply="Thanks for reporting this. We will investigate.",
        embedding=[0.1, 0.2, 0.3],
    )

    with sqlite3.connect(db_path) as db:
        row = db.execute(
            """
            SELECT repo, issue_number, run_id, final_labels,
                   final_reply, embedding
            FROM approved_memories WHERE id = ?
            """,
            (memory_id,),
        ).fetchone()

    assert row is not None
    assert row[0:3] == ("owner/sandbox", 12, "run-123")
    assert json.loads(row[3]) == ["bug", "needs-investigation"]
    assert row[4] == "Thanks for reporting this. We will investigate."
    assert json.loads(row[5]) == [0.1, 0.2, 0.3]


def test_save_approved_memory_records_human_edit(tmp_path):
    db_path = tmp_path / "app.db"
    init_db(db_path)

    memory_id = save_approved_memory(
        db_path,
        repo="owner/sandbox",
        issue_number=13,
        run_id="run-456",
        issue_title="Application crashes",
        issue_body="It crashes on startup.",
        final_labels=["bug"],
        final_reply="Thanks. We will investigate the startup crash.",
        embedding=[0.4, 0.5],
        original_labels=["question"],
        original_reply="Can you provide more information?",
    )

    with sqlite3.connect(db_path) as db:
        edit = db.execute(
            """
            SELECT memory_id, original_labels, final_labels,
                   original_reply, final_reply
            FROM memory_edits WHERE memory_id = ?
            """,
            (memory_id,),
        ).fetchone()

    assert edit is not None
    assert edit[0] == memory_id
    assert json.loads(edit[1]) == ["question"]
    assert json.loads(edit[2]) == ["bug"]
    assert edit[3] == "Can you provide more information?"
    assert edit[4] == "Thanks. We will investigate the startup crash."


def test_save_approved_memory_is_idempotent(tmp_path):
    db_path = tmp_path / "app.db"
    init_db(db_path)

    kwargs = {
        "repo": "owner/sandbox",
        "issue_number": 14,
        "run_id": "run-789",
        "issue_title": "Broken search",
        "issue_body": "Search returns no results.",
        "final_labels": ["bug"],
        "final_reply": "Thanks. We will investigate.",
        "embedding": [0.6, 0.7],
        "original_labels": ["question"],
        "original_reply": "What did you search for?",
    }

    first_id = save_approved_memory(db_path, **kwargs)
    second_id = save_approved_memory(db_path, **kwargs)

    assert first_id == second_id

    with sqlite3.connect(db_path) as db:
        memory_count = db.execute(
            "SELECT COUNT(*) FROM approved_memories"
        ).fetchone()[0]
        edit_count = db.execute(
            "SELECT COUNT(*) FROM memory_edits"
        ).fetchone()[0]

    assert memory_count == 1
    assert edit_count == 1


def test_save_approved_memory_without_edit_creates_no_edit_record(tmp_path):
    db_path = tmp_path / "app.db"
    init_db(db_path)

    memory_id = save_approved_memory(
        db_path,
        repo="owner/sandbox",
        issue_number=15,
        run_id="run-101",
        issue_title="Documentation typo",
        issue_body="There is a typo.",
        final_labels=["documentation"],
        final_reply="Thanks for pointing this out.",
        embedding=[0.8, 0.9],
        original_labels=["documentation"],
        original_reply="Thanks for pointing this out.",
    )

    with sqlite3.connect(db_path) as db:
        edit_count = db.execute(
            "SELECT COUNT(*) FROM memory_edits WHERE memory_id = ?",
            (memory_id,),
        ).fetchone()[0]

    assert edit_count == 0

class FakeEmbedder:
    def __init__(self, vector):
        self.vector = vector
        self.query_calls = 0

    def query(self, text):
        self.query_calls += 1
        return self.vector

    def documents(self, texts):
        return [[1.0, 0.0] for _ in texts]


def save_test_memory(
    db_path,
    *,
    repo="owner/sandbox",
    issue_number,
    run_id,
    embedding,
):
    return save_approved_memory(
        db_path,
        repo=repo,
        issue_number=issue_number,
        run_id=run_id,
        issue_title=f"Issue {issue_number}",
        issue_body=f"Body for issue {issue_number}",
        final_labels=["bug"],
        final_reply=f"Approved reply for issue {issue_number}",
        embedding=embedding,
    )


def test_search_approved_memories_scopes_excludes_and_ranks(tmp_path):
    db_path = tmp_path / "app.db"
    init_db(db_path)

    save_test_memory(
        db_path, issue_number=20, run_id="a",
        embedding=[0.8, 0.6],
    )
    save_test_memory(
        db_path, issue_number=21, run_id="b",
        embedding=[0.6, 0.8],
    )
    save_test_memory(
        db_path, issue_number=22, run_id="c",
        embedding=[0.0, 1.0],
    )
    # Must not retrieve another repository's memory.
    save_test_memory(
        db_path, repo="someone/else", issue_number=23,
        run_id="d", embedding=[1.0, 0.0],
    )
    # Must not retrieve the current issue's own memory.
    save_test_memory(
        db_path, issue_number=99, run_id="e",
        embedding=[1.0, 0.0],
    )

    embedder = FakeEmbedder([1.0, 0.0])

    results = search_approved_memories(
        db_path,
        repo="owner/sandbox",
        issue_number=99,
        query="Login is broken",
        embedder=embedder,
        k=2,
    )

    assert [item["issue_number"] for item in results] == [20, 21]
    assert results[0]["score"] == 0.8
    assert results[1]["score"] == 0.6
    assert results[0]["final_labels"] == ["bug"]
    assert results[0]["final_reply"] == "Approved reply for issue 20"
    assert embedder.query_calls == 1


def test_search_approved_memories_returns_empty_without_embedding(tmp_path):
    db_path = tmp_path / "app.db"
    init_db(db_path)
    embedder = FakeEmbedder([1.0, 0.0])

    results = search_approved_memories(
        db_path,
        repo="owner/sandbox",
        issue_number=1,
        query="Nothing here",
        embedder=embedder,
    )

    assert results == []
    assert embedder.query_calls == 0


def test_search_approved_memories_respects_k(tmp_path):
    db_path = tmp_path / "app.db"
    init_db(db_path)

    for number in range(1, 5):
        save_test_memory(
            db_path,
            issue_number=number,
            run_id=f"run-{number}",
            embedding=[1.0, 0.0],
        )

    results = search_approved_memories(
        db_path,
        repo="owner/sandbox",
        issue_number=99,
        query="Similar issue",
        embedder=FakeEmbedder([1.0, 0.0]),
        k=2,
    )

    assert len(results) == 2


def test_search_approved_memories_rejects_dimension_mismatch(tmp_path):
    db_path = tmp_path / "app.db"
    init_db(db_path)

    save_test_memory(
        db_path,
        issue_number=20,
        run_id="a",
        embedding=[1.0, 0.0, 0.5],
    )

    with pytest.raises(ValueError, match="different dimensions"):
        search_approved_memories(
            db_path,
            repo="owner/sandbox",
            issue_number=99,
            query="Dimension test",
            embedder=FakeEmbedder([1.0, 0.0]),
        )


def test_rebuild_does_not_delete_approved_memories(tmp_path):
    db_path = tmp_path / "app.db"
    init_db(db_path)

    save_test_memory(
        db_path,
        issue_number=20,
        run_id="a",
        embedding=[1.0, 0.0],
    )

    rebuild(
        db_path,
        files={"README.md": "Project documentation"},
        issues=[],
        embedder=FakeEmbedder([1.0, 0.0]),
    )

    results = search_approved_memories(
        db_path,
        repo="owner/sandbox",
        issue_number=99,
        query="Project documentation",
        embedder=FakeEmbedder([1.0, 0.0]),
    )

    assert len(results) == 1
    assert results[0]["issue_number"] == 20