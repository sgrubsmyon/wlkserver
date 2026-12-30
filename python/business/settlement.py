"""Daily settlement (Tagesabschluss) use case."""
from __future__ import annotations

import logging
import calendar
from datetime import date, datetime, time, timezone
from decimal import Decimal

from sqlmodel import Session, select

from ..models import (
    AbrechnungJahr,
    AbrechnungJahrMwst,
    AbrechnungMonat,
    AbrechnungMonatMwst,
    AbrechnungTag,
    AbrechnungTagMwst,
    AbrechnungTagTse,
    Kassenstand,
    Mwst,
    TSETransaction,
    User,
    Zaehlprotokoll,
    ZaehlprotokollDetails,
)
from ..schemas import (
    AbrechnungJahrPublic,
    AbrechnungMonatPublic,
    AbrechnungTagCreate,
    AbrechnungTagPublic,
)
from ..config import abrechnungen_export_dir, dsfinvk_z_kasse_id, tse_id, training_mode
from ..repositories import latest_kassenstand
from ..utils.pagination import paginate
from ..utils.times import local
from .cash_register import (
    aggregate_period,
    cash_withdrawals,
    open_period_range,
    storno_retouren_by_rate,
)
from .count_protocol import insert_count_protocol
from .errors import DomainError
from .vat_calculator import get_all_current_mwst_values_by_id

logger = logging.getLogger(__name__)


def last_settlement(session: Session) -> AbrechnungTag | None:
    """Most recent Tagesabschluss row, or None when nothing was settled yet."""
    return session.exec(select(AbrechnungTag).order_by(AbrechnungTag.id.desc()).limit(1)).first()


_SETTLEMENTS = {
    "tag": (AbrechnungTag, AbrechnungTagMwst, AbrechnungTagPublic),
    "monat": (AbrechnungMonat, AbrechnungMonatMwst, AbrechnungMonatPublic),
    "jahr": (AbrechnungJahr, AbrechnungJahrMwst, AbrechnungJahrPublic),
}


def settlement_uebersicht(
    session: Session,
    kind: str,
    von: date | None = None,
    bis: date | None = None,
    offset: int = 0,
    limit: int = 100,
    desc: bool = True,
) -> list[dict]:
    """Settlements of one kind including their VAT rows, newest first by default.

    The Abrechnungen page shows one column per settlement with all table columns
    and the per-rate VAT values, so everything is returned in one request. `von`/
    `bis` limit the settlement date (for yearly settlements the year it contains).
    """
    model, vat_model, public = _SETTLEMENTS[kind]
    column = {
        "tag": AbrechnungTag.zeitpunkt,
        "monat": AbrechnungMonat.monat,
        "jahr": AbrechnungJahr.jahr,
    }[kind]
    selection = select(model)
    if kind == "jahr":
        if von is not None:
            selection = selection.where(column >= von.year)
        if bis is not None:
            selection = selection.where(column <= bis.year)
    else:
        if von is not None:
            start = datetime.combine(von, time.min, timezone.utc) if kind == "tag" else von
            selection = selection.where(column >= start)
        if bis is not None:
            end = datetime.combine(bis, time.max, timezone.utc) if kind == "tag" else bis
            selection = selection.where(column <= end)
    order = column.desc() if desc else column.asc()
    # Second-precision timestamps can tie (two settlements in the same second);
    # the id keeps the order stable then.
    tie_break = model.id.desc() if desc else model.id.asc()
    rows = paginate(session, selection, offset, limit, order, tie_break)
    result = []
    for row in rows:
        obj = public.model_validate(row).model_dump()
        vat_rows = session.exec(
            select(vat_model).where(vat_model.id == row.id).order_by(vat_model.mwst_satz)
        ).all()
        storno_retouren = storno_retouren_by_rate(session, *_receipt_range(session, kind, row))
        obj["mwst"] = [
            {
                "mwst_satz": float(v.mwst_satz),
                "mwst_netto": float(v.mwst_netto),
                "mwst_betrag": float(v.mwst_betrag),
                "bar_brutto": float(v.bar_brutto),
                "storno": round(storno_retouren.get(float(v.mwst_satz), {}).get("storno", 0.0), 2),
                "retouren": round(
                    storno_retouren.get(float(v.mwst_satz), {}).get("retouren", 0.0), 2
                ),
            }
            for v in vat_rows
        ]
        if kind == "tag":
            user = session.get(User, row.user_id) if row.user_id is not None else None
            obj["username"] = user.username if user is not None else None
            obj["zaehlprotokolle"] = _count_protocols(session, row)
            vorher = session.exec(
                select(AbrechnungTag)
                .where(AbrechnungTag.id < row.id)
                .order_by(AbrechnungTag.id.desc())
                .limit(1)
            ).first()
            obj["entnahmen"] = round(
                cash_withdrawals(
                    session,
                    vorher.kassenstand_id if vorher is not None else None,
                    row.kassenstand_id,
                ),
                2,
            )
        result.append(obj)
    return result


