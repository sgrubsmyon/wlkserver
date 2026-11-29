"""Shared receipt document, rendered as ESC/POS bytes and as PDF.

The receipt layout (lines, alignment, VAT/payment/TSE blocks) is built once in
`build_receipt`; the renderers only add their transport-specific formatting.
The PDF additionally carries the DSFinV-K TSE QR code, which the receipt
printer cannot print.
"""
from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import or_
from sqlmodel import Session, select

from .. import config
from ..models import (
    AbrechnungTagTse,
    Anzahlung,
    AnzahlungDetails,
    Gutschein,
    TSETransaction,
    Verkauf,
    VerkaufPdf,
)
from .special_artikel import SPECIAL_ARTIKEL

ESC = b"\x1b"
GS = b"\x1d"
ROW_LENGTH = 31
INDENT = " " * 9
BEZ_LAENGE = 23

# Java `Quittung.printEscPosItems` prints these position types compactly on one line.
COMPACT_TYPES = {"gutschein", "rabattrechnung", "anzahlung", "anzahlungsaufloesung"}


@dataclass(frozen=True)
class ReceiptLine:
    text: str
    bold: bool = False
    large: bool = False


@dataclass(frozen=True)
class ReceiptDocument:
    rechnungs_nr: int
    lines: list[ReceiptLine] = field(default_factory=list)
    qr_content: str | None = None


def _dec(value) -> Decimal:
    return Decimal(str(value if value is not None else 0))


