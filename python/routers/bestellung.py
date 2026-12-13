"""Orders (Bestellung) and their positions.

Orders are grouped by `typ` (LM, KHW, IVT) and their positions use
`(bestell_nr, typ, position)` as key, so a typ change rewrites the child rows.
Positions must be unique and reference existing articles.
"""
from datetime import datetime, timezone
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import func
from sqlmodel import delete, select

from ..models import (
    Bestellung,
    BestellungDetails,
    Artikel,
)
from ..schemas import (
    BestellungPublic,
    BestellungCreate,
    BestellungUpdate,
    BestellungDetailsPublic,
    BestellungDetailsCreate,
)
from ..session import SessionDep
from ..dependencies import bearer_scheme, require_user
from fastapi.security import HTTPAuthorizationCredentials
from fastapi import Depends
from ..utils.pagination import paginate

router = APIRouter(
    prefix="/bestellung",
    tags=["bestellung"],
    responses={404: {"description": "Not found"}},
)


def _find_bestellung(session: SessionDep, bestell_nr: int, typ: str | None):
    """Order by number, disambiguated by typ when the same number exists twice.

    `bestellung` is keyed by `(bestell_nr, typ)`, so legacy data can hold the same
    number for two types; the SQLModel PK only covers `bestell_nr`.
    """
    if typ is None:
        return session.get(Bestellung, bestell_nr)
    return session.exec(
        select(Bestellung).where(Bestellung.bestell_nr == bestell_nr, Bestellung.typ == typ)
    ).first()


def _with_filters(selection, typ, von, bis, search_string=""):
    """Apply the list filters (typ, date range, article search) to a selection."""
    if typ is not None:
        selection = selection.where(Bestellung.typ == typ)
    if von is not None:
        selection = selection.where(Bestellung.bestell_datum >= von)
    if bis is not None:
        selection = selection.where(Bestellung.bestell_datum <= bis)
    # Each space separated term must occur in the name or number of one of the
    # order's articles, like the article search.
    for term in search_string.split():
        selection = selection.where(
            select(BestellungDetails.position)
            .join(Artikel, Artikel.artikel_id == BestellungDetails.artikel_id)
            .where(
                BestellungDetails.bestell_nr == Bestellung.bestell_nr,
                BestellungDetails.typ == Bestellung.typ,
                Artikel.artikel_name.contains(term) | Artikel.artikel_nr.contains(term),
            )
            .exists()
        )
    return selection


def _validated_details(session: SessionDep, details: list[BestellungDetailsCreate]):
    """Check positions are unique and articles exist before touching the DB."""
    positions = [d.position for d in details]
    if len(positions) != len(set(positions)):
        raise HTTPException(status_code=400, detail="Duplicate position in details")
    for d in details:
        if not session.get(Artikel, d.artikel_id):
            raise HTTPException(status_code=400, detail=f"Artikel {d.artikel_id} not found")


def _add_details(session: SessionDep, bestell_nr: int, typ: str, details: list[BestellungDetailsCreate]):
    """Stage the order's child rows; the caller commits."""
    for d in details:
        row = BestellungDetails(
            bestell_nr=bestell_nr,
            typ=typ,
            position=d.position,
            artikel_id=d.artikel_id,
            stueckzahl=d.stueckzahl,
        )
        session.add(row)


def _delete_details(session: SessionDep, bestell_nr: int, typ: str):
    """Delete the order's child rows of one typ via a bulk statement."""
    # Bulk delete: the parent row cannot be removed while child rows exist, and
    # relying on the ORM's flush order fails on MariaDB (FKs enforced).
    session.exec(delete(BestellungDetails).where(
        BestellungDetails.bestell_nr == bestell_nr, BestellungDetails.typ == typ
    ))


@router.get("/")
def read_bestellungen(
    session: SessionDep,
    typ: Optional[Literal["LM", "KHW", "IVT", "FHZ"]] = None,
    von: Optional[datetime] = None,
    bis: Optional[datetime] = None,
    search_string: str = "",
    offset: int = 0,
    limit: Annotated[int, Query(le=100)] = 100,
) -> list[BestellungPublic]:
    """List orders, optionally filtered by typ, order date range and articles.

    `search_string` keeps the orders that contain an article whose name or
    number matches all space separated terms.

    Columns are selected instead of ORM rows: `(bestell_nr, typ)` is the DB key,
    but the model's key covers only `bestell_nr`, so the identity map would merge
    legacy rows that share a number for two types and drop one of them.
    """
    selection = _with_filters(
        select(
            Bestellung.bestell_nr,
            Bestellung.typ,
            Bestellung.bestell_datum,
            Bestellung.jahr,
            Bestellung.kw,
            select(func.count())
            .select_from(BestellungDetails)
            .where(
                BestellungDetails.bestell_nr == Bestellung.bestell_nr,
                BestellungDetails.typ == Bestellung.typ,
            )
            .scalar_subquery()
            .label("positionen"),
        ),
        typ,
        von,
        bis,
        search_string,
    )
    # Newest first, like the Java POS (`ORDER BY bestell_nr DESC`).
    rows = paginate(session, selection, offset, limit, Bestellung.bestell_nr.desc())
    return [
        BestellungPublic(
            bestell_nr=bestell_nr,
            typ=typ,
            # Column selects bypass the ORM `load` listener that marks datetimes UTC.
            bestell_datum=(
                bestell_datum
                if bestell_datum.tzinfo
                else bestell_datum.replace(tzinfo=timezone.utc)
            ),
            jahr=jahr,
            kw=kw,
            positionen=positionen,
        )
        for bestell_nr, typ, bestell_datum, jahr, kw, positionen in rows
    ]


