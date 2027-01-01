"""Terminals: per-device data of the client devices.

Each device (laptop, tablet) proves its identity with a random token the client
keeps in a browser cookie and sends as `X-Terminal-Token`. The token is bound to
a terminal row by an admin; until then the client stays locked (see
`/terminaldaten` in the client).
"""
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlmodel import select, update

from .. import config
from ..dependencies import get_current_terminal, require_admin
from ..models import Terminal
from ..schemas import TerminalCreate, TerminalPublic
from ..session import SessionDep
from ..utils.terminal import TERMINAL_TOKEN_HEADER, terminal_token_hash

router = APIRouter(
    prefix="/terminal",
    tags=["terminal"],
    responses={404: {"description": "Not found"}},
)


_EDITABLE = ("name", "dsfinvk_terminal_id", "brand", "modell", "seriennr")


def _public(row: Terminal) -> TerminalPublic:
    """A terminal plus the software values only the server knows."""
    return TerminalPublic(
        terminal_id=row.terminal_id,
        **{key: getattr(row, key) for key in _EDITABLE},
        sw_brand=config.env("DSFINVK_TERMINAL_SW_BRAND", "Weltladenkasse"),
        sw_version=config.env("DSFINVK_TERMINAL_SW_VERSION", ""),
        restricted=not row.dsfinvk_terminal_id,
    )


def _device_token(request: Request) -> str:
    """The calling device's token (`X-Terminal-Token`)."""
    token = request.headers.get(TERMINAL_TOKEN_HEADER)
    if not token:
        raise HTTPException(status_code=400, detail="X-Terminal-Token fehlt")
    return token


def _unbind(session: SessionDep, token_hash: str) -> None:
    """Free the token: one device belongs to exactly one terminal."""
    session.exec(
        update(Terminal).where(Terminal.token_hash == token_hash).values(token_hash=None)
    )
    session.commit()


def _get(session: SessionDep, terminal_id: int) -> Terminal:
    row = session.get(Terminal, terminal_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Terminal not found")
    return row


@router.get("/current", response_model=TerminalPublic)
def read_current_terminal(terminal: Terminal | None = Depends(get_current_terminal)):
    """The terminal of the calling device; 404 while the device is not approved."""
    if terminal is None:
        raise HTTPException(status_code=404, detail="Terminal nicht freigeschaltet")
    return _public(terminal)


@router.get("/", response_model=list[TerminalPublic])
def read_terminals(session: SessionDep, _admin=Depends(require_admin)):
    """All terminals of the shop."""
    return [_public(row) for row in session.exec(select(Terminal).order_by(Terminal.name)).all()]


@router.post("/", response_model=TerminalPublic, status_code=201)
def create_terminal(
    payload: TerminalCreate,
    session: SessionDep,
    request: Request,
    _admin=Depends(require_admin),
):
    """Create a terminal and bind the calling device to it."""
    token_hash = terminal_token_hash(_device_token(request))
    _unbind(session, token_hash)
    row = Terminal(**payload.model_dump(), token_hash=token_hash)
    session.add(row)
    session.commit()
    session.refresh(row)
    return _public(row)


@router.patch("/{terminal_id}", response_model=TerminalPublic)
def update_terminal(
    terminal_id: int,
    payload: TerminalCreate,
    session: SessionDep,
    _admin=Depends(require_admin),
):
    """Replace the data of a terminal. The device binding is untouched."""
    row = _get(session, terminal_id)
    for key, value in payload.model_dump().items():
        setattr(row, key, value)
    session.add(row)
    session.commit()
    session.refresh(row)
    return _public(row)


@router.post("/{terminal_id}/bind", response_model=TerminalPublic)
def bind_terminal(
    terminal_id: int,
    session: SessionDep,
    request: Request,
    _admin=Depends(require_admin),
):
    """Bind the calling device to an existing terminal.

    For a device whose browser storage was cleared or which replaces a broken
    device: it takes over the data instead of creating a duplicate.
    """
    row = _get(session, terminal_id)
    token_hash = terminal_token_hash(_device_token(request))
    _unbind(session, token_hash)
    row.token_hash = token_hash
    session.add(row)
    session.commit()
    session.refresh(row)
    return _public(row)


@router.post("/{terminal_id}/reset", response_model=TerminalPublic)
def reset_terminal(terminal_id: int, session: SessionDep, _admin=Depends(require_admin)):
    """Unbind the device from a terminal; the next login needs a reapproval."""
    row = _get(session, terminal_id)
    row.token_hash = None
    session.add(row)
    session.commit()
    session.refresh(row)
    return _public(row)


@router.delete("/{terminal_id}", status_code=204)
def delete_terminal(terminal_id: int, session: SessionDep, _admin=Depends(require_admin)):
    """Delete a terminal. Its device must be approved again."""
    session.delete(_get(session, terminal_id))
    session.commit()
