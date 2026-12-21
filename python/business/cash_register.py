"""Cash register (Kasse/Kassenstand) business logic."""
from __future__ import annotations

import threading
from contextlib import nullcontext
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_FLOOR
from typing import Any, Mapping, Optional

from .errors import DomainError, NotFoundError
from sqlmodel import Session, select
from sqlalchemy import and_, func, or_
from sqlalchemy.orm import aliased

from ..models import (
    Artikel,
    Kassenstand,
    Verkauf,
    VerkaufDetails,
    VerkaufMwst,
)
from ..repositories import latest_kassenstand, open_receipt_range, sales_between
from .. import config
from .vat_calculator import _to_decimal
EC_THRESHOLD = Decimal("10.00")

CENT = Decimal("0.01")
# Euro denominations, Java `BaseClass.muenz_werte`/`schein_werte`.
COIN_DENOMINATIONS = (
    Decimal("0.01"), Decimal("0.02"), Decimal("0.05"), Decimal("0.10"),
    Decimal("0.20"), Decimal("0.50"), Decimal("1.00"), Decimal("2.00"),
)
NOTE_DENOMINATIONS = (
    Decimal("5.00"), Decimal("10.00"), Decimal("20.00"),
    Decimal("50.00"), Decimal("100.00"), Decimal("200.00"),
)
SMALLEST_NOTE = NOTE_DENOMINATIONS[0]

# Internal product groups (Intern, Rabatt*, Gutschein, Pfand) never count as
# retouren; Java `prepareStmtRetouren` excludes (1, 6, 7, 8).
INTERN_PRODUKTGRUPPEN = (1, 2, 3, 4, 5, 6, 7, 8)

# Balance updates are read-modify-write; serialize them in this process and lock
# the balance row on databases that support SELECT ... FOR UPDATE (MariaDB).
KASSENSTAND_LOCK = threading.Lock()

def _resolve(a, b):
    """Return arguments as `(session, value)` regardless of their order."""
    from sqlmodel import Session as S
    if isinstance(a, S) and not isinstance(b, S):
        return a, b
    if isinstance(b, S) and not isinstance(a, S):
        return b, a
    return a, b


def get_current_kassenstand(session: Session) -> Optional[Kassenstand]:
    """Latest `kassenstand` row, or None while no cash entry exists."""
    return latest_kassenstand(session)


def get_current_balance(session: Session) -> Decimal:
    """Current drawer balance (`neuer_kassenstand`), 0 when there is no entry."""
    ks = get_current_kassenstand(session)
    if ks is None:
        return Decimal("0")
    return _to_decimal(ks.neuer_kassenstand) or Decimal("0")


def calculate_change(total: Any, kunde_gibt: Any) -> Decimal:
    """Change to hand back: `kunde_gibt - total`, rounded to cents."""
    t = _to_decimal(total) or Decimal("0")
    k = _to_decimal(kunde_gibt) or Decimal("0")
    return (k - t).quantize(Decimal("0.01"))


def ec_payment_threshold_check(total: Any, ec_zahlung: bool) -> Optional[str]:
    """Warning text when an EC payment is below `EC_THRESHOLD`, else None."""
    t = _to_decimal(total) or Decimal("0")
    if ec_zahlung and t < EC_THRESHOLD:
        return "Gesamtbetrag liegt unter 10,00 EUR bei EC-Zahlung"
    return None


def validate_balance_change(alter, neuer, entnahme: bool = False) -> Decimal:
    """Validate a new cash balance against the previous one.

    An Entnahme (cash withdrawal) must lower the balance and must not exceed
    the cash in the drawer. Regular sales/storno entries may go negative, which
    mirrors the Java POS (a refund can exceed the current balance).
    """
    previous = _to_decimal(alter) or Decimal("0")
    new = _to_decimal(neuer) or Decimal("0")
    if entnahme:
        if new > previous:
            raise DomainError(detail="Entnahme must not increase the Kassenstand")
        if new < 0:
            raise DomainError(detail="Entnahme exceeds the current Kassenstand")
    return new


