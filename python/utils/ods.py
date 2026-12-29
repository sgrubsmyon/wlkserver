"""Fill ODF spreadsheet templates (ODS) without LibreOffice or jOpenDocument.

The templates in `VORLAGEN_DIR` are ordinary LibreOffice files. Values are
written by coordinate, like the Java POS did with jOpenDocument: existing cell
styles (currency, date, borders) stay intact, and rows are cloned from a model
row when a table grows. ODF files are ZIP containers of XML; this module uses
`odfpy` instead of patching that XML by hand.
"""
from __future__ import annotations

import copy
import io
from datetime import date, datetime
from decimal import Decimal

from odf.opendocument import load
from odf.table import Table, TableCell, TableRow
from odf.text import P


def load_sheet(content: bytes, model_row: int = 0) -> tuple:
    """Open an ODS file and return `(document, Sheet)` for its first sheet.

    `model_row` is the row cloned when the table has to grow (a data row in the
    template, so new rows keep its formatting).
    """
    document = load(io.BytesIO(content))
    tables = document.getElementsByType(Table)
    if not tables:
        raise ValueError("ODS template contains no table")
    return document, Sheet(document, tables[0], model_row)


def save(document) -> bytes:
    """Serialize a loaded document back to ODS bytes."""
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def row_text(row, column: int) -> str:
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


def _copy(element):
    """Deep-copy a node without dragging the whole document along.

    odfpy nodes reference their `parentNode` and `ownerDocument`; a plain
    `copy.deepcopy` follows those links and copies the entire document for
    every cell, which made exports take minutes.
    """
    memo = {}
    for link in (element.parentNode, element.ownerDocument,
                 element.previousSibling, element.nextSibling):
        if link is not None:
            memo[id(link)] = link
    clone = copy.deepcopy(element, memo)
    clone.parentNode = None  # addElement() would otherwise unlink it from the real tree
    _register(clone, element.ownerDocument)
    return clone


def _register(element, document) -> None:
    """Register a cloned subtree in odfpy's element cache.

    odfpy looks up every node it removes from the tree in `element_dict`, so a
    clone that is later restructured (e.g. split repeated cells) must be listed.
    """
    if document is None:
        return
    document.element_dict.setdefault(element.qname, []).append(element)
    for child in element.childNodes:
        if child.nodeType == child.ELEMENT_NODE:
            _register(child, document)


class Sheet:
    """Coordinate-based cell writer for one sheet of a loaded template."""

    def __init__(self, document, table, model_row: int = 0):
        self.document = document
        self.table = table
        self.model_row(model_row)

    def model_row(self, index: int) -> None:
        """Use the row at `index` as the template for rows the table has to grow."""
        self._model = _copy(self.table.getElementsByType(TableRow)[index])
        if self._model.getAttribute("numberrowsrepeated") is not None:
            self._model.setAttribute("numberrowsrepeated", 1)

    def set(self, row: int, column: int, value, currency: bool = False,
            style: str | None = None) -> None:
        """Set one cell (0-based), growing the table by cloning the model row.

        `currency` writes a money value even when the template cell has no
        currency format (unstyled cells would otherwise show a bare number);
        `style` applies an existing cell style, e.g. the template's currency cell.
        """
        table_row = self._row(row)
        cells = _expand_row(table_row, column + 1)
        if style is not None:
            cells[column].setAttribute("stylename", style)
        _set_value(cells[column], value, currency)

    def cell_style(self, row: int, column: int) -> str | None:
        """Cell style name at a coordinate, to reuse it elsewhere in the sheet."""
        return _expand_row(self._row(row), column + 1)[column].getAttribute("stylename")

    def _row(self, index: int) -> TableRow:
        # Rows may be stored as one element with `number-rows-repeated` (e.g. 8
        # empty spacer rows). Index by the row the user sees, like LibreOffice
        # and jOpenDocument do, splitting the repeated run when needed.
        position = 0
        for row in list(self.table.getElementsByType(TableRow)):
            repeat = int(row.getAttribute("numberrowsrepeated") or 1)
            if index < position + repeat:
                if repeat > 1:
                    _split_row(row, index - position)
                return row
            position += repeat
        while position <= index:
            clone = _copy(self._model)
            for cell in clone.getElementsByType(TableCell):
                for child in cell.childNodes:
                    child.parentNode = None
                cell.childNodes.clear()
                for attribute in ("valuetype", "value", "datevalue", "timevalue", "booleanvalue"):
                    if cell.getAttribute(attribute) is not None:
                        cell.removeAttribute(attribute)
            self.table.addElement(clone)
            position += int(clone.getAttribute("numberrowsrepeated") or 1)
        return clone


