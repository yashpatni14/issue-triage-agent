"""Local approval page and background worker.

Bind this to 127.0.0.1 only. Never point the public tunnel at it.
"""

import hashlib
import hmac
import logging
import os
import secrets
import sqlite3
import threading
from contextlib import asynccontextmanager
from html import escape
from pathlib import Path
from urllib.parse import parse_qs

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command
from starlette.middleware.trustedhost import TrustedHostMiddleware

from issue_agent.db import init_db, pending_deliveries, set_status
from issue_agent.graph import GraphServices, build_graph, invoke_config

log = logging.getLogger("uvicorn.error")

STYLE = """body{font-family:system-ui;max-width:760px;margin:24px auto;padding:0 16px}
textarea{width:100%;height:220px}pre{white-space:pre-wrap;background:#8882;padding:8px}
button{padding:8px 16px;margin-right:8px}"""


def _page(title: str, body: str) -> HTMLResponse:
    return HTMLResponse(
        f"<!doctype html><meta charset=utf-8><title>{escape(title)}</title>"
        f"<style>{STYLE}</style><h1>{escape(title)}</h1>{body}"
    )


class Runs:
    """All graph access goes through one lock, so a double click cannot post twice."""

    def __init__(self, services: GraphServices, checkpointer):
        self.services = services
        self.checkpointer = checkpointer
        self.graph = build_graph(services, checkpointer)
        self.lock = threading.RLock()

    def state(self, thread_id: str):
        with self.lock:
            return self.graph.get_state(invoke_config(thread_id))

    def thread_ids(self) -> list[str]:
        with self.lock:
            found = {
                item.config["configurable"]["thread_id"]
                for item in self.checkpointer.list(None)
            }
        return sorted(found)

    def process_pending(self) -> None:
        db_path = self.services.db_path
        for delivery_id, number in pending_deliveries(db_path):
            thread_id = f"issue-{number}"
            with self.lock:
                # An issue is opened once. Never overwrite a run that exists.
                if self.state(thread_id).values:
                    set_status(db_path, delivery_id, "skipped")
                    continue
                try:
                    self.graph.invoke({"issue_number": number}, invoke_config(thread_id))
                    set_status(db_path, delivery_id, "drafted")
                except Exception as error:
                    log.error("Drafting issue %s failed: %s", number, error)
                    set_status(db_path, delivery_id, "failed")

    def decide(self, thread_id: str, decision: dict) -> None:
        with self.lock:
            if self.state(thread_id).next != ("wait_for_approval",):
                raise HTTPException(409, "This run is not waiting for a decision.")
            self.graph.invoke(Command(resume=decision), invoke_config(thread_id))

    def retry_post(self, thread_id: str) -> None:
        with self.lock:
            if self.state(thread_id).next != ("post",):
                raise HTTPException(409, "There is nothing to retry.")
            self.graph.invoke(None, invoke_config(thread_id))


def _default_runs() -> Runs:
    from issue_agent.chat import build_chat
    from issue_agent.embeddings import OllamaEmbedder
    from issue_agent.github_client import GitHubClient

    path = Path(os.getenv("CHECKPOINT_DB_PATH", "data/checkpoints.db"))
    path.parent.mkdir(parents=True, exist_ok=True)
    checkpointer = SqliteSaver(sqlite3.connect(path, check_same_thread=False))
    checkpointer.setup()
    services = GraphServices(
        github=GitHubClient(os.environ["GITHUB_TOKEN"], os.environ["ALLOWED_REPO"]),
        embedder=OllamaEmbedder(
            os.getenv("OLLAMA_URL", "http://127.0.0.1:11434"),
            os.getenv("EMBED_MODEL", "nomic-embed-text"),
        ),
        chat=build_chat(),
        db_path=Path(os.getenv("DB_PATH", "data/app.db")),
        repo=os.environ["ALLOWED_REPO"],
    )
    return Runs(services, checkpointer)


