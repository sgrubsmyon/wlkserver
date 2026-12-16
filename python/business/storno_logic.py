"""Advanced storno (refund) logic."""
from __future__ import annotations

from contextlib import ExitStack
from datetime import datetime, timezone
from typing import Any, Optional

from .errors import DomainError, NotFoundError
from sqlmodel import Session, select

from ..models import (
    AbrechnungTag,
    Verkauf,
    VerkaufDetails,
    VerkaufMwst,
)
from ..repositories import storno_of
from .receipt import add_receipt_pdf
from .receipt_upload import kick_upload_worker
from .tse_signing import sign_receipt
from .vat_calculator import _to_decimal


def can_storno(verkauf: Verkauf, session: Optional[Session] = None) -> tuple[bool, str]:
    """Whether a receipt may be storniert, with the reason when it may not.

    Rejects missing receipts, stornos of stornos, receipts that already have a
    storno and receipts inside a completed Tagesabschluss. The last two checks
    need `session`.
    """
    if verkauf is None:
        return False, "Verkauf not found"
    if getattr(verkauf, "storno_von", None) is not None:
        return False, "Cannot storno a storno"
    if session is not None:
        existing = storno_of(session, verkauf.beleg_nr)
        if existing is not None:
            return False, "This Verkauf already has a storno"
        settled = session.exec(
            select(AbrechnungTag).where(
                AbrechnungTag.beleg_nr_von <= verkauf.beleg_nr,
                AbrechnungTag.beleg_nr_bis >= verkauf.beleg_nr,
            )
        ).first()
        if settled is not None:
            return False, (
                f"Verkauf {verkauf.beleg_nr} is already part of the completed "
                f"Tagesabschluss {settled.id} and can no longer be storniert"
            )
    return True, ""


def validate_storno(*args, **kwargs):
    """Load the original receipt and check `can_storno`.

    Raises `NotFoundError` when it does not exist and `DomainError` when it may
    not be storniert. Accepts session and receipt number in either order.
    """
    session = kwargs.get('session')
    beleg_nr = kwargs.get('beleg_nr')
    if session is None or beleg_nr is None:
        if len(args) >= 2:
            if isinstance(args[0], Session):
                session, beleg_nr = args[0], args[1]
            elif isinstance(args[1], Session):
                beleg_nr, session = args[0], args[1]
            else:
                beleg_nr, session = args[0], args[1]
    original = session.get(Verkauf, beleg_nr)
    if not original:
        raise NotFoundError(detail="Original Verkauf not found")
    ok, msg = can_storno(original, session)
    if not ok:
        raise DomainError(detail=msg)
    return original

def invert_detail(detail: VerkaufDetails, storno_beleg_nr: int) -> VerkaufDetails:
    """Mirror one sale position: negative quantity and negative price."""
    inv = VerkaufDetails(
        position=detail.position,
        stueckzahl=-detail.stueckzahl,
        ges_preis=-detail.ges_preis if detail.ges_preis is not None else None,
        mwst_satz=detail.mwst_satz,
        beleg_nr=storno_beleg_nr,
        artikel_id=detail.artikel_id,
        rabatt_id=detail.rabatt_id,
    )
    return inv


def invert_mwst(mwst: VerkaufMwst, storno_beleg_nr: int) -> VerkaufMwst:
    """Mirror one VAT row: negative net and tax amounts."""
    inv = VerkaufMwst(
        beleg_nr=storno_beleg_nr,
        mwst_satz=mwst.mwst_satz,
        mwst_netto=-mwst.mwst_netto,
        mwst_betrag=-mwst.mwst_betrag,
    )
    return inv


def create_storno(*args, **kwargs):
    """Insert the reversing receipt (details and VAT rows inverted).

    The new receipt copies the original payment mode and points back via
    `storno_von`. `commit=False` keeps it in the caller's transaction; the
    caller then books the cash payout in the same transaction. Rolls back on
    any error so no half-written storno remains.
    """
    session = kwargs.get("session")
    beleg_nr = kwargs.get("beleg_nr")
    if session is None or beleg_nr is None:
        if len(args) >= 2:
            if isinstance(args[0], Session):
                session, beleg_nr = args[0], args[1]
            elif isinstance(args[1], Session):
                beleg_nr, session = args[0], args[1]
            else:
                session, beleg_nr = args[0], args[1]
    user_id = kwargs.get("user_id")
    terminal_id = kwargs.get("terminal_id")
    # `commit=False` lets the caller (the storno endpoint) book the whole storno -
    # receipt, voucher/installment reversal and cash payout - in one transaction.
    commit = kwargs.get("commit", True)
    original = validate_storno(beleg_nr, session)
    # The storno receipt mirrors the original payment mode (Java
    # HeutigeRechnungen.insertStornoIntoVerkauf: ec_zahlung = !zahlMod.equals("Bar")).
    # Whether the customer is paid out in cash is decided by the caller.
    storno_sale = Verkauf(
        verkaufsdatum=datetime.now(timezone.utc),
        ec_zahlung=original.ec_zahlung,
        kunde_gibt=None,
        storno_von=beleg_nr,
        user_id=user_id,
        terminal_id=terminal_id,
    )
    storno_sale.beleg_nr = None
    session.add(storno_sale)
    try:
        session.flush()  # assigns the new beleg_nr without committing
        for d in original.verkauf_details or []:
            session.add(invert_detail(d, storno_sale.beleg_nr))
        for m in original.verkauf_mwst or []:
            session.add(invert_mwst(m, storno_sale.beleg_nr))
        add_receipt_pdf(session, storno_sale.beleg_nr, storno_sale.verkaufsdatum)
        session.flush()
        if commit:
            session.commit()
            session.refresh(storno_sale)
    except Exception:
        # never leave a half-written storno behind
        session.rollback()
        raise
    return storno_sale


