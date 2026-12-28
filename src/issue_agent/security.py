"""Proof that a request really came from GitHub."""

import hashlib
import hmac


def sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def verify_signature(secret: str, body: bytes, header: str | None) -> bool:
    if not header:
        return False
    # compare_digest takes the same time wherever the strings differ, so an
    # attacker cannot guess the signature one character at a time.
    return hmac.compare_digest(sign(secret, body).encode(), header.encode())
