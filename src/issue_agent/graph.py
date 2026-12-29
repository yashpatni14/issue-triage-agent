
"""Milestone 3 LangGraph workflow.

Only the post node writes to GitHub, and only after a human approves or edits.
Approved outcomes are saved to local memory after GitHub operations succeed.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from issue_agent.db import init_db, save_approved_memory
from issue_agent.index import (
    read_file,
    search,
    search_approved_memories,
)
from issue_agent.schemas import ApprovalDecision, TriageDraft


MAX_ISSUE_CHARS = 3_000
MAX_SIMILAR_ISSUES = 3
MAX_CODE_HITS = 3
MAX_CODE_CHARS = 1_500
MAX_SIMILAR_CHARS = 500
MAX_GRAPH_STEPS = 12
MAX_APPROVED_MEMORIES = 2


MORE_INFO_PATTERNS = (
    r"\bplease (provide|share|send|attach|include|confirm)\b",
    r"\b(could|can|would) you\b",
    r"\bwe need (more|additional|further)\b",
    r"\bwhat (happens|happened|did you)\b",
    r"\bhow can we reproduce\b",
)


class TriageState(TypedDict, total=False):
    run_id: str
    posted: bool
    repo: str
    issue_number: int
    issue: dict[str, Any]
    allowed_labels: list[str]

    similar_issues: list[dict[str, Any]]
    approved_memories: list[dict[str, Any]]

    code_evidence: list[dict[str, str]]
    read_evidence: dict[str, str]

    draft: dict[str, Any]
    original_draft: dict[str, Any]
    evidence: list[str]

    validation_errors: list[str]
    approval: dict[str, Any]
    error: str


@dataclass(frozen=True)
class GraphServices:
    github: Any
    embedder: Any
    chat: Any
    db_path: Path
    repo: str = ""


def _needs_more_info(reply: str, issue_body: str) -> bool:
    """Determine whether the draft requests additional reporter information."""

    if not issue_body.strip():
        return True

    text = reply.lower()

    return any(
        re.search(pattern, text)
        for pattern in MORE_INFO_PATTERNS
    )


def _normalize_draft(
    draft: TriageDraft,
    issue: dict[str, Any],
) -> TriageDraft:
    """Keep the needs_more_info flag consistent with the reply."""

    requires_info = (
        draft.needs_more_info
        or _needs_more_info(
            draft.reply,
            issue.get("body", ""),
        )
    )

    return draft.model_copy(
        update={
            "needs_more_info": requires_info,
        }
    )


def _load_issue(
    state: TriageState,
    services: GraphServices,
) -> dict:
    """Retrieve and normalize the GitHub issue."""

    init_db(services.db_path)

    issue = services.github.issue(
        int(state["issue_number"])
    )

    issue = {
        "number": int(issue["number"]),
        "title": str(issue["title"])[:500],
        "body": str(issue.get("body") or "")[:MAX_ISSUE_CHARS],
    }

    return {
        "issue": issue,
        "allowed_labels": services.github.labels(),
        "approval": None,
        "posted": False,
        "run_id": uuid.uuid4().hex,
        "original_draft": None,
    }


def _find_similar_issues(
    state: TriageState,
    services: GraphServices,
) -> dict:
    """Find related indexed issues and previously approved memories."""

    issue = state["issue"]

    query = (
        f"{issue['title']}\n"
        f"{issue['body']}"
    )

    hits = search(
        services.db_path,
        "issue",
        query,
        services.embedder,
        k=MAX_SIMILAR_ISSUES,
        exclude=str(issue["number"]),
    )

    similar = [
        {
            "number": str(hit["ref"]),
            "text": hit["text"][:MAX_SIMILAR_CHARS],
        }
        for hit in hits
    ]

    memories = search_approved_memories(
        services.db_path,
        services.repo,
        int(issue["number"]),
        query,
        services.embedder,
        k=MAX_APPROVED_MEMORIES,
    )

    return {
        "similar_issues": similar,
        "approved_memories": memories,
    }


def _search_repo(
    state: TriageState,
    services: GraphServices,
) -> dict:
    """Retrieve indexed source files and similar issue evidence."""

    issue = state["issue"]

    query = (
        f"{issue['title']}\n"
        f"{issue['body']}"
    )

    hits = search(
        services.db_path,
        "code",
        query,
        services.embedder,
        k=MAX_CODE_HITS,
    )

    code_evidence: list[dict[str, str]] = []
    read_evidence: dict[str, str] = {}

    seen: set[str] = set()

    for hit in hits:
        path = str(hit["ref"])

        if path in seen:
            continue

        seen.add(path)

        content = read_file(
            services.db_path,
            path,
        )

        if content is None:
            continue

        read_evidence[path] = content

        code_evidence.append(
            {
                "path": path,
                "text": "\n".join(
                    f"{number}: {line}"
                    for number, line in enumerate(
                        content[:MAX_CODE_CHARS].splitlines(),
                        1,
                    )
                ),
            }
        )

    # Similar issues are also valid evidence because
    # they were retrieved by the issue search.
    for hit in state.get("similar_issues", []):
        number = str(hit["number"])

        read_evidence[number] = str(
            hit["text"]
        )

    return {
        "code_evidence": code_evidence,
        "read_evidence": read_evidence,
    }


def _draft(
    state: TriageState,
    services: GraphServices,
) -> dict:
    """Generate a structured draft using the chat model."""

    draft = services.chat.draft(
        state["issue"],
        state["allowed_labels"],
        state.get("similar_issues", []),
        state.get("code_evidence", []),
        approved_memories=state.get("approved_memories", []),
    )

    if not isinstance(draft, TriageDraft):
        draft = TriageDraft.model_validate(draft)

    draft = _normalize_draft(
        draft,
        state["issue"],
    )

    return {
        "draft": draft.model_dump(),
        "evidence": draft.evidence,
        "validation_errors": [],
    }


def _source_name(item: str) -> str:
    """Turn 'login.py:18' or 'README.md (lines 9-13)' or '#4' into the source name."""
    return re.sub(r"(:\d+([-–]\d+)?|\s*\(lines?\b[^)]*\))$", "", item.strip()).lstrip("#")


def _validate(
    state: TriageState,
) -> dict:
    """Drop invented labels and evidence, and tell the approver."""

    draft = TriageDraft.model_validate(state["draft"])
    allowed = set(state["allowed_labels"])
    available = set(state.get("read_evidence", {}))

    labels = [
        name
        for name in draft.labels
        if name in allowed
    ]

    evidence = []
    unread = []

    for item in draft.evidence:
        ref = item if item in available else _source_name(item)

        if ref not in available:
            unread.append(item)
        elif ref not in evidence:
            evidence.append(ref)

    errors = []

    unknown = sorted(set(draft.labels) - allowed)

    if unknown:
        errors.append(
            "Removed unknown labels: " + ", ".join(unknown)
        )

    if unread:
        errors.append(
            "Removed evidence that was not read: " + ", ".join(unread)
        )

    draft = draft.model_copy(
        update={
            "labels": labels,
            "evidence": evidence,
        }
    )

    return {
        "draft": draft.model_dump(),
        "evidence": evidence,
        "validation_errors": errors,
    }


def _wait_for_approval(
    state: TriageState,
) -> dict:
    """Pause for human approval without performing external side effects."""

    decision = interrupt(
        {
            "kind": "issue_triage_approval",
            "issue": state["issue"],
            "draft": state["draft"],
            "validation_errors": state.get("validation_errors", []),
            "allowed_labels": state["allowed_labels"],
            "evidence": sorted(
                state.get("read_evidence", {}).keys()
            ),
        },
        response_schema=ApprovalDecision,
    )

    if not isinstance(decision, ApprovalDecision):
        decision = ApprovalDecision.model_validate(decision)

    # ----------------------------------------------
    # HUMAN EDIT
    # ----------------------------------------------
    if decision.action == "edit":
        labels = (
            decision.labels
            if decision.labels is not None
            else state["draft"]["labels"]
        )

        reply = (
            decision.reply
            if decision.reply is not None
            else state["draft"]["reply"]
        )

        # Preserve the validated model draft before human changes.
        original_draft = state["draft"]

        edited = TriageDraft.model_validate(
            {
                **state["draft"],
                "labels": labels,
                "reply": reply,
            }
        )

        edited = _normalize_draft(
            edited,
            state["issue"],
        )

        allowed = set(state["allowed_labels"])

        unknown = sorted(
            set(edited.labels) - allowed
        )

        available_evidence = set(
            state.get("read_evidence", {})
        )

        unread = sorted(
            set(edited.evidence) - available_evidence
        )

        if unknown or unread:
            raise ValueError(
                "Edited draft failed validation. "
                f"Unknown labels: {unknown}; "
                f"unread evidence: {unread}"
            )

        return {
            "draft": edited.model_dump(),
            "evidence": edited.evidence,
            "approval": decision.model_dump(),
            "original_draft": original_draft,
        }

    # ----------------------------------------------
    # HUMAN APPROVAL OR REJECTION
    # ----------------------------------------------
    return {
        "approval": decision.model_dump(),
        "evidence": state["draft"]["evidence"],
        "original_draft": state["draft"],
    }


def _post(
    state: TriageState,
    services: GraphServices,
) -> dict:
    """Publish an approved draft and save its memory after GitHub succeeds."""

    number = int(state["issue"]["number"])
    issue = state["issue"]

    draft = TriageDraft.model_validate(
        state["draft"]
    )

    original = TriageDraft.model_validate(
        state.get("original_draft") or state["draft"]
    )

    # Drafts made before run IDs existed can still be approved.
    run_id = state.get("run_id") or f"issue-{number}"

    if not services.repo:
        raise RuntimeError(
            "GraphServices.repo must be configured."
        )

    # Hidden in the rendered comment. It identifies this approval on a retry.
    marker = f"<!-- issue-triage-agent:{run_id} -->"

    existing_comments = services.github.comments(number)

    if not any(
        marker in body
        for body in existing_comments
    ):
        services.github.create_comment(
            number,
            f"{draft.reply[:7900]}\n\n{marker}",
        )

    labels = [
        name
        for name in draft.labels
        if name in state["allowed_labels"]
    ]

    if labels:
        services.github.add_labels(
            number,
            labels,
        )

    # Embed the issue itself for future similarity searches.
    memory_text = (
        f"{issue['title']}\n"
        f"{issue['body']}"
    )

    vectors = services.embedder.documents(
        [memory_text]
    )

    if len(vectors) != 1:
        raise RuntimeError(
            "Expected exactly one approved-memory embedding."
        )

    save_approved_memory(
        services.db_path,
        repo=services.repo,
        issue_number=number,
        run_id=run_id,
        issue_title=issue["title"],
        issue_body=issue["body"],
        final_labels=labels,
        final_reply=draft.reply,
        embedding=vectors[0],
        original_labels=original.labels,
        original_reply=original.reply,
    )

    return {
        "posted": True,
    }


def _after_approval(
    state: TriageState,
) -> str:
    action = (
        state.get("approval") or {}
    ).get("action")

    return (
        "post"
        if action in ("approve", "edit")
        else END
    )


def build_graph(
    services: GraphServices,
    checkpointer,
):
    """Compile the graph with a durable or in-memory checkpointer."""

    builder = StateGraph(
        TriageState
    )

    builder.add_node(
        "load_issue",
        lambda state: _load_issue(
            state,
            services,
        ),
    )

    builder.add_node(
        "find_similar_issues",
        lambda state: _find_similar_issues(
            state,
            services,
        ),
    )

    builder.add_node(
        "search_repo",
        lambda state: _search_repo(
            state,
            services,
        ),
    )

    builder.add_node(
        "draft",
        lambda state: _draft(
            state,
            services,
        ),
    )

    builder.add_node(
        "validate",
        _validate,
    )

    builder.add_node(
        "wait_for_approval",
        _wait_for_approval,
    )

    builder.add_node(
        "post",
        lambda state: _post(
            state,
            services,
        ),
    )

    builder.add_edge(
        START,
        "load_issue",
    )

    builder.add_edge(
        "load_issue",
        "find_similar_issues",
    )

    builder.add_edge(
        "find_similar_issues",
        "search_repo",
    )

    builder.add_edge(
        "search_repo",
        "draft",
    )

    builder.add_edge(
        "draft",
        "validate",
    )

    builder.add_edge(
        "validate",
        "wait_for_approval",
    )

    builder.add_conditional_edges(
        "wait_for_approval",
        _after_approval,
        ["post", END],
    )

    builder.add_edge(
        "post",
        END,
    )

    return builder.compile(
        checkpointer=checkpointer
    )


def invoke_config(
    thread_id: str,
) -> dict:
    """Return common bounded invocation configuration."""

    return {
        "configurable": {
            "thread_id": thread_id,
        },
        "recursion_limit": MAX_GRAPH_STEPS,
    }
