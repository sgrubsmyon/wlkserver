"""Sale creation workflow helpers."""
from __future__ import annotations

from contextlib import ExitStack
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP

from .errors import DomainError
from sqlmodel import Session, select

from ..models import (
    Anzahlung,
    AnzahlungDetails,
    Artikel,
    Gutschein,
    Mwst,
    Rabattaktion,
    Verkauf,
    VerkaufDetails,
    VerkaufMwst,
)
from ..schemas import (
    VerkaufDetailsCreate,
)
from ..repositories import voucher_rows
from .cash_register import (
    EC_THRESHOLD,
    KASSENSTAND_LOCK,
    ec_payment_threshold_check,
    process_payment,
    update_kassenstand_for_sale,
)
from .receipt import add_receipt_pdf
from .receipt_upload import kick_upload_worker
from .special_artikel import SPECIAL_ARTIKEL
from .tse_signing import get_open_transaction, sign_receipt
from .vat_calculator import calculate_mwst_values_in_beleg
from .voucher_logic import VOUCHER_LOCK, next_gutschein_nr, redeem_voucher

CENT = Decimal("0.01")


def _resolve(a, b):
    """Return arguments as `(session, value)` regardless of their order."""
    if isinstance(a, Session) and not isinstance(b, Session):
        return a, b
    if isinstance(b, Session) and not isinstance(a, Session):
        return b, a
    return a, b


def _field(detail, name, default=None):
    """Read a detail field from a model instance or a plain dict."""
    value = getattr(detail, name, None)
    if value is None and isinstance(detail, dict):
        value = detail.get(name)
    return default if value is None else value


def validate_detail(*args, **kwargs):
    """Reject a position with zero quantity or unknown article/discount ids.

    Accepts the detail as first argument or as `detail=` keyword, with the
    session in either order. Raises `DomainError`; without a session only the
    quantity is checked.
    """
    detail = kwargs.get("detail")
    session = kwargs.get("session")
    if detail is None and len(args) >= 1:
        # guess: if first is Session, second detail
        if len(args) >= 2 and isinstance(args[0], Session):
            session, detail = args[0], args[1]
        else:
            detail = args[0]
            session = args[1] if len(args) > 1 else session
    stueckzahl = _field(detail, "stueckzahl", 1)
    if stueckzahl == 0:
        raise DomainError(detail="stueckzahl must not be zero")
    if session is None:
        return
    artikel_id = _field(detail, "artikel_id")
    if artikel_id is not None and session.get(Artikel, artikel_id) is None:
        raise DomainError(detail=f"Artikel {artikel_id} not found")
    rabatt_id = _field(detail, "rabatt_id")
    if rabatt_id is not None and session.get(Rabattaktion, rabatt_id) is None:
        raise DomainError(detail=f"Rabattaktion {rabatt_id} not found")


def determine_mwst_satz(*args, **kwargs):
    """VAT rate of a position: the article's product group, else the given rate.

    Returns None when neither the article nor the detail yields a rate.
    """
    session = kwargs.get("session")
    detail = kwargs.get("detail")
    if session is None or detail is None:
        if len(args) >= 2:
            session, detail = _resolve(args[0], args[1])
        elif len(args) == 1:
            detail = args[0]
    artikel_id = getattr(detail, "artikel_id", None)
    if artikel_id is None and isinstance(detail, dict):
        artikel_id = detail.get("artikel_id")
    if artikel_id is not None and session is not None:
        artikel = session.get(Artikel, artikel_id)
        if artikel is not None:
            pg = artikel.produktgruppe
            if pg is not None and pg.mwst_id is not None:
                mwst = session.get(Mwst, pg.mwst_id)
                if mwst is not None and mwst.mwst_satz is not None:
                    return float(mwst.mwst_satz)
    mwst_satz = getattr(detail, "mwst_satz", None)
    if mwst_satz is None and isinstance(detail, dict):
        mwst_satz = detail.get("mwst_satz")
    return mwst_satz


