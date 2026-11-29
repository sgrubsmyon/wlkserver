"""Print requests queued from the local QR display and claimed by the POS."""
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException
from sqlalchemy import or_
from sqlmodel import select

from ..models import VerkaufPdf
from ..session import SessionDep

router = APIRouter(prefix="/print-requests", tags=["print-requests"])


@router.get("/next")
def next_print_request(session: SessionDep):
    """Oldest pending request, or null; the POS client prints and acknowledges it."""
    row = session.exec(
        select(VerkaufPdf)
        .where(
            VerkaufPdf.print_requested_at.is_not(None),
            or_(
                VerkaufPdf.print_printed_at.is_(None),
                VerkaufPdf.print_printed_at < VerkaufPdf.print_requested_at,
            ),
        )
        .order_by(VerkaufPdf.print_requested_at)
    ).first()
    if row is None:
        return None
    return {
        "rechnungs_nr": row.rechnungs_nr,
        "requested_at": row.print_requested_at,
    }


def _finish(rechnungs_nr: int, session, error: str | None) -> dict:
    row = session.exec(
        select(VerkaufPdf).where(VerkaufPdf.rechnungs_nr == rechnungs_nr)
    ).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Quittung not found")
    row.print_printed_at = datetime.now(timezone.utc)
    session.add(row)
    session.commit()
    return {"rechnungs_nr": rechnungs_nr, "status": "failed" if error else "done"}


@router.post("/{rechnungs_nr}/done")
def print_request_done(rechnungs_nr: int, session: SessionDep):
    return _finish(rechnungs_nr, session, None)


@router.post("/{rechnungs_nr}/failed")
def print_request_failed(rechnungs_nr: int, session: SessionDep):
    return _finish(rechnungs_nr, session, "Druck fehlgeschlagen")