def _receipt_range(session: Session, kind: str, row) -> tuple[int, int]:
    """Receipt-number range a settlement covers (month/year: their daily settlements)."""
    if kind == "tag":
        return row.beleg_nr_von, row.beleg_nr_bis
    tags = session.exec(
        select(AbrechnungTag).where(
            AbrechnungTag.id >= row.abrechnung_tag_id_von,
            AbrechnungTag.id <= row.abrechnung_tag_id_bis,
        )
    ).all()
    if not tags:
        return 0, 0
    return min(t.beleg_nr_von for t in tags), max(t.beleg_nr_bis for t in tags)


def _amount(value) -> Decimal:
    """Column value (Decimal from MariaDB, float from SQLite) as cents-safe Decimal."""
    return Decimal(str(value))


def _count_protocols(session: Session, settlement: AbrechnungTag) -> list[dict]:
    """The settlement's count protocols, newest first, with their comparisons.

    Mirrors `AbrechnungenTag.queryZaehlprotokoll` of the Java POS: the counted sum
    is compared with the balance linked to the settlement (Soll-Kassenstand) and
    with the first later `Tagesabschluss` balance of a manual booking (the cash
    takings of the day).
    """
    linked = (
        session.get(Kassenstand, settlement.kassenstand_id)
        if settlement.kassenstand_id is not None
        else None
    )
    soll = _amount(linked.neuer_kassenstand) if linked is not None else None
    later = None
    if settlement.kassenstand_id is not None:
        later = session.exec(
            select(Kassenstand)
            .where(
                Kassenstand.kassenstand_id > settlement.kassenstand_id,
                Kassenstand.manuell == True,
                Kassenstand.entnahme == False,
                Kassenstand.kommentar == "Tagesabschluss",
            )
            .order_by(Kassenstand.kassenstand_id)
            .limit(1)
        ).first()
    neuer = _amount(later.neuer_kassenstand) if later is not None else None

    protocols = session.exec(
        select(Zaehlprotokoll)
        .where(Zaehlprotokoll.abrechnung_tag_id == settlement.id)
        .order_by(Zaehlprotokoll.id.desc())
    ).all()
    result = []
    for protocol in protocols:
        details = session.exec(
            select(ZaehlprotokollDetails)
            .where(ZaehlprotokollDetails.zaehlprotokoll_id == protocol.id)
            .order_by(ZaehlprotokollDetails.einheit)
        ).all()
        summe = sum((_amount(d.einheit) * d.anzahl for d in details), Decimal("0"))
        result.append(
            {
                "id": protocol.id,
                "zeitpunkt": protocol.zeitpunkt.isoformat(),
                "kommentar": protocol.kommentar,
                "aktiv": bool(protocol.aktiv),
                "details": [
                    {"einheit": float(d.einheit), "anzahl": d.anzahl} for d in details
                ],
                "summe": float(summe),
                "soll_kassenstand": float(soll) if soll is not None else None,
                "differenz": float(summe - soll) if soll is not None else None,
                "tageseinnahmen": float(summe - neuer) if neuer is not None else None,
            }
        )
    return result


def _configured_tse_id() -> int | None:
    """`bc.TSE_ID` of the Java POS: the TSE number stored in `abrechnung_tag_tse`."""
    return tse_id()


def _last_settled_tx_number(session: Session, last: AbrechnungTag | None) -> int:
    """TX number of the previous settlement's last receipt (Java `previousLastTxNumber`).

    Used as the start of the fallback export by transaction number. Java also
    returns 1 when the lookup is empty (which then starts at TX 2); we start at
    TX 1 instead so no transaction is skipped.
    """
    if last is None:
        return 0
    row = session.exec(
        select(TSETransaction)
        .where(TSETransaction.beleg_nr == last.beleg_nr_bis)
        .order_by(TSETransaction.transaction_id.desc())
    ).first()
    if row is None or row.transaction_number is None:
        return 0
    return row.transaction_number


