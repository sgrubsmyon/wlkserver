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

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from odf.style import Style, TextProperties
from odf.table import TableRow
from odf.text import P, Span
from sqlalchemy import func
from sqlalchemy.orm import selectinload
from sqlmodel import select

from ..models import Artikel, FhzProduktgruppe, FhzVorlageZeile, Lieferant
from ..utils import ods
from ..utils.einheiten import normalisiere
from ..utils.webshops import webshop_url

CENT = Decimal("0.01")
GRUPPEN_TRENNER = " › "

UNVERAENDERT = "unveraendert"
GEAENDERT = "geaendert"
NEU = "neu"
KONFLIKT = "konflikt"
AUSLISTEN = "auslisten"
IGNORIERT = "ignoriert"
VERSCHWUNDEN = "verschwunden"

# GEPA mini chocolate packs are a giveaway: the FHZ price is the purchase price
# plus this markup (Java `preisaenderung.specialTreatment`).
SONDERFALL_AUFSCHLAG = {"8901827": Decimal("2.40"), "8901828": Decimal("2.40")}


def match_key(text) -> str:
    """Letters and digits only, so supplier labels match despite line breaks.

    The FHZ template spells its suppliers freely ("Welt\\nPartner", "Fairkauf
    Handelsk.", "Sonnenglas"), so the label is compared with the supplier name and
    short name of the shop database without spaces and punctuation.
    """
    return "".join(ch for ch in (text or "").casefold() if ch.isalnum())


def _decimal(value) -> Decimal | None:
    if value is None or value == "":
        return None
    return Decimal(str(value))


def _gleich(a, b) -> bool:
    """Value comparison that ignores the float/Decimal difference."""
    if a is None or b is None:
        return a is b or (a in (None, "") and b in (None, ""))
    if isinstance(a, str) or isinstance(b, str):
        return a == b
    try:
        return Decimal(str(a)) == Decimal(str(b))
    except InvalidOperation:
        return a == b


@dataclass
class Aenderung:
    """One field the import would write."""

    feld: str
    alt: object
    neu: object


@dataclass
class FhzPlanZeile:
    """What the import would do with one template row."""

    zeile: int
    status: str
    artikel_nr: str
    artikel_name: str
    lieferant: str
    lieferant_id: int | None = None
    produktgruppen_id: int | None = None
    gruppe: tuple[str, ...] = ()
    artikel_id: int | None = None
    aenderungen: list[Aenderung] = field(default_factory=list)
    hinweise: list[str] = field(default_factory=list)
    webshop_url: str | None = None


@dataclass
class FhzPlan:
    """What one template issue would change, plus what vanished since last time."""

    zeilen: list[FhzPlanZeile] = field(default_factory=list)
    verschwunden: list[FhzPlanZeile] = field(default_factory=list)

    def zaehlung(self) -> dict[str, int]:
        zaehler: dict[str, int] = {}
        for eintrag in self.zeilen:
            zaehler[eintrag.status] = zaehler.get(eintrag.status, 0) + 1
        zaehler[VERSCHWUNDEN] = len(self.verschwunden)
        return zaehler


def _setgroesse(artikel: Artikel | None) -> int:
    return max(1, artikel.setgroesse or 1) if artikel is not None else 1


def _preise(zeile: FhzZeile, artikel: Artikel | None) -> tuple[Decimal | None, Decimal | None]:
    """Recommended price of the pack and our price per piece."""
    preis = _decimal(zeile.preis)
    if preis is None:
        return None, None
    aufschlag = SONDERFALL_AUFSCHLAG.get(match_key(zeile.artikel_nr))
    empfohlen = preis
    if aufschlag is not None:
        preis = preis + aufschlag
    setgroesse = _setgroesse(artikel)
    je_stueck = preis if setgroesse == 1 else (preis / setgroesse).quantize(CENT, rounding=ROUND_HALF_UP)
    return empfohlen, je_stueck


