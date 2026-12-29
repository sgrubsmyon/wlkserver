"""Fill the Java POS spreadsheet templates (ODS).

The templates live in `VORLAGEN_DIR` (default: the Java POS `git/vorlagen`
directory next to this repository) and are ordinary LibreOffice files. Cell
positions and column layout mirror `BestellAnzeige.java` (orders and inventory)
and `Abrechnungen.java`/`AbrechnungenTag.java` (daily/monthly/yearly
settlements), so an existing template can be edited in LibreOffice without
touching this module.

The ODT text documents (price tags, receipts) are not exported yet: their
templates still contain jOpenDocument fields. They will use placeholder strings
and `utils.odt.render_odt_template` once reworked (see `concepts/TODO.md`).
"""
from __future__ import annotations

import logging
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from sqlmodel import select

from odf.table import TableRow
from odf.text import P

from .. import config
from ..models import (
    AbrechnungJahr,
    AbrechnungJahrMwst,
    AbrechnungMonat,
    AbrechnungMonatMwst,
    AbrechnungTag,
    AbrechnungTagMwst,
    Artikel,
    Bestellung,
    BestellungDetails,
    Kassenstand,
    User,
    Zaehlprotokoll,
    ZaehlprotokollDetails,
)
from ..utils import ods
from ..utils.times import local
from .errors import NotFoundError
from .cash_register import (
    COIN_DENOMINATIONS,
    NOTE_DENOMINATIONS,
    storno_retouren_by_rate,
)
from .vat_calculator import calculate_vat

CENT = Decimal("0.01")
MONTHS = ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli",
          "August", "September", "Oktober", "November", "Dezember")
CURRENCY = "€"
TITLES = {"tag": "Tagesabrechnung", "monat": "Monatsabrechnung", "jahr": "Jahresabrechnung"}

logger = logging.getLogger(__name__)


def _decimal(value) -> Decimal:
    return Decimal(str(value)) if value is not None else Decimal("0")


def _template(name: str) -> bytes:
    path = Path(config.templates_dir()) / name
    if not path.exists():
        raise RuntimeError(f"ODS template not found: {path} (set VORLAGEN_DIR)")
    return path.read_bytes()


def _writer(name: str, model_row: int):
    return ods.load_sheet(_template(name), model_row)


def _vat_label(rate) -> str:
    percent = (_decimal(rate) * 100).normalize()
    return f"{format(percent, 'f').replace('.', ',')}%"


def _money_label(value) -> str:
    return format(_decimal(value).quantize(CENT, rounding=ROUND_HALF_UP), "f").replace(".", ",")


def _row_text(row, column: int) -> str:
    """Text of one ODS cell, expanding repeated and covered cells by column."""
    index = 0
    for cell in row.childNodes:
        if cell.tagName not in ("table:table-cell", "table:covered-table-cell"):
            continue
        repeat = int(cell.getAttribute("numbercolumnsrepeated") or 1)
        if index <= column < index + repeat:
            return "".join(
                node.data
                for paragraph in cell.getElementsByType(P)
                for node in paragraph.childNodes
                if hasattr(node, "data")
            ).strip()
        index += repeat
    return ""


def _fhz_layout(rows):
    """Header row and the columns of the FHZ order template, found by label."""
    for index, row in enumerate(rows[:60]):
        labels = [_row_text(row, column) for column in range(30)]
        folded = [label.casefold() for label in labels]
        if not any("bestell" in label and "menge" in label for label in folded):
            continue
        supplier = next((i for i, label in enumerate(folded) if "lieferant" in label), None)
        article = next(
            (i for i, label in enumerate(folded) if "artikel" in label and "nummer" in label), None
        )
        quantity = next(
            (i for i, label in enumerate(folded) if "bestell" in label and "menge" in label), None
        )
        name = next((i for i, label in enumerate(folded) if "bezeichnung" in label), None)
        if None not in (supplier, article, quantity, name):
            return index, labels, supplier, article, quantity, name
    raise RuntimeError("FHZ template has no 'Bestellmenge' header row")