def _tse_status_row(at_id: int) -> AbrechnungTagTse:
    """TSE status row of a settlement (Java `AbrechnungenTag` :1243-1288).

    All status columns stay NULL when the TSE is not operational (Java stores
    `tseStatusValues == null`).
    """
    row = AbrechnungTagTse(id=at_id, tse_id=_configured_tse_id())
    try:
        from ..utils.tse_client import tse_client

        status = tse_client.status_values()
    except Exception:
        logger.exception("Reading the TSE status for the Tagesabschluss failed")
        status = None
    if status:
        cert = status.get("certificate") or ""
        row.tse_serial = (status.get("serial_number") or "")[:68] or None
        row.tse_sig_algo = (status.get("signature_algorithm") or "")[:21] or None
        row.tse_time_format = (status.get("time_sync_variant") or "")[:31] or None
        row.tse_pd_encoding = "UTF-8"  # Java `bc.TSE_PD_ENCODING`
        row.tse_public_key = (status.get("public_key") or "")[:512] or None
        row.tse_cert_i = cert[:1000] or None
        row.tse_cert_ii = cert[1000:2000] or None
    return row


def invalidate_period_settlements(session: Session, zeitpunkt: datetime) -> None:
    """Drop month/year settlements covering a (re)opened daily settlement.

    Mirrors Java `AbrechnungenTag.deleteAbrechnungIfNeedBe()`: a backdated daily
    settlement makes the enclosing month and year settlements outdated, so they
    must be recreated by the next `POST /abrechnung/monat|jahr`. The caller owns
    the transaction.
    """
    month = zeitpunkt.date().replace(day=1)
    for row in session.exec(
        select(AbrechnungMonat).where(AbrechnungMonat.monat == month)
    ).all():
        for m in session.exec(
            select(AbrechnungMonatMwst).where(AbrechnungMonatMwst.id == row.id)
        ).all():
            session.delete(m)
        session.delete(row)
    for row in session.exec(
        select(AbrechnungJahr).where(AbrechnungJahr.jahr == zeitpunkt.year)
    ).all():
        for m in session.exec(
            select(AbrechnungJahrMwst).where(AbrechnungJahrMwst.id == row.id)
        ).all():
            session.delete(m)
        session.delete(row)
    session.flush()


def _write_tse_export(name: str, data: bytes, when: datetime) -> None:
    """Archive a TSE export in the settlement year's `DSFINVK_EXPORT_DIR` folder."""
    if not data:
        return
    from .dsfinvk_export import export_year_dir

    target = export_year_dir(when)
    if target is not None:
        (target / name).write_bytes(data)


def _export_tse_log(session: Session, last: AbrechnungTag | None, prev_sig: int,
                    when: datetime) -> int | None:
    """Incremental TSE export by signature counter, falling back to the TX range.

    Mirrors Java `AbrechnungenTag.exportTSELog()`: the counter read *before* the
    export is the last one included (and the one stored for the next
    settlement), and the export is written as
    `tse_export_<date>_Sig_from_<from>_to_<to>.tar` into `DSFINVK_EXPORT_DIR`.
    """
    if training_mode():  # Java: no TSE exports in training mode
        return None
    try:
        from ..utils.tse_client import tse_client

        last_sig = tse_client.get_signature_counter()
        date_str = local(when).strftime("%Y-%m-%d")
        data = tse_client.export_partial(last_excluded_signature_counter=prev_sig)
        end = last_sig if last_sig is not None else "unknown"
        name = f"tse_export_{date_str}_Sig_from_{prev_sig + 1}_to_{end}.tar"
        if not data:
            last_tx = _last_settled_tx_number(session, last)
            data = tse_client.export_partial(start_tx_number=last_tx + 1)
            end = tse_client.get_transaction_counter()
            name = (
                f"tse_export_{date_str}_Tx_from_{last_tx + 1}"
                f"_to_{end if end is not None else 'unknown'}.tar"
            )
        _write_tse_export(name, data, when)
        return last_sig
    except Exception:
        logger.exception("TSE export for the Tagesabschluss failed")
        return None


def _month_bounds(monat: date) -> tuple[date, date]:
    """First and last day of the month containing `monat`."""
    first = monat.replace(day=1)
    return first, first.replace(day=calendar.monthrange(first.year, first.month)[1])


