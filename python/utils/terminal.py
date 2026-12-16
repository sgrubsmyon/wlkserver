"""Terminal device tokens.

The client's browser holds a random token in a cookie and sends it as
`X-Terminal-Token`; the `terminal` table stores only its SHA-256 hash, so a
database dump does not hand out device identities.
"""
import hashlib
import secrets

TERMINAL_TOKEN_HEADER = "x-terminal-token"


def new_terminal_token() -> str:
    return secrets.token_urlsafe(32)


def terminal_token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