def _rabatt_matches(rabatt: Rabattaktion, artikel: Artikel) -> bool:
    """True if the action targets the article directly or its product group.

    Mirrors the Java POS group matching: a NULL sub/subsub id acts as a wildcard
    so an action can be attached to a higher-level group.
    """
    if rabatt.artikel_id is not None:
        return rabatt.artikel_id == artikel.artikel_id
    if rabatt.produktgruppen_id is None:
        return False
    pg = artikel.produktgruppe
    action_pg = rabatt.produktgruppe
    if pg is None or action_pg is None:
        return False
    if action_pg.toplevel_id != pg.toplevel_id:
        return False
    if action_pg.sub_id is not None and action_pg.sub_id != pg.sub_id:
        return False
    if action_pg.subsub_id is not None and action_pg.subsub_id != pg.subsub_id:
        return False
    return True


def _active_rabattaktionen(session: Session, artikel: Artikel, rabatt_id=None):
    """Discount actions to apply: an explicit one, or all currently active ones.

    Automatic selection mirrors the Java POS (`Kassieren.checkForRabatt`): the
    action must be within its `von..bis` window and target the article or its
    product group.
    """
    now = datetime.now(timezone.utc)
    if rabatt_id is not None:
        rabatt = session.get(Rabattaktion, rabatt_id)
        if rabatt is None:
            raise DomainError(detail=f"Rabattaktion {rabatt_id} not found")
        if rabatt.von is not None and rabatt.von > now:
            raise DomainError(detail="Rabattaktion is not active yet")
        if rabatt.bis is not None and rabatt.bis < now:
            raise DomainError(detail="Rabattaktion has expired")
        if not _rabatt_matches(rabatt, artikel):
            raise DomainError(detail="Rabattaktion does not apply to this article")
        return [rabatt]

    rows = session.exec(
        select(Rabattaktion)
        .where(
            Rabattaktion.von <= now,
            (Rabattaktion.bis.is_(None)) | (Rabattaktion.bis >= now),
        )
        .order_by(Rabattaktion.rabatt_id)
    ).all()
    return [r for r in rows if _rabatt_matches(r, artikel)]


def _apply_rabattaktionen(base_unit, stueckzahl, aktionen):
    """Line price and one discount amount per action.

    Java order (`Kassieren.checkForRabatt`): absolute, relative, free items,
    quantity-relative. Each stage works on the unit price left by the previous
    one. The return value is `(net_total, [(action, reduction), ...])`; each
    reduction becomes its own RABATT position, like Java `addRabattRow`.
    """
    qty = Decimal(str(stueckzahl))
    unit = Decimal(str(base_unit))
    per_action = {}

    def add(r, amount):
        """Accumulate the reduction of one action (one RABATT line per action)."""
        if amount:
            per_action.setdefault(r.rabatt_id, [r, Decimal("0")])[1] += amount

    for r in aktionen:
        if r.rabatt_absolut is not None:
            add(r, qty * Decimal(str(r.rabatt_absolut)))
            unit -= Decimal(str(r.rabatt_absolut))
    for r in aktionen:
        if r.rabatt_relativ is not None:
            add(r, qty * Decimal(str(r.rabatt_relativ)) * unit)
            unit -= Decimal(str(r.rabatt_relativ)) * unit
    for r in aktionen:
        if (r.mengenrabatt_schwelle and r.mengenrabatt_anzahl_kostenlos
                and stueckzahl >= r.mengenrabatt_schwelle):
            free = (stueckzahl // r.mengenrabatt_schwelle) * r.mengenrabatt_anzahl_kostenlos
            add(r, free * unit)
    for r in aktionen:
        if (r.mengenrabatt_relativ is not None and r.mengenrabatt_schwelle
                and stueckzahl >= r.mengenrabatt_schwelle):
            add(r, qty * Decimal(str(r.mengenrabatt_relativ)) * unit)
            unit -= Decimal(str(r.mengenrabatt_relativ)) * unit

    reductions = [(r, amount.quantize(CENT, rounding=ROUND_HALF_UP))
                  for r, amount in per_action.values()]
    total = qty * Decimal(str(base_unit)) - sum((amount for _, amount in reductions), Decimal("0"))
    if total < 0:
        raise DomainError(detail="Rabattaktion exceeds the line price")
    return total.quantize(CENT, rounding=ROUND_HALF_UP), reductions


def determine_ges_preis(*args, **kwargs):
    """Total line price of a position.

    An explicit `ges_preis` wins; otherwise the article's fixed `vk_preis` is
    multiplied by the quantity, with active discount actions applied. Returns
    None for variable-price articles or an unknown article.
    """
    session = kwargs.get("session")
    detail = kwargs.get("detail")
    if session is None or detail is None:
        if len(args) >= 2:
            session, detail = _resolve(args[0], args[1])
        elif len(args) == 1:
            detail = args[0]
    artikel_id = _field(detail, "artikel_id")
    stueckzahl = _field(detail, "stueckzahl", 1)
    ges_preis = _field(detail, "ges_preis")
    if ges_preis is not None:
        return float(ges_preis)
    if artikel_id is not None and session is not None:
        artikel = session.get(Artikel, artikel_id)
        if artikel is not None and not getattr(artikel, "variabler_preis", False) and artikel.vk_preis is not None:
            if stueckzahl <= 0:
                return float((Decimal(str(artikel.vk_preis)) * Decimal(str(stueckzahl))).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP))
            aktionen = _active_rabattaktionen(session, artikel, _field(detail, "rabatt_id"))
            if aktionen:
                return float(_apply_rabattaktionen(artikel.vk_preis, stueckzahl, aktionen)[0])
            return float((Decimal(str(artikel.vk_preis)) * Decimal(str(stueckzahl))).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP))
    return None


