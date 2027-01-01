"""Authorization dependencies."""
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlmodel import select

from .models import (
    Anmeldung,
    Terminal,
    User,
)
from .session import SessionDep
from .utils.auth import decode_token
from .utils.terminal import TERMINAL_TOKEN_HEADER, terminal_token_hash

bearer_scheme = HTTPBearer(auto_error=False)

CredentialsDep = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)]


def get_current_user(session: SessionDep, credentials: CredentialsDep = None) -> User | None:
    if credentials is None:
        return None
    payload = decode_token(credentials.credentials)
    if not payload:
        return None
    user_id = payload.get("user_id")
    if user_id is None:
        return None
    user = session.get(User, user_id)
    if not user or not user.active:
        return None
    anmeldung_id = payload.get("anmeldung_id")
    if anmeldung_id is not None:
        anmeldung = session.get(Anmeldung, anmeldung_id)
        if not anmeldung or anmeldung.user_id != user.user_id or anmeldung.logout_time is not None:
            return None
    return user


def require_user(session: SessionDep, credentials: CredentialsDep = None) -> User:
    user = get_current_user(session, credentials)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


def require_admin(session: SessionDep, credentials: CredentialsDep = None) -> User:
    user = require_user(session, credentials)
    if user.role != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin role required")
    return user


def get_current_terminal(session: SessionDep, request: Request) -> Terminal | None:
    """The terminal this request comes from, or None for an unknown device.

    Identity is the device token the client keeps in its browser cookie. Routes
    that do not need it simply do not depend on this, so no extra query runs.
    """
    token = request.headers.get(TERMINAL_TOKEN_HEADER)
    if not token:
        return None
    return session.exec(
        select(Terminal).where(Terminal.token_hash == terminal_token_hash(token))
    ).first()


def require_full_access(terminal: Terminal | None = Depends(get_current_terminal)) -> None:
    """Reject TSE work from a device approved without terminal data.

    The restriction is derived from `dsfinvk_terminal_id`: a terminal created
    without it may only use the TSE-free routes (stock, orders, master data).
    Requests without a device token stay unrestricted, so scripts keep working.
    """
    if terminal is not None and not terminal.dsfinvk_terminal_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Dieses Gerät ist auf eingeschränkten Zugriff beschränkt (keine Terminaldaten).",
        )
