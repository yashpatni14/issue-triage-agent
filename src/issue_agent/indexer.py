"""Download the allowed parts of a repository and index them."""

from pathlib import Path

from issue_agent.files import is_allowed
from issue_agent.index import rebuild

MAX_FILES = 200


def index_repository(github, embedder, db_path: Path) -> tuple[int, int, int]:
    entries = [entry for entry in github.tree() if is_allowed(entry)]
    if len(entries) > MAX_FILES:
        raise RuntimeError(f"More than {MAX_FILES} files; this tool is for small repositories.")

    files = {}
    for entry in entries:
        data = github.blob(entry["sha"])
        if b"\x00" not in data:  # skip binary files
            files[entry["path"]] = data.decode("utf-8", errors="replace")

    issues = github.issues()
    chunks = rebuild(db_path, files, issues, embedder)
    return len(files), len(issues), chunks
