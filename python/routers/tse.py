"""TSE (German fiscal device) integration.

Covers the transaction log used for receipt signing, device commissioning and
PIN/PUK unblocking, status checks and the DSFinV-K export endpoints. Commissioning
and repair are admin-only and validate PIN/PUK bytes before the device is opened.
"""
import io
import tarfile
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.responses import Response
from pydantic import BaseModel
from sqlmodel import select

from ..models import (
    TSETransaction,
    Terminal,
    User,
    Verkauf,
)
from ..schemas import (
    TSETransactionPublic,
    TSETransactionCreate,
)
from ..session import SessionDep
from ..business.tse_signing import (
    abort_transaction as abort_started_transaction,
    start_transaction as start_basket_transaction,
)
from ..utils.tse_client import PIN_LENGTH, PUK_LENGTH, tse_client
from ..config import tse_time_admin_pin
from ..dependencies import (
    bearer_scheme,
    get_current_terminal,
    require_admin,
    require_full_access,
    require_user,
)
from ..utils.pagination import paginate

router = APIRouter(
    prefix="/tse",
    tags=["tse"],
    responses={404: {"description": "Not found"}},
    dependencies=[Depends(require_full_access)],
)


class TSEExportPartialRequest(BaseModel):
    criterion: str = "sig_counter"  # tx_number | date | sig_counter
    start_tx_number: int | None = None
    end_tx_number: int | None = None
    start_date: str | None = None
    end_date: str | None = None
    last_excluded_signature_counter: int | None = None
    max_records: int | None = None


class TSEInitializeRequest(BaseModel):
    """The four values the admin enters once for a brand-new TSE (`TSEInitDialog`)."""

    admin_pin: str
    admin_puk: str
    time_admin_pin: str
    time_admin_puk: str
    # Only for a partly commissioned TSE: confirms that the PUKs in this body
    # are the ones already stored, so a PIN may be unblocked with them (gap G6).
    confirm_stored_puks: bool = False


class TSEUnblockRequest(BaseModel):
    """Repair a blocked PIN with its PUK (recovery matrix)."""

    user: Literal["Admin", "TimeAdmin"]
    puk: str
    new_pin: str


class TSEExportDeleteRequest(BaseModel):
    last_excluded_signature_counter: int | None = None
    max_records: int | None = None