def settle_month(
    session: Session,
    monat: date | None = None,
    von_id: int | None = None,
    bis_id: int | None = None,
) -> AbrechnungMonat:
    """Aggregate a month's daily settlements (Java `AbrechnungenMonat.insertNewMonths`).

    Without `monat` the earliest unsettled month is chosen, falling back to the
    current one. The daily settlement id range may be overridden with `von_id`/
    `bis_id`. An existing settlement of the month and its VAT rows are rebuilt.
    """
    if monat is None:
        settled = {(m.monat.year, m.monat.month) for m in session.exec(select(AbrechnungMonat)).all()}
        chosen = next(
            (
                (t.zeitpunkt.year, t.zeitpunkt.month)
                for t in session.exec(select(AbrechnungTag).order_by(AbrechnungTag.id)).all()
                if (t.zeitpunkt.year, t.zeitpunkt.month) not in settled
            ),
            None,
        )
        if chosen is None:
            now = datetime.now(timezone.utc)
            chosen = (now.year, now.month)
        monat = date(chosen[0], chosen[1], 1)
    first, last = _month_bounds(monat)

    daily = session.exec(
        select(AbrechnungTag).where(
            AbrechnungTag.zeitpunkt >= datetime(first.year, first.month, first.day, tzinfo=timezone.utc),
            AbrechnungTag.zeitpunkt <= datetime(last.year, last.month, last.day, 23, 59, 59, tzinfo=timezone.utc),
        )
    ).all()
    if not daily:
        raise DomainError(detail="No daily settlements for this month")
    if von_id is None:
        von_id = min(d.id for d in daily)
    if bis_id is None:
        bis_id = max(d.id for d in daily)

    for row in session.exec(select(AbrechnungMonat).where(AbrechnungMonat.monat == monat)).all():
        for vat in session.exec(select(AbrechnungMonatMwst).where(AbrechnungMonatMwst.id == row.id)).all():
            session.delete(vat)
        session.delete(row)
        session.flush()

    mwst_map = {}
    for d in session.exec(
        select(AbrechnungTag).where(AbrechnungTag.id >= von_id, AbrechnungTag.id <= bis_id)
    ).all():
        for m in session.exec(select(AbrechnungTagMwst).where(AbrechnungTagMwst.id == d.id)).all():
            entry = mwst_map.setdefault(m.mwst_satz, {"netto": 0.0, "betrag": 0.0, "bar": 0.0})
            entry["netto"] += m.mwst_netto
            entry["betrag"] += m.mwst_betrag
            entry["bar"] += m.bar_brutto

    am = AbrechnungMonat(monat=monat, abrechnung_tag_id_von=von_id, abrechnung_tag_id_bis=bis_id)
    am.id = None
    session.add(am)
    session.flush()
    for satz, vals in mwst_map.items():
        session.add(AbrechnungMonatMwst(
            id=am.id,
            mwst_satz=satz,
            mwst_netto=vals["netto"],
            mwst_betrag=vals["betrag"],
            bar_brutto=vals["bar"],
        ))
    session.commit()
    write_settlement_export(session, "monat", am.id)
    return am


def settle_year(
    session: Session,
    jahr: int | None = None,
    von_id: int | None = None,
    bis_id: int | None = None,
) -> AbrechnungJahr:
    """Aggregate a year's monthly settlements (Java `AbrechnungenJahr`).

    Without `jahr` the earliest unsettled year is chosen, falling back to the
    current one. The receipt id range may be overridden with `von_id`/`bis_id`.
    An existing settlement of the year and its VAT rows are rebuilt.
    """
    if jahr is None:
        settled = {a.jahr for a in session.exec(select(AbrechnungJahr)).all()}
        chosen = next(
            (m.monat.year for m in session.exec(select(AbrechnungMonat).order_by(AbrechnungMonat.id)).all()
             if m.monat.year not in settled),
            None,
        )
        if chosen is None:
            chosen = datetime.now(timezone.utc).year
        jahr = chosen

    monate = [
        m for m in session.exec(select(AbrechnungMonat)).all() if m.monat.year == jahr
    ]
    if not monate:
        raise DomainError(detail="No monthly settlements for this year")
    if von_id is None:
        von_id = min(m.abrechnung_tag_id_von for m in monate)
    if bis_id is None:
        bis_id = max(m.abrechnung_tag_id_bis for m in monate)

    for row in session.exec(select(AbrechnungJahr).where(AbrechnungJahr.jahr == jahr)).all():
        for vat in session.exec(select(AbrechnungJahrMwst).where(AbrechnungJahrMwst.id == row.id)).all():
            session.delete(vat)
        session.delete(row)
        session.flush()

    mwst_map = {}
    for m in monate:
        for x in session.exec(select(AbrechnungMonatMwst).where(AbrechnungMonatMwst.id == m.id)).all():
            entry = mwst_map.setdefault(x.mwst_satz, {"netto": 0.0, "betrag": 0.0, "bar": 0.0})
            entry["netto"] += x.mwst_netto
            entry["betrag"] += x.mwst_betrag
            entry["bar"] += x.bar_brutto

    aj = AbrechnungJahr(jahr=jahr, abrechnung_tag_id_von=von_id, abrechnung_tag_id_bis=bis_id)
    aj.id = None
    session.add(aj)
    session.flush()
    for satz, vals in mwst_map.items():
        session.add(AbrechnungJahrMwst(
            id=aj.id,
            mwst_satz=satz,
            mwst_netto=vals["netto"],
            mwst_betrag=vals["betrag"],
            bar_brutto=vals["bar"],
        ))
    session.commit()
    write_settlement_export(session, "jahr", aj.id)
    return aj