def _match_key(text) -> str:
    """Letters and digits only, so supplier labels match despite line breaks.

    The FHZ template spells its suppliers freely ("Welt\\nPartner", "Fairkauf
    Handelsk.", "Sonnenglas"), so the label is compared with the supplier name and
    short name of the shop database without spaces and punctuation.
    """
    return "".join(ch for ch in (text or "").casefold() if ch.isalnum())


def export_bestellung_fhz(session, bestell_nr: int) -> tuple[bytes, list[dict]]:
    """Fill `Bestellvorlage_FHZ.ods` and report articles missing from it.

    The template already contains every article. Only the `Bestellmenge` cell of
    the matching row is written: supplier name plus article number, falling back
    to the article number alone, which is unique in the template.
    """
    _, rows = _order_details(session, bestell_nr, "FHZ")
    document, sheet = _writer("Bestellvorlage_FHZ.ods", model_row=0)
    table_rows = sheet.table.getElementsByType(TableRow)
    header_row, labels, supplier_col, article_col, quantity_col, name_col = _fhz_layout(table_rows)

    by_number = {}
    by_supplier = {}
    for index, row in enumerate(table_rows[header_row + 1:], start=header_row + 1):
        supplier = _match_key(_row_text(row, supplier_col))
        artikel_nr = _match_key(_row_text(row, article_col))
        if not artikel_nr:
            continue
        by_number.setdefault(artikel_nr, index)
        if supplier:
            by_supplier.setdefault((supplier, artikel_nr), index)
    sheet.model_row(next(iter(by_number.values()), header_row + 1))

    missing, missing_details = [], []
    for detail, artikel, _, lieferant in rows:
        keys = {_match_key(lieferant.lieferant_name if lieferant else None),
                _match_key(lieferant.lieferant_kurzname if lieferant else None)}
        artikel_nr = _match_key(artikel.artikel_nr)
        position = next(
            (by_supplier[(key, artikel_nr)] for key in keys if (key, artikel_nr) in by_supplier),
            by_number.get(artikel_nr),
        )
        if position is None:
            missing.append({"artikel_nr": artikel.artikel_nr, "artikel_name": artikel.artikel_name})
            missing_details.append((artikel, lieferant))
        else:
            sheet.set(position, quantity_col, detail.stueckzahl)

    if missing:
        # Drop the template's trailing repeated empty rows so the table follows
        # the existing content instead of ending up below a million blank rows.
        last_content = max(
            (index for index, row in enumerate(table_rows)
             if any(_row_text(row, column) for column in range(30))),
            default=header_row,
        )
        for row in table_rows[last_content + 1:]:
            sheet.table.removeChild(row)
        start = last_content + 1
        sheet.set(start, 0, None)  # empty separator row
        sheet.set(start + 1, 0, "Nicht gefundene Artikel:")
        for column, label in enumerate(labels):
            if label:
                sheet.set(start + 2, column, label)
        for offset, (artikel, lieferant) in enumerate(missing_details):
            sheet.set(start + 3 + offset, supplier_col, lieferant.lieferant_kurzname if lieferant else None)
            sheet.set(start + 3 + offset, article_col, artikel.artikel_nr)
            sheet.set(start + 3 + offset, name_col, artikel.artikel_name)

    return ods.save(document), missing


def _order_details(session, bestell_nr: int, typ: str):
    order = session.get(Bestellung, bestell_nr)
    if not order or order.typ != typ:
        raise NotFoundError(f"Bestellung {bestell_nr}/{typ} not found")
    details = session.exec(
        select(BestellungDetails).where(
            BestellungDetails.bestell_nr == bestell_nr,
            BestellungDetails.typ == typ,
        )
    ).all()
    rows = []
    for detail in details:
        artikel = session.get(Artikel, detail.artikel_id)
        if artikel is None:
            continue
        rows.append((detail, artikel, artikel.produktgruppe, artikel.lieferant))
    rows.sort(key=lambda item: (
        item[2].toplevel_id if item[2] and item[2].toplevel_id is not None else 0,
        item[2].sub_id if item[2] and item[2].sub_id is not None else 0,
        item[2].subsub_id if item[2] and item[2].subsub_id is not None else 0,
        item[1].artikel_name,
    ))
    return order, rows