def create_app(runs: Runs | None = None, secret: str | None = None, worker: bool = True) -> FastAPI:
    secret = secret or os.getenv("APPROVAL_SECRET", "")
    if len(secret) < 16:
        raise RuntimeError("APPROVAL_SECRET must be at least 16 characters.")
    runs = runs or _default_runs()
    init_db(runs.services.db_path)
    csrf_key = secrets.token_bytes(32)
    stop = threading.Event()

    def csrf(thread_id: str) -> str:
        return hmac.new(csrf_key, thread_id.encode(), hashlib.sha256).hexdigest()

    def work():
        while not stop.is_set():
            try:
                runs.process_pending()
            except Exception as error:
                log.error("Worker error: %s", error)
            stop.wait(3)

    @asynccontextmanager
    async def lifespan(_app):
        if worker:
            threading.Thread(target=work, daemon=True).start()
        yield
        stop.set()

    basic = HTTPBasic()

    def signed_in(credentials: HTTPBasicCredentials = Depends(basic)):
        if not hmac.compare_digest(credentials.password.encode(), secret.encode()):
            raise HTTPException(401, "Wrong secret", {"WWW-Authenticate": "Basic"})

    app = FastAPI(
        docs_url=None, redoc_url=None, openapi_url=None,
        lifespan=lifespan, dependencies=[Depends(signed_in)],
    )
    # Stops another website reaching this page through a DNS trick.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @app.middleware("http")
    async def headers(request, call_next):
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; style-src 'unsafe-inline'; "
            "form-action 'self'; frame-ancestors 'none'"
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/")
    def home():
        rows = []
        for thread_id in runs.thread_ids():
            snapshot = runs.state(thread_id)
            if snapshot.next == ("wait_for_approval",):
                status = "waiting for you"
            elif snapshot.next == ("post",):
                status = "posting failed"
            elif snapshot.next:
                status = "drafting failed"
            elif snapshot.values.get("posted"):
                status = "posted"
            else:
                status = "rejected or closed"
            title = snapshot.values.get("issue", {}).get("title", "")
            rows.append(
                f"<li><a href='/run/{escape(thread_id)}'>{escape(thread_id)}</a> "
                f"{escape(title)} <b>{status}</b></li>"
            )
        return _page("Triage runs", "<ul>" + ("".join(rows) or "<li>Nothing yet</li>") + "</ul>")

    @app.get("/run/{thread_id}")
    def show(thread_id: str):
        snapshot = runs.state(thread_id)
        values = snapshot.values
        if not values.get("draft"):
            raise HTTPException(404, "No draft for this run.")
        issue, draft = values["issue"], values["draft"]
        body = (
            f"<p><a href='/'>All runs</a></p><h2>#{issue['number']} {escape(issue['title'])}</h2>"
            f"<pre>{escape(issue['body'])}</pre>"
        )
        for error in values.get("validation_errors", []):
            body += f"<p><b>Warning:</b> {escape(error)}</p>"
        body += "<h2>Evidence</h2>"
        read = values.get("read_evidence", {})
        for ref in draft["evidence"]:
            body += (
                f"<details><summary>{escape(ref)}</summary>"
                f"<pre>{escape(read.get(ref, ''))}</pre></details>"
            )
        token = f"<input type=hidden name=csrf value='{csrf(thread_id)}'>"
        action = f"<form method=post action='/run/{escape(thread_id)}'>{token}"
        if snapshot.next == ("wait_for_approval",):
            boxes = "".join(
                f"<label><input type=checkbox name=labels value='{escape(name)}'"
                f"{' checked' if name in draft['labels'] else ''}> {escape(name)}</label> "
                for name in values["allowed_labels"]
            )
            body += (
                f"{action}<h2>Labels</h2>{boxes}<h2>Reply</h2>"
                f"<textarea name=reply maxlength=7900>{escape(draft['reply'])}</textarea>"
                "<p>Approve posts exactly what is in the boxes above.</p>"
                "<button name=action value=approve>Approve and post</button>"
                "<button name=action value=reject>Reject</button></form>"
            )
        elif snapshot.next == ("post",):
            body += f"{action}<button name=action value=retry>Retry posting</button></form>"
        else:
            result = "Posted to GitHub." if values.get("posted") else "Nothing was posted."
            body += f"<pre>{escape(draft['reply'])}</pre><p><b>{result}</b></p>"
        return _page("Review draft", body)

    async def form_data(request: Request) -> dict:
        return parse_qs((await request.body()).decode(), keep_blank_values=True)

    @app.post("/run/{thread_id}")
    def submit(thread_id: str, form: dict = Depends(form_data)):
        if not hmac.compare_digest(form.get("csrf", [""])[0].encode(), csrf(thread_id).encode()):
            raise HTTPException(403, "Bad or expired form. Reload the page.")
        action = form.get("action", [""])[0]
        try:
            if action == "retry":
                runs.retry_post(thread_id)
            elif action == "reject":
                runs.decide(thread_id, {"action": "reject"})
            elif action == "approve":
                draft = runs.state(thread_id).values.get("draft", {})
                reply = form.get("reply", [""])[0].replace("\r\n", "\n").strip()
                labels = form.get("labels", [])
                if not reply:
                    raise HTTPException(400, "The reply cannot be empty.")
                changed = reply != draft.get("reply") or set(labels) != set(draft.get("labels", []))
                decision = {"action": "approve"}
                if changed:
                    decision = {"action": "edit", "reply": reply, "labels": labels}
                runs.decide(thread_id, decision)
            else:
                raise HTTPException(400, "Unknown action")
        except HTTPException:
            raise
        except Exception as error:
            log.error("Run %s failed: %s", thread_id, error)
            raise HTTPException(502, "GitHub call failed. Open the run again to retry.")
        return RedirectResponse(f"/run/{thread_id}", status_code=303)

    return app