def settle_finished_periods(session: Session, now: datetime | None = None) -> None:
    """Create the monthly/yearly settlements of finished, still unsettled periods.

    Java creates them when the settlement tabs are opened
    (`AbrechnungenMonat.insertNewMonths`): every month before the current one
    with daily settlements gets a monthly settlement, every past year with
    monthly settlements a yearly one. Called with each daily settlement, so the
    first one of a new month (or year) closes the previous period.
    """
    now = now or datetime.now(timezone.utc)
    settled_months = {(m.monat.year, m.monat.month) for m in session.exec(select(AbrechnungMonat)).all()}
    months = sorted({(t.year, t.month) for t in session.exec(select(AbrechnungTag.zeitpunkt)).all()})
    for year, month in months:
        if (year, month) < (now.year, now.month) and (year, month) not in settled_months:
            settle_month(session, date(year, month, 1))
    settled_years = {a.jahr for a in session.exec(select(AbrechnungJahr)).all()}
    years = {m.monat.year for m in session.exec(select(AbrechnungMonat)).all()}
    for year in sorted(years):
        if year < now.year and year not in settled_years:
            settle_year(session, year)


def write_settlement_export(session: Session, kind: str, settlement_id: int | None) -> None:
    """Write a settlement's ODS (daily also the Lexware file) to `ABRECHNUNGEN_EXPORT_DIR`.

    The Java POS exports the settlement right after creating it and again after
    the "Kassenstand zurücksetzen" dialog, without any export click. Best-effort:
    a missing template or export folder never fails the settlement.
    """
    if settlement_id is None or training_mode() or not abrechnungen_export_dir():
        return
    try:
        from .template_export import export_settlement

        export_settlement(session, kind, settlement_id)
    except Exception:
        logger.exception("Writing the %s export of settlement %s failed", kind, settlement_id)


def refresh_last_settlement_export(session: Session) -> None:
    """Re-write the newest daily settlement's export files.

    The closing "Tagesabschluss" cash balance is the cash takings reference of
    the export, so the files written at settlement creation are refreshed after
    that booking (Java exports only after the reset dialog).
    """
    last = last_settlement(session)
    write_settlement_export(session, "tag", last.id if last is not None else None)