def export_bestellung(session, bestell_nr: int, typ: str) -> bytes:
    """Fill `Bestellvorlage_<typ>.ods` with one order (date, KW, positions)."""
    order, rows = _order_details(session, bestell_nr, typ)
    document, sheet = _writer(f"Bestellvorlage_{typ}.ods", model_row=8)
    sheet.set(1, 2, local(order.bestell_datum).strftime("%d.%m.%Y"))  # C2
    sheet.set(1, 8, order.kw)  # I2
    for index, (detail, artikel, _, lieferant) in enumerate(rows):
        vk_preis = artikel.empf_vk_preis if artikel.empf_vk_preis is not None else artikel.vk_preis
        sheet.set(8 + index, 0, lieferant.lieferant_name if lieferant else None)
        sheet.set(8 + index, 1, artikel.artikel_nr)
        sheet.set(8 + index, 2, artikel.artikel_name)
        sheet.set(8 + index, 3, artikel.vpe)
        sheet.set(8 + index, 4, vk_preis)
        sheet.set(8 + index, 5, artikel.ek_preis)
        sheet.set(8 + index, 6, artikel.produktgruppe.mwst.mwst_satz if artikel.produktgruppe and artikel.produktgruppe.mwst else None)
        sheet.set(8 + index, 7, detail.stueckzahl)
    return ods.save(document)


def export_inventur(session, bestell_nr: int, typ: str = "IVT") -> bytes:
    """Fill `Inventur.ods` with the counted stock of one inventory order."""
    order, rows = _order_details(session, bestell_nr, typ)
    document, sheet = _writer("Inventur.ods", model_row=3)
    sheet.set(0, 0, f"Inventur 31.12.{order.jahr}")
    for index, (detail, artikel, _, lieferant) in enumerate(rows):
        setgroesse = Decimal(str(artikel.setgroesse or 1))
        ek_preis_set = _decimal(artikel.ek_preis) if artikel.ek_preis is not None else None
        mwst = _decimal(artikel.produktgruppe.mwst.mwst_satz) if artikel.produktgruppe and artikel.produktgruppe.mwst else Decimal("0")
        stueck = Decimal(str(detail.stueckzahl))
        ek_preis = single_mwst = single_netto = total_brutto = total_mwst = total_netto = None
        if ek_preis_set is not None:
            ek_preis = (ek_preis_set / setgroesse).quantize(CENT, rounding=ROUND_HALF_UP)
            single_mwst = calculate_vat(ek_preis, mwst)
            single_netto = ek_preis - single_mwst
            total_brutto = ek_preis * stueck
            total_mwst = single_mwst * stueck
            total_netto = single_netto * stueck
        total_vkp = (_decimal(artikel.vk_preis) * stueck) if artikel.vk_preis is not None else None
        values = (
            lieferant.lieferant_kurzname if lieferant else None,
            artikel.artikel_nr,
            artikel.artikel_name,
            artikel.vk_preis,
            artikel.empf_vk_preis,
            artikel.setgroesse,
            (_decimal(artikel.ek_rabatt) * 100) if artikel.ek_rabatt is not None else None,
            ek_preis_set,
            ek_preis,
            mwst * 100,
            single_netto,
            single_mwst,
            detail.stueckzahl,
            total_netto,
            total_mwst,
            total_brutto,
            total_vkp,
        )
        for column, value in enumerate(values):
            sheet.set(3 + index, column, value)
    return ods.save(document)