def drawer_targets() -> tuple[Decimal, Decimal]:
    """Configured target drawer stock in coins and notes (EUR).

    Mirrors `bc.sollMuenzKassenstand` / `bc.sollScheinKassenstand` of the Java
    config (`SOLL_MUENZ_KASSENSTAND`, `SOLL_SCHEIN_KASSENSTAND`, 50/100 by default).
    """
    def read(name: str, default: str) -> Decimal:
        """Read one configured amount; raise ValueError if it is not cent-exact."""
        raw = config.env(name, default)
        try:
            value = Decimal(str(raw).strip())
        except InvalidOperation:
            raise ValueError(f"Invalid {name} {raw!r}; expected an amount in EUR")
        if value < 0 or value % CENT:
            raise ValueError(f"Invalid {name} {raw!r}; expected a non-negative cent amount")
        return value

    return read("SOLL_MUENZ_KASSENSTAND", "50.00"), read("SOLL_SCHEIN_KASSENSTAND", "100.00")


def _whole_notes(amount: Decimal, rounding: str) -> Decimal:
    """Largest whole-note amount within `amount`, rounded up or down as given."""
    return (amount / SMALLEST_NOTE).to_integral_value(rounding=rounding) * SMALLEST_NOTE


def kassenstand_reset_suggestion(counts: Mapping[Decimal, int]) -> dict:
    """How to bring the counted cash drawer back to its target stock.

    Mirrors `KassenstandZuruecksetzenDialog.showHeader` of the Java POS, but
    derives both buckets instead of branching on the sign of the net difference,
    so an under-filled drawer (negative `entnahme`) with a wrong coin/note split
    is covered as well.

    `counts` maps denomination -> counted pieces (missing denominations count 0).
    `tausch` is the amount moved between the buckets: positive = notes to coins,
    negative = coins to notes. `scheine_delta` / `muenzen_delta` are the remaining
    signed changes of each bucket: positive = take from the spare-change till,
    negative = remove from the drawer. Applying `tausch` first and then both
    deltas always ends at the target stock.
    """
    unknown = set(counts) - set(COIN_DENOMINATIONS) - set(NOTE_DENOMINATIONS)
    if unknown:
        raise DomainError(
            detail=f"Unknown denomination(s): {', '.join(sorted(str(u) for u in unknown))}",
        )
    soll_muenzen, soll_scheine = drawer_targets()
    coins = sum((wert * counts.get(wert, 0) for wert in COIN_DENOMINATIONS), Decimal("0"))
    notes = sum((wert * counts.get(wert, 0) for wert in NOTE_DENOMINATIONS), Decimal("0"))

    # Per-bucket needs: positive = add, negative = remove.
    need_notes = soll_scheine - notes
    need_coins = soll_muenzen - coins
    tausch = Decimal("0")
    if need_notes <= 0 <= need_coins:
        # notes over, coins short: only whole notes can be exchanged, the cents
        # remainder stays a coin removal
        tausch = min(-need_notes, _whole_notes(need_coins, ROUND_CEILING))
    elif need_notes >= 0 >= need_coins:
        # notes short, coins over: the exchanged notes come from the spare till,
        # but the coins handed over must exist in the drawer
        tausch = -_whole_notes(min(need_notes, -need_coins), ROUND_FLOOR)

    soll = soll_scheine + soll_muenzen
    counted = notes + coins
    cent = lambda value: value.quantize(CENT)
    return {
        "soll_scheine": cent(soll_scheine),
        "soll_muenzen": cent(soll_muenzen),
        "soll_kassenstand": cent(soll),
        "gezaehlt_scheine": cent(notes),
        "gezaehlt_muenzen": cent(coins),
        "gezaehlt_kassenstand": cent(counted),
        "entnahme": cent(counted - soll),
        "tausch": cent(tausch),
        "scheine_delta": cent(need_notes + tausch),
        "muenzen_delta": cent(need_coins - tausch),
    }