def _split_row(row: TableRow, offset: int) -> None:
    """Split a repeated row run: single rows up to `offset`, remainder still repeated."""
    repeat = int(row.getAttribute("numberrowsrepeated") or 1)
    row.setAttribute("numberrowsrepeated", 1)
    for _ in range(offset):
        row.parentNode.insertBefore(_copy(row), row)
    rest = repeat - offset - 1
    if rest > 0:
        tail = _copy(row)
        tail.setAttribute("numberrowsrepeated", rest)
        row.parentNode.insertBefore(tail, row.nextSibling)


def _expand_row(row: TableRow, upto: int) -> list:
    """Materialize repeated cells up to `upto`, keeping the rest repeated.

    Covered cells of merged cells must keep their position: removing only the
    real cells would leave them at the front of the row and shift the visible
    content right by the span width.
    """
    specs = [
        (cell, int(cell.getAttribute("numbercolumnsrepeated") or 1))
        for cell in row.childNodes
        if cell.tagName in ("table:table-cell", "table:covered-table-cell")
    ]
    for cell, _ in specs:
        row.removeChild(cell)
    cells, index = [], 0
    for cell, repeat in specs:
        while repeat > 0 and index < upto:
            single = _copy(cell)
            single.setAttribute("numbercolumnsrepeated", 1)
            row.addElement(single)
            cells.append(single)
            repeat -= 1
            index += 1
        if repeat > 0:
            rest = _copy(cell)
            rest.setAttribute("numbercolumnsrepeated", repeat)
            row.addElement(rest)
    while len(cells) < upto:  # row had fewer cells than requested
        filler = _copy(cells[-1]) if cells else TableCell()
        row.addElement(filler)
        cells.append(filler)
    return cells


def _set_value(cell: TableCell, value, currency: bool = False) -> None:
    """Write a string, number or date into a cell, clearing its old content."""
    for child in list(cell.childNodes):
        cell.removeChild(child)
    for attribute in ("valuetype", "value", "datevalue", "timevalue", "booleanvalue", "currency"):
        if cell.getAttribute(attribute) is not None:
            cell.removeAttribute(attribute)
    if value is None:
        return
    if isinstance(value, bool):
        cell.setAttribute("valuetype", "boolean")
        cell.setAttribute("booleanvalue", "true" if value else "false")
        cell.addElement(P(text="WAHR" if value else "FALSCH"))
    elif isinstance(value, (int, float, Decimal)):
        cell.setAttribute("valuetype", "currency" if currency else "float")
        cell.setAttribute("value", _decimal(value))
        if currency:
            cell.setAttribute("currency", "EUR")
    elif isinstance(value, datetime):
        cell.setAttribute("valuetype", "date")
        cell.setAttribute("datevalue", value.strftime("%Y-%m-%dT%H:%M:%S"))
        cell.addElement(P(text=value.strftime("%d.%m.%Y %H:%M:%S")))
    elif isinstance(value, date):
        cell.setAttribute("valuetype", "date")
        cell.setAttribute("datevalue", value.strftime("%Y-%m-%d"))
        cell.addElement(P(text=value.strftime("%d.%m.%Y")))
    else:
        cell.setAttribute("valuetype", "string")
        cell.addElement(P(text=str(value)))


def _decimal(value) -> str:
    number = Decimal(str(value))
    return format(number.normalize(), "f") if number == number.to_integral() else str(number)
