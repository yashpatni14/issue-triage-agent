"""Commands to try the read tools by hand.

python -m issue_agent.cli index | search TEXT | similar NUMBER | read PATH | labels
"""

import os
import sys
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
        token, repo = os.getenv("GITHUB_TOKEN"), os.getenv("ALLOWED_REPO")
        if not token or not repo:
            raise SystemExit("Set GITHUB_TOKEN and ALLOWED_REPO in .env")
        return GitHubClient(token, repo)

    if command == "index":
        files, issues, chunks = index_repository(github(), embedder, db_path)
        print(f"Indexed {files} files and {issues} issues as {chunks} chunks.")
    elif command == "search" and args:
        for hit in search(db_path, "code", " ".join(args), embedder):
            print(f"--- {hit['ref']} (score {hit['score']})\n{hit['text'][:400]}")
    elif command == "similar" and args:
        issue = github().issue(int(args[0]))
        query = f"{issue['title']}\n{issue['body']}"
        hits = search(db_path, "issue", query, embedder, exclude=str(issue["number"]))
        for hit in hits:
            print(f"#{hit['ref']} (score {hit['score']}) {hit['text'].splitlines()[0]}")
        if not hits:
            print("No other issues indexed.")
    elif command == "read" and args:
        content = read_file(db_path, args[0])
        print(content if content is not None else "Not available.")
    elif command == "labels":
        print("\n".join(github().labels()))
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