def prepare_detail(*args, **kwargs):
    """Normalize one input position into a `VerkaufDetails` row.

    Fills a missing VAT rate from the article, derives the price when none is
    given, and attaches the automatically matching discount action (only when
    exactly one applies). Missing values default to 0 / 1.
    """
    session = kwargs.get("session")
    detail = kwargs.get("detail")
    if session is None or detail is None:
        if len(args) >= 2:
            session, detail = _resolve(args[0], args[1])
        elif len(args) == 1:
            detail = args[0]
    # Normalize to a dict so we can derive missing fields uniformly.
    if isinstance(detail, dict):
        data = detail
    elif hasattr(detail, "model_dump"):
        data = {k: v for k, v in detail.model_dump().items() if v is not None}
    else:
        data = {}

    stueckzahl = data.get("stueckzahl", 1)
    mwst_satz = data.get("mwst_satz")
    ges_preis = data.get("ges_preis")
    explicit_price = ges_preis is not None

    if mwst_satz is None:
        derived = determine_mwst_satz(session, data) if session is not None else determine_mwst_satz(data)
        if derived is not None:
            mwst_satz = derived
    if ges_preis is None:
        derived = determine_ges_preis(session, data) if session is not None else determine_ges_preis(data)
        if derived is not None:
            ges_preis = derived

    rabatt_id = data.get("rabatt_id")
    if (rabatt_id is None and not explicit_price and session is not None
            and data.get("artikel_id") is not None):
        artikel = session.get(Artikel, data["artikel_id"])
        if artikel is not None and not getattr(artikel, "variabler_preis", False):
            aktionen = _active_rabattaktionen(session, artikel)
            if len(aktionen) == 1:
                rabatt_id = aktionen[0].rabatt_id

    return VerkaufDetails(
        position=data.get("position"),
        stueckzahl=stueckzahl,
        ges_preis=ges_preis if ges_preis is not None else 0.0,
        mwst_satz=mwst_satz if mwst_satz is not None else 0.0,
        beleg_nr=data.get("beleg_nr", 0),
        artikel_id=data.get("artikel_id"),
        rabatt_id=rabatt_id,
    )


def _special_artikel(session, key) -> Artikel:
    """Look up one of the fixed `SPECIAL_ARTIKEL` rows by its key."""
    nr = SPECIAL_ARTIKEL[key]
    artikel = session.exec(select(Artikel).where(Artikel.artikel_nr == nr)).first()
    if artikel is None:
        raise DomainError(detail=f"Special article {nr} not found")
    return artikel


def _mwst_of(artikel: Artikel) -> float:
    """VAT rate of an article's product group, 0.0 when it has none."""
    pg = artikel.produktgruppe
    if pg is not None and pg.mwst is not None and pg.mwst.mwst_satz is not None:
        return float(pg.mwst.mwst_satz)
    return 0.0


