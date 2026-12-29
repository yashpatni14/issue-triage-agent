import re
import sqlite3

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from issue_agent.approval import Runs, create_app
from issue_agent.db import init_db, save_delivery
from issue_agent.graph import GraphServices
from test_graph import FakeChat, FakeEmbedder, FakeGitHub, seed_index

SECRET = "local-approval-secret"

def memory_rows(runs):
    with sqlite3.connect(runs.services.db_path) as db:
        return db.execute(
            """
            SELECT repo, issue_number, run_id, final_labels, final_reply
            FROM approved_memories
            """
        ).fetchall()


def edit_rows(runs):
    with sqlite3.connect(runs.services.db_path) as db:
        return db.execute(
            """
            SELECT original_labels, final_labels,
                   original_reply, final_reply
            FROM memory_edits
            """
        ).fetchall()


class FlakyGitHub(FakeGitHub):
    fail_labels = False

    def add_labels(self, number, labels):
        if self.fail_labels:
            raise RuntimeError("GitHub down")
        super().add_labels(number, labels)


@pytest.fixture
def setup(tmp_path):
    db = tmp_path / "app.db"
    seed_index(db)
    init_db(db)
    save_delivery(db, "d1", "me/sandbox", 1, "Login crashes", "")
    github = FlakyGitHub(body="<script>alert(1)</script>")
    runs = Runs(GraphServices(github, FakeEmbedder(), FakeChat(), db, repo="me/sandbox",), InMemorySaver())
    runs.process_pending()
    client = TestClient(create_app(runs, SECRET, worker=False), base_url="http://127.0.0.1")
    client.auth = ("me", SECRET)
    return client, runs, github


def token(client):
    return re.search(r"name=csrf value='(\w+)'", client.get("/run/issue-1").text)[1]


def send(client, action, **fields):
    data = {"csrf": token(client), "action": action, "labels": ["bug"], **fields}
    return client.post("/run/issue-1", data=data, follow_redirects=False)


def draft_reply(runs):
    return runs.state("issue-1").values["draft"]["reply"]


def test_secret_is_required(setup):
    client = setup[0]
    client.auth = ("me", "wrong")
    assert client.get("/").status_code == 401


def test_drafting_posts_nothing_and_escapes_the_issue(setup):
    client, _, github = setup
    page = client.get("/run/issue-1").text
    assert "<script>" not in page and "&lt;script&gt;" in page
    assert github.comments(1) == []


def test_forged_form_is_refused(setup):
    client, _, github = setup
    response = client.post("/run/issue-1", data={"csrf": "x", "action": "approve", "reply": "hi"})
    assert response.status_code == 403 and github.comments(1) == []


def test_reject_posts_nothing(setup):
    client, _, github = setup
    send(client, "reject")
    assert github.comments(1) == []


def test_approve_posts_once(setup):
    client, runs, github = setup
    form = {"csrf": token(client), "action": "approve", "reply": draft_reply(runs), "labels": "bug"}
    first = client.post("/run/issue-1", data=form, follow_redirects=False)
    second = client.post("/run/issue-1", data=form, follow_redirects=False)
    assert (first.status_code, second.status_code) == (303, 409)
    assert len(github.comments(1)) == 1 and github.labelled == ["bug"]


def test_edited_text_is_what_gets_posted(setup):
    client, _, github = setup
    send(client, "approve", reply="My own words")
    assert github.comments(1)[0].startswith("My own words")


def test_retry_after_partial_failure_does_not_duplicate(setup):
    client, runs, github = setup
    github.fail_labels = True
    assert send(client, "approve", reply=draft_reply(runs)).status_code == 502
    assert len(github.comments(1)) == 1
    github.fail_labels = False
    assert send(client, "retry").status_code == 303
    assert len(github.comments(1)) == 1 and github.labelled == ["bug"]


def test_existing_run_is_not_overwritten(setup):
    _, runs, _ = setup
    save_delivery(runs.services.db_path, "d2", "me/sandbox", 1, "again", "")
    before = runs.state("issue-1").values["run_id"]
    runs.process_pending()
    assert runs.state("issue-1").values["run_id"] == before

def test_approval_saves_final_memory(setup):
    client, runs, github = setup

    original_reply = draft_reply(runs)

    response = send(
        client,
        "approve",
        reply=original_reply,
    )

    assert response.status_code == 303

    rows = memory_rows(runs)

    assert len(rows) == 1
    assert rows[0][0] == "me/sandbox"
    assert rows[0][1] == 1
    assert rows[0][3] == '["bug"]'
    assert rows[0][4] == original_reply
    assert edit_rows(runs) == []


def test_human_edit_saves_original_and_final_versions(setup):
    client, runs, github = setup
    original_reply = draft_reply(runs)

    response = send(
        client,
        "approve",
        reply="Human-edited reply",
    )

    assert response.status_code == 303
    assert github.comments(1)[0].startswith("Human-edited reply")

    edits = edit_rows(runs)
    assert len(edits) == 1
    assert edits[0][0] == '["bug"]'
    assert edits[0][1] == '["bug"]'
    assert edits[0][2] == original_reply
    assert edits[0][3] == "Human-edited reply"


def test_rejection_does_not_save_memory(setup):
    client, runs, github = setup

    response = send(client, "reject")

    assert response.status_code == 303
    assert memory_rows(runs) == []
    assert edit_rows(runs) == []


def test_partial_github_failure_saves_memory_only_after_retry(setup):
    client, runs, github = setup
    github.fail_labels = True

    response = send(client, "approve", reply="Approved reply")

    assert response.status_code == 502
    assert len(github.comments(1)) == 1
    assert memory_rows(runs) == []

    github.fail_labels = False
    response = send(client, "retry")

    assert response.status_code == 303
    assert len(github.comments(1)) == 1
    assert len(memory_rows(runs)) == 1