def _make_tar_bytes(name: str) -> bytes:
    """Placeholder tar archive used when the device returns no export data."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        data = b"TSE export placeholder"
        ti = tarfile.TarInfo(name="export.txt")
        ti.size = len(data)
        tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


@router.get("/transaction/verkauf/{beleg_nr}")
def read_tse_transactions_for_verkauf(beleg_nr: int, session: SessionDep) -> list[TSETransactionPublic]:
    """All TSE transactions signed for one receipt."""
    rows = session.exec(
        select(TSETransaction).where(TSETransaction.beleg_nr == beleg_nr)
    ).all()
    return [TSETransactionPublic.model_validate(r) for r in rows]


@router.get("/transaction")
def read_tse_transactions(
    session: SessionDep,
    beleg_nr: Optional[int] = None,
    offset: int = 0,
    limit: Annotated[int, Query(le=100)] = 100,
) -> list[TSETransactionPublic]:
    """List TSE transactions with pagination, optionally for one receipt."""
    selection = select(TSETransaction)
    if beleg_nr is not None:
        selection = selection.where(TSETransaction.beleg_nr == beleg_nr)
    rows = paginate(session, selection, offset, limit, TSETransaction.transaction_id)
    return [TSETransactionPublic.model_validate(r) for r in rows]


@router.get("/transaction/{transaction_id}")
def read_single_tse_transaction(transaction_id: int, session: SessionDep) -> TSETransactionPublic:
    """Read one TSE transaction by id; 404 when it does not exist."""
    t = session.get(TSETransaction, transaction_id)
    if not t:
        raise HTTPException(status_code=404, detail="TSETransaction not found")
    return TSETransactionPublic.model_validate(t)


@router.post("/transaction", response_model=TSETransactionPublic)
def create_tse_transaction(
    payload: TSETransactionCreate,
    session: SessionDep,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    _user=Depends(require_user),
    terminal: Terminal | None = Depends(get_current_terminal),
):
    """Sign a transaction on the TSE and store it.

    Values missing from the payload are taken from the signing client (numbers,
    timestamps, signature counter, signature and error). A referenced
    `beleg_nr` must exist, otherwise the request fails with 400.
    """
    if payload.beleg_nr is not None:
        v = session.get(Verkauf, payload.beleg_nr)
        if not v:
            raise HTTPException(status_code=400, detail="Verkauf not found")
    user_id = payload.user_id if hasattr(payload, "user_id") else None
    if user_id is None and credentials is not None and credentials.credentials:
        from ..utils.auth import decode_token
        tok = decode_token(credentials.credentials)
        if tok:
            user_id = tok.get("user_id")
    # Use client to "sign"
    signed = tse_client.create_transaction(
        process_type=payload.process_type,
        process_data=payload.process_data,
        training=payload.training,
    )
    new_t = TSETransaction(
        transaction_number=payload.transaction_number if payload.transaction_number is not None else signed["transaction_number"],
        beleg_nr=payload.beleg_nr,
        training=payload.training,
        transaction_start=payload.transaction_start if payload.transaction_start is not None else signed["transaction_start"],
        transaction_end=payload.transaction_end if payload.transaction_end is not None else signed["transaction_end"],
        process_type=payload.process_type,
        signature_counter=payload.signature_counter if payload.signature_counter is not None else signed["signature_counter"],
        signature_base64=payload.signature_base64 if payload.signature_base64 is not None else signed["signature_base64"],
        tse_error=payload.tse_error if payload.tse_error is not None else signed["tse_error"],
        process_data=payload.process_data,
        user_id=user_id,
        terminal_id=getattr(terminal, "terminal_id", None),
    )
    new_t.transaction_id = None
    session.add(new_t)
    session.commit()
    session.refresh(new_t)
    return TSETransactionPublic.model_validate(new_t)


@router.post("/transaction/start", response_model=TSETransactionPublic)
def start_tse_transaction(
    session: SessionDep,
    _user: User = Depends(require_user),
    terminal: Terminal | None = Depends(get_current_terminal),
):
    """Start the TSE transaction of a new basket (first article scanned)."""
    row = start_basket_transaction(
        session,
        user_id=getattr(_user, "user_id", None),
        terminal_id=getattr(terminal, "terminal_id", None),
    )
    return TSETransactionPublic.model_validate(row)


@router.post("/transaction/{transaction_id}/abbruch", response_model=TSETransactionPublic)
def abort_tse_transaction(transaction_id: int, session: SessionDep, _user: User = Depends(require_user)):
    """Abort a started transaction: the sale did not happen (`AVBelegabbruch`)."""
    row = abort_started_transaction(session, transaction_id)
    return TSETransactionPublic.model_validate(row)


@router.get("/status")
def get_tse_status():
    """Current device status from the TSE client (read-only)."""
    return tse_client.status()


def _credential_bytes(name: str, value: str, length: int) -> bytes:
    """Validate a PIN/PUK before the device is opened (gap G5).

    The C API counts bytes while Python counts characters, and a written
    whitespace or control character passes commissioning but fails later when a
    human types the intended value. Only printable, non-whitespace ASCII is
    accepted.
    """
    raw = value.encode("utf-8")
    if len(raw) != length:
        raise HTTPException(status_code=400, detail=f"{name} must be {length} ASCII bytes")
    if not all(0x21 <= byte <= 0x7E for byte in raw):
        raise HTTPException(
            status_code=400,
            detail=f"{name} must contain only printable ASCII characters without whitespace",
        )
    return raw


def _init_values(payload: TSEInitializeRequest) -> tuple[bytes, bytes, bytes, bytes]:
    """Validate the four values before the device is opened (gaps G2, G5)."""
    admin_pin = _credential_bytes("admin_pin", payload.admin_pin, PIN_LENGTH)
    admin_puk = _credential_bytes("admin_puk", payload.admin_puk, PUK_LENGTH)
    time_admin_pin = _credential_bytes("time_admin_pin", payload.time_admin_pin, PIN_LENGTH)
    time_admin_puk = _credential_bytes("time_admin_puk", payload.time_admin_puk, PUK_LENGTH)
    # Later time syncs use TSE_TIME_ADMIN_PIN, so a different value here would be
    # written to the TSE and then burn a PIN retry on every restart (gap G2).
    configured = tse_time_admin_pin()
    if configured is None:
        raise HTTPException(status_code=400, detail="TSE_TIME_ADMIN_PIN is not set in .env")
    if time_admin_pin != configured:
        raise HTTPException(status_code=400, detail="time_admin_pin must equal TSE_TIME_ADMIN_PIN")
    return admin_pin, admin_puk, configured, time_admin_puk


@router.post("/init/preflight")
def preflight_tse(
    payload: Optional[TSEInitializeRequest] = None,
    _user: User = Depends(require_admin),
):
    """Report what `POST /tse/init` would do, without writing to the TSE (gap G10).

    With a body the four values are validated exactly as init validates them,
    so a green preflight means init would pass the same checks.
    """
    if payload is not None:
        _init_values(payload)
    return tse_client.preflight()


@router.post("/init")
def init_tse(payload: Optional[TSEInitializeRequest] = None, force: bool = False, _user: User = Depends(require_admin)):
    """Commission a brand-new TSE, or keep the time of a running one set.

    With a body: sets both PINs and both PUKs while the TSE is still in transport
    state, initializes it, sets its time and registers this client id
    (`se_initializePuk` + `se_unblockUser`, `se_initialize`, `se_updateTime`,
    `se_registerClient`; v3.1 replaces the deprecated `se_initializePinValues`).
    Without a body: opens the device and keeps its time set; `force=true` skips
    the sync-interval shortcut (used by the GUI's "set time now" button).
    """
    if payload is None:
        return tse_client.ensure_ready(force=force)
    admin_pin, admin_puk, configured, time_admin_puk = _init_values(payload)
    return tse_client.initialize(
        admin_pin, admin_puk, configured, time_admin_puk,
        confirm_stored_puks=payload.confirm_stored_puks,
    )


@router.post("/register-client")
def register_client(_user: User = Depends(require_admin)):
    """Map this API's client id on the TSE (idempotent, admin-only).

    `ErrorERSalreadyMapped` is reported as `already_registered`, not as an error
    (TSE_FAILURE_PATHWAYS.md W3).
    """
    return tse_client.register_client()


@router.post("/unblock")
def unblock_tse(payload: TSEUnblockRequest, _user: User = Depends(require_admin)):
    """Repair a blocked Admin/TimeAdmin PIN with its PUK (recovery matrix).

    The PUK cannot be verified with a read call, so a wrong PUK may block it
    permanently. TimeAdmin must keep `TSE_TIME_ADMIN_PIN` as its new PIN,
    otherwise the next restart cannot set the time (gap G2).
    """
    puk = _credential_bytes("puk", payload.puk, PUK_LENGTH)
    new_pin = _credential_bytes("new_pin", payload.new_pin, PIN_LENGTH)
    if payload.user == "TimeAdmin":
        configured = tse_time_admin_pin()
        if configured is None:
            raise HTTPException(status_code=400, detail="TSE_TIME_ADMIN_PIN is not set in .env")
        if new_pin != configured:
            raise HTTPException(status_code=400, detail="new_pin must equal TSE_TIME_ADMIN_PIN")
    return tse_client.unblock_user(payload.user, puk, new_pin)


@router.post("/certificates")
def export_certificates():
    """Download the TSE certificates as a tar archive.

    Falls back to a placeholder archive when the device returns nothing, so the
    client always receives a file.
    """
    try:
        data = tse_client.export_certificates()
    except Exception:
        data = b""
    if not data:
        data = _make_tar_bytes("certificates")
    return Response(
        content=data,
        media_type="application/x-tar",
        headers={"Content-Disposition": 'attachment; filename="tse_certificates.tar"'},
    )


@router.post("/export/full")
def export_full():
    """Download the full TSE export as a tar archive (placeholder on empty result)."""
    try:
        data = tse_client.export_full()
    except Exception:
        data = b""
    if not data:
        data = _make_tar_bytes("full")
    return Response(
        content=data,
        media_type="application/x-tar",
        headers={"Content-Disposition": 'attachment; filename="tse_export_full.tar"'},
    )


@router.post("/export/partial")
def export_partial(payload: Optional[TSEExportPartialRequest] = None):
    """Download a partial TSE export as a tar archive.

    The selection is by `criterion` (tx number, date or signature counter) with
    the matching start/end values, an optional
    `last_excluded_signature_counter` and `max_records` limit.
    """
    p = payload or TSEExportPartialRequest()
    kwargs = {
        "criterion": p.criterion,
        "start_tx_number": p.start_tx_number,
        "end_tx_number": p.end_tx_number,
        "start_date": p.start_date,
        "end_date": p.end_date,
        "last_excluded_signature_counter": p.last_excluded_signature_counter,
        "max_records": p.max_records,
    }
    try:
        data = tse_client.export_partial(**kwargs)
    except Exception:
        data = b""
    if not data:
        data = _make_tar_bytes("partial")
    return Response(
        content=data,
        media_type="application/x-tar",
        headers={"Content-Disposition": 'attachment; filename="tse_export_partial.tar"'},
    )


@router.post("/export/delete")
def export_delete(payload: Optional[TSEExportDeleteRequest] = None, _user: User = Depends(require_admin)):
    """Export TSE data and delete it from the device (admin-only, destructive)."""
    p = payload or TSEExportDeleteRequest()
    kwargs = {
        "last_excluded_signature_counter": p.last_excluded_signature_counter,
        "max_records": p.max_records,
    }
    try:
        data = tse_client.export_and_delete(**kwargs)
    except Exception:
        data = b""
    if not data:
        data = _make_tar_bytes("delete")
    return Response(
        content=data,
        media_type="application/x-tar",
        headers={"Content-Disposition": 'attachment; filename="tse_export_delete.tar"'},
    )


# Aliases
read_tse_transaction = read_tse_transactions
read_tse_transactions_alias = read_tse_transactions
create_tse_transaction_entry = create_tse_transaction