def _aux_line(artikel: Artikel, stueckzahl, ges_preis, mwst_satz, rabatt_id=None):
    """Auxiliary position (discount, adjustment, deposit) without position number."""
    return VerkaufDetails(
        position=None,
        stueckzahl=stueckzahl,
        ges_preis=float(ges_preis),
        mwst_satz=mwst_satz,
        artikel_id=artikel.artikel_id,
        rabatt_id=rabatt_id,
    )


def build_sale_details(session, verkauf) -> list[VerkaufDetails]:
    """Expand a sale request into all positions, including auxiliary lines.

    Mirrors the Java cashier: the article line keeps its full price and every
    discount becomes its own negative RABATT line (or positive ANPASSUNG line
    for a price increase). A product-group deposit appends a PFAND position,
    the receipt-level discount adds one RABATT line per VAT rate, and a voucher
    redemption adds a negative GUTSCHEINEINLOES position. Discount and Pfand lines
    have no position number, like Java `hinzufuegenRaw(addPosition=false)`.
    """
    rows, article_rows = expand_details(
        session, getattr(verkauf, "verkauf_details", None) or []
    )

    beleg_rabatt = getattr(verkauf, "beleg_rabatt_relativ", None)
    if beleg_rabatt:
        rows.extend(receipt_discount_rows(
            session, article_rows, Decimal(str(beleg_rabatt))))

    gutschein_nr = getattr(verkauf, "gutschein_einloesung_nr", None)
    if gutschein_nr is None and getattr(verkauf, "gutschein_einloesung_betrag", None) is not None:
        raise DomainError(
            detail="gutschein_einloesung_betrag requires gutschein_einloesung_nr",
        )
    if gutschein_nr is not None:
        from .voucher_logic import voucher_balance
        balance = voucher_balance(session, gutschein_nr)
        betrag = getattr(verkauf, "gutschein_einloesung_betrag", None)
        amount = Decimal(str(betrag)) if betrag is not None else balance
        amount = amount.quantize(CENT, rounding=ROUND_HALF_UP)
        if amount <= 0:
            raise DomainError(detail="Gutschein has no remaining balance")
        if amount > balance:
            raise DomainError(
                detail=f"Gutschein-Einlösung exceeds the remaining balance of {balance}",
            )
        artikel = _special_artikel(session, "gutschein_einloesung")
        rows.append(VerkaufDetails(
            position=next_position(rows),
            stueckzahl=1,
            ges_preis=float(-amount),
            mwst_satz=_mwst_of(artikel),
            artikel_id=artikel.artikel_id,
            rabatt_id=None,
        ))

    return rows


def next_position(rows) -> int:
    """Next free position number of the receipt (highest used + 1)."""
    return max((r.position or 0 for r in rows), default=0) + 1


