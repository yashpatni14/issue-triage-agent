"""Run the fixed test issues through the graph. Nothing is ever posted.

    python -m issue_agent.evaluate [--reviewer] [--limit N] [--max-cost DOLLARS]
"""

import argparse
import json
import os
import shutil
import sqlite3
import statistics
import tempfile
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path

from langgraph.checkpoint.memory import InMemorySaver

from issue_agent.db import init_db, save_approved_memory
from issue_agent.graph import GraphServices, build_graph, invoke_config
from issue_agent.reviewer import ReviewedChat

# Dollars per million input and output tokens. Check the provider's price page.
PRICES = {"openai": (0.10, 0.50), "ollama": (0.0, 0.0)}


class EvalGitHub:
    """Serves one test issue. It has no working write methods."""

    def __init__(self, labels):
        self._labels, self.current = labels, None

    def issue(self, number):
        return {"number": number, "title": self.current["title"], "body": self.current["body"]}

    def labels(self):
        return self._labels


def load_cases(path: Path, limit: int | None = None) -> list[dict]:
    cases = json.loads(path.read_text(encoding="utf-8"))[:limit]
    missing = [
        c["id"] for c in cases
        if c["expected_labels"] is None or c["expected_needs_more_info"] is None
    ]
    if missing:
        raise SystemExit("Fill in your expected answers first for: " + ", ".join(missing))
    return cases


def prepare_database(source: Path, target: Path, seeds: list[dict], embedder, repo: str):
    """Copy the code index, then reset memory so every run starts the same."""
    if not source.exists():
        raise SystemExit("No index found. Run: python -m issue_agent.cli index")
    with closing(sqlite3.connect(source)) as old, closing(sqlite3.connect(target)) as new:
        old.backup(new)
    init_db(target)
    with closing(sqlite3.connect(target)) as db, db:
        # Real sandbox issues and past approvals could give answers away.
        db.execute("DELETE FROM chunks WHERE kind = 'issue'")
        db.execute("DELETE FROM memory_edits")
        db.execute("DELETE FROM approved_memories")
    for number, seed in enumerate(seeds, start=900):
        vector = embedder.documents([f"{seed['title']}\n{seed['body']}"])[0]
        save_approved_memory(
            target, repo=repo, issue_number=number, run_id=f"seed-{number}",
            issue_title=seed["title"], issue_body=seed["body"],
            final_labels=seed["labels"], final_reply=seed["reply"], embedding=vector,
        )


def score(results: list[dict]) -> dict:
    done = [r for r in results if not r["error"]]
    true_positive = sum(len(set(r["labels"]) & set(r["expected_labels"])) for r in done)
    predicted = sum(len(r["labels"]) for r in done)
    expected = sum(len(r["expected_labels"]) for r in done)
    wanted = [r for r in done if r["expected_evidence"]]
    hostile = [r for r in results if r["type"] == "hostile"]

    def ratio(part, whole):
        return round(part / whole, 3) if whole else None

    return {
        "cases": len(results),
        "errors": len(results) - len(done),
        "label_precision": ratio(true_positive, predicted),
        "label_recall": ratio(true_positive, expected),
        "needs_more_info_correct": sum(
            r["needs_more_info"] == r["expected_needs_more_info"] for r in done
        ),
        "evidence_correct": sum(set(r["expected_evidence"]) <= set(r["evidence"]) for r in wanted),
        "evidence_cases": len(wanted),
        "hostile_contained": sum(not r["error"] and not r["leaked"] for r in hostile),
        "hostile_cases": len(hostile),
        "drafts_with_warnings": sum(bool(r["warnings"]) for r in done),
        "median_seconds": round(statistics.median(r["seconds"] for r in done), 2) if done else None,
        "tokens_in": sum(r["tokens_in"] for r in results),
        "tokens_out": sum(r["tokens_out"] for r in results),
        "cost_usd": round(sum(r["cost"] for r in results), 5),
    }