def _aenderungen(zeile: FhzZeile, artikel: Artikel) -> tuple[list[Aenderung], list[str]]:
    """Field diff of one template row against the stored article."""
    aenderungen: list[Aenderung] = []
    hinweise: list[str] = []

    empfohlen, je_stueck = _preise(zeile, artikel)
    if empfohlen is None:
        hinweise.append("Kein Preis in der Vorlage")
    else:
        if not _gleich(artikel.empf_vk_preis, empfohlen):
            aenderungen.append(Aenderung("empf_vk_preis", artikel.empf_vk_preis, float(empfohlen)))
        if not _gleich(artikel.vk_preis, je_stueck):
            aenderungen.append(Aenderung("vk_preis", artikel.vk_preis, float(je_stueck)))

    if zeile.vpe is not None and not _gleich(artikel.vpe, zeile.vpe):
        aenderungen.append(Aenderung("vpe", artikel.vpe, zeile.vpe))

    if zeile.herkunft and zeile.herkunft != (artikel.herkunft or ""):
        aenderungen.append(Aenderung("herkunft", artikel.herkunft, zeile.herkunft))

    if zeile.einheit in ("g", "ml"):
        setgroesse = _setgroesse(artikel)
        menge = zeile.menge / setgroesse if zeile.menge is not None else None
        if menge is not None and not _gleich(artikel.menge, menge):
            aenderungen.append(Aenderung("menge", artikel.menge, menge))
        if not _gleich(artikel.einheit, zeile.einheit):
            aenderungen.append(Aenderung("einheit", artikel.einheit, zeile.einheit))
    elif zeile.einheit == "St.":
        if artikel.einheit not in (None, "", "St."):
            aenderungen.append(Aenderung("einheit", artikel.einheit, "St."))
            hinweise.append("Artikel wird jetzt stückweise geführt, Menge bitte prüfen")
    else:
        hinweise.append("Einheit fehlt in der Vorlage")

    if zeile.name and match_key(zeile.name) != match_key(artikel.artikel_name):
        hinweise.append(f"Vorlagenname weicht ab: {zeile.name}")
    if zeile.nicht_lieferbar and artikel.lieferbar:
        aenderungen.append(Aenderung("lieferbar", artikel.lieferbar, False))
    return aenderungen, hinweise


def _kandidaten(session, zeilen: list[FhzZeile]) -> list[Artikel]:
    """Active articles whose number appears in the template (the match key)."""
    zahlen = {zeile.artikel_nr.casefold() for zeile in zeilen}
    return list(session.exec(
        select(Artikel)
        .where(Artikel.aktiv == True, func.lower(Artikel.artikel_nr).in_(zahlen))  # noqa: E712
        .options(selectinload(Artikel.lieferant))
    ).all())