def expand_details(session, details):
    """Expand input details into article rows plus their Pfand/Rabatt lines.

    Returns `(rows, article_rows)` where `article_rows` is a list of
    `(line, mwst_satz, has_discount)` used by the receipt-level discount.
    Shared by `build_sale_details` and the cart preview endpoints, so a preview
    can never diverge from the receipt.
    """
    rows: list[VerkaufDetails] = []
    article_rows = []

    for detail in details:
        validate_detail(session, detail)
        data = detail.model_dump() if hasattr(detail, "model_dump") else dict(detail)
        artikel_id = data.get("artikel_id")
        artikel = session.get(Artikel, artikel_id) if artikel_id is not None else None
        stueckzahl = data.get("stueckzahl", 1)
        qty = Decimal(str(stueckzahl))
        mwst_satz = _mwst_of(artikel) if artikel is not None else 0.0

        explicit = data.get("ges_preis")
        if explicit is not None:
            total = Decimal(str(explicit)).quantize(CENT, rounding=ROUND_HALF_UP)
            unit = total / qty if qty else Decimal("0")
        else:
            unit = Decimal("0")
            if (artikel is not None and not getattr(artikel, "variabler_preis", False)
                    and artikel.vk_preis is not None):
                unit = Decimal(str(artikel.vk_preis))
            total = (unit * qty).quantize(CENT, rounding=ROUND_HALF_UP)
        line = VerkaufDetails(
            position=next_position(rows),
            stueckzahl=stueckzahl,
            ges_preis=float(total),
            mwst_satz=mwst_satz,
            artikel_id=artikel_id,
            rabatt_id=None,
        )
        rows.append(line)
        has_discount = False

        if artikel is not None and stueckzahl > 0:
            aktionen = _active_rabattaktionen(session, artikel, data.get("rabatt_id"))
            if aktionen:
                _, reductions = _apply_rabattaktionen(unit, stueckzahl, aktionen)
                for rabatt, reduction in reductions:
                    if reduction > 0:
                        rows.append(_aux_line(_special_artikel(session, "rabatt"), stueckzahl,
                                              -reduction, mwst_satz, rabatt.rabatt_id))
                        has_discount = True

            rabatt_absolut = data.get("rabatt_absolut")
            if rabatt_absolut is not None:
                amount = (Decimal(str(rabatt_absolut)) * qty).quantize(CENT, rounding=ROUND_HALF_UP)
                if amount:
                    key = "rabatt" if amount > 0 else "preisanpassung"
                    rows.append(_aux_line(_special_artikel(session, key), stueckzahl,
                                          -amount, mwst_satz))
                    has_discount = True

        article_rows.append((line, mwst_satz, has_discount))

        # A price-negated return (Rückgabe) refunds the article only; its deposit
        # comes back through the Leergut mode, so no Pfand line is added here.
        is_return = explicit is not None and total < 0
        pfand = artikel.produktgruppe.pfand if artikel is not None and artikel.produktgruppe else None
        pfand_artikel = pfand.artikel if pfand is not None else None
        if (stueckzahl and not is_return
                and pfand_artikel is not None and pfand_artikel.vk_preis is not None):
            # Java `checkForPfand` adds the deposit without a position number.
            rows.append(VerkaufDetails(
                position=None,
                stueckzahl=stueckzahl,
                ges_preis=float((Decimal(str(pfand_artikel.vk_preis)) * qty).quantize(
                    CENT, rounding=ROUND_HALF_UP)),
                mwst_satz=mwst_satz,
                artikel_id=pfand_artikel.artikel_id,
                rabatt_id=None,
            ))

    return rows, article_rows


def receipt_discount_rows(session, article_rows, factor: Decimal) -> list[VerkaufDetails]:
    """One negative RABATT line per VAT rate for "Rabatt auf Beleg".

    Articles that already carry a discount and voucher purchases are skipped:
    buying a voucher is a value transfer, not a sale that can be discounted.
    Returns (negative lines) are refunds, not discounted sales, so they do not
    shrink the base either.
    """
    rows: list[VerkaufDetails] = []
    sums: dict[float, Decimal] = {}
    for line, mwst_satz, has_discount in article_rows:
        artikel = session.get(Artikel, line.artikel_id) if line.artikel_id is not None else None
        if has_discount or (line.ges_preis or 0) <= 0:
            continue
        if artikel is not None and artikel.artikel_nr == "GUTSCHEIN":
            continue
        sums[mwst_satz] = sums.get(mwst_satz, Decimal("0")) + Decimal(str(line.ges_preis))
    rabatt_artikel = _special_artikel(session, "beleg_rabatt")
    for mwst_satz, summe in sums.items():
        reduction = (factor * summe).quantize(CENT, rounding=ROUND_HALF_UP)
        if reduction > 0:
            rows.append(_aux_line(rabatt_artikel, 1, -reduction, mwst_satz))
    return rows


