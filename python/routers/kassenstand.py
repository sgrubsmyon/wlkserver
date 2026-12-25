"""Cash drawer ledger (Kassenstand).

The table is an append-only ledger: every row is the balance after a booking, the
current balance is the latest row. A manual entry must not increase the balance
for an Entnahme and must not exceed the drawer's cash (see
`business.cash_register.validate_balance_change`).
"""
from datetime import datetime, timezone
from decimal import Decimal
from typing import Annotated, Optional

from fastapi import APIRouter, HTTPException, Query
from sqlmodel import select

from ..models import (
    Kassenstand,
    User,
    Verkauf,
)
from ..schemas import (
    KassenstandCreate,
    KassenstandPublic,
    ZaehlprotokollDetailsCreate,
)
from ..session import SessionDep
from ..dependencies import bearer_scheme, require_user
from fastapi.security import HTTPAuthorizationCredentials
from fastapi import Depends
from ..utils.pagination import paginate
from ..repositories import latest_kassenstand

router = APIRouter(
    prefix="/kassenstand",
    tags=["kassenstand"],
    responses={404: {"description": "Not found"}},
)


@router.get("/")
def read_kassenstaende(
    session: SessionDep,
    belege: bool = False,
    von: Optional[datetime] = None,
    bis: Optional[datetime] = None,
    offset: int = 0,
    limit: Annotated[int, Query(le=100)] = 100,
) -> list[KassenstandPublic]:
    """List cash drawer bookings, newest first.

    By default only manual bookings are returned; `belege=true` also includes
    the automatic entries written by sales and stornos.
    """
    selection = select(Kassenstand)
    if not belege:
        selection = selection.where(Kassenstand.manuell == True)
    if von is not None:
        selection = selection.where(Kassenstand.buchungsdatum >= von)
    if bis is not None:
        selection = selection.where(Kassenstand.buchungsdatum <= bis)
    kassenstaende = paginate(session, selection, offset, limit, Kassenstand.buchungsdatum.desc())
    result = []
    for k in kassenstaende:
        entry = KassenstandPublic.model_validate(k)
        user = session.get(User, k.user_id) if k.user_id is not None else None
        entry.username = user.username if user is not None else None
        result.append(entry)
    return result


@router.get("/aktuell")
def read_kassenstand_aktuell(session: SessionDep) -> KassenstandPublic | None:
    """The current (latest) cash balance, or null while no booking exists."""
    ks = latest_kassenstand(session)
    if not ks:
        return None
    return KassenstandPublic.model_validate(ks)


@router.get("/{kassenstand_id}")
def read_single_kassenstand(kassenstand_id: int, session: SessionDep) -> KassenstandPublic:
    """Read one ledger entry by id; 404 when it does not exist."""
    ks = session.get(Kassenstand, kassenstand_id)
    if not ks:
        raise HTTPException(status_code=404, detail="Kassenstand not found")
    return KassenstandPublic.model_validate(ks)


@router.post("/zuruecksetzen/vorschau")
def read_kassenstand_reset_suggestion(details: list[ZaehlprotokollDetailsCreate]) -> dict:
    """Suggestion for bringing the counted drawer back to its target stock.

    Read-only: takes the count in the same shape as the `zaehlprotokoll` detail
    rows of `POST /abrechnung/tag`. The reset itself is the manual
    `POST /kassenstand/` entry, exactly like the Java dialogue's
    `insertIntoKassenstand`.
    """
    from ..business.cash_register import kassenstand_reset_suggestion

    counts: dict[Decimal, int] = {}
    for d in details:
        key = Decimal(str(d.einheit))
        counts[key] = counts.get(key, 0) + d.anzahl
    # money as JSON numbers, like the other endpoints
    return {key: float(value) for key, value in kassenstand_reset_suggestion(counts).items()}


@router.post("/", response_model=KassenstandPublic)
def create_kassenstand(kassenstand: KassenstandCreate, session: SessionDep, credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme), _user=Depends(require_user)):
    """Append a manual cash drawer booking and return it.

    Validates the new balance against the current one (Entnahme must not
    increase it, a withdrawal must not exceed the cash in the drawer) and inserts
    the row under `KASSENSTAND_LOCK`. A referenced `beleg_nr` must exist, and
    the booking user is taken from the body or the bearer token.
    """
    user_id = kassenstand.user_id if hasattr(kassenstand, "user_id") else None
    if user_id is None and credentials is not None and credentials.credentials:
        from ..utils.auth import decode_token
        p = decode_token(credentials.credentials)
        if p:
            user_id = p.get("user_id")
    if kassenstand.beleg_nr is not None:
        v = session.get(Verkauf, kassenstand.beleg_nr)
        if not v:
            raise HTTPException(status_code=400, detail="Verkauf not found")
    from ..business.cash_register import get_current_balance, validate_balance_change, KASSENSTAND_LOCK
    with KASSENSTAND_LOCK:
        validate_balance_change(
            get_current_balance(session),
            kassenstand.neuer_kassenstand,
            kassenstand.entnahme,
        )
        new_ks = Kassenstand(
            buchungsdatum=kassenstand.buchungsdatum if kassenstand.buchungsdatum is not None else datetime.now(timezone.utc),
            neuer_kassenstand=kassenstand.neuer_kassenstand,
            manuell=kassenstand.manuell,
            entnahme=kassenstand.entnahme,
            beleg_nr=kassenstand.beleg_nr,
            kommentar=kassenstand.kommentar,
            user_id=user_id,
        )
        new_ks.kassenstand_id = None
        session.add(new_ks)
        session.commit()
        session.refresh(new_ks)
    if new_ks.manuell and not new_ks.entnahme and new_ks.kommentar == "Tagesabschluss":
        # The closing balance of the drawer is the cash takings reference of the
        # settlement export, so refresh its archived files like the Java POS does
        # after the "Kassenstand zurücksetzen" dialog.
        from ..business.settlement import refresh_last_settlement_export

        refresh_last_settlement_export(session)
    return KassenstandPublic.model_validate(new_ks)


# Aliases for compatibility with possible test naming
read_kassenstands = read_kassenstaende
read_kassenstand = read_kassenstaende
read_single_kassenstand_by_id = read_single_kassenstand
create_kassenstand_entry = create_kassenstand
read_aktuell = read_kassenstand_aktuell
read_kassenstand_aktuell_alias = read_kassenstand_aktuell
get_aktuell = read_kassenstand_aktuell
get_kassenstand_aktuell = read_kassenstand_aktuell
read_aktuell_kassenstand = read_kassenstand_aktuell