def update_kassenstand_for_sale(*args, **kwargs) -> Kassenstand:
    """Append a cash entry for a receipt: previous balance plus the receipt total.

    The balance is read-modify-write, so the call holds `KASSENSTAND_LOCK` and
    locks the latest row `FOR UPDATE` where the database supports it. Raises
    `NotFoundError` when the receipt does not exist, and `DomainError` from
    `validate_balance_change` for an invalid Entnahme.

    `commit=False` keeps the row in the caller's transaction; the caller must
    then hold `KASSENSTAND_LOCK` until its commit (pass `lock=False` only inside
    that lock).
    """
    session = kwargs.get('session')
    beleg_nr = kwargs.get('beleg_nr')
    if session is None or beleg_nr is None:
        if len(args) >= 2:
            session, beleg_nr = _resolve(args[0], args[1])
        elif len(args) == 1:
            session = args[0]
    manuell = kwargs.get('manuell', False)
    entnahme = kwargs.get('entnahme', False)
    kommentar = kwargs.get('kommentar', None)
    buchungsdatum = kwargs.get('buchungsdatum', None)
    # `commit=False` lets the caller commit the whole sale in one transaction;
    # it must keep `KASSENSTAND_LOCK` (pass `lock=False` only inside it) so the
    # read-modify-write stays serialized until that commit.
    commit = kwargs.get('commit', True)
    lock = kwargs.get('lock', True)
    with (KASSENSTAND_LOCK if lock else nullcontext()):
        v = session.get(Verkauf, beleg_nr)
        if v is None:
            raise NotFoundError(detail="Verkauf not found")
        # total price = sum of detail ges_preis
        total = Decimal("0")
        for d in (v.verkauf_details or []):
            if d.ges_preis is not None:
                total += _to_decimal(d.ges_preis) or Decimal("0")
        last = latest_kassenstand(session, for_update=True)
        alter = _to_decimal(last.neuer_kassenstand) if last is not None else Decimal("0")
        alter = alter or Decimal("0")
        neuer = (alter + total).quantize(Decimal("0.01"))
        validate_balance_change(alter, neuer, entnahme)
        new_ks = Kassenstand(
            buchungsdatum=buchungsdatum if buchungsdatum is not None else (v.verkaufsdatum if v.verkaufsdatum is not None else datetime.now(timezone.utc)),
            neuer_kassenstand=float(neuer),
            manuell=manuell,
            entnahme=entnahme,
            beleg_nr=beleg_nr,
            kommentar=kommentar,
        )
        new_ks.kassenstand_id = None
        session.add(new_ks)
        session.flush()
        if commit:
            session.commit()
            session.refresh(new_ks)
    return new_ks



def process_payment(total, ec_zahlung=False, kunde_gibt=None):
    """Process a payment and return (change, warning)."""
    t = _to_decimal(total) or Decimal("0")
    warning = ec_payment_threshold_check(t, bool(ec_zahlung))
    change = calculate_change(t, kunde_gibt) if kunde_gibt is not None else Decimal("0.00")
    return change, warning


def last_settlement(session: Session):
    """Most recent Tagesabschluss row, or None when the day is still open."""
    from ..models import AbrechnungTag
    return session.exec(select(AbrechnungTag).order_by(AbrechnungTag.id.desc()).limit(1)).first()


def open_period_range(session: Session):
    """Receipt-number range since the last Tagesabschluss (None if no open sales)."""
    last = last_settlement(session)
    return open_receipt_range(session, last.beleg_nr_bis if last is not None else 0)


