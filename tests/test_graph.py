
import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from issue_agent.graph import GraphServices, build_graph, invoke_config
from issue_agent.schemas import TriageDraft


class FakeEmbedder:
    def query(self, text):
        return [1.0, 0.0]

    def documents(self, texts):
        return [[1.0, 0.0] for _ in texts]


class FakeGitHub:
    def __init__(self, body="Login crashes on submit"):
        self.body = body

    def issue(self, number):
        return {
            "number": number,
            "title": "Login crashes",
            "body": self.body,
        }

    def labels(self):
        return ["bug", "question", "needs-info"]

    def comments(self, number):
        return list(getattr(self, "posted", []))

    def create_comment(self, number, body):
        self.posted = self.comments(number) + [body]

    def add_labels(self, number, labels):
        self.labelled = labels


class FakeChat:
    def __init__(
        self,
        evidence=("auth.py",),
        needs_more_info=True,
        reply="Thanks for reporting this. Could you share the exact error?",
    ):
        self.evidence = list(evidence)
        self.needs_more_info = needs_more_info
        self.reply = reply
        self.seen = None

    def draft(self, issue, allowed_labels, similar_issues, code_evidence, approved_memories=None,):
        self.seen = (
            issue,
            allowed_labels,
            similar_issues,
            code_evidence,
            approved_memories or [],
        )
        return TriageDraft(
            labels=["bug"],
            reply=self.reply,
            evidence=self.evidence,
            confidence=0.82,
            needs_more_info=self.needs_more_info,
        )


def seed_index(db_path):
    from issue_agent.index import rebuild

    rebuild(
        db_path,
        {
            "auth.py": (
                "def login():\n"
                "    raise RuntimeError('bad credentials')"
            )
        },
        [
            {
                "number": 4,
                "title": "Login error",
                "body": "Login fails",
            }
        ],
        FakeEmbedder(),
    )


def make_graph(
    tmp_path,
    chat=None,
    issue_body="Login crashes on submit",
):
    db_path = tmp_path / "app.db"
    seed_index(db_path)

    services = GraphServices(
        FakeGitHub(issue_body),
        FakeEmbedder(),
        chat or FakeChat(),
        db_path,
        repo="me/sandbox",
    )

    saver = InMemorySaver()

    return build_graph(services, saver), saver


def test_graph_drafts_and_interrupts_before_any_write(tmp_path):
    graph, _ = make_graph(tmp_path)
    config = invoke_config("issue-7")

    result = graph.invoke(
        {"issue_number": 7},
        config,
    )

    assert result["draft"]["labels"] == ["bug"]
    assert result["draft"]["evidence"] == ["auth.py"]
    assert result["evidence"] == ["auth.py"]
    assert result["__interrupt__"][0].value["kind"] == "issue_triage_approval"
    assert result.get("approval") is None


def test_approval_interrupt_can_be_resumed(tmp_path):
    graph, _ = make_graph(tmp_path)
    config = invoke_config("issue-8")

    paused = graph.invoke(
        {"issue_number": 8},
        config,
    )

    assert "__interrupt__" in paused

    completed = graph.invoke(
        Command(resume={"action": "approve"}),
        config,
    )

    assert completed["approval"]["action"] == "approve"
    assert completed["evidence"] == ["auth.py"]


def test_reject_decision_is_recorded_without_posting(tmp_path):
    graph, _ = make_graph(tmp_path)
    config = invoke_config("issue-9")

    graph.invoke(
        {"issue_number": 9},
        config,
    )

    completed = graph.invoke(
        Command(resume={"action": "reject"}),
        config,
    )

    assert completed["approval"]["action"] == "reject"
    assert completed["evidence"] == ["auth.py"]


def test_empty_issue_body_requires_more_information(tmp_path):
    chat = FakeChat(
        needs_more_info=False,
        reply="Please provide the error message and logs.",
    )

    graph, _ = make_graph(
        tmp_path,
        chat=chat,
        issue_body="",
    )

    result = graph.invoke(
        {"issue_number": 10},
        invoke_config("issue-10"),
    )

    assert result["draft"]["needs_more_info"] is True


def test_request_for_error_details_sets_needs_more_info(tmp_path):
    chat = FakeChat(
        needs_more_info=False,
        reply="Could you share the exact error message?",
    )

    graph, _ = make_graph(
        tmp_path,
        chat=chat,
    )

    result = graph.invoke(
        {"issue_number": 11},
        invoke_config("issue-11"),
    )

    assert result["draft"]["needs_more_info"] is True


def test_needs_more_info_false_when_no_information_is_requested(tmp_path):
    chat = FakeChat(
        needs_more_info=False,
        reply="The login function appears to raise an exception.",
    )

    graph, _ = make_graph(
        tmp_path,
        chat=chat,
    )

    result = graph.invoke(
        {"issue_number": 12},
        invoke_config("issue-12"),
    )

    assert result["draft"]["needs_more_info"] is False


def test_unknown_label_is_removed_and_reported():
    from issue_agent.graph import _validate

    result = _validate({
        "draft": {
            "labels": ["admin"],
            "reply": "Please provide logs.",
            "evidence": ["auth.py"],
            "confidence": 0.5,
            "needs_more_info": True,
        },
        "allowed_labels": ["bug"],
        "read_evidence": {"auth.py": "source"},
    })

    assert result["draft"]["labels"] == []
    assert "admin" in result["validation_errors"][0]


def test_unread_evidence_is_removed_and_reported():
    from issue_agent.graph import _validate

    result = _validate({
        "draft": {
            "labels": ["bug"],
            "reply": "Please provide logs.",
            "evidence": ["missing.py"],
            "confidence": 0.5,
            "needs_more_info": True,
        },
        "allowed_labels": ["bug"],
        "read_evidence": {},
    })

    assert result["evidence"] == []
    assert "missing.py" in result["validation_errors"][0]

def test_graph_retrieves_approved_memory_and_passes_it_to_chat(tmp_path):
    from issue_agent.db import init_db, save_approved_memory

    chat = FakeChat()
    graph, _ = make_graph(tmp_path, chat=chat)

    db_path = tmp_path / "app.db"
    init_db(db_path)

    # A previous approved issue in the same repository.
    save_approved_memory(
        db_path,
        repo="me/sandbox",
        issue_number=4,
        run_id="previous-run",
        issue_title="Login error",
        issue_body="Login fails",
        final_labels=["bug"],
        final_reply="The login failure was caused by an authentication error.",
        embedding=[1.0, 0.0],
    )

    # A memory belonging to the current issue must not be retrieved.
    save_approved_memory(
        db_path,
        repo="me/sandbox",
        issue_number=7,
        run_id="current-run",
        issue_title="Login crashes",
        issue_body="Login crashes on submit",
        final_labels=["question"],
        final_reply="This must not be retrieved.",
        embedding=[1.0, 0.0],
    )

    graph.invoke(
        {"issue_number": 7},
        invoke_config("issue-7-memory"),
    )

    assert chat.seen is not None

    approved_memories = chat.seen[4]

    assert len(approved_memories) == 1
    assert approved_memories[0]["issue_number"] == 4
    assert approved_memories[0]["final_labels"] == ["bug"]
    assert (
        approved_memories[0]["final_reply"]
        == "The login failure was caused by an authentication error."
    )