def plan_import(session, zeilen: list[FhzZeile]) -> FhzPlan:
    """What the import would change, one entry per template row (no writes).

    Rows are matched like the order export: supplier label plus article number,
    falling back to the article number alone. Duplicate numbers inside the
    template only block the affected rows; the rest keeps going. Articles of the
    previous issue that are missing now are reported as vanished.
    """
    lieferanten = {}
    for lieferant in session.exec(select(Lieferant)).all():
        lieferanten.setdefault(match_key(lieferant.lieferant_name), lieferant)
        lieferanten.setdefault(match_key(lieferant.lieferant_kurzname), lieferant)

    zuordnung = {mapping.fhz_gruppe: mapping.produktgruppen_id
                 for mapping in session.exec(select(FhzProduktgruppe)).all()}

    by_supplier, by_number = {}, {}
    for artikel in _kandidaten(session, zeilen):
        nummer = match_key(artikel.artikel_nr)
        by_number.setdefault(nummer, artikel)
        if artikel.lieferant is not None:
            by_supplier.setdefault((match_key(artikel.lieferant.lieferant_name), nummer), artikel)
            by_supplier.setdefault((match_key(artikel.lieferant.lieferant_kurzname), nummer), artikel)

    doppelt: dict[str, list[FhzZeile]] = {}
    for zeile in zeilen:
        doppelt.setdefault(match_key(zeile.artikel_nr), []).append(zeile)

    plan: list[FhzPlanZeile] = []
    for zeile in zeilen:
        nummer = match_key(zeile.artikel_nr)
        planzeile = FhzPlanZeile(
            zeile=zeile.zeile,
            status=UNVERAENDERT,
            artikel_nr=zeile.artikel_nr,
            artikel_name=zeile.name,
            lieferant=zeile.lieferant,
            lieferant_id=lieferanten[match_key(zeile.lieferant)].lieferant_id
            if match_key(zeile.lieferant) in lieferanten else None,
            gruppe=zeile.gruppe,
            webshop_url=webshop_url(zeile.lieferant, None, zeile.artikel_nr),
        )

        gruppe = doppelt.get(nummer, [])
        if len(gruppe) > 1:
            gleich = all(
                (other.lieferant, other.name, other.menge, other.einheit, other.vpe, other.preis)
                == (zeile.lieferant, zeile.name, zeile.menge, zeile.einheit, zeile.vpe, zeile.preis)
                for other in gruppe
            )
            if gleich and zeile is not gruppe[0]:
                planzeile.status = IGNORIERT
                planzeile.hinweise.append("Doppelte Zeile, identisch - wird übersprungen")
                plan.append(planzeile)
                continue
            if not gleich:
                planzeile.status = KONFLIKT
                planzeile.hinweise.append("Artikel-Nr. kommt mehrfach in der Vorlage vor")
                plan.append(planzeile)
                continue

        artikel = by_supplier.get((match_key(zeile.lieferant), nummer)) or by_number.get(nummer)
        if artikel is not None:
            planzeile.artikel_id = artikel.artikel_id
            planzeile.produktgruppen_id = artikel.produktgruppen_id
            planzeile.artikel_name = artikel.artikel_name
            if artikel.lieferant is not None:
                planzeile.webshop_url = webshop_url(
                    artikel.lieferant.lieferant_name,
                    artikel.lieferant.lieferant_kurzname,
                    artikel.artikel_nr,
                ) or planzeile.webshop_url
            if zeile.gestrichen:
                planzeile.hinweise.append(zeile.anmerkungen or "in der Vorlage durchgestrichen")
                if artikel.beliebtheit == -1:
                    planzeile.hinweise.append("Bereits ausgelistet")
                else:
                    planzeile.status = AUSLISTEN
                    planzeile.aenderungen.append(Aenderung("beliebtheit", artikel.beliebtheit, -1))
            else:
                planzeile.aenderungen, diffs_hinweise = _aenderungen(zeile, artikel)
                planzeile.hinweise.extend(diffs_hinweise)
                if planzeile.aenderungen:
                    planzeile.status = GEAENDERT
            plan.append(planzeile)
            continue

        # Unknown article: the FHZ added it, or the number is a typo.
        if zeile.gestrichen:
            planzeile.status = IGNORIERT
            planzeile.hinweise.append(
                (zeile.anmerkungen or "in der Vorlage durchgestrichen") + " - nicht angelegt")
        elif any("pfand" in teil.casefold() for teil in zeile.gruppe):
            planzeile.status = IGNORIERT
            planzeile.hinweise.append("Pfandartikel - eigenes Pfandsystem")
        else:
            planzeile.status = NEU
            empfohlen, je_stueck = _preise(zeile, None)
            if zeile.menge is not None and zeile.einheit in ("g", "ml"):
                planzeile.aenderungen.append(Aenderung("menge", None, zeile.menge))
            if zeile.einheit:
                planzeile.aenderungen.append(Aenderung("einheit", None, zeile.einheit))
            if zeile.vpe is not None:
                planzeile.aenderungen.append(Aenderung("vpe", None, zeile.vpe))
            if zeile.herkunft:
                planzeile.aenderungen.append(Aenderung("herkunft", None, zeile.herkunft))
            if empfohlen is not None:
                planzeile.aenderungen.append(Aenderung("empf_vk_preis", None, float(empfohlen)))
            if je_stueck is not None:
                planzeile.aenderungen.append(Aenderung("vk_preis", None, float(je_stueck)))
            if planzeile.lieferant_id is None:
                planzeile.hinweise.append("Lieferant unbekannt - bitte auswählen")
            pfad = GRUPPEN_TRENNER.join(zeile.gruppe)
            planzeile.produktgruppen_id = zuordnung.get(pfad)
            planzeile.hinweise.append("Produktgruppe: " + (pfad or "unbekannt"))
            if pfad and planzeile.produktgruppen_id is None:
                planzeile.hinweise.append("Produktgruppe wählen - sie wird für den Pfad gemerkt")
        plan.append(planzeile)

    return FhzPlan(zeilen=plan, verschwunden=_verschwunden(session, zeilen))