def _price(value) -> str:
    """`priceFormatter`: 2 decimals, HALF_UP, German decimal mark."""
    amount = _dec(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if amount == 0:
        amount = abs(amount)  # no "-0,00"
    return f"{amount:.2f}".replace(".", ",")


def _vat(rate) -> str:
    """`vatFormatter`: 0.07 -> "7%"."""
    return f"{(_dec(rate) * 100).normalize():f}%".replace(".", ",")


def _unify(value) -> str:
    """`unifyDecimal`: strip trailing zeros and use the German decimal mark."""
    return f"{_dec(value).normalize():f}".replace(".", ",")


def _fit(text, width: int) -> str:
    return ("" if text is None else str(text))[:width]


def _left(text, width: int = ROW_LENGTH) -> str:
    return _fit(text, width).ljust(width)


def _right(text, width: int = ROW_LENGTH) -> str:
    return _fit(text, width).rjust(width)


def _center(text, width: int = ROW_LENGTH) -> str:
    text = _fit(text, width)
    spaces = width - len(text)
    return " " * (spaces // 2) + text + " " * (spaces - spaces // 2)


def _columns(widths, alignments, values, width: int = ROW_LENGTH) -> str:
    cells = []
    for size, align, value in zip(widths, alignments, values):
        cells.append(_right(value, size) if align == "r" else _left(value, size))
    return _left(" ".join(cells), width)


def _space_between(left, right, width: int = ROW_LENGTH) -> str:
    left, right = str(left), str(right)
    if len(left) + len(right) > width:
        return left + right[: width - len(left)]
    return left + " " * (width - len(left) - len(right)) + right


def _escpos_line(text, *, bold: bool = False, font_a: bool = False) -> bytes:
    data = bytearray()
    if font_a:
        data += ESC + b"M\x00"
    if bold:
        data += ESC + b"E\x01"
    data += (text + "\n").encode("cp858", "replace")
    if bold:
        data += ESC + b"E\x00"
    if font_a:
        data += ESC + b"M\x01"
    return bytes(data)


def _format_menge(menge, einheit) -> str:
    """`formatMengeForOutput`: 0.1 kg -> "100 g"."""
    try:
        value = _dec(menge)
    except (ArithmeticError, ValueError):
        return ""
    if value <= 0:
        return ""
    if einheit in ("kg", "l") and value < 1:
        value *= 1000
        einheit = "g" if einheit == "kg" else "ml"
    return f"{_unify(value)} {einheit or ''}".strip()


def _save_space_in_menge(menge: str) -> str:
    return menge.replace(" ", "").replace("St.", "St")


def _datetime(value) -> str:
    """Format a stored (UTC) timestamp in the shop's local time."""
    if not value:
        return ""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone().strftime("%d.%m.%Y, %H:%M:%S Uhr")


def _tse_datetime(value: str | None) -> str:
    """DSFinV-K timestamp -> the shorter ISO form printed on the receipt.

    Java parses the DSFinV-K string and formats it in the local timezone; keep
    the same wall-clock display when the stored value carries another offset.
    """
    if not value:
        return "???"
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return value
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone()
    return parsed.strftime("%Y-%m-%dT%H:%M:%S.") + f"{parsed.microsecond // 1000:03d}"


def _shop_lines() -> tuple[str, str, str, str]:
    """Java `BaseClass` NAME_FOR_RECEIPT/STRASSE/PLZ/ORT/PHONE/URL."""
    street = config.env("DSFINVK_STRASSE", "") or ""
    plz = config.env("DSFINVK_PLZ", "") or ""
    ort = config.env("DSFINVK_ORT", "") or ""
    address = ", ".join(part for part in (street, f"{plz} {ort}".strip()) if part)
    name = config.env("RECEIPT_NAME") or config.env("DSFINVK_NAME", "") or ""
    return name, address, config.env("RECEIPT_PHONE", "") or "", config.env("RECEIPT_URL", "") or ""


def _voucher_names(session: Session, details) -> dict[int, tuple[str, int]]:
    vd_ids = [d.vd_id for d in details if d.vd_id is not None]
    if not vd_ids:
        return {}
    rows = session.exec(
        select(Gutschein).where(or_(
            Gutschein.gutschein_in_vd_id.in_(vd_ids),
            Gutschein.einloesung_in_vd_id.in_(vd_ids),
        ))
    ).all()
    names = {}
    for row in rows:
        if row.gutschein_in_vd_id in vd_ids:
            names[row.gutschein_in_vd_id] = ("gutschein", row.gutschein_nr)
        if row.einloesung_in_vd_id in vd_ids:
            names[row.einloesung_in_vd_id] = ("gutscheineinloesung", row.gutschein_nr)
    return names


def _anzahlung_name(session: Session, rechnungs_nr: int) -> str:
    row = session.exec(
        select(Anzahlung).where(Anzahlung.aufloesung_in_rech_nr == rechnungs_nr)
    ).first()
    if row is None:
        return "Anzahlungsauflösung"
    original = session.exec(
        select(Anzahlung).where(
            Anzahlung.anzahlung_in_rech_nr == row.anzahlung_in_rech_nr,
            Anzahlung.aufloesung_in_rech_nr.is_(None),
        )
    ).first()
    if original is None:
        return "Anzahlungsauflösung"
    return (
        f"Anzahlung vom {original.datum.strftime('%d.%m.%Y, %H:%M Uhr')}, "
        f"Rech.-Nr. {original.anzahlung_in_rech_nr}"
    )


def _position_type(session: Session, detail, vouchers) -> tuple[str, str]:
    """Return `(type, name)` like Java `Rechnungen.getDetailData`."""
    artikel = detail.artikel
    nr = artikel.artikel_nr if artikel is not None else None
    artikel_name = artikel.artikel_name if artikel is not None else ""
    kurzname = (artikel.kurzname or "") if artikel is not None else ""
    voucher = vouchers.get(detail.vd_id)
    if voucher is not None:
        kind, number = voucher
        if kind == "gutschein":
            return kind, f"Gutschein Nr. {number}"
        return kind, f"Einlösung Gutschein Nr. {number}"
    if nr == SPECIAL_ARTIKEL["rechnung_rabatt"]:
        return "rabattrechnung", artikel_name
    if nr == SPECIAL_ARTIKEL["anzahlung"]:
        return "anzahlung", artikel_name
    if nr == SPECIAL_ARTIKEL["anzahlungsaufloesung"]:
        return "anzahlungsaufloesung", _anzahlung_name(session, detail.rechnungs_nr)
    if nr == SPECIAL_ARTIKEL["gutschein_einloesung"]:
        return "gutscheineinloesung", artikel_name
    if nr in (SPECIAL_ARTIKEL["rabatt"], SPECIAL_ARTIKEL["preisanpassung"]):
        return "rabatt", "      " + artikel_name
    if detail.rabattaktion is not None:
        return "rabatt", "      " + (detail.rabattaktion.aktionsname or artikel_name)
    if artikel is not None and artikel.pfand is not None:
        if (detail.stueckzahl or 0) > 0:
            return "pfand", "      " + artikel_name
        return "leergut", artikel_name
    return "artikel", kurzname or artikel_name


def _position_lines(session: Session, verkauf: Verkauf, vat_index: dict[float, int]) -> list[ReceiptLine]:
    details = sorted(verkauf.verkauf_details or [], key=lambda d: d.vd_id or 0)
    vouchers = _voucher_names(session, details)
    anzahlung_prices = {
        row.vd_id: row.ges_preis
        for row in session.exec(
            select(AnzahlungDetails).where(AnzahlungDetails.rechnungs_nr == verkauf.rechnungs_nr)
        ).all()
    }

    lines = []
    for detail in details:
        kind, name = _position_type(session, detail, vouchers)
        artikel = detail.artikel
        menge = "" if kind == "rabattrechnung" else _format_menge(
            artikel.menge if artikel is not None else None,
            artikel.einheit if artikel is not None else None,
        )
        stueckzahl = detail.stueckzahl or 0
        total = anzahlung_prices.get(detail.vd_id, detail.ges_preis)
        einzelpreis = _dec(total) / stueckzahl if stueckzahl else _dec(total)
        index = vat_index.get(round(float(detail.mwst_satz or 0), 5), 0)

        if kind in COMPACT_TYPES:
            lines.append(ReceiptLine(INDENT + _columns(
                [21, 7, 1], ["l", "r", "r"],
                [name.strip(), _price(total), str(index)],
            )))
        else:
            lines.append(ReceiptLine(INDENT + _left(name.strip(), BEZ_LAENGE)))
            lines.append(ReceiptLine(INDENT + _columns(
                [7, 6, 6, 7, 1], ["r"] * 5,
                [
                    _save_space_in_menge(menge),
                    f"{stueckzahl} x",
                    _price(einzelpreis),
                    "" if detail.vd_id in anzahlung_prices else _price(total),
                    str(index),
                ],
            )))
    return lines


def _total_lines(verkauf: Verkauf) -> list[ReceiptLine]:
    details = verkauf.verkauf_details or []
    total = sum((_dec(d.ges_preis) for d in details), Decimal("0"))
    rows = sorted(verkauf.verkauf_mwst or [], key=lambda m: m.mwst_satz)
    lines = [
        ReceiptLine(INDENT + "-" * ROW_LENGTH),
        ReceiptLine(INDENT + _columns(
            [5, 7, 7, 7, 1], ["l", "r", "r", "r", "r"],
            ["MwSt.", "Netto", "Steuer", "Umsatz", "M"],
        )),
    ]
    for index, row in enumerate(rows, start=1):
        lines.append(ReceiptLine(INDENT + _columns(
            [5, 7, 7, 7, 1], ["l", "r", "r", "r", "r"],
            [
                _vat(row.mwst_satz),
                _price(row.mwst_netto),
                _price(row.mwst_betrag),
                _price(_dec(row.mwst_netto) + _dec(row.mwst_betrag)),
                str(index),
            ],
        )))
    lines.append(ReceiptLine(""))

    def payment(label: str, amount) -> ReceiptLine:
        return ReceiptLine(
            INDENT + " " + _columns(
                [10, 12], ["l", "r"], [label, f"{_price(amount)} €"], BEZ_LAENGE,
            ),
            bold=True,
            large=True,
        )

    if verkauf.ec_zahlung:
        lines.append(payment("EC", total))
    else:
        lines.append(payment("BAR", total))
        if verkauf.kunde_gibt is not None:
            lines.append(payment("Kunde gibt", verkauf.kunde_gibt))
            lines.append(payment("Rückgeld", _dec(verkauf.kunde_gibt) - total))
    lines.append(ReceiptLine(""))

    if verkauf.storno_von is not None:
        lines.append(ReceiptLine(INDENT + "!!! STORNO VON !!!"))
        lines.append(ReceiptLine(INDENT + f"!!! RECHN.-NR. {verkauf.storno_von} !!!"))
        lines.append(ReceiptLine(""))
    return lines


def _tse_block(tx, status) -> list[ReceiptLine]:
    lines = [ReceiptLine(
        INDENT + ("--- TSE ausgefallen!!! ---" if tx and tx.tse_error else "--- TSE ---")
    )]
    if tx is None:
        lines.append(ReceiptLine(INDENT + "TSE-Daten nicht verfügbar"))
        return lines

    lines.append(ReceiptLine(INDENT + _space_between("Start:", _tse_datetime(tx.transaction_start))))
    lines.append(ReceiptLine(INDENT + _space_between("Ende:", _tse_datetime(tx.transaction_end))))
    if tx.tse_error:
        return lines

    if tx.transaction_number is not None:
        lines.append(ReceiptLine(
            INDENT + _space_between("Transaktionsnr.:", str(tx.transaction_number))
        ))
    z_kasse_id = config.env("DSFINVK_Z_KASSE_ID")
    if z_kasse_id:
        lines.append(ReceiptLine(INDENT + "Kassen-Seriennr. (clientID):"))
        lines.append(ReceiptLine(INDENT + _right(z_kasse_id)))

    serial = config.env("TSE_SERIAL") or (status.tse_serial if status is not None else None)
    if serial:
        lines.append(ReceiptLine(INDENT + _space_between("TSE-Seriennr.:", serial[:16])))
        for start in range(16, len(serial), 24):
            lines.append(ReceiptLine(INDENT + _right(serial[start:start + 24])))
    else:
        lines.append(ReceiptLine(
            INDENT + _space_between("TSE-Seriennr.:", "nicht verfügbar")
        ))
    return lines


def tse_qr_content(tx: TSETransaction | None, status: AbrechnungTagTse | None) -> str | None:
    """DSFinV-K Anhang I TSE QR content (`Quittung.printEscPosTSEQRCode`)."""
    if tx is None or tx.tse_error:
        return None
    if tx.transaction_number is None or tx.signature_counter is None:
        return None
    if not (tx.transaction_start and tx.transaction_end and tx.signature_base64):
        return None
    if not (tx.process_type and tx.process_data):
        return None

    client_id = config.env("DSFINVK_Z_KASSE_ID")
    sig_algo = (status.tse_sig_algo if status else None) or config.env("TSE_SIG_ALGO")
    time_format = (status.tse_time_format if status else None) or config.env("TSE_ZEITFORMAT")
    public_key = (status.tse_public_key if status else None) or config.env("TSE_PUBLIC_KEY")
    if not (client_id and sig_algo and time_format and public_key):
        return None

    return ";".join([
        "V0",
        client_id,
        tx.process_type,
        tx.process_data,
        str(tx.transaction_number),
        str(tx.signature_counter),
        tx.transaction_start,
        tx.transaction_end,
        sig_algo,
        time_format,
        tx.signature_base64,
        public_key,
    ])


def build_receipt(session: Session, verkauf: Verkauf) -> ReceiptDocument:
    """Build the common receipt document from the stored sale."""
    name, address, phone, url = _shop_lines()
    vat_rows = sorted(verkauf.verkauf_mwst or [], key=lambda m: m.mwst_satz)
    vat_index = {round(float(row.mwst_satz), 5): i for i, row in enumerate(vat_rows, start=1)}
    tx = session.exec(
        select(TSETransaction)
        .where(TSETransaction.rechnungs_nr == verkauf.rechnungs_nr)
        .order_by(TSETransaction.transaction_id.desc())
    ).first()
    status = session.exec(
        select(AbrechnungTagTse).order_by(AbrechnungTagTse.id.desc())
    ).first()

    lines = [
        ReceiptLine(INDENT + _center(name), bold=True),
        ReceiptLine(INDENT + _center(address)),
        ReceiptLine(INDENT + _center(phone)),
        ReceiptLine(INDENT + _center(url)),
        ReceiptLine(INDENT + "-" * ROW_LENGTH),
        ReceiptLine(INDENT + _center(_datetime(verkauf.verkaufsdatum))),
        ReceiptLine(INDENT + _space_between("Rechnungsnummer:", verkauf.rechnungs_nr)),
        ReceiptLine(INDENT + "-" * ROW_LENGTH),
        ReceiptLine(INDENT + "Bezeichnung"),
        ReceiptLine(INDENT + _columns(
            [7, 6, 6, 7, 1], ["r"] * 5, ["Menge", "Stk", "Einzel", "Ges. €", "M"],
        )),
        ReceiptLine(INDENT + "-" * ROW_LENGTH),
    ]
    lines += _position_lines(session, verkauf, vat_index)
    lines += _total_lines(verkauf)
    lines += _tse_block(tx, status)
    return ReceiptDocument(
        rechnungs_nr=verkauf.rechnungs_nr,
        lines=lines,
        qr_content=tse_qr_content(tx, status),
    )


def render_escpos(document: ReceiptDocument) -> bytes:
    """ESC/POS job; the printer has no QR support, so the PDF carries the TSE QR."""
    data = bytearray(ESC + b"@" + ESC + b"t\x13" + ESC + b"M\x01")  # init, CP858, font B
    for line in document.lines:
        data += _escpos_line(line.text, bold=line.bold, font_a=line.large)
    data += b"\n" * 6 + GS + b"V\x00"  # feed 6 lines, full cut
    return bytes(data)


def render_pdf(document: ReceiptDocument) -> bytes:
    """PDF receipt with the DSFinV-K TSE QR code (80 mm wide)."""
    import segno
    from io import BytesIO
    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas

    page_width = 80 * mm
    margin = 5 * mm
    normal_size = 8.5
    large_size = 10.5
    normal_leading = 3.2 * mm
    large_leading = 4.2 * mm
    qr_size = 45 * mm
    qr_extra = qr_size + 12 * mm

    def leading(line: ReceiptLine) -> float:
        return large_leading if line.large else normal_leading

    height = 2 * margin + sum(leading(line) for line in document.lines)
    if document.qr_content:
        height += qr_extra
    height = max(height, 120 * mm)

    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=(page_width, height), pageCompression=1)
    pdf.setTitle(f"Quittung {document.rechnungs_nr}")
    pdf.setAuthor("Weltladenkasse")

    y = height - margin
    for line in document.lines:
        y -= leading(line)
        pdf.setFont("Courier-Bold" if line.bold else "Courier",
                    large_size if line.large else normal_size)
        pdf.drawString(margin, y, line.text)

    if document.qr_content:
        y -= 4 * mm
        pdf.setFont("Courier", 8)
        pdf.drawCentredString(page_width / 2, y, "TSE-Daten (QR)")
        y -= 4 * mm
        qr = segno.make(document.qr_content, error="m")
        matrix = qr.matrix
        border = 4
        modules = len(matrix) + 2 * border
        module = qr_size / modules
        left = (page_width - qr_size) / 2
        for row_index, row in enumerate(matrix):
            for col_index, value in enumerate(row):
                if value:
                    pdf.rect(
                        left + (col_index + border) * module,
                        y - (row_index + border + 1) * module,
                        module, module, stroke=0, fill=1,
                    )
        y -= qr_size

    pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def add_receipt_pdf(session: Session, rechnungs_nr: int, created_at: datetime) -> VerkaufPdf:
    """Create the public token row inside the sale/storno transaction."""
    row = VerkaufPdf(
        rechnungs_nr=rechnungs_nr,
        token=secrets.token_urlsafe(32),
        created_at=created_at,
        displayed_at=created_at,
    )
    session.add(row)
    return row


def ensure_receipt_token(
    session: Session, rechnungs_nr: int, retention_days: int
) -> VerkaufPdf:
    """Make a receipt current, regenerating its token when it has expired.

    A missing row or one older than `retention_days` gets a fresh token; the
    upload worker then publishes a new PDF. Recent rows are only moved to the
    front (`displayed_at`), so they keep their existing token/URL.
    """
    now = datetime.now(timezone.utc)
    row = session.exec(
        select(VerkaufPdf).where(VerkaufPdf.rechnungs_nr == rechnungs_nr)
    ).first()
    cutoff = now - timedelta(days=retention_days) if retention_days else None
    regenerate = row is None or (cutoff is not None and row.created_at < cutoff)
    if regenerate:
        if row is not None:
            session.delete(row)
            session.flush()
        row = VerkaufPdf(
            rechnungs_nr=rechnungs_nr,
            token=secrets.token_urlsafe(32),
            created_at=now,
            displayed_at=now,
        )
        session.add(row)
    else:
        row.displayed_at = now
        session.add(row)
    session.commit()
    session.refresh(row)
    return row