def aggregate_period(session: Session, von: int, bis: int) -> dict:
    """Aggregate sales of a receipt range for the Tagesabschluss.

    Mirrors the Java queries: VAT net/tax per rate from `verkauf_mwst`,
    `bar_brutto` from the detail prices of cash (non-EC) receipts only, plus the
    separate storno (original amounts) and retouren reporting.
    """
    sales = sales_between(session, von, bis)

    stornoed_numbers = {v.storno_von for v in sales if v.storno_von is not None}
    storno_summe = 0.0
    retouren_summe = 0.0
    for v in sales:
        if v.beleg_nr in stornoed_numbers:
            # report the amounts of the cancelled original receipts (positive)
            for m in v.verkauf_mwst or []:
                storno_summe += (m.mwst_netto or 0) + (m.mwst_betrag or 0)
        if v.storno_von is None:
            for d in v.verkauf_details or []:
                if d.stueckzahl is not None and d.stueckzahl < 0 and d.ges_preis is not None:
                    retouren_summe += d.ges_preis

    mwst_map = {}
    for v in sales:
        for m in v.verkauf_mwst or []:
            entry = mwst_map.setdefault(m.mwst_satz, {"netto": 0.0, "betrag": 0.0, "bar": 0.0})
            entry["netto"] += m.mwst_netto
            entry["betrag"] += m.mwst_betrag
    # Storno/retour receipts have negative ges_preis and are included (nets out).
    for v in sales:
        if v.ec_zahlung:
            continue
        for d in v.verkauf_details or []:
            if d.mwst_satz is None or d.ges_preis is None:
                continue
            entry = mwst_map.setdefault(d.mwst_satz, {"netto": 0.0, "betrag": 0.0, "bar": 0.0})
            entry["bar"] += d.ges_preis

    return {
        "sales": sales,
        "storno_summe": storno_summe,
        "retouren_summe": retouren_summe,
        "mwst_map": mwst_map,
        "cash_sales": [v for v in sales if not v.ec_zahlung],
        "ec_sales": [v for v in sales if v.ec_zahlung],
    }


def storno_retouren_by_rate(session: Session, von: int, bis: int) -> dict[float, dict[str, float]]:
    """Cancelled receipts and returned articles per VAT rate.

    Mirrors the Java `prepareStmtStornos`/`prepareStmtRetouren` queries: "Storno"
    is the VAT amount of the cancelled original receipts of the range (positive),
    "Retouren" the value (VK price) of the articles taken back via "Rückgabe"
    (negative, like the receipt). A return is a line for a real article with a
    negative quantity (Java POS) or a negative total (API); internal articles
    (Rabatt, Gutschein, Pfand, ...) do not count.
    """
    werte: dict[float, dict[str, float]] = {}

    def eintrag(satz) -> dict[str, float]:
        return werte.setdefault(float(satz), {"storno": 0.0, "retouren": 0.0})

    storniert = select(Verkauf.storno_von).where(Verkauf.storno_von.is_not(None))
    for satz, summe in session.exec(
        select(
            VerkaufMwst.mwst_satz,
            func.sum(VerkaufMwst.mwst_netto + VerkaufMwst.mwst_betrag),
        )
        .where(
            VerkaufMwst.beleg_nr.in_(storniert),
            VerkaufMwst.beleg_nr >= von,
            VerkaufMwst.beleg_nr <= bis,
        )
        .group_by(VerkaufMwst.mwst_satz)
    ).all():
        eintrag(satz)["storno"] = float(summe or 0)

    for satz, summe in session.exec(
        select(VerkaufDetails.mwst_satz, func.sum(VerkaufDetails.ges_preis))
        .join(Verkauf, Verkauf.beleg_nr == VerkaufDetails.beleg_nr)
        .outerjoin(Artikel, Artikel.artikel_id == VerkaufDetails.artikel_id)
        .where(
            Verkauf.beleg_nr >= von,
            Verkauf.beleg_nr <= bis,
            Verkauf.storno_von.is_(None),
            or_(
                VerkaufDetails.stueckzahl < 0,
                and_(VerkaufDetails.ges_preis < 0, VerkaufDetails.position.is_not(None)),
            ),
            or_(
                Artikel.produktgruppen_id.is_(None),
                Artikel.produktgruppen_id.notin_(INTERN_PRODUKTGRUPPEN),
            ),
        )
        .group_by(VerkaufDetails.mwst_satz)
    ).all():
        eintrag(satz)["retouren"] = float(summe or 0)
    return werte


