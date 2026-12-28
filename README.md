# issue-triage-agent

Drafts labels and a reply for new GitHub issues. Nothing is posted without approval.

Status: Milestone 1 (webhook receiver). No agent yet.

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

## Security so far

- HMAC SHA-256 check on the raw body, compared in constant time.
- Repeated delivery IDs are ignored, including after a restart.
- Only one allowed repository; bot events ignored; 1 MB body limit.