@router.get("/anzahl")
def count_bestellungen(
    session: SessionDep,
    typ: Optional[Literal["LM", "KHW", "IVT", "FHZ"]] = None,
    von: Optional[datetime] = None,
    bis: Optional[datetime] = None,
    search_string: str = "",
) -> dict:
    """Number of orders matching the list filters, for the client's paging."""
    selection = _with_filters(
        select(func.count()).select_from(Bestellung), typ, von, bis, search_string
    )
    return {"anzahl": session.exec(selection).one()}


@router.get("/{bestell_nr}")
def read_single_bestellung(
    bestell_nr: int, session: SessionDep, typ: Optional[str] = None
) -> dict:
    """Read one order including its positions; 404 when it does not exist.

    Pass `typ` when the same order number exists for more than one type.
    """
    b = _find_bestellung(session, bestell_nr, typ)
    if not b:
        raise HTTPException(status_code=404, detail="Bestellung not found")
    rows = session.exec(
        select(BestellungDetails, Artikel)
        .join(Artikel, Artikel.artikel_id == BestellungDetails.artikel_id)
        .where(BestellungDetails.bestell_nr == bestell_nr, BestellungDetails.typ == b.typ)
        .order_by(BestellungDetails.position)
    ).all()
    obj = BestellungPublic.model_validate(b).model_dump()
    obj["details"] = [
        BestellungDetailsPublic.model_validate(d, update={
            "artikel_name": a.artikel_name,
            "artikel_nr": a.artikel_nr,
            "lieferant_name": a.lieferant.lieferant_name if a.lieferant else None,
            "lieferant_kurzname": a.lieferant.lieferant_kurzname if a.lieferant else None,
            "vk_preis": a.vk_preis,
            "vpe": a.vpe,
            "beliebtheit": a.beliebtheit,
        }).model_dump()
        for d, a in rows
    ]
    return obj


@router.post("/", response_model=BestellungPublic)
def create_bestellung(bestellung: BestellungCreate, session: SessionDep, credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme), _user=Depends(require_user)):
    """Create an order with optional positions and return it.

    Missing `typ`, `bestell_datum`, `jahr` and `kw` default to LM, now, the
    current year and KW 1. Positions must have unique `position` values and
    existing articles (400 otherwise).
    """
    user_id = None
    if credentials is not None and credentials.credentials:
        from ..utils.auth import decode_token
        tok = decode_token(credentials.credentials)
        if tok:
            user_id = tok.get("user_id")
    if bestellung.details:
        _validated_details(session, bestellung.details)
    now = datetime.now(timezone.utc)
    new_b = Bestellung(
        typ=bestellung.typ if bestellung.typ is not None else "LM",
        bestell_datum=bestellung.bestell_datum if bestellung.bestell_datum is not None else now,
        jahr=bestellung.jahr if bestellung.jahr is not None else now.year,
        kw=bestellung.kw if bestellung.kw is not None else 1,
        user_id=user_id,
    )
    new_b.bestell_nr = None
    session.add(new_b)
    session.commit()
    session.refresh(new_b)
    if bestellung.details:
        _add_details(session, new_b.bestell_nr, new_b.typ, bestellung.details)
        session.commit()
    return BestellungPublic.model_validate(new_b)


@router.patch("/{bestell_nr}", response_model=BestellungPublic)
def update_bestellung(bestell_nr: int, bestellung: BestellungUpdate, session: SessionDep, typ: Optional[str] = None, _user=Depends(require_user)):
    """Patch an order and, when details are sent, replace its positions.

    Details are validated like on creation; replacing them deletes the rows of the
    old typ first. A typ change without details re-keys the existing child rows.
    `typ` selects the row when the number exists for more than one type.
    """
    old = _find_bestellung(session, bestell_nr, typ)
    if not old:
        raise HTTPException(status_code=404, detail="Bestellung not found")
    data = bestellung.model_dump(exclude_unset=True)
    details = bestellung.details
    data.pop("details", None)
    if details is not None:
        _validated_details(session, details)
    old_typ = old.typ
    for key, value in data.items():
        setattr(old, key, value)
    session.add(old)
    if details is not None:
        _delete_details(session, bestell_nr, old_typ)
        _add_details(session, bestell_nr, old.typ, details)
    elif old.typ != old_typ:
        # typ is part of the detail primary key, keep the children consistent
        rows = session.exec(
            select(BestellungDetails).where(BestellungDetails.bestell_nr == bestell_nr, BestellungDetails.typ == old_typ)
        ).all()
        for row in rows:
            row.typ = old.typ
            session.add(row)
    session.commit()
    session.refresh(old)
    return BestellungPublic.model_validate(old)


@router.delete("/{bestell_nr}")
def delete_bestellung(bestell_nr: int, session: SessionDep, typ: Optional[str] = None, _user=Depends(require_user)):
    """Delete an order and its positions; 404 when it does not exist.

    `typ` selects the row when the number exists for more than one type.
    """
    b = _find_bestellung(session, bestell_nr, typ)
    if not b:
        raise HTTPException(status_code=404, detail="Bestellung not found")
    _delete_details(session, bestell_nr, b.typ)
    session.delete(b)
    session.commit()
    return {"message": "Bestellung deleted"}


# Aliases
read_bestellung = read_bestellungen
create_bestellung_entry = create_bestellung