def cash_withdrawals(
    session: Session,
    last_kassenstand_id: int | None = None,
    bis_kassenstand_id: int | None = None,
) -> float:
    """Sum of Entnahmen since the previous settlement, reported negative.

    Like the Java POS (`prepareStmtEntnahmen`): each withdrawal is
    `neuer_kassenstand` minus the balance before it, summed into a negative
    amount (the drawer got smaller). The closing "Tagesabschluss" reset is no
    Entnahme (`entnahme = FALSE`), so it never counts.
    `bis_kassenstand_id` limits it to a closed settlement's own balance entry, so
    the Abrechnungen page can show the Entnahmen of that period.

    Only the Entnahme rows are fetched; the balance before each one comes from a
    correlated subquery (loading the whole ledger per settlement took seconds).
    """
    eintrag = aliased(Kassenstand)
    davor = aliased(Kassenstand)
    basis = (
        select(davor.neuer_kassenstand)
        .where(davor.kassenstand_id < eintrag.kassenstand_id)
        .order_by(davor.kassenstand_id.desc())
        .limit(1)
        .scalar_subquery()
    )
    selection = select(
        func.sum(eintrag.neuer_kassenstand - func.coalesce(basis, float(get_current_balance(session))))
    ).where(eintrag.entnahme.is_(True))
    if last_kassenstand_id is not None:
        selection = selection.where(eintrag.kassenstand_id > last_kassenstand_id)
    if bis_kassenstand_id is not None:
        selection = selection.where(eintrag.kassenstand_id <= bis_kassenstand_id)
    return float(session.exec(selection).one() or 0)


def end_of_day_procedure(session: Session) -> dict:
    """Read-only preview of the open Tagesabschluss (nothing is written).

    Same calculation as `POST /abrechnung/tag`, so the cashier can compare the
    expected drawer with the counted cash before closing the day.
    """
    last = last_settlement(session)
    current_balance = get_current_balance(session)
    entnahmen = cash_withdrawals(
        session, last.kassenstand_id if last is not None else None
    )
    period = open_period_range(session)
    if period is None:
        return {
            "open": False,
            "beleg_nr_von": None,
            "beleg_nr_bis": None,
            "sales": 0,
            "cash_sales": 0,
            "ec_sales": 0,
            "stornos": 0,
            "storno_summe": 0.0,
            "retouren_summe": 0.0,
            "mwst": [],
            "current_balance": float(current_balance),
            "entnahmen": round(entnahmen, 2),
            "expected_balance": float(current_balance),
        }

    von, bis = period
    agg = aggregate_period(session, von, bis)
    storno_retouren = storno_retouren_by_rate(session, von, bis)
    return {
        "open": True,
        "beleg_nr_von": von,
        "beleg_nr_bis": bis,
        "sales": len(agg["sales"]),
        "cash_sales": len(agg["cash_sales"]),
        "ec_sales": len(agg["ec_sales"]),
        "stornos": sum(1 for v in agg["sales"] if v.storno_von is not None),
        "storno_summe": round(agg["storno_summe"], 2),
        "retouren_summe": round(agg["retouren_summe"], 2),
        "mwst": [
            {
                "mwst_satz": satz,
                "mwst_netto": round(values["netto"], 2),
                "mwst_betrag": round(values["betrag"], 2),
                "bar_brutto": round(values["bar"], 2),
                "storno": round(storno_retouren.get(satz, {}).get("storno", 0.0), 2),
                "retouren": round(storno_retouren.get(satz, {}).get("retouren", 0.0), 2),
            }
            for satz, values in sorted(agg["mwst_map"].items())
        ],
        "current_balance": float(current_balance),
        "entnahmen": round(entnahmen, 2),
        # the ledger balance already contains all cash movements of the period
        "expected_balance": float(current_balance),
    }


# aliases
get_aktuell = get_current_kassenstand
get_current = get_current_kassenstand
retrieve_kassenstand = get_current_balance
cash_register_update_for_sale = update_kassenstand_for_sale


__all__ = [
    "get_current_kassenstand",
    "get_current_balance",
    "calculate_change",
    "ec_payment_threshold_check",
    "update_kassenstand_for_sale",
    "validate_balance_change",
    "drawer_targets",
    "kassenstand_reset_suggestion",
    "last_settlement",
    "open_period_range",
    "aggregate_period",
    "cash_withdrawals",
    "end_of_day_procedure",
    "EC_THRESHOLD",
]
