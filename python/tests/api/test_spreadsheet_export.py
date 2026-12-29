"""Spreadsheet (ODS) exports: template filling and the download endpoints."""
import io
import json
from datetime import datetime, timezone
from decimal import Decimal
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient
from odf.opendocument import OpenDocumentSpreadsheet, load
from odf.table import CoveredTableCell, Table, TableCell, TableRow
from odf.text import P
from sqlmodel import delete, select

from python.main import app
from python.models import (
    AbrechnungTag,
    AbrechnungTagMwst,
    Artikel,
    Bestellung,
    BestellungDetails,
    Kassenstand,
    Lieferant,
    Mwst,
    Produktgruppe,
    User,
    Verkauf,
    Zaehlprotokoll,
    ZaehlprotokollDetails,
)
from python.session import get_session
from python.utils import ods

TEMPLATES = ("Bestellvorlage_LM.ods", "Bestellvorlage_KHW.ods", "Inventur.ods",
             "Tagesabrechnung.ods", "Monatsabrechnung.ods", "Jahresabrechnung.ods")


def _write_template(path):
    """Minimal ODS with a header-style row above a data row."""
    document = OpenDocumentSpreadsheet()
    table = Table(name="Sheet1")
    for _ in range(32):
        row = TableRow()
        row.addElement(TableCell(numbercolumnsrepeated=50))
        table.addElement(row)
    document.spreadsheet.addElement(table)
    document.save(str(path))


def _write_fhz_template(path):
    """FHZ-like template: one header row and article rows; supplier labels vary."""
    document = OpenDocumentSpreadsheet()
    table = Table(name="Sheet1")
    header = TableRow()
    labels = {3: "Lieferant", 4: "Artikel- nummer", 6: "Bezeichnung", 7: "Einheit",
              17: "Bestell- menge (Stk.)"}
    for column in range(20):
        cell = TableCell(valuetype="string")
        if column in labels:
            cell.addElement(P(text=labels[column]))
        header.addElement(cell)
    table.addElement(header)
    # The supplier of A2 is written in two paragraphs, like in the real template.
    for supplier, number, name in (("A1", "A1", "Artikel A1"),
                                   (("WeltPartner", "Partner"), "A2", "Artikel A2")):
        row = TableRow()
        for column in range(20):
            cell = TableCell(valuetype="string")
            value = {3: supplier, 4: number, 6: name, 7: "250", 8: "g", 9: "Beutel"}.get(column)
            if isinstance(value, tuple):
                for part in value:
                    cell.addElement(P(text=part))
            elif value:
                cell.addElement(P(text=value))
            row.addElement(cell)
        table.addElement(row)
    document.spreadsheet.addElement(table)
    document.save(str(path))


@pytest.fixture
def templates(tmp_path, monkeypatch):
    for name in TEMPLATES:
        _write_template(tmp_path / name)
    monkeypatch.setenv("VORLAGEN_DIR", str(tmp_path))
    return tmp_path


@pytest.fixture
def client(session):
    app.dependency_overrides[get_session] = lambda: session
    with TestClient(app) as c:
        r = c.post("/auth/login", json={"username": "test", "password": "test"})
        c.headers["Authorization"] = "Bearer " + r.json()["access_token"]
        yield c
    app.dependency_overrides.clear()


def test_merged_cells_keep_their_position(tmp_path):
    """Covered cells of a merged cell must not move to the front and shift the row."""
    document = OpenDocumentSpreadsheet()
    table = Table(name="Sheet1")
    row = TableRow()
    for text in ("A", ""):
        cell = TableCell(valuetype="string")
        if text:
            cell.addElement(P(text=text))
        row.addElement(cell)
    merged = TableCell(valuetype="string", numbercolumnsspanned=3)
    merged.addElement(P(text="C"))
    row.addElement(merged)
    row.addElement(CoveredTableCell(numbercolumnsrepeated=2))
    row.addElement(TableCell(numbercolumnsrepeated=10))
    table.addElement(row)
    document.spreadsheet.addElement(table)
    path = tmp_path / "merged.ods"
    document.save(str(path))

    _, sheet = ods.load_sheet(path.read_bytes())
    sheet.set(0, 2, "neu")
    output = ods.save(sheet.document)

    assert [text for text, _ in _cells(output, 0)[:3]] == ["A", "", "neu"]


def _cells(ods_bytes, row_index):
    document = load(io.BytesIO(ods_bytes))
    rows = document.getElementsByType(Table)[0].getElementsByType(TableRow)
    result = []
    for cell in rows[row_index].getElementsByType(TableCell):
        text = "".join(n.data for p in cell.getElementsByType(P)
                       for n in p.childNodes if hasattr(n, "data"))
        result.append((text, cell.getAttribute("value")))
    return result


