"""Reading the FHZ order template back in (`business/fhz_import.py`)."""
from odf.opendocument import OpenDocumentSpreadsheet
from odf.style import Style, TextProperties
from odf.table import Table, TableCell, TableRow
from odf.text import LineBreak, P, Span

from python.business.fhz_import import parse_fhz_template

HEADER = {1: "Bio", 2: "vegan (v)", 3: "Lieferant", 4: "Artikel- nummer", 5: "x",
          6: "Bezeichnung", 7: "Einheit", 10: "Herkunftsland", 11: "VPE",
          12: "je Ein- heit", 15: "MwSt", 17: "Bestell- menge (Stk.)",
          21: "Anmerkungen"}


def _row(values: dict, cell_style: str | None = None, price_style: str | None = None):
    row = TableRow()
    for column in range(24):
        value = values.get(column)
        style = cell_style if column in (4, 6) else price_style if column == 12 else None
        if isinstance(value, float):
            cell = TableCell(valuetype="float", value=value, stylename=style)
        else:
            cell = TableCell(valuetype="string", stylename=style)
            if value:
                cell.addElement(P(text=value))
        row.addElement(cell)
    return row


def _write_template(path):
    document = OpenDocumentSpreadsheet()
    strike = Style(name="Strike", family="table-cell")
    strike.addElement(TextProperties(textlinethroughstyle="solid"))
    document.automaticstyles.addElement(strike)

    table = Table(name="Sheet1")
    table.addElement(_row({0: "Bestellvorlage Lebensmittel"}))
    table.addElement(_row(HEADER))
    table.addElement(_row({6: "Kaffee"}))                  # Übergruppe
    table.addElement(_row({6: "Länderkaffees"}))           # Untergruppe, direkt darunter
    table.addElement(_row({1: "BIO", 2: "V", 3: "EP", 4: "AT1-13-120", 5: "x",
                           6: "Oromia gemahlen", 7: "250", 8: "g", 9: "Beutel",
                           10: "Äthiopien", 11: "6", 12: 8.49, 15: "7%"}))
    table.addElement(_row({3: "WeltPartner", 4: "ET1-13-101", 6: "Café Sidamo",
                           7: "250", 8: "g", 9: "Beutel", 11: "10", 12: 8.59,
                           21: "nicht mehr im Sortiment"}, cell_style="Strike"))
    table.addElement(_row({}))                             # Leerzeile trennt Untergruppen
    table.addElement(_row({6: "Kaffee-Mischungen"}))       # weitere Untergruppe
    table.addElement(_row({3: "GEPA", 4: "3050901", 6: "Orgánico",
                           7: "250", 8: "g", 11: "6", 12: 7.99,
                           21: "Fest-Rabatt ab 1 VPE 20%"}, price_style="Strike"))
    document.spreadsheet.addElement(table)
    document.save(str(path))


def test_names_join_paragraphs_with_comma(tmp_path):
    """The FHZ breaks names over paragraphs, line breaks and spans."""
    document = OpenDocumentSpreadsheet()
    table = Table(name="Sheet1")
    table.addElement(_row(HEADER))

    # Two paragraphs, the second one in a span ("… entkoffeiniert" / "Bohnen").
    row = TableRow()
    for column in range(24):
        cell = TableCell(valuetype="string")
        if column == 3:
            cell.addElement(P(text="GEPA"))
        elif column == 4:
            cell.addElement(P(text="8950922"))
        elif column == 6:
            cell.addElement(P(text="Barista Caffè Crema entkoffeiniert"))
            paragraph = P()
            paragraph.addElement(Span(text="Bohnen"))
            cell.addElement(paragraph)
        elif column == 7:
            cell.addElement(P(text="250"))
        elif column == 8:
            cell.addElement(P(text="g"))
        row.addElement(cell)
    table.addElement(row)

    # One paragraph with a line break element.
    row = TableRow()
    for column in range(24):
        cell = TableCell(valuetype="string")
        if column == 4:
            cell.addElement(P(text="A2"))
        elif column == 6:
            paragraph = P(text="Kaffee")
            paragraph.addElement(LineBreak())
            paragraph.addElement(Span(text="gemahlen"))
            cell.addElement(paragraph)
        row.addElement(cell)
    table.addElement(row)
    document.spreadsheet.addElement(table)

    path = tmp_path / "namen.ods"
    document.save(str(path))
    zeilen = parse_fhz_template(path.read_bytes())

    assert zeilen[0].name == "Barista Caffè Crema entkoffeiniert, Bohnen"
    assert zeilen[1].name == "Kaffee, gemahlen"


def test_parse_fhz_template(tmp_path):
    path = tmp_path / "Bestellvorlage_FHZ.ods"
    _write_template(path)

    zeilen = parse_fhz_template(path.read_bytes())

    assert [zeile.artikel_nr for zeile in zeilen] == ["AT1-13-120", "ET1-13-101", "3050901"]
    oromia, sidamo, organico = zeilen

    # Headings become a hint path; a single heading continues the current section.
    assert oromia.gruppe == ("Kaffee", "Länderkaffees")
    assert sidamo.gruppe == ("Kaffee", "Länderkaffees")
    assert organico.gruppe == ("Kaffee", "Kaffee-Mischungen")

    assert oromia.lieferant == "EP"
    assert oromia.menge == 250.0
    assert oromia.einheit == "g"
    assert oromia.verpackung == "Beutel"
    assert oromia.herkunft == "Äthiopien"
    assert oromia.vpe == 6
    assert oromia.preis == 8.49
    assert oromia.mwst == "7%"
    assert (oromia.bio, oromia.vegan, oromia.bestandsortiment) == (True, True, True)
    assert oromia.gestrichen is False

    # Struck-through name = the FHZ dropped the article.
    assert sidamo.gestrichen is True
    assert sidamo.anmerkungen == "nicht mehr im Sortiment"

    # A struck price is a note on a valid row ("Fest-Rabatt"), not a delisting.
    assert organico.gestrichen is False
    assert organico.anmerkungen == "Fest-Rabatt ab 1 VPE 20%"


def test_strike_through_span(tmp_path):
    """Line-through can also sit on a text span instead of the cell style."""
    document = OpenDocumentSpreadsheet()
    strike = Style(name="StrikeText", family="text")
    strike.addElement(TextProperties(textlinethroughstyle="solid"))
    document.automaticstyles.addElement(strike)

    table = Table(name="Sheet1")
    table.addElement(_row(HEADER))
    row = TableRow()
    for column in range(24):
        cell = TableCell(valuetype="string")
        if column == 6:
            paragraph = P()
            paragraph.addElement(Span(stylename="StrikeText", text="Artikel"))
            cell.addElement(paragraph)
        elif column in (3, 4, 7):
            cell.addElement(P(text={3: "EP", 4: "A1", 7: "1"}[column]))
        row.addElement(cell)
    table.addElement(row)
    document.spreadsheet.addElement(table)

    path = tmp_path / "span.ods"
    document.save(str(path))
    zeilen = parse_fhz_template(path.read_bytes())

    assert zeilen[0].gestrichen is True
