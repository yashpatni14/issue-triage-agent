"""The only app exposed to the internet. It verifies, stores and replies."""

import json

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from issue_agent.config import Settings, load_settings
from issue_agent.db import init_db, save_delivery
from issue_agent.security import verify_signature

MAX_BODY_BYTES = 1_000_000


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    init_db(settings.db_path)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.post("/webhook")
    async def webhook(request: Request):
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > MAX_BODY_BYTES:
                raise HTTPException(413, "Payload too large")
        raw = bytes(body)

        # Verify the exact bytes received, before parsing anything.
        if not verify_signature(
            settings.webhook_secret, raw, request.headers.get("x-hub-signature-256")
        ):
            raise HTTPException(401, "Invalid signature")

        event = request.headers.get("x-github-event")
        delivery_id = request.headers.get("x-github-delivery")
        if not event or not delivery_id:
            raise HTTPException(400, "Missing GitHub headers")
        if event == "ping":
            return {"status": "pong"}

        try:
            payload = json.loads(raw)
            if event != "issues" or payload["action"] != "opened":
                return {"status": "ignored", "reason": "event not handled"}
            repo = payload["repository"]["full_name"]
            if repo.lower() != settings.allowed_repo.lower():
                return {"status": "ignored", "reason": "repository not allowed"}
            if settings.bot_login and payload["sender"]["login"] == settings.bot_login:
                return {"status": "ignored", "reason": "own event"}
            issue = payload["issue"]
            number = int(issue["number"])
            title = str(issue["title"])
            text = str(issue["body"] or "")
        except (ValueError, KeyError, TypeError, AttributeError):
            raise HTTPException(400, "Malformed payload")

        # Store before replying: if the app crashes now, the job is not lost.
        if not save_delivery(settings.db_path, delivery_id, repo, number, title, text):
            return {"status": "duplicate"}
        return JSONResponse({"status": "queued"}, status_code=202)

    return app