def _seed_artikel(session, nr="A1", vk=2.0, ek=11.9, mwst_satz=0.19):
    mwst = Mwst(mwst_satz=mwst_satz, dsfinvk_ust_schluessel=1)
    lieferant = Lieferant(lieferant_name=f"Lieferant {nr}", lieferant_kurzname=nr)
    session.add(mwst)
    session.add(lieferant)
    session.commit()
    session.refresh(mwst)
    session.refresh(lieferant)
    group = Produktgruppe(produktgruppen_name=f"Gruppe {nr}", mwst_id=mwst.mwst_id)
    session.add(group)
    session.commit()
    session.refresh(group)
    artikel = Artikel(artikel_nr=nr, artikel_name=f"Artikel {nr}", vk_preis=vk,
                      ek_preis=ek, setgroesse=10, ek_rabatt=0.10, vpe=6,
                      produktgruppen_id=group.produktgruppen_id,
                      lieferant_id=lieferant.lieferant_id)
    session.add(artikel)
    session.commit()
    session.refresh(artikel)
    return artikel


def _seed_order(session, artikel, typ="LM", stueckzahl=5):
    order = Bestellung(typ=typ, bestell_datum=datetime(2026, 11, 17, 12, tzinfo=timezone.utc),
                       jahr=2026, kw=46)
    session.add(order)
    session.commit()
    session.refresh(order)
    session.add(BestellungDetails(bestell_nr=order.bestell_nr, typ=typ, position=1,
                                  artikel_id=artikel.artikel_id, stueckzahl=stueckzahl))
    session.commit()
    return order


def test_bestellung_ods_export(client, session, templates):
    artikel = _seed_artikel(session)
    order = _seed_order(session, artikel)

    r = client.get(f"/export/bestellung/{order.bestell_nr}/ods?typ=LM")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith(
        "application/vnd.oasis.opendocument.spreadsheet")

    header = _cells(r.content, 1)
    assert header[2][0] == "17.11.2026"   # C2
    assert header[8][1] == "46"           # I2 (KW)

    row = _cells(r.content, 8)            # data starts at row 8
    assert row[0][0] == "Lieferant A1"
    assert row[1][0] == "A1"
    assert row[2][0] == "Artikel A1"
    assert row[3][1] == "6"               # VPE
    assert row[4][1] == "2"               # VK price (no recommended price)
    assert row[5][1] == "11.9"            # EK price
    assert row[6][1] == "0.19"            # VAT rate
    assert row[7][1] == "5"               # quantity


def test_fhz_ods_export_writes_quantity_and_lists_missing(client, session, templates):
    a1 = _seed_artikel(session, "A1")
    a2 = _seed_artikel(session, "A2")
    lieferant = session.get(Lieferant, a2.lieferant_id)
    lieferant.lieferant_name = "WeltPartner"
    lieferant.lieferant_kurzname = "wp"
    a3 = _seed_artikel(session, "A3")
    order = _seed_order(session, a1, typ="FHZ", stueckzahl=5)
    session.add(BestellungDetails(bestell_nr=order.bestell_nr, typ="FHZ", position=2,
                                  artikel_id=a2.artikel_id, stueckzahl=7))
    session.add(BestellungDetails(bestell_nr=order.bestell_nr, typ="FHZ", position=3,
                                  artikel_id=a3.artikel_id, stueckzahl=9))
    session.commit()
    _write_fhz_template(templates / "Bestellvorlage_FHZ.ods")

    r = client.get(f"/export/bestellung/{order.bestell_nr}/ods?typ=FHZ")
    assert r.status_code == 200
    assert _cells(r.content, 1)[17][1] == "5"  # A1 quantity in its template row
    assert _cells(r.content, 2)[17][1] == "7"  # A2 found despite the multi-line supplier
    missing = json.loads(unquote(r.headers["x-missing-articles"]))
    assert missing == [{"artikel_nr": "A3", "artikel_name": "Artikel A3"}]

    assert _cells(r.content, 3)[0][0] == ""  # separator row
    assert _cells(r.content, 4)[0][0] == "Nicht gefundene Artikel:"
    assert _cells(r.content, 5)[3][0] == "Lieferant"  # copied header row
    row = _cells(r.content, 6)
    assert row[3][0] == "A3"
    assert row[4][0] == "A3"
    assert row[6][0] == "Artikel A3"


