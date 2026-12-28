"""Commands to try read tools and the draft-only triage graph by hand.

Commands:
    python -m issue_agent.cli index
    python -m issue_agent.cli search TEXT
    python -m issue_agent.cli similar NUMBER
    python -m issue_agent.cli read PATH
    python -m issue_agent.cli labels
    python -m issue_agent.cli triage NUMBER
    python -m issue_agent.cli resume THREAD_ID approve|reject
"""

import json
import os
import sys
import sqlite3
from contextlib import closing
from pathlib import Path

from issue_agent.embeddings import OllamaEmbedder
from issue_agent.github_client import GitHubClient
from issue_agent.index import read_file, search
from issue_agent.indexer import index_repository


def main() -> None:
    command, *args = sys.argv[1:] or ["help"]

    db_path = Path(os.getenv("DB_PATH", "data/app.db"))

    embedder = OllamaEmbedder(
        os.getenv("OLLAMA_URL", "http://127.0.0.1:11434"),
        os.getenv("EMBED_MODEL", "nomic-embed-text"),
    )

    def github() -> GitHubClient:
        token = os.getenv("GITHUB_TOKEN")
        repo = os.getenv("ALLOWED_REPO")

        if not token or not repo:
            raise SystemExit(
                "Set GITHUB_TOKEN and ALLOWED_REPO in your .env file."
            )

        return GitHubClient(token, repo)

    # --------------------------------------------------
    # INDEX REPOSITORY
    # --------------------------------------------------
    if command == "index":
        files, issues, chunks = index_repository(
            github(),
            embedder,
            db_path,
        )

        print(
            f"Indexed {files} files and "
            f"{issues} issues as {chunks} chunks."
        )

    # --------------------------------------------------
    # SEARCH CODE
    # --------------------------------------------------
    elif command == "search" and args:
        hits = search(
            db_path,
            "code",
            " ".join(args),
            embedder,
        )

        for hit in hits:
            print(
                f"--- {hit['ref']} "
                f"(score {hit['score']})\n"
                f"{hit['text'][:400]}"
            )

        if not hits:
            print("No matching code found.")

    # --------------------------------------------------
    # FIND SIMILAR ISSUES
    # --------------------------------------------------
    elif command == "similar" and args:
        try:
            issue_number = int(args[0])
        except ValueError:
            raise SystemExit("Issue number must be an integer.")

        issue = github().issue(issue_number)

        query = f"{issue['title']}\n{issue['body']}"

        hits = search(
            db_path,
            "issue",
            query,
            embedder,
            exclude=str(issue["number"]),
        )

        for hit in hits:
            print(
                f"#{hit['ref']} "
                f"(score {hit['score']}) "
                f"{hit['text'].splitlines()[0]}"
            )

        if not hits:
            print("No other issues indexed.")

    # --------------------------------------------------
    # READ INDEXED FILE
    # --------------------------------------------------
    elif command == "read" and args:
        content = read_file(db_path, args[0])

        print(
            content if content is not None
            else "Not available."
        )

    # --------------------------------------------------
    # LIST GITHUB LABELS
    # --------------------------------------------------
    elif command == "labels":
        print("\n".join(github().labels()))

    # --------------------------------------------------
    # TRIAGE AND HUMAN APPROVAL
    # --------------------------------------------------
    elif command in {"triage", "resume"}:

        if command == "triage" and len(args) != 1:
            raise SystemExit(
                "Usage: python -m issue_agent.cli triage ISSUE_NUMBER"
            )

        if command == "resume" and len(args) != 2:
            raise SystemExit(
                "Usage: python -m issue_agent.cli "
                "resume THREAD_ID approve|reject"
            )

        # Import LangGraph only when needed.
        from langgraph.checkpoint.sqlite import SqliteSaver
        from langgraph.types import Command

        from issue_agent.graph import (
            GraphServices,
            build_graph,
            invoke_config,
        )

        from issue_agent.ollama_chat import OllamaChat

        # --------------------------------------------------
        # CHECK CHAT MODEL CONFIGURATION
        # --------------------------------------------------
        chat_model = os.getenv(
            "OLLAMA_CHAT_MODEL",
            "",
        ).strip()

        if not chat_model:
            raise SystemExit(
                "Set OLLAMA_CHAT_MODEL in your .env file "
                "and install it using ollama pull <model>."
            )

        # --------------------------------------------------
        # CHECKPOINT DATABASE
        # --------------------------------------------------
        checkpoint_path = Path(
            os.getenv(
                "CHECKPOINT_DB_PATH",
                "data/checkpoints.db",
            )
        )

        checkpoint_path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        # --------------------------------------------------
        # INITIALIZE GRAPH SERVICES
        # --------------------------------------------------
        services = GraphServices(
            github=github(),
            embedder=embedder,
            chat=OllamaChat(
                os.getenv(
                    "OLLAMA_URL",
                    "http://127.0.0.1:11434",
                ),
                chat_model,
            ),
            db_path=db_path,
        )

        # --------------------------------------------------
        # OPEN CHECKPOINT DATABASE
        # --------------------------------------------------
        with closing(
            sqlite3.connect(
                checkpoint_path,
                check_same_thread=False,
            )
        ) as conn:

            checkpointer = SqliteSaver(conn)
            checkpointer.setup()

            graph = build_graph(
                services,
                checkpointer,
            )

            # ==============================================
            # START NEW TRIAGE
            # ==============================================
            if command == "triage":

                try:
                    issue_number = int(args[0])
                except ValueError:
                    raise SystemExit(
                        "Issue number must be an integer."
                    )

                thread_id = f"issue-{issue_number}"

                config = invoke_config(thread_id)

                print(
                    f"\nStarting triage for issue "
                    f"#{issue_number}"
                )

                print(
                    f"Thread ID: {thread_id}\n"
                )

                result = graph.invoke(
                    {
                        "issue_number": issue_number,
                    },
                    config,
                )

            # ==============================================
            # RESUME EXISTING TRIAGE
            # ==============================================
            else:

                thread_id, action = args

                if action not in {
                    "approve",
                    "reject",
                }:
                    raise SystemExit(
                        "Action must be approve or reject."
                    )

                config = invoke_config(thread_id)

                # Verify the checkpoint exists.
                checkpoint = checkpointer.get_tuple(
                    config
                )

                if checkpoint is None:
                    raise SystemExit(
                        f"No saved checkpoint found "
                        f"for thread '{thread_id}'. "
                        "Run triage first."
                    )

                if not graph.get_state(config).next:
                    raise SystemExit(
                        f"Thread '{thread_id}' is already finished."
                    )

                print(
                    f"\nResuming thread: {thread_id}"
                )

                print(
                    f"Decision: {action}\n"
                )

                result = graph.invoke(
                    Command(
                        resume={
                            "action": action,
                        }
                    ),
                    config,
                )

            # ==============================================
            # DISPLAY RESULT
            # ==============================================
            if "__interrupt__" in result:

                print(
                    "\nHuman approval required:\n"
                )

                print(
                    json.dumps(
                        result["__interrupt__"][0].value,
                        indent=2,
                        ensure_ascii=False,
                    )
                )

                print(
                    "\nTo approve:"
                )

                print(
                    f"python -m issue_agent.cli "
                    f"resume {thread_id} approve"
                )

                print(
                    "\nTo reject:"
                )

                print(
                    f"python -m issue_agent.cli "
                    f"resume {thread_id} reject"
                )

            else:

                output = {
                    "approval": result.get("approval"),
                    "draft": result.get("draft"),
                    "evidence": result.get(
                        "evidence",
                        [],
                    ),
                }

                print(
                    "\nTriage completed:\n"
                )

                print(
                    json.dumps(
                        output,
                        indent=2,
                        ensure_ascii=False,
                    )
                )

    # --------------------------------------------------
    # HELP
    # --------------------------------------------------
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
