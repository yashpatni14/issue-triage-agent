import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from issue_agent.config import Settings
from issue_agent.security import sign
from issue_agent.webhook import create_app

SECRET = "test-secret-" + "x" * 32
REPO = "me/sandbox"


@pytest.fixture
def settings(tmp_path):
    return Settings(SECRET, REPO, "my-bot", tmp_path / "app.db")


@pytest.fixture
def client(settings):
    return TestClient(create_app(settings))


def payload(action="opened", repo=REPO, sender="someone", body="It crashes"):
    return {
        "action": action,
        "repository": {"full_name": repo},
        "sender": {"login": sender},
        "issue": {"number": 7, "title": "Bug", "body": body},
    }


def send(client, data, delivery="d-1", event="issues", signature=None):
    raw = data if isinstance(data, bytes) else json.dumps(data).encode()
    headers = {
        "X-GitHub-Event": event,
        "X-GitHub-Delivery": delivery,
        "X-Hub-Signature-256": signature or sign(SECRET, raw),
    }
    return client.post("/webhook", content=raw, headers=headers)


def rows(settings):
    with sqlite3.connect(settings.db_path) as db:
        return db.execute("SELECT delivery_id, status FROM deliveries").fetchall()


def test_valid_issue_is_queued(client, settings):
    assert send(client, payload()).status_code == 202
    assert rows(settings) == [("d-1", "pending")]


def test_forged_signature_is_rejected(client, settings):
    response = send(client, payload(), signature="sha256=" + "0" * 64)
    assert response.status_code == 401
    assert rows(settings) == []


def test_missing_signature_is_rejected(client):
    assert client.post("/webhook", content=b"{}").status_code == 401


def test_changed_body_is_rejected(client):
    old = sign(SECRET, json.dumps(payload()).encode())
    assert send(client, payload(body="changed"), signature=old).status_code == 401


def test_repeated_delivery_is_ignored(client, settings):
    send(client, payload())
    assert send(client, payload()).json() == {"status": "duplicate"}
    assert len(rows(settings)) == 1


def test_duplicate_is_remembered_after_restart(settings):
    send(TestClient(create_app(settings)), payload())
    again = send(TestClient(create_app(settings)), payload())
    assert again.json() == {"status": "duplicate"}


@pytest.mark.parametrize(
    "data",
    [payload(action="edited"), payload(repo="other/repo"), payload(sender="my-bot")],
)
def test_unwanted_events_are_not_stored(client, settings, data):
    assert send(client, data).json()["status"] == "ignored"
    assert rows(settings) == []


def test_ping(client):
    assert send(client, {"zen": "hi"}, event="ping").json() == {"status": "pong"}


def test_malformed_payload(client):
    assert send(client, b"[]").status_code == 400
    assert send(client, b"not json").status_code == 400


def test_large_payload_is_rejected(client):
    assert send(client, b"x" * 1_000_001).status_code == 413


def test_non_ascii_text_and_null_body(client):
    data = payload(body=None)
    data["issue"]["title"] = "क्रैश"
    assert send(client, data).status_code == 202