def _settlement_rows(session, kind: str, settlement_id: int):
    if kind == "tag":
        row = session.get(AbrechnungTag, settlement_id)
        vat_model = AbrechnungTagMwst
        label = local(row.zeitpunkt) if row else None
        template = "Tagesabrechnung.ods"
    elif kind == "monat":
        row = session.get(AbrechnungMonat, settlement_id)
        vat_model = AbrechnungMonatMwst
        label = f"{MONTHS[row.monat.month - 1]} {row.monat.year}" if row else None
        template = "Monatsabrechnung.ods"
    elif kind == "jahr":
        row = session.get(AbrechnungJahr, settlement_id)
        vat_model = AbrechnungJahrMwst
        label = str(row.jahr) if row else None
        template = "Jahresabrechnung.ods"
    else:
        raise NotFoundError(f"Unknown settlement kind: {kind}")
    if row is None:
        raise NotFoundError(f"{kind} settlement {settlement_id} not found")
    vat_rows = session.exec(
        select(vat_model).where(vat_model.id == settlement_id).order_by(vat_model.mwst_satz)
    ).all()
    return row, vat_rows, label, template


def export_settlement(session, kind: str, settlement_id: int) -> tuple[bytes, str]:
    """Fill Tages-/Monats-/Jahresabrechnung.ods like the Java POS export.

    Daily settlements also carry the per-rate stornos/retouren, the withdrawals
    and the most recent count protocol with its balance checks. Returns the file
    bytes and the filename used for the download and the archived copy.
    """
    row, vat_rows, label, template = _settlement_rows(session, kind, settlement_id)
    document, sheet = _writer(template, model_row=13)
    sheet.set(6, 1, label)  # B7
    sheet.set(7, 1, settlement_id)  # B8

    totals = [_decimal(v.mwst_netto) + _decimal(v.mwst_betrag) for v in vat_rows]
    bar = [_decimal(v.bar_brutto) for v in vat_rows]
    total_brutto = sum(totals, Decimal("0"))
    total_bar = sum(bar, Decimal("0"))
    for offset, value in enumerate((total_brutto, total_bar, total_brutto - total_bar)):
        sheet.set(9 + offset, 1, value)

    line = 13  # Java: totals, one empty row, then the VAT block
    for vat in vat_rows:
        rate = _vat_label(vat.mwst_satz)
        brutto = _decimal(vat.mwst_netto) + _decimal(vat.mwst_betrag)
        for offset, (suffix, value) in enumerate((
            ("MwSt. Brutto:", brutto),
            ("MwSt. Netto:", _decimal(vat.mwst_netto)),
            ("MwSt. Betrag:", _decimal(vat.mwst_betrag)),
        )):
            sheet.set(line + offset, 0, f"{rate} {suffix}")
            sheet.set(line + offset, 1, value)
        line += 4

    if kind == "tag":
        user = session.get(User, row.user_id) if row.user_id is not None else None
        sheet.set(0, 2, user.username if user is not None else None)  # C1
        rates = [_decimal(vat.mwst_satz) for vat in vat_rows]
        # Storno/Retouren/Entnahmen and the count summary rows have no number
        # format in the template; reuse the currency format of "Gesamt Brutto".
        money = sheet.cell_style(9, 1)
        # Same numbers as the Abrechnungen page: one query for stornos and retouren
        # per VAT rate (a Rückgabe may also be a negative total with positive count).
        storno_retouren = storno_retouren_by_rate(session, row.beleg_nr_von, row.beleg_nr_bis)
        for suffix, key in (("Storno", "storno"), ("Retouren", "retouren")):
            for rate in rates:
                sheet.set(line, 0, f"{suffix} ({_vat_label(rate)})")
                sheet.set(
                    line, 1,
                    Decimal(str(storno_retouren.get(float(rate), {}).get(key, 0.0))),
                    currency=True, style=money,
                )
                line += 1
        sheet.set(line, 0, "Entnahmen")
        sheet.set(line, 1, _withdrawals(session, row), currency=True, style=money)
        _write_count_protocol(session, sheet, row, money)

    data = ods.save(document)
    name = _export_name(kind, row)
    _write_export_files(session, kind, row, name, data)
    return data, name


