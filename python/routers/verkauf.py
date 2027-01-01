"""Sales receipts (Verkauf): list, read, create and storno.

`POST /verkauf` delegates to `business.sale_workflow.create_sale`, which books the
whole sale (positions, VAT, voucher, Anzahlung, Kassenstand) in one transaction.
A storno exists only via `/{beleg_nr}/storno`, never by posting a receipt
with `storno_von` set.
"""
from datetime import datetime
from typing import Annotated, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlmodel import func, or_, select
from sqlalchemy.orm import selectinload

from ..models import (
    AbrechnungTag,
    Gutschein,
    Terminal,
    User,
    Verkauf,
)
from ..schemas import (
    VerkaufPublic,
    VerkaufCreate,
)
from ..schemas.serializers import verkauf_public
from ..session import SessionDep
from ..dependencies import require_user, get_current_terminal, require_full_access
from ..models import User
from .. import config
from ..business.receipt import build_receipt, ensure_receipt_token, render_escpos
from ..business.receipt_upload import kick_upload_worker
from ..business.sale_workflow import create_sale
from ..business.storno_logic import storno_sale
from ..utils.pagination import paginate

router = APIRouter(
    prefix="/verkauf",
    tags=["verkauf"],
    responses={404: {"description": "Not found"}},
)


@router.get("/")
def read_verkaeufe(
    session: SessionDep,
    von: Optional[datetime] = None,
    bis: Optional[datetime] = None,
    only_storno: bool = False,
    include_details: bool = False,
    include_mwst: bool = False,
    offset: int = 0,
    limit: Annotated[int, Query(le=100)] = 100,
    desc: bool = False,
) -> List[dict]:
    """List receipts, optionally filtered by date range or storno flag.

    `include_details` adds the receipt positions and `include_mwst` the VAT rows.
    """
    selection = select(Verkauf)
    if von is not None:
        selection = selection.where(Verkauf.verkaufsdatum >= von)
    if bis is not None:
        selection = selection.where(Verkauf.verkaufsdatum <= bis)
    if only_storno:
        selection = selection.where(Verkauf.storno_von.is_not(None))
    verkaeufe = paginate(session, selection, offset, limit, Verkauf.verkaufsdatum.desc() if desc else Verkauf.verkaufsdatum)
    return [
        verkauf_public(v, include_details=include_details, include_mwst=include_mwst)
        for v in verkaeufe
    ]


@router.get("/uebersicht")
def read_verkauf_uebersicht(
    session: SessionDep,
    nur_heute: bool = False,
    von: Optional[datetime] = None,
    bis: Optional[datetime] = None,
    limit: Annotated[int, Query(le=500)] = 500,
):
    """Sales overview for the client list.

    `nur_heute` returns the sales after the last daily settlement (the ones
    that can still be stornoed); otherwise the ones already settled.
    """
    last_bis = session.exec(select(func.max(AbrechnungTag.beleg_nr_bis))).one()
    selection = select(Verkauf)
    if last_bis is None:
        if not nur_heute:
            return []
    elif nur_heute:
        selection = selection.where(Verkauf.beleg_nr > last_bis)
    else:
        selection = selection.where(Verkauf.beleg_nr <= last_bis)
    if von is not None:
        selection = selection.where(Verkauf.verkaufsdatum >= von)
    if bis is not None:
        selection = selection.where(Verkauf.verkaufsdatum <= bis)

    verkaeufe = session.exec(
        selection.order_by(Verkauf.verkaufsdatum.desc(), Verkauf.beleg_nr.desc())
        .limit(limit)
        # Two extra queries instead of one per receipt (500 rows take seconds).
        .options(
            selectinload(Verkauf.verkauf_details),
            selectinload(Verkauf.verkauf_mwst),
        )
    ).all()

    benutzer = {}
    result = []
    for verkauf in verkaeufe:
        details = verkauf.verkauf_details or []
        mwst = {
            round(float(row.mwst_satz), 4): float(row.mwst_betrag)
            for row in (verkauf.verkauf_mwst or [])
        }
        if verkauf.user_id not in benutzer:
            benutzer[verkauf.user_id] = (
                session.get(User, verkauf.user_id) if verkauf.user_id is not None else None
            )
        user = benutzer[verkauf.user_id]
        result.append({
            "beleg_nr": verkauf.beleg_nr,
            "verkaufsdatum": verkauf.verkaufsdatum,
            "summe": round(sum(float(d.ges_preis or 0) for d in details), 2),
            "mwst_7": mwst.get(0.07, 0.0),
            "mwst_19": mwst.get(0.19, 0.0),
            "ec_zahlung": verkauf.ec_zahlung,
            "kunde_gibt": verkauf.kunde_gibt,
            "storno_von": verkauf.storno_von,
            "user_id": verkauf.user_id,
            "username": user.username if user is not None else None,
        })
    return result


