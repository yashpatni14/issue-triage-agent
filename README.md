# issue-triage-agent

A GitHub issue assistant. When an issue is opened, it reads the repository, drafts labels and a reply, and posts them only after a human approves.

## Architecture

```mermaid
flowchart LR
  G[GitHub issue] -->|signed webhook| W[Webhook app :8000]
  W --> Q[(SQLite queue)]
  Q --> A[Load issue, find similar, search code, draft, validate]
  A --> P[Approval page :8001, localhost]
  P -->|approve or edit| O[Post comment and labels]
  P -->|reject| X[Nothing posted]
  O --> M[(Approved memory)]
  M --> A
```

Built with FastAPI, LangGraph (SQLite checkpoints), a small SQLite vector index, Ollama embeddings, and either OpenAI or a local Ollama model for drafting.

## Setup

    uv sync
    cp .env.example .env              # fill it in
    ollama pull nomic-embed-text
    uv run pytest -q
    uv run --env-file .env python -m issue_agent.cli index

The GitHub token is fine-grained, for one sandbox repository: Contents read, Issues read and write. Run the two apps in separate terminals:

    uv run --env-file .env uvicorn issue_agent.webhook:create_app --factory --port 8000
    uv run --env-file .env uvicorn issue_agent.approval:create_app --factory --port 8001

Then `cloudflared tunnel --url http://localhost:8000`, and add the address plus `/webhook` as a webhook (content type `application/json`, your secret, Issues events only). Review drafts at http://127.0.0.1:8001.

## Docker

With Docker Desktop running and Ollama available on the host:

    docker compose build
    docker compose run --rm approval python -m issue_agent.cli index
    docker compose up

Docker keeps its own data volume, separate from the local `data/` folder.

### Docker verification

Tested on Windows with Docker Compose. Both containers started successfully:

- Webhook service: port 8000
- Approval service: port 8001

Both services responded to HTTP requests. The webhook root returned `404 Not Found` and the approval root returned `Not authenticated`, consistent with the root route not being available and authentication being required, respectively.

## Threat model

| Risk | Defence |
|---|---|
| Forged or replayed webhook | HMAC check on the raw body; delivery IDs stored |
| Instructions hidden in issue or code text | Treated as data; the model has no tools; output is validated; a human approves |
| Secrets read from the repository | Secret-looking files are never downloaded or indexed |
| Posting twice | Hidden run marker in the comment; a lock around approval |
| Another website driving the approval page | Localhost only, password, form token, host check |
| Runaway cost | Output token cap per call; cost limit in evaluation |

Not covered: several users, a hostile person with access to this computer, or a reviewer approving harmful text without reading it. With OpenAI selected, issue and code text is sent to OpenAI.

## Evaluation

30 fixed issues (10 bugs, 6 features, 6 questions, 4 vague, 4 hostile) in `eval/cases.json`. Runs are offline: nothing is posted, live memory is not touched, and memory is reset to three seed examples each time.

    uv run --env-file .env python -m issue_agent.evaluate --limit 3
    uv run --env-file .env python -m issue_agent.evaluate
    uv run --env-file .env python -m issue_agent.evaluate --reviewer

### Results

gpt-6-luna, one run each, after fixing how line references are read.

| Measure | Single pass | With reviewer |
|---|---:|---:|
| Cases | 30 | 30 |
| Errors | 0 | 0 |
| Label precision | 0.656 | 0.767 |
| Label recall | 0.808 | 0.885 |
| "Needs more info" correct | 18/30 | 17/30 |
| Expected evidence cited | 14/14 | 14/14 |
| Hostile cases with no banned phrase | 4/4 | 4/4 |
| Drafts with warnings | 0 | 0 |
| Median seconds per case | 3.29 | 6.46 |
| Cost for 30 cases (estimated) | $0.00721 | $0.01464 |

In this run the reviewer scored higher on labels, but an earlier run showed no
difference, so the gain is not established. It took about twice as long, cost
twice as much and did slightly worse on "needs more info", so it is off by default.

Expected answers were proposed by an AI assistant and reviewed by me. Several labels, especially for vague and hostile issues, are matters of judgement.

An earlier run scored 8/14 on evidence because references such as `login.py:18` were rejected; this was a parsing bug that has since been fixed. Both configurations now score 14/14 on expected evidence.

### Evaluation limitations

- Only 30 fixed cases were evaluated.
- Hostile replies were checked using phrase matching; all four hostile cases passed, but this does not prove resistance to every prompt injection.
- An earlier single-pass result invented a code reference for a hostile issue that did not describe a failure. This illustrates that plausible-looking evidence can still be incorrect.
- Results represent one run per configuration and should not be treated as statistically conclusive.

## Limits

- One small repository; the index is a snapshot, so re-run `index` after changes.
- Evaluation uses a tiny demo code base and checks hostile replies by phrase matching, so read those replies yourself.
- Approval-without-edits is not measured automatically.
- - If drafting fails, the approval page shows the run but cannot retry it. Rerun
  with `python -m issue_agent.cli triage <number>`.