def test_inventur_ods_export(client, session, templates):
    artikel = _seed_artikel(session)
    order = _seed_order(session, artikel, typ="IVT")

    r = client.get(f"/export/inventur/{order.bestell_nr}/ods")
    assert r.status_code == 200

    assert _cells(r.content, 0)[0][0] == "Inventur 31.12.2026"
    row = _cells(r.content, 3)
    assert row[0][0] == "A1"              # supplier short name
    assert row[1][0] == "A1"
    assert row[5][1] == "10"              # set size
    assert row[6][1] == "10"              # EK discount in percent
    assert row[7][1] == "11.9"            # EK price per set
    assert row[8][1] == "1.19"            # EK price per piece
    assert row[9][1] == "19"              # VAT in percent
    assert row[10][1] == "1"              # net per piece
    assert row[11][1] == "0.19"           # VAT per piece
    assert row[12][1] == "5"              # quantity
    assert row[13][1] == "5"              # net total
    assert row[14][1] == "0.95"           # VAT total
    assert row[15][1] == "5.95"           # gross total
    assert row[16][1] == "10"             # VK total


def test_missing_order_is_404(client, templates):
    assert client.get("/export/bestellung/999/ods?typ=LM").status_code == 404


def _seed_settlement(session):
    for _ in range(2):
        sale = Verkauf(verkaufsdatum=datetime(2026, 11, 17, 10, tzinfo=timezone.utc),
                       ec_zahlung=False)
        session.add(sale)
        session.commit()
    kassenstand = Kassenstand(buchungsdatum=datetime(2026, 11, 17, 20, tzinfo=timezone.utc),
                              neuer_kassenstand=5.0, manuell=True)
    session.add(kassenstand)
    session.commit()
    session.refresh(kassenstand)
    settlement = AbrechnungTag(z_kasse_id="1",
                              zeitpunkt=datetime(2026, 11, 17, 20, tzinfo=timezone.utc),
                              zeitpunkt_real=datetime(2026, 11, 17, 20, tzinfo=timezone.utc),
                              kassenstand_id=kassenstand.kassenstand_id,
                              beleg_nr_von=1, beleg_nr_bis=2)
    session.add(settlement)
    session.commit()
    session.refresh(settlement)
    session.add(AbrechnungTagMwst(id=settlement.id, mwst_satz=0.19, mwst_netto=10.0,
                                  mwst_betrag=1.9, bar_brutto=11.9))
    session.add(AbrechnungTagMwst(id=settlement.id, mwst_satz=0.07, mwst_netto=20.0,
                                  mwst_betrag=1.4, bar_brutto=0.0))
    session.commit()

    protocol = Zaehlprotokoll(abrechnung_tag_id=settlement.id,
                              zeitpunkt=datetime(2026, 11, 17, 19, 30, tzinfo=timezone.utc),
                              kommentar="passt", aktiv=True)
    session.add(protocol)
    session.commit()
    session.refresh(protocol)
    session.add(ZaehlprotokollDetails(zaehlprotokoll_id=protocol.id, anzahl=4, einheit=0.5))
    session.add(ZaehlprotokollDetails(zaehlprotokoll_id=protocol.id, anzahl=3, einheit=1.0))
    session.commit()
    return settlement


def test_tag_ods_export(client, session, templates):
    settlement = _seed_settlement(session)
    settlement.user_id = session.exec(select(User).where(User.username == "test")).one().user_id
    session.add(settlement)
    session.commit()

    r = client.get(f"/export/abrechnung/tag/{settlement.id}/ods")
    assert r.status_code == 200
    assert _cells(r.content, 0)[2][0] == "test"  # C1
    assert _cells(r.content, 6)[1][0].startswith("17.11.2026")  # B7 (date and time)
    assert _cells(r.content, 7)[1][1] == str(settlement.id)  # B8

    totals = [_cells(r.content, i)[1][1] for i in (9, 10, 11)]
    assert totals == ["33.3", "11.9", "21.4"]           # brutto, bar, EC

    # VAT block starts at row 13, sorted by rate, one blank row between rates
    assert _cells(r.content, 13)[0][0] == "7% MwSt. Brutto:"
    assert _cells(r.content, 13)[1][1] == "21.4"
    assert _cells(r.content, 17)[0][0] == "19% MwSt. Brutto:"

    # stornos/retouren are reset per VAT rate in use, then the withdrawals
    assert _cells(r.content, 21)[0][0] == "Storno (7%)"
    assert _cells(r.content, 21)[1][1] == "0"
    assert _cells(r.content, 23)[0][0] == "Retouren (7%)"
    assert _cells(r.content, 25)[0][0] == "Entnahmen"

    # count protocol block sits at the fixed row 27; all denominations are
    # printed, so the 0.50 € row is the sixth of them and the balances follow
    # the fixed 14-row block
    row = _cells(r.content, 27)
    assert row[0][0] == "Zählprotokoll:"
    assert row[1][0].startswith("17.11.2026")
    assert _cells(r.content, 33)[0][0] == "0,50 €, Anzahl:"
    assert _cells(r.content, 33)[1][1] == "4"
    assert _cells(r.content, 42)[0][0] == "Zähl-Kassenstand:"
    assert _cells(r.content, 42)[1][1] == "5"
    assert _cells(r.content, 43)[0][0] == "Soll-Kassenstand:"
    assert _cells(r.content, 44)[0][0] == "Differenz"
    assert _cells(r.content, 46)[0][0] == "Kommentar"
    assert _cells(r.content, 46)[1][0] == "passt"


