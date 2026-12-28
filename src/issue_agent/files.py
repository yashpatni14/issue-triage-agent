"""Which repository files the agent is allowed to see."""

from fnmatch import fnmatch
from pathlib import PurePosixPath

MAX_FILE_BYTES = 50_000
TEXT_SUFFIXES = {
    ".py", ".js", ".ts", ".tsx", ".jsx", ".java", ".go", ".rs", ".c", ".cpp", ".h",
    ".md", ".txt", ".rst", ".toml", ".yaml", ".yml", ".json", ".html", ".css", ".sql", ".sh",
}
SECRET_PATTERNS = (
    ".env*", "*.env", "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa*", "id_ed25519*",
    "*secret*", "*credential*", "*password*", ".npmrc", ".pypirc",
)


def is_secret(path: str) -> bool:
    return any(
        fnmatch(part.lower(), pattern)
        for part in PurePosixPath(path).parts
        for pattern in SECRET_PATTERNS
    )


def is_allowed(entry: dict) -> bool:
    """Judge a Git tree entry before its content is ever downloaded."""
    path = entry["path"]
    return (
        entry["type"] == "blob"
        and entry["mode"] != "120000"  # symbolic link
        and entry.get("size", 0) <= MAX_FILE_BYTES
        and PurePosixPath(path).suffix.lower() in TEXT_SUFFIXES
        and not is_secret(path)
    )