def _export_name(kind: str, row) -> str:
    """`<title>_<shop>_<YYYY-MM-DD_hhmmss.0>` of a settlement (Java `dateForFilename`)."""
    if kind == "tag":
        stamp = local(row.zeitpunkt).strftime("%Y-%m-%d_%H%M%S.0")
    elif kind == "monat":
        stamp = row.monat.strftime("%Y-%m-%d") + "_000000.0"
    else:
        stamp = f"{row.jahr}-01-01_000000.0"
    return f"{TITLES[kind]}_{config.abrechnungen_export_name()}_{stamp}"


def _write_export_files(session, kind: str, row, name: str, data: bytes) -> None:
    """Keep a copy of the settlement exports in `ABRECHNUNGEN_EXPORT_DIR`.

    Java `Abrechnungen.export()` saves under `<title>/<year>[/<month>]`, and
    daily settlements also write the Lexware file next to the ODS. Best-effort: a
    failing export directory must not break the download.
    """
    root = config.abrechnungen_export_dir()
    if not root or config.training_mode():
        return
    if kind == "tag":
        when = local(row.zeitpunkt)
        folder = Path(root) / "Tagesabrechnungen" / when.strftime("%Y") / (
            f"{when.month:02d} {MONTHS[when.month - 1]}"
        )
    elif kind == "monat":
        folder = Path(root) / "Monatsabrechnungen" / str(row.monat.year)
    else:
        folder = Path(root) / "Jahresabrechnungen"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{name}.ods").write_bytes(data)
        if kind == "tag":
            (folder / f"{name}.txt").write_bytes(export_lexware(session, row))
    except Exception:
        logger.exception("Writing the %s export files for %s failed", kind, row.id)


# Column definitions of the Lexware CSV (`Schnittstellenbeschreibung Lexware
# buchhaltung.pdf`): text columns are quoted, amounts use a decimal comma.
_LEXWARE_COLUMNS = (
    "Belegdatum", "Belegnummernkreis", "Belegnummer", "Buchungstext", "Sollkonto",
    "Habenkonto", "Steuerschlüssel", "Kostenstelle 1", "Kostenstelle 2",
    "Buchungsbetrag", "Zusatzangaben",
)
_LEXWARE_TEXT_COLUMNS = (
    "Belegdatum", "Belegnummernkreis", "Belegnummer", "Buchungstext",
    "Kostenstelle 1", "Kostenstelle 2",
)


def _lexware_line(fields: dict) -> str:
    cells = []
    for name in _LEXWARE_COLUMNS:
        value = fields.get(name, "")
        if name == "Buchungsbetrag":
            cells.append(f"{_decimal(value):.2f}".replace(".", ","))
        elif name in _LEXWARE_TEXT_COLUMNS:
            cells.append('"' + value.replace('"', '""') + '"')
        else:
            cells.append(value)
    return ";".join(cells)


def _lexware_erloese(rate) -> dict:
    """Accounts, text and tax key of a VAT revenue row (Java `getLexwareDataErloese`).

    Below 14% is the reduced rate, which leaves room for changed VAT rates.
    """
    percent = _decimal(rate)
    if percent <= 0:
        kind = "OHNE_STEUER"
    elif percent < Decimal("0.14"):
        kind = "REDUZIERTE_STEUER"
    else:
        kind = "NORMALE_STEUER"
    text = config.lexware(
        "BUCHUNGSTEXT_ERLOESE_OHNE_STEUER" if kind == "OHNE_STEUER" else "BUCHUNGSTEXT_ERLOESE"
    )
    if kind != "OHNE_STEUER":
        text = text.replace("{{MWST}}", _vat_label(rate))
    return {
        "Buchungstext": text,
        "Sollkonto": config.lexware("SOLL_KONTO_ERLOESE"),
        "Habenkonto": config.lexware(f"HABEN_KONTO_ERLOESE_{kind}"),
        "Steuerschlüssel": config.lexware(f"STEUERSCHLUESSEL_{kind}"),
    }


