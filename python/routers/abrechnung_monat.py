"""Monthly settlement (Monatsabschluss).

Aggregates the VAT rows of the month's daily settlements. A month can only be
settled once daily settlements exist for it; re-settling replaces the existing
monthly settlement and its VAT rows.
"""
from datetime import datetime, timezone, date
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.security import HTTPAuthorizationCredentials
from sqlmodel import select

from ..models import (
    AbrechnungMonat,
    AbrechnungMonatMwst,
    AbrechnungTag,
)
from ..schemas import (
    AbrechnungMonatPublic,
    AbrechnungMonatCreate,
    AbrechnungMonatMwstPublic,
)
from ..session import SessionDep
from ..dependencies import bearer_scheme, require_user
from ..business.settlement import settle_month, settlement_uebersicht

router = APIRouter(
    prefix="/abrechnung/monat",
    tags=["abrechnung_monat"],
    responses={404: {"description": "Not found"}},
)


def _parse_month(value) -> date:
    """Normalize a date or `YYYY-MM` / `YYYY-MM-DD` string to the month's first day."""
    if isinstance(value, date):
        return value.replace(day=1)
    if isinstance(value, str):
        # accept YYYY-MM or YYYY-MM-DD
        parts = value.split("-")
        y = int(parts[0])
        m = int(parts[1])
        return date(y, m, 1)
    raise HTTPException(status_code=400, detail="Invalid month format")


@router.get("/")
def read_abrechnung_monate(
    session: SessionDep,
    desc: bool = False,
    von: Optional[date] = None,
    bis: Optional[date] = None,
    offset: int = 0,
    limit: Annotated[int, Query(le=100)] = 100,
) -> list[dict]:
    """List monthly settlements with their VAT rows, optionally limited to a date range."""
    return settlement_uebersicht(session, "monat", von, bis, offset, limit, desc)


@router.get("/offen")
def read_offene_abrechnung_monate(session: SessionDep) -> list[str]:
    """Months (`YYYY-MM`) with daily settlements that are not settled yet."""
    # months present in abrechnung_tag
    tags = session.exec(select(AbrechnungTag)).all()
    months_present = set()
    for t in tags:
        months_present.add((t.zeitpunkt.year, t.zeitpunkt.month))
    # months already settled
    settled = session.exec(select(AbrechnungMonat)).all()
    settled_set = set((m.monat.year, m.monat.month) for m in settled)
    now = datetime.now(timezone.utc)
    result = []
    for (y, m) in months_present:
        if (y, m) in settled_set:
            continue
        # only months that have already passed (<= current month)
        if (y, m) > (now.year, now.month):
            continue
        result.append(f"{y:04d}-{m:02d}")
    result.sort()
    return result


@router.get("/{monat_id}")
def read_single_abrechnung_monat(monat_id: int, session: SessionDep) -> dict:
    """Read one monthly settlement including its VAT rows; 404 when unknown."""
    m = session.get(AbrechnungMonat, monat_id)
    if not m:
        raise HTTPException(status_code=404, detail="AbrechnungMonat not found")
    mwsts = session.exec(
        select(AbrechnungMonatMwst).where(AbrechnungMonatMwst.id == monat_id)
    ).all()
    obj = AbrechnungMonatPublic.model_validate(m).model_dump()
    obj["mwst"] = [AbrechnungMonatMwstPublic.model_validate(x).model_dump() for x in mwsts]
    return obj


@router.post("/", response_model=AbrechnungMonatPublic)
def create_abrechnung_monat(payload: Optional[AbrechnungMonatCreate], session: SessionDep, credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme), _user=Depends(require_user)):
    """Settle a month from its daily settlements (logged-in only).

    Without `monat` the earliest unsettled month is chosen, falling back to the
    current one. The daily settlement id range may be overridden by
    `abrechnung_tag_id_von` / `_bis`. Fails with 400 when the month has no daily
    settlements. An existing settlement for the month and its VAT rows are
    deleted and rebuilt.
    """
    p = payload or AbrechnungMonatCreate()
    am = settle_month(
        session,
        _parse_month(p.monat) if p.monat is not None else None,
        p.abrechnung_tag_id_von,
        p.abrechnung_tag_id_bis,
    )
    return AbrechnungMonatPublic.model_validate(am)


# Aliases
read_abrechnung_monat = read_abrechnung_monate
create_abrechnung_monat_entry = create_abrechnung_monat