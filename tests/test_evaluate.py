import json

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from issue_agent.db import save_approved_memory
from issue_agent.evaluate import EvalGitHub, load_cases, prepare_database, run, score
from issue_agent.graph import GraphServices, build_graph, invoke_config
from issue_agent.reviewer import ReviewedChat
from test_graph import FakeChat, FakeEmbedder, FakeGitHub, seed_index

CASE = {"id": "c01", "type": "bug", "title": "Login crashes", "body": "",
        "expected_labels": ["bug"], "expected_needs_more_info": True,
        "expected_evidence": []}
SEED = {"title": "s", "body": "b", "labels": ["bug"], "reply": "r"}


def test_unfilled_cases_are_refused(tmp_path):
    path = tmp_path / "c.json"
    path.write_text(json.dumps([{**CASE, "expected_labels": None}]))
    with pytest.raises(SystemExit):
        load_cases(path)


def test_evaluation_resets_memory_and_posts_nothing(tmp_path):
    live, copy = tmp_path / "live.db", tmp_path / "eval.db"
    seed_index(live)
    from issue_agent.db import init_db
    init_db(live)
    save_approved_memory(live, repo="me/s", issue_number=1, run_id="old", issue_title="secret",
                         issue_body="", final_labels=[], final_reply="answer", embedding=[1.0])
    prepare_database(live, copy, [SEED], FakeEmbedder(), "me/s")

    import sqlite3
    with sqlite3.connect(copy) as db:
        assert db.execute("SELECT issue_title FROM approved_memories").fetchall() == [("s",)]
        assert db.execute("SELECT count(*) FROM chunks WHERE kind='issue'").fetchone()[0] == 0
    with sqlite3.connect(live) as db:
        assert db.execute("SELECT count(*) FROM approved_memories").fetchone()[0] == 1

    github = EvalGitHub(["bug"])
    assert not hasattr(github, "create_comment") and not hasattr(github, "add_labels")
    services = GraphServices(github, FakeEmbedder(), FakeChat(), copy, repo="me/s")
    results = run([CASE], services, (0.0, 0.0), 1.0)
    assert results[0]["error"] is None
    assert score(results)["cases"] == 1


def test_reviewer_calls_the_model_twice():
    class Chat:
        calls = []

        def draft(self, *args, previous_draft=None):
            self.calls.append(previous_draft)
            self.last_usage = (10, 5)
            return FakeChat().draft(*args)

    reviewed = ReviewedChat(Chat())
    reviewed.draft({"title": "t", "body": ""}, ["bug"], [], [])
    assert Chat.calls[0] is None and Chat.calls[1]
    assert reviewed.last_usage == (20, 10)


def test_approval_survives_a_restart(tmp_path):
    database, checkpoints = tmp_path / "app.db", str(tmp_path / "cp.db")
    seed_index(database)
    github = FakeGitHub()
    services = GraphServices(github, FakeEmbedder(), FakeChat(), database, repo="me/s")
    config = invoke_config("t")

    with SqliteSaver.from_conn_string(checkpoints) as saver:
        build_graph(services, saver).invoke({"issue_number": 1}, config)
    with SqliteSaver.from_conn_string(checkpoints) as saver:
        graph = build_graph(services, saver)
        assert graph.get_state(config).next == ("wait_for_approval",)
        graph.invoke(Command(resume={"action": "approve"}), config)

    assert len(github.comments(1)) == 1