def export_lexware(session, settlement: AbrechnungTag) -> bytes:
    """Lexware Buchhaltung plus import file of a daily settlement.

    Mirrors Java `AbrechnungenTag.writeLexwareCSVFile`: one row for the card
    payments, one per VAT rate revenue and one for the cash takings. Zero rows
    are left out because Lexware rejects them.
    """
    vat_rows = session.exec(
        select(AbrechnungTagMwst).where(AbrechnungTagMwst.id == settlement.id)
    ).all()
    base = {
        "Belegdatum": local(settlement.zeitpunkt).strftime(
            # Java date pattern of LEXWARE_BELEGDATUM_FORMAT, e.g. "dd.MM.yyyy"
            config.lexware("BELEGDATUM_FORMAT")
            .replace("yyyy", "%Y").replace("dd", "%d").replace("MM", "%m")
        ),
        "Belegnummernkreis": config.lexware("BELEGNUMMERNKREIS"),
        "Belegnummer": str(settlement.id),  # laufende Nummer like the Java POS
        "Kostenstelle 1": config.lexware("KOSTENSTELLE_1"),
        "Kostenstelle 2": config.lexware("KOSTENSTELLE_2"),
        "Zusatzangaben": config.lexware("ZUSATZANGABEN"),
    }
    rows = []
    brutto = sum((_decimal(v.mwst_netto) + _decimal(v.mwst_betrag) for v in vat_rows), Decimal("0"))
    karte = brutto - sum((_decimal(v.bar_brutto) for v in vat_rows), Decimal("0"))
    if karte:
        rows.append(base | {
            "Buchungstext": config.lexware("BUCHUNGSTEXT_GELDTRANSIT_KARTE"),
            "Sollkonto": config.lexware("SOLL_KONTO_GELDTRANSIT_KARTE"),
            "Habenkonto": config.lexware("HABEN_KONTO_GELDTRANSIT_KARTE"),
            "Buchungsbetrag": karte,
        })
    for vat in sorted(vat_rows, key=lambda v: _decimal(v.mwst_satz), reverse=True):
        betrag = _decimal(vat.mwst_netto) + _decimal(vat.mwst_betrag)
        if betrag:
            rows.append(base | _lexware_erloese(vat.mwst_satz) | {"Buchungsbetrag": betrag})
    einnahmen = _settlement_cash(session, settlement)
    if einnahmen:
        rows.append(base | {
            "Buchungstext": config.lexware("BUCHUNGSTEXT_GELDTRANSIT_KASSE"),
            "Sollkonto": config.lexware("SOLL_KONTO_GELDTRANSIT_KASSE"),
            "Habenkonto": config.lexware("HABEN_KONTO_GELDTRANSIT_KASSE"),
            "Buchungsbetrag": einnahmen,
        })
    text = ";".join(_LEXWARE_COLUMNS) + "\r\n" + "".join(
        f"{_lexware_line(row)}\r\n" for row in rows
    )
    return text.encode("iso-8859-1")


def _following_balance(session, settlement) -> Decimal | None:
    """Balance of the next manual "Tagesabschluss" booking (cash takings reference)."""
    if settlement.kassenstand_id is None:
        return None
    after = session.exec(
        select(Kassenstand).where(
            Kassenstand.kassenstand_id > settlement.kassenstand_id,
            Kassenstand.manuell == True,  # noqa: E712 - SQL expression
            Kassenstand.entnahme == False,  # noqa: E712 - SQL expression
            Kassenstand.kommentar == "Tagesabschluss",
        ).order_by(Kassenstand.kassenstand_id)
    ).first()
    return _decimal(after.neuer_kassenstand) if after is not None else None