@router.get("/{beleg_nr}")
def read_single_verkauf(
    beleg_nr: int,
    session: SessionDep,
    include_details: bool = True,
    include_mwst: bool = True,
) -> dict:
    """Read one receipt by number; 404 when it does not exist."""
    v = session.get(Verkauf, beleg_nr)
    if not v:
        raise HTTPException(status_code=404, detail="Verkauf not found")
    result = verkauf_public(v, include_details=include_details, include_mwst=include_mwst)
    if include_details:
        # The positions store no number themselves: a purchase is linked via
        # `gutschein_in_vd_id`, a redemption via `einloesung_in_vd_id`.
        details = result["verkauf_details"]
        vd_ids = [detail.vd_id for detail in details]
        vouchers = session.exec(
            select(Gutschein).where(or_(
                Gutschein.gutschein_in_vd_id.in_(vd_ids),
                Gutschein.einloesung_in_vd_id.in_(vd_ids),
            ))
        ).all()
        by_vd = {}
        for voucher in vouchers:
            if voucher.gutschein_in_vd_id in vd_ids:
                by_vd[voucher.gutschein_in_vd_id] = voucher.gutschein_nr
            if voucher.einloesung_in_vd_id in vd_ids:
                by_vd[voucher.einloesung_in_vd_id] = voucher.gutschein_nr
        for detail in details:
            detail.gutschein_nr = by_vd.get(detail.vd_id)
    return result


@router.get("/{beleg_nr}/escpos")
def read_verkauf_escpos(beleg_nr: int, session: SessionDep) -> Response:
    """ESC/POS byte stream of the receipt, for the client's local print agent."""
    v = session.get(Verkauf, beleg_nr)
    if not v:
        raise HTTPException(status_code=404, detail="Verkauf not found")
    return Response(
        content=render_escpos(build_receipt(session, v)),
        media_type="application/octet-stream",
    )


@router.post("/", response_model=VerkaufPublic)
def create_verkauf(
    verkauf: VerkaufCreate,
    session: SessionDep,
    _user: User = Depends(require_user),
    terminal: Terminal | None = Depends(get_current_terminal),
    _access=Depends(require_full_access),
):
    """Book a sale and return the stored receipt (requires a logged-in user).

    `create_sale` expands Pfand/discount/voucher lines, writes positions, VAT,
    voucher and Kassenstand rows in one transaction and signs the receipt on the
    TSE. The response additionally carries `change` (cash change) and
    `ec_warning` (card terminal warning); validation failures surface as domain
    errors from `create_sale`.
    """
    new_v, change, ec_warning = create_sale(
        session, verkauf,
        user_id=getattr(_user, "user_id", None),
        terminal_id=getattr(terminal, "terminal_id", None),
    )
    result = read_single_verkauf(new_v.beleg_nr, session)
    result["ec_warning"] = ec_warning
    result["change"] = float(change) if change is not None else None
    return result


# --- Storno endpoint ---


@router.post("/{beleg_nr}/storno", response_model=dict)
def storno_verkauf(
    beleg_nr: int,
    session: SessionDep,
    cash_refund: bool = True,
    _user: User = Depends(require_user),
    terminal: Terminal | None = Depends(get_current_terminal),
    _access=Depends(require_full_access),
):
    """Storno a receipt that is not yet part of a completed Tagesabschluss.

    The shop can only refund in cash, so `cash_refund` defaults to true (see
    `business.storno_logic.storno_sale`).
    """
    storno = storno_sale(
        session,
        beleg_nr,
        user_id=getattr(_user, "user_id", None),
        cash_refund=cash_refund,
        terminal_id=getattr(terminal, "terminal_id", None),
    )
    return read_single_verkauf(storno.beleg_nr, session)


@router.post("/{beleg_nr}/online-quittung")
def show_online_quittung(beleg_nr: int, session: SessionDep):
    """Point the local QR display at this receipt, regenerating it if expired."""
    v = session.get(Verkauf, beleg_nr)
    if not v:
        raise HTTPException(status_code=404, detail="Verkauf not found")
    settings = config.receipt_pdf_settings()
    if settings is None:
        raise HTTPException(
            status_code=503,
            detail="Online-Quittung ist nicht konfiguriert (FTPS fehlt).",
        )
    row = ensure_receipt_token(session, beleg_nr, settings["retention_days"])
    kick_upload_worker()
    return {
        "beleg_nr": row.beleg_nr,
        "token": row.token,
        "status": "ready" if row.uploaded_at and row.public_url else "pending",
    }


# --- VerkaufMwst subroutes ---


# @router.get("/{beleg_nr}/mwst")
# def read_verkauf_mwst(beleg_nr: int, session: SessionDep) -> List[VerkaufMwstPublic]:
#     v = session.get(Verkauf, beleg_nr)
#     if not v:
#         raise HTTPException(status_code=404, detail="Verkauf not found")
#     return [VerkaufMwstPublic.model_validate(m) for m in (v.verkauf_mwst or [])]