def apply_anzahlung(session, verkauf, rows) -> dict | None:
    """Apply an Anzahlung (deposit) to the built sale rows.

    Creating one (`anzahlung_betrag`) splits the paid amount across the VAT
    rates of the basket, appends one ANZAHLUNG position per rate and zeroes all
    other positions; their original prices are kept for `anzahlung_details`
    (Java `Kassieren.anzahlungHinzufuegen` / `maybeInsertIntoAnzahlung`).

    Resolving one (`anzahlung_aufloesen_nr`) re-adds the open deposit's
    positions with their original prices and turns each ANZAHLUNG line into a
    negative ANZAHLAUFLOES line (Java `AnzahlungAufloesDialog` /
    `maybeInsertAufloesungIntoAnzahlung`).
    """
    betrag = getattr(verkauf, "anzahlung_betrag", None)
    aufloesen_nr = getattr(verkauf, "anzahlung_aufloesen_nr", None)
    if betrag is not None and aufloesen_nr is not None:
        raise DomainError(
            detail="Cannot create and resolve an Anzahlung in the same sale",
        )

    if betrag is not None:
        total = sum((Decimal(str(r.ges_preis)) for r in rows), Decimal("0"))
        amount = Decimal(str(betrag)).quantize(CENT, rounding=ROUND_HALF_UP)
        if amount <= 0:
            raise DomainError(detail="anzahlung_betrag must be positive")
        if total <= 0:
            raise DomainError(detail="Anzahlung requires article positions")
        if amount > total:
            raise DomainError(
                detail="anzahlung_betrag exceeds the sale total",
            )

        summary = calculate_mwst_summary(rows)
        shares = []
        remaining = amount
        items = list(summary.items())
        for index, (rate, values) in enumerate(items):
            if index == len(items) - 1:
                share = remaining
            else:
                share = (values["brutto"] / total * amount).quantize(
                    CENT, rounding=ROUND_HALF_UP)
                remaining -= share
            shares.append((rate, share))

        originals = [(row, row.ges_preis) for row in rows]
        for row in rows:
            row.ges_preis = 0.0

        artikel = _special_artikel(session, "anzahlung")
        position = max((r.position or 0) for r in rows) + 1
        for rate, share in shares:
            rows.append(VerkaufDetails(
                position=position,
                stueckzahl=1,
                ges_preis=float(share),
                mwst_satz=float(rate),
                artikel_id=artikel.artikel_id,
                rabatt_id=None,
            ))
            position += 1
        return {"type": "create", "originals": originals}

    if aufloesen_nr is not None:
        if session.get(Verkauf, aufloesen_nr) is None:
            raise DomainError(detail="Anzahlung Verkauf not found")
        already = session.exec(
            select(Anzahlung).where(
                Anzahlung.anzahlung_in_beleg_nr == aufloesen_nr,
                Anzahlung.aufloesung_in_beleg_nr.is_not(None),
            )
        ).first()
        if already is not None:
            raise DomainError(detail="Anzahlung is already resolved")

        anzahlung_artikel = _special_artikel(session, "anzahlung")
        aufloesung_artikel = _special_artikel(session, "anzahlungsaufloesung")
        original_rows = session.exec(
            select(VerkaufDetails)
            .where(VerkaufDetails.beleg_nr == aufloesen_nr)
            .order_by(VerkaufDetails.vd_id)
        ).all()
        anzahlung_rows = [
            r for r in original_rows if r.artikel_id == anzahlung_artikel.artikel_id
        ]
        if not anzahlung_rows:
            raise DomainError(detail="Verkauf is not an Anzahlung")
        last_vd_id = max(r.vd_id for r in anzahlung_rows)
        original_prices = {
            d.vd_id: d.ges_preis
            for d in session.exec(
                select(AnzahlungDetails).where(
                    AnzahlungDetails.beleg_nr == aufloesen_nr)
            ).all()
        }

        position = max((r.position or 0 for r in rows), default=0) + 1
        for original in original_rows:
            if original.vd_id > last_vd_id:
                continue
            if original.artikel_id == anzahlung_artikel.artikel_id:
                rows.append(VerkaufDetails(
                    position=position,
                    stueckzahl=1,
                    ges_preis=-original.ges_preis,
                    mwst_satz=original.mwst_satz,
                    artikel_id=aufloesung_artikel.artikel_id,
                    rabatt_id=None,
                ))
            else:
                rows.append(VerkaufDetails(
                    position=position,
                    stueckzahl=original.stueckzahl,
                    ges_preis=original_prices.get(original.vd_id, original.ges_preis),
                    mwst_satz=original.mwst_satz,
                    artikel_id=original.artikel_id,
                    rabatt_id=original.rabatt_id,
                ))
            position += 1
        return {"type": "resolve", "anzahlung_in_beleg_nr": aufloesen_nr}

    return None