def _settlement_cash(session, settlement) -> Decimal | None:
    """Bar-Tageseinnahmen of a daily settlement (Java `zaehlprotokollEinnahmen`)."""
    protocol = session.exec(
        select(Zaehlprotokoll)
        .where(Zaehlprotokoll.abrechnung_tag_id == settlement.id)
        .order_by(Zaehlprotokoll.id.desc())
    ).first()
    if protocol is None:
        return None
    counted = sum(
        (_decimal(d.einheit) * d.anzahl for d in session.exec(
            select(ZaehlprotokollDetails).where(
                ZaehlprotokollDetails.zaehlprotokoll_id == protocol.id
            )
        ).all()),
        Decimal("0"),
    )
    after = _following_balance(session, settlement)
    return counted - after if after is not None else None


def _withdrawals(session, settlement) -> Decimal:
    """Cash withdrawals (Entnahmen) booked between the previous and this settlement."""
    previous = session.exec(
        select(AbrechnungTag).where(AbrechnungTag.id < settlement.id).order_by(AbrechnungTag.id.desc())
    ).first()
    lower = previous.kassenstand_id if previous and previous.kassenstand_id else 0
    upper = settlement.kassenstand_id if settlement.kassenstand_id else 2**32 - 1
    entries = session.exec(
        select(Kassenstand).where(
            Kassenstand.kassenstand_id > lower,
            Kassenstand.kassenstand_id < upper,
            Kassenstand.entnahme == True,  # noqa: E712 - SQL expression
        )
    ).all()
    total = Decimal("0")
    for entry in entries:
        before = session.get(Kassenstand, entry.kassenstand_id - 1)
        if before is not None:
            total += _decimal(entry.neuer_kassenstand) - _decimal(before.neuer_kassenstand)
    return total


def _write_count_protocol(session, sheet, settlement, money: str | None = None) -> None:
    """Write the newest count protocol block at the fixed Java rows 28-47."""
    protocol = session.exec(
        select(Zaehlprotokoll)
        .where(Zaehlprotokoll.abrechnung_tag_id == settlement.id)
        .order_by(Zaehlprotokoll.id.desc())
    ).first()
    if protocol is None:
        return
    details = session.exec(
        select(ZaehlprotokollDetails)
        .where(ZaehlprotokollDetails.zaehlprotokoll_id == protocol.id)
        .order_by(ZaehlprotokollDetails.einheit)
    ).all()
    counts = {_decimal(d.einheit): d.anzahl for d in details}
    denominations = COIN_DENOMINATIONS + NOTE_DENOMINATIONS
    counted = sum((einheit * counts.get(einheit, 0) for einheit in denominations), Decimal("0"))

    # Fixed rows: every denomination is printed (Java `zpEinheiten`), with 0
    # when it was not counted, so the block below never shifts.
    sheet.set(27, 0, "Zählprotokoll:")
    sheet.set(27, 1, local(protocol.zeitpunkt))
    for offset, einheit in enumerate(denominations):
        sheet.set(28 + offset, 0, f"{_money_label(einheit)} {CURRENCY}, Anzahl:")
        sheet.set(28 + offset, 1, counts.get(einheit, 0))
        sheet.set(28 + offset, 2, "Wert:")
        sheet.set(28 + offset, 3, einheit * counts.get(einheit, 0), currency=True)
    sheet.set(42, 0, "Zähl-Kassenstand:")
    sheet.set(42, 1, counted, currency=True, style=money)
    target = (
        session.get(Kassenstand, settlement.kassenstand_id)
        if settlement.kassenstand_id is not None
        else None
    )
    if target is not None:
        soll = _decimal(target.neuer_kassenstand)
        sheet.set(43, 0, "Soll-Kassenstand:")
        sheet.set(43, 1, soll, currency=True, style=money)
        sheet.set(44, 0, "Differenz")
        sheet.set(44, 1, counted - soll, currency=True, style=money)
        after = _following_balance(session, settlement)
        if after is not None:
            sheet.set(45, 0, "Bar-Einnahmen")
            sheet.set(45, 1, counted - after, currency=True, style=money)
    sheet.set(46, 0, "Kommentar")
    sheet.set(46, 1, protocol.kommentar)