# @router.post("/{beleg_nr}/mwst", response_model=List[VerkaufMwstPublic])
# def create_verkauf_mwst(beleg_nr: int, mwst: List[VerkaufMwstCreate], session: SessionDep):
#     v = session.get(Verkauf, beleg_nr)
#     if not v:
#         raise HTTPException(status_code=404, detail="Verkauf not found")
#     created = []
#     for m in mwst:
#         m_obj = VerkaufMwst.model_validate(m)
#         m_obj.beleg_nr = beleg_nr
#         session.add(m_obj)
#         created.append(m_obj)
#     session.commit()
#     for c in created:
#         session.refresh(c)
#     return [VerkaufMwstPublic.model_validate(c) for c in created]


## @router.delete("/{beleg_nr}/mwst/{mwst_satz}")
## def delete_verkauf_mwst(beleg_nr: int, mwst_satz: float, session: SessionDep):
##     key = (beleg_nr, mwst_satz)
##     stmt = select(VerkaufMwst).where(
##         VerkaufMwst.beleg_nr == beleg_nr,
##         VerkaufMwst.mwst_satz == mwst_satz,
##     )
##     row = session.exec(stmt).one_or_none()
##     if not row:
##         raise HTTPException(status_code=404, detail="VerkaufMwst not found")
##     session.delete(row)
##     session.commit()
##     return {"message": "VerkaufMwst deleted"}


# --- VerkaufDetails subroutes ---


# @router.get("/{beleg_nr}/details")
# def read_verkauf_details(beleg_nr: int, session: SessionDep) -> List[dict]:
#     v = session.get(Verkauf, beleg_nr)
#     if not v:
#         raise HTTPException(status_code=404, detail="Verkauf not found")
#     out = []
#     for d in (v.verkauf_details or []):
#         d_obj = VerkaufDetailsPublic.model_validate(d).model_dump(update={
#             "artikel_name": d.artikel.artikel_name if d.artikel else None,
#             "artikel_kurzname": d.artikel.kurzname if d.artikel else None,
#             "artikel_vk_preis": d.artikel.vk_preis if d.artikel else None,
#         })
#         out.append(d_obj)
#     return out


# @router.post("/{beleg_nr}/details", response_model=VerkaufDetailsPublic)
# def create_verkauf_detail(beleg_nr: int, detail: VerkaufDetailsCreate, session: SessionDep):
#     v = session.get(Verkauf, beleg_nr)
#     if not v:
#         raise HTTPException(status_code=404, detail="Verkauf not found")
#     d = VerkaufDetails.model_validate(detail)
#     d.vd_id = None
#     d.beleg_nr = beleg_nr
#     if d.position is None:
#         q = select(VerkaufDetails).where(VerkaufDetails.beleg_nr == beleg_nr)
#         existing = session.exec(q).all()
#         d.position = (max((e.position or 0) for e in existing) + 1) if existing else 1
#     session.add(d)
#     session.commit()
#     session.refresh(d)
#     # enrich with artikel info
#     d_out = VerkaufDetailsPublic.model_validate(d).model_dump(update={
#         "artikel_name": d.artikel.artikel_name if d.artikel else None,
#         "artikel_kurzname": d.artikel.kurzname if d.artikel else None,
#         "artikel_vk_preis": d.artikel.vk_preis if d.artikel else None,
#     })
#     return d_out


## @router.delete("/{beleg_nr}/details/{vd_id}")
## def delete_verkauf_detail(beleg_nr: int, vd_id: int, session: SessionDep):
##     d = session.get(VerkaufDetails, vd_id)
##     if not d or d.beleg_nr != beleg_nr:
##         raise HTTPException(status_code=404, detail="VerkaufDetails not found")
##     session.delete(d)
##     session.commit()
##     return {"message": "VerkaufDetails deleted"}


## @router.patch("/{beleg_nr}/details/{vd_id}", response_model=VerkaufDetailsPublic)
## def update_verkauf_detail(beleg_nr: int, vd_id: int, detail: VerkaufDetailsCreate, session: SessionDep):
##     d = session.get(VerkaufDetails, vd_id)
##     if not d or d.beleg_nr != beleg_nr:
##         raise HTTPException(status_code=404, detail="VerkaufDetails not found")
##     data = detail.model_dump(exclude_unset=True)
##     for k, v in data.items():
##         setattr(d, k, v)
##     session.add(d)
##     session.commit()
##     session.refresh(d)
##     d_out = VerkaufDetailsPublic.model_validate(d).model_dump(update={
##         "artikel_name": d.artikel.artikel_name if d.artikel else None,
##         "artikel_kurzname": d.artikel.kurzname if d.artikel else None,
##         "artikel_vk_preis": d.artikel.vk_preis if d.artikel else None,
##     })
##     return d_out