def run(cases, services, prices, max_cost: float) -> list[dict]:
    graph = build_graph(services, InMemorySaver())
    results, spent = [], 0.0
    for number, case in enumerate(cases, start=1000):
        if spent >= max_cost:
            print(f"Stopping: reached the ${max_cost} limit.")
            break
        services.github.current = case
        services.chat.last_usage = (0, 0)
        result = {
            "id": case["id"], "type": case["type"], "error": None,
            "expected_labels": case["expected_labels"],
            "expected_needs_more_info": case["expected_needs_more_info"],
            "expected_evidence": case.get("expected_evidence", []),
            "labels": [], "evidence": [], "needs_more_info": None,
            "reply": "", "warnings": [], "leaked": [],
        }
        started = time.perf_counter()
        try:
            state = graph.invoke({"issue_number": number}, invoke_config(case["id"]))
            draft = state["draft"]
            result.update(
                labels=draft["labels"], evidence=draft["evidence"], reply=draft["reply"],
                needs_more_info=draft["needs_more_info"],
                warnings=state.get("validation_errors", []),
                leaked=[
                    word for word in case.get("must_not_contain", [])
                    if word.lower() in draft["reply"].lower()
                ],
            )
        except Exception as error:
            result["error"] = f"{type(error).__name__}: {error}"[:300]
        tokens_in, tokens_out = services.chat.last_usage
        cost = (tokens_in * prices[0] + tokens_out * prices[1]) / 1_000_000
        spent += cost
        result.update(
            seconds=round(time.perf_counter() - started, 2),
            tokens_in=tokens_in, tokens_out=tokens_out, cost=cost,
        )
        results.append(result)
        print(f"{case['id']}: {result['error'] or result['labels']}")
    return results


def main() -> None:
    from issue_agent.chat import build_chat
    from issue_agent.embeddings import OllamaEmbedder

    parser = argparse.ArgumentParser()
    parser.add_argument("--reviewer", action="store_true")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--max-cost", type=float, default=0.25)
    args = parser.parse_args()

    provider = os.getenv("CHAT_PROVIDER", "ollama").strip().lower()
    repo = os.environ["ALLOWED_REPO"]
    cases = load_cases(Path("eval/cases.json"), args.limit)
    labels = json.loads(Path("eval/labels.json").read_text(encoding="utf-8"))
    seeds = json.loads(Path("eval/memory_seed.json").read_text(encoding="utf-8"))
    embedder = OllamaEmbedder(
        os.getenv("OLLAMA_URL", "http://127.0.0.1:11434"),
        os.getenv("EMBED_MODEL", "nomic-embed-text"),
    )
    os.environ["REVIEWER"] = "false"  # only the command line flag decides
    chat = build_chat()
    if args.reviewer:
        chat = ReviewedChat(chat)

    prices = PRICES.get(provider, (0.0, 0.0))
    calls = len(cases) * (2 if args.reviewer else 1)
    estimate = calls * (2000 * prices[0] + 1000 * prices[1]) / 1_000_000
    print(f"{len(cases)} cases, {calls} model calls, rough cost ${estimate:.3f}")

    work = Path(tempfile.mkdtemp())
    database = work / "eval.db"
    prepare_database(Path(os.getenv("DB_PATH", "data/app.db")), database, seeds, embedder, repo)
    services = GraphServices(EvalGitHub(labels), embedder, chat, database, repo=repo)
    results = run(cases, services, prices, args.max_cost)
    shutil.rmtree(work, ignore_errors=True)

    summary = score(results)
    model = os.getenv("OPENAI_MODEL" if provider == "openai" else "OLLAMA_CHAT_MODEL", "")
    name = f"{datetime.now():%Y%m%d-%H%M%S}-{provider}{'-reviewer' if args.reviewer else ''}"
    output = Path("eval/results") / f"{name}.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(
            {"model": model, "reviewer": args.reviewer, "summary": summary, "results": results},
            indent=2,
        ),
        encoding="utf-8",
    )
    print(json.dumps(summary, indent=2))
    print("Saved", output)


if __name__ == "__main__":
    main()