def write_anzahlung(session, meta, beleg_nr, datum, user_id=None, commit=True):
    """Write the `anzahlung` row(s) after the sale positions are stored.

    `commit=False` keeps the rows in the caller's sale transaction.
    """
    if not meta:
        return None
    if meta["type"] == "create":
        new_a = Anzahlung(
            datum=datum,
            anzahlung_in_beleg_nr=beleg_nr,
            user_id=user_id,
        )
        new_a.anzahlung_id = None
        session.add(new_a)
        session.flush()
        for source, price in meta["originals"]:
            session.add(AnzahlungDetails(
                beleg_nr=beleg_nr,
                vd_id=source.vd_id,
                ges_preis=price,
            ))
        session.flush()
        if commit:
            session.commit()
        return new_a

    new_a = Anzahlung(
        datum=datum,
        anzahlung_in_beleg_nr=meta["anzahlung_in_beleg_nr"],
        aufloesung_in_beleg_nr=beleg_nr,
        user_id=user_id,
    )
    new_a.anzahlung_id = None
    session.add(new_a)
    session.flush()
    if commit:
        session.commit()
    return new_a


def calculate_mwst_summary(details):
    """VAT summary per rate for the given positions.

    Delegates to `calculate_mwst_values_in_beleg`, so the receipt rounding
    method configured via `VAT_ROUNDING_METHOD` (horizontal/vertical) applies.
    """
    items = [
        {"ges_preis": d.ges_preis, "mwst_satz": d.mwst_satz}
        for d in details
        if getattr(d, "mwst_satz", None) is not None and getattr(d, "ges_preis", None) is not None
    ]
    return {
        rate: {"mwst_netto": values[0], "mwst_betrag": values[1], "brutto": values[2]}
        for rate, values in calculate_mwst_values_in_beleg(items).items()
    }


def check_ec_payment_threshold(total, ec_zahlung=None):
    """EC card warning below the 10 EUR threshold (delegates to cash_register)."""
    if isinstance(total, bool):
        total, ec_zahlung = ec_zahlung, total
    return ec_payment_threshold_check(total, bool(ec_zahlung))


