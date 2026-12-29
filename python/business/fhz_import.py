"""Read the FHZ order template (`Bestellvorlage_FHZ.ods`) back in.

The same file that the order export fills is the FHZ price list: supplier,
article number, quantity/unit/package, origin, VPE and the recommended
end-consumer price ("je Einheit"). It is re-issued several times a year, so the
rows are matched like in the export: supplier label plus article number, with
the article number (unique in the template) as fallback.

Articles the FHZ drops are first listed with struck-through text and only
removed in the following issue; `gestrichen` exposes that marker early.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from odf.style import Style, TextProperties
from odf.table import TableRow
from odf.text import P, Span

from ..utils import ods


@dataclass(frozen=True)
class FhzSpalten:
    """Column numbers of one template issue, found by their header labels."""

    header_row: int
    lieferant: int
    artikel_nr: int
    name: int
    menge: int
    einheit: int
    verpackung: int | None
    herkunft: int | None
    vpe: int | None
    preis: int | None
    mwst: int | None
    anmerkungen: int | None
    bestandsortiment: int | None
    nicht_lieferbar: int | None
    bio: int | None
    vegan: int | None
    bestellmenge: int

    def max_column(self) -> int:
        values = [value for value in vars(self).values() if isinstance(value, int) and value > 1]
        return max(values) + 1 if values else 30


@dataclass
class FhzZeile:
    """One article row of the template."""

    zeile: int
    gruppe: tuple[str, ...]
    lieferant: str
    artikel_nr: str
    name: str
    menge: float | None = None
    einheit: str = ""
    verpackung: str = ""
    herkunft: str = ""
    vpe: int | None = None
    preis: float | None = None
    mwst: str = ""
    bio: bool = False
    vegan: bool = False
    bestandsortiment: bool = False
    nicht_lieferbar: bool = False
    anmerkungen: str = ""
    gestrichen: bool = False


def _labels(row, count: int = 40) -> list[str]:
    """Header labels with everything but letters and digits removed.

    The file writes "Artikel- nummer", "je Ein- heit" and "Bestell- menge (Stk.)",
    so the label is normalized before it is searched.
    """
    return [
        "".join(ch for ch in ods.row_text(row, column).casefold() if ch.isalnum())
        for column in range(count)
    ]


def _find(labels: list[str], *parts: str, exact: bool = False) -> int | None:
    for index, label in enumerate(labels):
        if not label:
            continue
        if exact and label == "".join(parts):
            return index
        if not exact and all(part in label for part in parts):
            return index
    return None


def fhz_layout(rows) -> FhzSpalten:
    """Header row and columns of the template, found by their labels.

    The quantity column carries the header "Einheit", its two unnamed neighbours
    hold the unit and the package ("250", "g", "Beutel").
    """
    for index, row in enumerate(rows[:60]):
        labels = _labels(row)
        if _find(labels, "bestell", "menge") is None:
            continue
        lieferant = _find(labels, "lieferant")
        artikel_nr = _find(labels, "artikel", "nummer")
        name = _find(labels, "bezeichnung")
        menge = _find(labels, "einheit", exact=True)
        bestellmenge = _find(labels, "bestell", "menge")
        if None in (lieferant, artikel_nr, name, menge, bestellmenge):
            continue
        return FhzSpalten(
            header_row=index,
            lieferant=lieferant,
            artikel_nr=artikel_nr,
            name=name,
            menge=menge,
            einheit=menge + 1,
            verpackung=menge + 2,
            herkunft=_find(labels, "herkunftsland"),
            vpe=_find(labels, "vpe"),
            preis=_find(labels, "je", "einheit"),
            mwst=_find(labels, "mwst"),
            anmerkungen=_find(labels, "anmerkungen"),
            bestandsortiment=_find(labels, "x", exact=True),
            nicht_lieferbar=_find(labels, "nicht", "lieferbar"),
            bio=_find(labels, "bio", exact=True),
            vegan=_find(labels, "vegan"),
            bestellmenge=bestellmenge,
        )
    raise RuntimeError("FHZ template has no 'Bestellmenge' header row")


def _cells(row, limit: int) -> dict[int, object]:
    """Cells of one row by column, reading repeated cells lazily."""
    cells, index = {}, 0
    for cell in row.childNodes:
        if cell.tagName not in ("table:table-cell", "table:covered-table-cell"):
            continue
        repeat = int(cell.getAttribute("numbercolumnsrepeated") or 1)
        for column in range(index, min(index + repeat, limit)):
            cells[column] = cell
        index += repeat
        if index >= limit:
            break
    return cells


def _text(cell) -> str:
    if cell is None:
        return ""
    return "".join(
        node.data
        for paragraph in cell.getElementsByType(P)
        for node in paragraph.childNodes
        if hasattr(node, "data")
    ).strip()


def _zahl(cell) -> float | None:
    if cell is None:
        return None
    raw = cell.getAttribute("value") or _text(cell)
    if not raw:
        return None
    try:
        return float(Decimal(str(raw).replace(",", ".")))
    except InvalidOperation:
        return None


class _Stricken:
    """Struck-through text, read from cell, paragraph and span styles.

    LibreOffice keeps the line-through in `style:text-properties` of whichever
    style carries it, so the cell style and its parents are searched as well as
    the paragraph and inline text styles of the cell.
    """

    def __init__(self, document):
        self._styles = {}
        for container in (document.styles, document.automaticstyles):
            for style in container.getElementsByType(Style):
                self._styles[style.getAttribute("name")] = style
        self._cache: dict[str, bool] = {}

    def _style(self, name) -> bool:
        key = name or ""
        if key not in self._cache:
            self._cache[key] = self._resolve(name)
        return self._cache[key]

    def _resolve(self, name) -> bool:
        seen = set()
        while name and name not in seen:
            seen.add(name)
            style = self._styles.get(name)
            if style is None:
                return False
            for properties in style.getElementsByType(TextProperties):
                value = properties.getAttribute("textlinethroughstyle")
                if value:
                    return value != "none"
            name = style.getAttribute("parentstylename")
        return False

    def any(self, *cells) -> bool:
        for cell in cells:
            if cell is None:
                continue
            if self._style(cell.getAttribute("stylename")):
                return True
            for paragraph in cell.getElementsByType(P):
                if self._style(paragraph.getAttribute("stylename")):
                    return True
                for span in paragraph.getElementsByType(Span):
                    if self._style(span.getAttribute("stylename")):
                        return True
        return False


def _gruppe(bisher: tuple[str, ...], lauf: list[str]) -> tuple[str, ...]:
    """Block headings above the next article.

    Consecutive heading rows open a new section (their own path), a single
    heading after a block is a new last level of the current section. The file
    is typed by hand and its nesting is not always consistent, so the path is a
    display and mapping hint only.
    """
    if len(lauf) >= 2 or not bisher:
        return tuple(lauf)
    return bisher[:-1] + tuple(lauf)


def parse_fhz_template(data: bytes) -> list[FhzZeile]:
    """All article rows of a template file, in file order."""
    document, sheet = ods.load_sheet(data)
    rows = sheet.table.getElementsByType(TableRow)
    spalten = fhz_layout(rows)
    stricken = _Stricken(document)
    limit = spalten.max_column()

    def text(cells, column):
        return _text(cells.get(column)) if column is not None else ""

    zeilen: list[FhzZeile] = []
    gruppe: tuple[str, ...] = ()
    lauf: list[str] = []
    for index in range(spalten.header_row + 1, len(rows)):
        cells = _cells(rows[index], limit)
        name = _text(cells.get(spalten.name))
        artikel_nr = _text(cells.get(spalten.artikel_nr))
        lieferant = _text(cells.get(spalten.lieferant))
        if not artikel_nr:
            if name and not lieferant:
                lauf.append(name)
            else:
                lauf = []  # a blank row ends the heading block
            continue
        if lauf:
            gruppe = _gruppe(gruppe, lauf)
            lauf = []
        vpe = _zahl(cells.get(spalten.vpe)) if spalten.vpe is not None else None
        zeilen.append(FhzZeile(
            zeile=index + 1,
            gruppe=gruppe,
            lieferant=lieferant,
            artikel_nr=artikel_nr,
            name=name,
            menge=_zahl(cells.get(spalten.menge)),
            einheit=text(cells, spalten.einheit),
            verpackung=text(cells, spalten.verpackung),
            herkunft=text(cells, spalten.herkunft),
            vpe=int(vpe) if vpe is not None else None,
            preis=_zahl(cells.get(spalten.preis)) if spalten.preis is not None else None,
            mwst=text(cells, spalten.mwst),
            bio=bool(text(cells, spalten.bio)),
            vegan=bool(text(cells, spalten.vegan)),
            bestandsortiment=bool(text(cells, spalten.bestandsortiment)),
            nicht_lieferbar=bool(text(cells, spalten.nicht_lieferbar)),
            anmerkungen=text(cells, spalten.anmerkungen),
            # Only the name and the number: struck prices mean "Fest-Rabatt",
            # "nur komplette VPE" and similar notes on otherwise valid rows.
            gestrichen=stricken.any(cells.get(spalten.name), cells.get(spalten.artikel_nr)),
        ))
    return zeilen