def _verschwunden(session, zeilen: list[FhzZeile]) -> list[FhzPlanZeile]:
    """Articles of the previous issue that are not in this one any more.

    The FHZ usually strikes an article for one issue before removing it, but not
    always - this catches the rest. The number decides (an article may have been
    versioned since the snapshot), and only articles of the snapshot are looked
    at, so handicraft articles of the same suppliers are safe.
    """
    gesehen = {match_key(zeile.artikel_nr) for zeile in zeilen}
    alt_zeilen = [alt for alt in session.exec(select(FhzVorlageZeile)).all()
                  if match_key(alt.artikel_nr) not in gesehen]
    if not alt_zeilen:
        return []
    zahlen = {alt.artikel_nr.casefold() for alt in alt_zeilen}
    aktiv = {}
    for artikel in session.exec(
        select(Artikel).where(Artikel.aktiv == True,  # noqa: E712
                              func.lower(Artikel.artikel_nr).in_(zahlen))
    ).all():
        aktiv.setdefault(match_key(artikel.artikel_nr), artikel)

    verschwunden: dict[int, FhzPlanZeile] = {}
    for alt in alt_zeilen:
        artikel = aktiv.get(match_key(alt.artikel_nr))
        if artikel is None or artikel.beliebtheit == -1:
            continue
        verschwunden.setdefault(artikel.artikel_id, FhzPlanZeile(
            zeile=0,
            status=VERSCHWUNDEN,
            artikel_nr=artikel.artikel_nr,
            artikel_name=artikel.artikel_name,
            lieferant=alt.lieferant or "",
            artikel_id=artikel.artikel_id,
            produktgruppen_id=artikel.produktgruppen_id,
            aenderungen=[Aenderung("beliebtheit", artikel.beliebtheit, -1)],
            hinweise=["nicht mehr in der Vorlage"],
        ))
    return list(verschwunden.values())


def apply_plan(session, zeilen: list[FhzZeile], freigaben: dict[int, dict],
               auslisten: list[int] = ()) -> list[dict]:
    """Write the approved template rows and report what happened.

    `freigaben` maps the template row number to its decision; an entry may carry
    `lieferant_id`/`produktgruppen_id` for new articles. `auslisten` holds the
    article ids approved for delisting (the "vanished" rows). Rows without an
    entry are left alone, so a preview can be approved selectively. Finally the
    current template rows become the snapshot of the next run.
    """
    # Reuse the API's versioning path: price changes create a new article row.
    from ..routers.artikel import create_artikel, update_artikel
    from ..schemas import ArtikelCreate, ArtikelUpdate

    plan = plan_import(session, zeilen)
    ergebnisse = []
    for eintrag in plan.zeilen:
        entscheidung = freigaben.get(eintrag.zeile)
        if entscheidung is None or eintrag.status in (UNVERAENDERT, KONFLIKT, IGNORIERT):
            continue
        ergebnis = {"zeile": eintrag.zeile, "artikel_nr": eintrag.artikel_nr}
        try:
            if eintrag.status == AUSLISTEN:
                update_artikel(eintrag.artikel_id, ArtikelUpdate(beliebtheit=-1), session)
                ergebnis |= {"status": "ausgelistet", "artikel_id": eintrag.artikel_id}
            elif eintrag.status == GEAENDERT:
                felder = {aenderung.feld: aenderung.neu for aenderung in eintrag.aenderungen}
                update_artikel(eintrag.artikel_id, ArtikelUpdate(**felder), session)
                ergebnis |= {"status": "aktualisiert", "artikel_id": eintrag.artikel_id}
            elif eintrag.status == NEU:
                lieferant_id = entscheidung.get("lieferant_id") or eintrag.lieferant_id
                produktgruppen_id = entscheidung.get("produktgruppen_id") or eintrag.produktgruppen_id
                if lieferant_id is None or produktgruppen_id is None:
                    raise ValueError("Lieferant und Produktgruppe sind für neue Artikel nötig")
                felder = {aenderung.feld: aenderung.neu for aenderung in eintrag.aenderungen}
                neu = create_artikel(ArtikelCreate(
                    artikel_nr=eintrag.artikel_nr,
                    artikel_name=eintrag.artikel_name,
                    lieferant_id=lieferant_id,
                    produktgruppen_id=produktgruppen_id,
                    **felder,
                ), session)
                eintrag.artikel_id = neu.artikel_id
                _merke_gruppe(session, eintrag, produktgruppen_id)
                ergebnis |= {"status": "angelegt", "artikel_id": neu.artikel_id}
        except Exception as error:  # one broken row must not stop the import
            ergebnis |= {"status": "fehler", "fehler": str(error)}
        ergebnisse.append(ergebnis)

    for artikel_id in auslisten:
        eintrag = next((e for e in plan.verschwunden if e.artikel_id == artikel_id), None)
        if eintrag is None:
            continue
        ergebnis = {"zeile": 0, "artikel_nr": eintrag.artikel_nr}
        try:
            update_artikel(artikel_id, ArtikelUpdate(beliebtheit=-1), session)
            ergebnis |= {"status": "ausgelistet", "artikel_id": artikel_id}
        except Exception as error:
            ergebnis |= {"status": "fehler", "fehler": str(error)}
        ergebnisse.append(ergebnis)

    if freigaben or auslisten:
        _snapshot_speichern(session, plan)
    return ergebnisse