# voucher/installment handling hooks (placeholders for integration)
def handle_storno_voucher(session: Session, original: Verkauf, commit: bool = True) -> None:
    """Reverse voucher side-effects caused by the sale (best-effort)."""
    from datetime import datetime, timezone
    from ..models import (
        Gutschein,
        VerkaufDetails,
    )
    from sqlmodel import select
    vd_ids = [d.vd_id for d in (original.verkauf_details or []) if d.vd_id is not None]
    if not vd_ids:
        return
    gutscheine = session.exec(
        select(Gutschein).where(Gutschein.gutschein_in_vd_id.in_(vd_ids))
    ).all()
    for g in gutscheine:
        # Cancel the voucher by creating a new entry with restbetrag 0
        new_g = Gutschein(
            gutschein_nr=g.gutschein_nr,
            datum=datetime.now(timezone.utc),
            gutschein_in_vd_id=g.gutschein_in_vd_id,
            einloesung_in_vd_id=None,
            restbetrag=0.0,
        )
        new_g.gutschein_id = None
        session.add(new_g)
    if gutscheine and commit:
        session.commit()


def handle_storno_installment(session: Session, original: Verkauf, commit: bool = True) -> None:
    """Reverse installment (Anzahlung) handling: resolve open installments against storno."""
    from datetime import datetime, timezone
    from ..models import Anzahlung
    from sqlmodel import select
    open_anz = session.exec(
        select(Anzahlung).where(
            Anzahlung.anzahlung_in_beleg_nr == original.beleg_nr,
            Anzahlung.aufloesung_in_beleg_nr.is_(None),
        )
    ).all()
    # Find the storno sale created for original
    from ..models import Verkauf
    storno_sale = storno_of(session, original.beleg_nr)
    target_nr = storno_sale.beleg_nr if storno_sale is not None else original.beleg_nr
    for a in open_anz:
        new_a = Anzahlung(
            datum=datetime.now(timezone.utc),
            anzahlung_in_beleg_nr=a.anzahlung_in_beleg_nr,
            aufloesung_in_beleg_nr=target_nr,
        )
        new_a.anzahlung_id = None
        session.add(new_a)
    if open_anz and commit:
        session.commit()


create_storno_sale = create_storno
storno_verkauf_logic = create_storno


def storno_sale(
    session: Session,
    beleg_nr: int,
    user_id=None,
    cash_refund: bool = True,
    terminal_id=None,
) -> Verkauf:
    """Storno a receipt: reversing receipt, voucher/installment reversal, cash payout.

    The shop can only refund in cash (Java `HeutigeRechnungen.insertStornoIntoTSE`
    sends "Bar" even for EC sales), so the payout happens for cash and EC sales
    unless `cash_refund` says the card was not charged.
    """
    from .cash_register import (
        KASSENSTAND_LOCK,
        update_kassenstand_for_sale,
    )
    from .voucher_logic import VOUCHER_LOCK

    original = session.get(Verkauf, beleg_nr)
    if not original:
        raise NotFoundError(detail="Verkauf not found")
    payout_cash = (not original.ec_zahlung) or cash_refund
    try:
        # The whole storno is one transaction: receipt, voucher and installment
        # reversals, cash payout. Lock order matches the sale (voucher, then
        # Kassenstand).
        with ExitStack() as locks:
            locks.enter_context(VOUCHER_LOCK)
            if payout_cash:
                locks.enter_context(KASSENSTAND_LOCK)
            storno = create_storno(
                session, beleg_nr, user_id=user_id, terminal_id=terminal_id, commit=False
            )
            handle_storno_voucher(session, original, commit=False)
            handle_storno_installment(session, original, commit=False)
            if payout_cash:
                update_kassenstand_for_sale(
                    session=session,
                    beleg_nr=storno.beleg_nr,
                    kommentar="Storno",
                    commit=False,
                    lock=False,
                )
            session.commit()
    except Exception:
        session.rollback()
        raise

    # Sign the storno receipt like the original sale (Java
    # `HeutigeRechnungen.insertStornoIntoTSE`). Signed after the commit: the
    # signature needs the receipt number. The refund is always sent as cash.
    gross = {
        row.mwst_satz: _to_decimal(row.mwst_netto) + _to_decimal(row.mwst_betrag)
        for row in session.exec(
            select(VerkaufMwst).where(VerkaufMwst.beleg_nr == storno.beleg_nr)
        ).all()
    }
    sign_receipt(session, storno.beleg_nr, gross, False, user_id, terminal_id=terminal_id)  # refund always "Bar"
    kick_upload_worker()
    return storno


__all__ = [
    "can_storno",
    "validate_storno",
    "invert_detail",
    "invert_mwst",
    "create_storno",
    "create_storno_sale",
    "storno_verkauf_logic",
    "storno_sale",
    "handle_storno_voucher",
    "handle_storno_installment",
]