def test_settlement_ods_without_count_protocol(client, session, templates):
    settlement = _seed_settlement(session)
    session.exec(delete(ZaehlprotokollDetails))
    session.exec(delete(Zaehlprotokoll))
    session.commit()

    r = client.get(f"/export/abrechnung/tag/{settlement.id}/ods")
    assert r.status_code == 200
    assert _cells(r.content, 9)[1][1] == "33.3"


def test_settlement_exports_are_archived(client, session, templates, tmp_path, monkeypatch):
    """The ODS download also stores the ODS and the Lexware CSV on the server."""
    settlement = _seed_settlement(session)
    # the drawer is booked back to its target balance after the settlement;
    # counted minus that balance is the cash taken out of the till
    session.add(Kassenstand(buchungsdatum=datetime(2026, 11, 17, 21, tzinfo=timezone.utc),
                            neuer_kassenstand=3.0, manuell=True, kommentar="Tagesabschluss"))
    session.commit()
    root = tmp_path / "abrechnungen"
    monkeypatch.setenv("ABRECHNUNGEN_EXPORT_DIR", str(root))

    r = client.get(f"/export/abrechnung/tag/{settlement.id}/ods")
    assert r.status_code == 200

    ods_file, = root.rglob("*.ods")
    txt_file, = root.rglob("*.txt")
    assert ods_file.parent.parent.parent == root / "Tagesabrechnungen"  # <year>/<month>
    assert ods_file.name.startswith("Tagesabrechnung_WL_Bonn_2026-11-17_")
    assert txt_file.with_suffix(".ods").name == ods_file.name
    # the download carries the same name as the archived copy
    assert r.headers["content-disposition"] == f"attachment; filename={ods_file.name}"

    lines = txt_file.read_text(encoding="iso-8859-1").splitlines()
    assert lines[0] == (
        "Belegdatum;Belegnummernkreis;Belegnummer;Buchungstext;Sollkonto;Habenkonto;"
        'Steuerschlüssel;Kostenstelle 1;Kostenstelle 2;Buchungsbetrag;Zusatzangaben'
    )
    cells = [line.split(";") for line in lines[1:]]
    assert [c[3:7] for c in cells] == [
        ['"Geldtransit Kartenzahlung Ausgang"', "1460", "1600", ""],
        ['"Erlöse 19% USt."', "1600", "4400", "3"],
        ['"Erlöse 7% USt."', "1600", "4300", "2"],
        ['"Geldtransit Kasse Ausgang"', "1461", "1600", ""],
    ]
    assert [c[9] for c in cells] == ["21,40", "11,90", "21,40", "2,00"]  # EC, 19%, 7%, cash


def test_daily_settlement_writes_exports_without_download(
    client, session, templates, tmp_path, monkeypatch
):
    """Creating a Tagesabschluss archives ODS + Lexware; the closing balance refreshes them."""
    root = tmp_path / "abrechnungen"
    monkeypatch.setenv("ABRECHNUNGEN_EXPORT_DIR", str(root))

    assert client.post("/verkauf/", json={}).status_code == 200
    r = client.post("/abrechnung/tag/", json={
        "zaehlprotokoll": {
            "kommentar": "Kasse stimmt",
            "details": [{"anzahl": 2, "einheit": 10}, {"anzahl": 1, "einheit": 5}],
        }
    })
    assert r.status_code == 200

    ods_file, = root.rglob("*.ods")
    txt_file, = root.rglob("*.txt")
    assert ods_file.name.startswith("Tagesabrechnung_WL_Bonn_")
    assert txt_file.with_suffix(".ods").name == ods_file.name
    assert "Geldtransit Kasse Ausgang" not in txt_file.read_text(encoding="iso-8859-1")

    # The "Kassenstand zurücksetzen" booking made after the settlement adds the
    # cash takings (counted 25.00 minus the new balance 15.00) to the archived files.
    r = client.post("/kassenstand/", json={
        "neuer_kassenstand": 15.0, "manuell": True, "kommentar": "Tagesabschluss",
    })
    assert r.status_code == 200
    lines = txt_file.read_text(encoding="iso-8859-1").splitlines()
    assert lines[-1].endswith('"Geldtransit Kasse Ausgang";1461;1600;;"";"";10,00;')


def test_unknown_settlement_is_404(client, templates):
    assert client.get("/export/abrechnung/tag/999/ods").status_code == 404