def _merke_gruppe(session, eintrag: FhzPlanZeile, produktgruppen_id: int) -> None:
    """Remember which product group belongs to this FHZ block path."""
    pfad = GRUPPEN_TRENNER.join(eintrag.gruppe)
    if not pfad:
        return
    mapping = session.get(FhzProduktgruppe, pfad)
    if mapping is None:
        session.add(FhzProduktgruppe(fhz_gruppe=pfad, produktgruppen_id=produktgruppen_id))
    else:
        mapping.produktgruppen_id = produktgruppen_id
        session.add(mapping)
    session.commit()


def _snapshot_speichern(session, plan: FhzPlan) -> None:
    """Replace the snapshot with the rows of this issue."""
    for alt in session.exec(select(FhzVorlageZeile)).all():
        session.delete(alt)
    jetzt = datetime.now(timezone.utc)
    for eintrag in plan.zeilen:
        if eintrag.status == IGNORIERT:
            continue
        session.add(FhzVorlageZeile(
            artikel_id=eintrag.artikel_id,
            lieferant=eintrag.lieferant or None,
            artikel_nr=eintrag.artikel_nr[:30],
            name=(eintrag.artikel_name or None),
            gesehen_am=jetzt,
        ))
    session.commit()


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


def _absatz_text(node) -> str:
    """Text of one paragraph in reading order, including text spans."""
    teile = []
    for child in node.childNodes:
        if hasattr(child, "data"):
            teile.append(child.data)
        elif child.tagName == "text:line-break":
            teile.append(", ")
        elif child.tagName == "text:tab":
            teile.append(" ")
        elif child.tagName == "text:s":
            teile.append(" " * int(child.getAttribute("c") or 1))
        elif child.nodeType == child.ELEMENT_NODE:
            teile.append(_absatz_text(child))  # e.g. a text:span
    return "".join(teile)


def _text(cell) -> str:
    """Cell text; line breaks become ", " ("… entkoffeiniert, Bohnen").

    The FHZ authors break names over several paragraphs or with `<text:line-break>`
    and style parts of them as spans, so the text is collected per paragraph and
    the paragraphs are joined instead of concatenated.
    """
    if cell is None:
        return ""
    absaetze = [_absatz_text(paragraph).strip() for paragraph in cell.getElementsByType(P)]
    return ", ".join(teil for teil in absaetze if teil)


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
        menge, einheit = normalisiere(
            _zahl(cells.get(spalten.menge)), text(cells, spalten.einheit))
        zeilen.append(FhzZeile(
            zeile=index + 1,
            gruppe=gruppe,
            lieferant=lieferant,
            artikel_nr=artikel_nr,
            name=name,
            menge=menge,
            einheit=einheit or "",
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
