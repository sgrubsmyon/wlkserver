"""Yearly settlement (Jahresabschluss).

Aggregates the VAT rows of the year's monthly settlements. A year can only be
settled once monthly settlements exist for it; re-settling replaces the existing
yearly settlement and its VAT rows.
"""
from datetime import datetime, timezone, date
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.security import HTTPAuthorizationCredentials
from sqlmodel import select

from ..models import (
    AbrechnungJahr,
    AbrechnungJahrMwst,
    AbrechnungMonat,
    AbrechnungMonatMwst,
)
from ..schemas import (
    AbrechnungJahrPublic,
    AbrechnungJahrCreate,
    AbrechnungJahrMwstPublic,
)
from ..session import SessionDep
from ..dependencies import bearer_scheme, require_user
from ..business.settlement import settle_year, settlement_uebersicht

router = APIRouter(
    prefix="/abrechnung/jahr",
    tags=["abrechnung_jahr"],
    responses={404: {"description": "Not found"}},
)


@router.get("/")
def read_abrechnung_jahre(
    session: SessionDep,
    desc: bool = False,
    von: Optional[date] = None,
    bis: Optional[date] = None,
    offset: int = 0,
    limit: Annotated[int, Query(le=100)] = 100,
) -> list[dict]:
    """List yearly settlements with their VAT rows, optionally limited to a date range."""
    return settlement_uebersicht(session, "jahr", von, bis, offset, limit, desc)


@router.get("/offen")
def read_offene_abrechnung_jahre(session: SessionDep) -> list[int]:
    """Years with monthly settlements that are not settled yet."""
    monate = session.exec(select(AbrechnungMonat)).all()
    years_present = set(m.monat.year for m in monate)
    settled = session.exec(select(AbrechnungJahr)).all()
    settled_set = set(a.jahr for a in settled)
    now = datetime.now(timezone.utc)
    result = []
    for y in years_present:
        if y in settled_set:
            continue
        if y > now.year:
            continue
        result.append(y)
    result.sort()
    return result


@router.get("/{jahr_id}")
def read_single_abrechnung_jahr(jahr_id: int, session: SessionDep) -> dict:
    """Read one yearly settlement including its VAT rows; 404 when unknown."""
    j = session.get(AbrechnungJahr, jahr_id)
    if not j:
        raise HTTPException(status_code=404, detail="AbrechnungJahr not found")
    mwsts = session.exec(
        select(AbrechnungJahrMwst).where(AbrechnungJahrMwst.id == jahr_id)
    ).all()
    obj = AbrechnungJahrPublic.model_validate(j).model_dump()
    obj["mwst"] = [AbrechnungJahrMwstPublic.model_validate(x).model_dump() for x in mwsts]
    return obj


@router.post("/", response_model=AbrechnungJahrPublic)
def create_abrechnung_jahr(payload: Optional[AbrechnungJahrCreate], session: SessionDep, credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme), _user=Depends(require_user)):
    """Settle a year from its monthly settlements (logged-in only).

    Without `jahr` the earliest unsettled year is chosen, falling back to the
    current one. The receipt id range may be overridden by
    `abrechnung_tag_id_von` / `_bis`. Fails with 400 when the year has no monthly
    settlements. An existing settlement for the year and its VAT rows are deleted
    and rebuilt.
    """
    p = payload or AbrechnungJahrCreate()
    aj = settle_year(
        session,
        p.jahr,
        p.abrechnung_tag_id_von,
        p.abrechnung_tag_id_bis,
    )
    return AbrechnungJahrPublic.model_validate(aj)


# Aliases
read_abrechnung_jahr = read_abrechnung_jahre
create_abrechnung_jahr_entry = create_abrechnung_jahr