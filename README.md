# issue-triage-agent

Drafts labels and a reply for new GitHub issues. Nothing is posted without approval.

Status: Milestones 1 and 2 are complete. Milestone 3 adds the draft-only LangGraph workflow; approval UI and GitHub writes are intentionally deferred to Milestone 4.

## Run locally

    uv sync
    cp .env.example .env        # then fill it in
    uv run pytest -q
    uv run --env-file .env uvicorn issue_agent.webhook:create_app --factory --port 8000
    uv run --env-file .env python scripts/send_test_event.py

## GitHub sandbox setup

1. Create a new repository that you own, only for testing.
2. Open a tunnel: `cloudflared tunnel --url http://localhost:8000`
3. In the sandbox repository: Settings, Webhooks, Add webhook.
   - Payload URL: the tunnel address followed by `/webhook`
   - Content type: `application/json`
   - Secret: the value of `GITHUB_WEBHOOK_SECRET`
   - Events: "Let me select individual events", then only Issues
4. Open an issue and check Recent Deliveries for a 202.

The tunnel address changes on each restart, so update the webhook. The tunnel
must only ever point at this webhook app, never at the future approval page.

## Read tools

Needs `GITHUB_TOKEN` in `.env` and `ollama pull nomic-embed-text`. For drafts, also set `OLLAMA_CHAT_MODEL` to a chat model installed in Ollama and run `ollama pull <model>`.

    uv run --env-file .env python -m issue_agent.cli index
    uv run --env-file .env python -m issue_agent.cli search login crash
    uv run --env-file .env python -m issue_agent.cli read login.py

Secret-looking files, links, binaries and files over 50 KB are never indexed.
The index is a snapshot: run `index` again after the repository changes.


## Draft-only triage graph (Milestone 3)

After indexing the sandbox repository, start a draft for an issue:

    uv run --env-file .env python -m issue_agent.cli triage 7

The graph loads the issue and allowed labels, retrieves similar indexed issues,
searches indexed repository code, asks Ollama for a structured draft, validates
all labels and evidence references, then pauses at a LangGraph interrupt. It
prints the approval payload as JSON. No GitHub write operation exists in this
milestone.

The checkpoint is stored in `CHECKPOINT_DB_PATH` (default
`data/checkpoints.db`). Resume a paused CLI run with the same thread ID:

    uv run --env-file .env python -m issue_agent.cli resume issue-7 approve
    uv run --env-file .env python -m issue_agent.cli resume issue-7 reject

The thread ID is `issue-NUMBER` in this CLI demo. Reuse it when resuming; a new
thread ID starts a new graph run. The approval node has no side effects because
LangGraph reruns an interrupted node from its beginning on resume.

Before syncing after this milestone's dependency changes, regenerate the lock:

    uv lock
    uv sync

## Approval page

    uv run --env-file .env uvicorn issue_agent.approval:create_app --factory --port 8001

Open http://127.0.0.1:8001 and sign in with any name and `APPROVAL_SECRET`.
This process also drafts replies for queued webhooks. The token needs Issues
read and write. Nothing is posted unless you approve. Never tunnel port 8001.

## Memory

After an approved comment and labels are posted, the final reply is stored
locally with the issue. Up to two similar ones are shown to the model as
untrusted examples, never as evidence. An issue never retrieves its own answer.
Human edits are recorded. Delete `data/app.db` and `data/checkpoints.db` to
start clean (this also removes the index and run history).

## Security so far

- HMAC SHA-256 check on the raw body, compared in constant time.
- Repeated delivery IDs are ignored, including after a restart.
- Only one allowed repository; bot events ignored; 1 MB body limit.