def create_daily_settlement(
    session: Session,
    payload: AbrechnungTagCreate | None = None,
    user_id=None,
) -> AbrechnungTagPublic:
    """Settle the open period and return the created Tagesabschluss.

    Includes the incremental TSE export, the month/year invalidation, the count
    protocol and the DSFinV-K file write, like Java `insertTagesAbrechnung`.
    """
    p = payload or AbrechnungTagCreate()
    now = datetime.now(timezone.utc)
    last = last_settlement(session)

    if p.beleg_nr_von is not None and p.beleg_nr_bis is not None:
        von, bis = p.beleg_nr_von, p.beleg_nr_bis
    else:
        period = open_period_range(session)
        if period is None:
            raise DomainError(detail="No sales to settle")
        von, bis = period

    agg = aggregate_period(session, von, bis)
    sales = agg["sales"]
    if not sales:
        raise DomainError(detail="No sales in range")
    mwst_map = agg["mwst_map"]

    # Link the settlement to the current Kassenstand entry (Java
    # AbrechnungenTag.insertTagesAbrechnung uses the highest kassenstand_id).
    # A closing balance is not invented here: the cashier records the counted cash
    # as a manual Kassenstand entry beforehand.
    ks_id = p.kassenstand_id
    if ks_id is not None and not session.get(Kassenstand, ks_id):
        raise DomainError(detail="Kassenstand not found")
    if ks_id is None:
        last_ks = latest_kassenstand(session)
        ks_id = last_ks.kassenstand_id if last_ks is not None else None

    prev_sig = p.last_tse_sig_counter
    if prev_sig is None and last is not None:
        prev_sig = last.last_tse_sig_counter
    if prev_sig is None:
        prev_sig = 0
    last_sig = _export_tse_log(session, last, prev_sig, now)
    if p.last_tse_sig_counter is not None:
        last_sig = p.last_tse_sig_counter  # explicit override (scripts/manual export)

    at = AbrechnungTag(
        z_kasse_id=p.z_kasse_id or dsfinvk_z_kasse_id(),
        zeitpunkt=p.zeitpunkt or now,
        zeitpunkt_real=p.zeitpunkt_real or now,
        kassenstand_id=ks_id,
        beleg_nr_von=von,
        beleg_nr_bis=bis,
        last_tse_sig_counter=last_sig,
        user_id=user_id,
    )
    at.id = None
    try:
        # The settlement, its VAT rows, the TSE status row, the reopened month/year
        # and the count protocol are one transaction: no partial settlement.
        session.add(at)
        session.flush()

        for satz, vals in mwst_map.items():
            session.add(AbrechnungTagMwst(
                id=at.id,
                mwst_satz=satz,
                mwst_netto=vals["netto"],
                mwst_betrag=vals["betrag"],
                bar_brutto=vals["bar"],
            ))

        # One TSE status row per settlement (Java
        # AbrechnungenTag.insertTagesAbrechnung always inserts it, with NULL status
        # columns when the TSE is not operational).
        session.add(_tse_status_row(at.id))

        # A backdated daily settlement reopens its month and year.
        invalidate_period_settlements(session, at.zeitpunkt)

        # The cashier counts the drawer while submitting; insert it afterwards and
        # deactivate any previous count of the same settlement (Java
        # AbrechnungenTag.insertZaehlprotokoll / setZaehlprotokollInactive).
        if p.zaehlprotokoll is not None:
            insert_count_protocol(session, at.id, p.zaehlprotokoll, user_id, commit=False)

        session.commit()
    except Exception:
        session.rollback()
        raise

    # DSFinV-K export (Java AbrechnungenTag.writeIntoDSFinVKCSVFiles): written
    # to DSFINVK_EXPORT_DIR when configured, otherwise on demand via
    # GET /export/dsfinvk/{id}. Training data never writes production files.
    if not training_mode():
        try:
            from .dsfinvk_export import write_dsfinvk_export

            write_dsfinvk_export(session, at.id)
        except Exception:
            logger.exception("DSFinV-K export for AbrechnungTag %s failed", at.id)

    # ODS and Lexware export of the settlement, like the automatic export the
    # Java POS opens after the Tagesabschluss (no export click required).
    write_settlement_export(session, "tag", at.id)

    # The first daily settlement of a new month (or year) closes the previous
    # period, like the Java POS creating missing monthly/yearly settlements
    # (`AbrechnungenMonat.insertNewMonths`). Never fails the Tagesabschluss.
    try:
        settle_finished_periods(session)
    except Exception:
        logger.exception("Automatic month/year settlement failed")

    # mwst values by ID (Java getAllCurrentMwstValuesByID)
    mwst_rates = {
        m.mwst_id: m.mwst_satz
        for m in session.exec(select(Mwst)).all()
        if m.mwst_id is not None
    }
    items = [
        {"ges_preis": d.ges_preis, "mwst_satz": d.mwst_satz}
        for v in sales
        for d in (v.verkauf_details or [])
    ]
    try:
        vals = get_all_current_mwst_values_by_id(mwst_rates, items=items)
        mwst_nach_id = {str(k): [float(x) for x in v] for k, v in vals.items()}
    except Exception:
        mwst_nach_id = None

    obj = AbrechnungTagPublic.model_validate(at)
    obj.storno_summe = agg["storno_summe"]
    obj.retouren_summe = agg["retouren_summe"]
    obj.mwst_nach_id = mwst_nach_id
    return obj