def create_sale(session: Session, payload, user_id=None, terminal_id=None):
    """Book a complete sale: positions, VAT rows, voucher, Anzahlung, Kassenstand.

    Everything is written in one transaction. Returns `(verkauf, change, ec_warning)`.
    """
    # A storno is only created by `storno_sale`, which inverts the receipt; a
    # client-set `storno_von` would fake one.
    if payload.storno_von is not None:
        raise DomainError(detail="storno_von is set by the storno endpoint")
    # A basket's TSE transaction must still be open before anything is written.
    if getattr(payload, "tse_transaction_id", None) is not None:
        get_open_transaction(session, payload.tse_transaction_id)
    # Expand auxiliary lines (Pfand, discounts, price adjustment, voucher
    # redemption, Anzahlung) and validate before writing anything.
    prepared = build_sale_details(session, payload)
    # Voucher numbers the carts showed to the cashier, in position order. They
    # are only claims: the number is assigned below, and a claim that is no
    # longer free fails the booking so no number reaches paper twice.
    claims = []
    for detail in getattr(payload, "verkauf_details", None) or []:
        artikel = session.get(Artikel, detail.artikel_id) if detail.artikel_id else None
        if (getattr(detail, "gutschein_nr", None) is not None and artikel is not None
                and artikel.artikel_nr == "GUTSCHEIN"):
            claims.append(detail.gutschein_nr)
    anzahlung = apply_anzahlung(session, payload, prepared)
    total = sum((Decimal(str(d.ges_preis or 0)) for d in prepared), Decimal("0"))
    if (
        not payload.ec_zahlung
        and payload.kunde_gibt is not None
        and Decimal(str(payload.kunde_gibt)) < total
    ):
        raise DomainError(
            detail=f"kunde_gibt ({payload.kunde_gibt}) is less than the sale total ({total})"
        )

    new_v = Verkauf(
        verkaufsdatum=datetime.now(timezone.utc),
        ec_zahlung=payload.ec_zahlung,
        kunde_gibt=payload.kunde_gibt,
        user_id=user_id,
        terminal_id=terminal_id,
    )
    try:
        # A failure must not leave a half-booked receipt behind.
        new_v.beleg_nr = None
        session.add(new_v)
        session.flush()

        for d_obj in prepared:
            d_obj.beleg_nr = new_v.beleg_nr
            session.add(d_obj)
        session.flush()

        # Deposit bookkeeping: the anzahlung row and the original prices of the
        # zeroed positions / the resolution entry for an open deposit.
        write_anzahlung(
            session, anzahlung, new_v.beleg_nr, new_v.verkaufsdatum,
            user_id, commit=False,
        )

        mwst_summary = calculate_mwst_summary(prepared)
        for mwst_satz, summary in mwst_summary.items():
            session.add(VerkaufMwst(
                beleg_nr=new_v.beleg_nr,
                mwst_satz=float(mwst_satz),
                mwst_netto=float(summary["mwst_netto"]),
                mwst_betrag=float(summary["mwst_betrag"]),
            ))

        detail_artikel = [
            (d, session.get(Artikel, d.artikel_id) if d.artikel_id is not None else None)
            for d in prepared
        ]
        creates_voucher = any(
            art is not None and art.artikel_nr == "GUTSCHEIN" for _, art in detail_artikel
        )

        # Voucher redemption as a sale position (Java
        # Kassieren.maybeInsertEinloesungIntoGutschein): the negative position is
        # booked with the receipt and reduces the voucher's remaining balance.
        voucher = None
        einloesung = None
        if payload.gutschein_einloesung_nr is not None:
            einloesung = next(
                (d for d, art in detail_artikel
                 if art is not None and art.artikel_nr == "GUTSCHEINEINLOES"),
                None,
            )
            voucher = next(iter(voucher_rows(session, payload.gutschein_einloesung_nr)), None)
            if einloesung is None or voucher is None:
                raise DomainError(detail="Gutschein not found")

        # Keep the voucher / cash-register locks until the single commit, so the
        # counter and balance read-modify-writes stay serialized.
        with ExitStack() as locks:
            if creates_voucher or voucher is not None:
                locks.enter_context(VOUCHER_LOCK)
            if creates_voucher:
                for d, art in detail_artikel:
                    if art is not None and art.artikel_nr == "GUTSCHEIN":
                        # One number per voucher, so the counter stays ahead even
                        # when a sale creates several.
                        nr = next_gutschein_nr(session, lock=False)
                        claimed = claims.pop(0) if claims else None
                        if claimed is not None and claimed != nr:
                            raise DomainError(
                                detail=(
                                    f"Gutscheinnummer {claimed} wurde inzwischen "
                                    f"vergeben (nächste freie Nummer ist {nr}). "
                                    "Bitte den Kassiervorgang neu beginnen."
                                )
                            )
                        g = Gutschein(
                            gutschein_nr=nr,
                            datum=new_v.verkaufsdatum,
                            gutschein_in_vd_id=d.vd_id,
                            einloesung_in_vd_id=None,
                            restbetrag=d.ges_preis if d.ges_preis is not None else 0.0,
                        )
                        g.gutschein_id = None
                        session.add(g)
                session.flush()
            if voucher is not None:
                redeem_voucher(
                    session, voucher.gutschein_id,
                    einloesung_in_vd_id=einloesung.vd_id,
                    user_id=user_id, commit=False, lock=False,
                )
            if not payload.ec_zahlung:
                locks.enter_context(KASSENSTAND_LOCK)
                update_kassenstand_for_sale(
                    session=session, beleg_nr=new_v.beleg_nr,
                    commit=False, lock=False,
                )
            add_receipt_pdf(session, new_v.beleg_nr, new_v.verkaufsdatum)
            session.commit()
    except Exception:
        session.rollback()
        raise

    change, ec_warning = process_payment(
        total, ec_zahlung=payload.ec_zahlung, kunde_gibt=payload.kunde_gibt
    )
    if not payload.ec_zahlung:
        ec_warning = None
    # Sign the finished receipt (Java `Kassieren.neuerKunde` -> `finishTransaction`).
    # Signed after the commit: the signature needs the receipt number.
    sign_receipt(
        session,
        new_v.beleg_nr,
        {rate: values["brutto"] for rate, values in mwst_summary.items()},
        payload.ec_zahlung,
        user_id,
        transaction_id=getattr(payload, "tse_transaction_id", None),
        terminal_id=terminal_id,
    )
    kick_upload_worker()
    return new_v, change, ec_warning


__all__ = [
    "EC_THRESHOLD",
    "validate_detail",
    "determine_mwst_satz",
    "determine_ges_preis",
    "prepare_detail",
    "build_sale_details",
    "apply_anzahlung",
    "write_anzahlung",
    "calculate_mwst_summary",
    "check_ec_payment_threshold",
    "create_sale",
]
