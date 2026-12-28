"""Settings come from environment variables so no secret lives in code."""

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    webhook_secret: str
    allowed_repo: str
    bot_login: str
    db_path: Path


def load_settings() -> Settings:
    secret = os.getenv("GITHUB_WEBHOOK_SECRET", "")
    repo = os.getenv("ALLOWED_REPO", "")
    # Fail at startup rather than run an endpoint that cannot verify requests.
    if len(secret) < 32:
        raise RuntimeError("GITHUB_WEBHOOK_SECRET must be at least 32 characters.")
    if repo.count("/") != 1:
        raise RuntimeError("ALLOWED_REPO must look like owner/name.")
    return Settings(
        webhook_secret=secret,
        allowed_repo=repo,
        bot_login=os.getenv("BOT_LOGIN", ""),
        db_path=Path(os.getenv("DB_PATH", "data/app.db")),
    )
