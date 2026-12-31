"""Planned and applied changes of the FHZ price list (`business/fhz_import.py`)."""
from datetime import datetime, timezone

import pytest
from odf.opendocument import OpenDocumentSpreadsheet
from odf.style import Style, TextProperties
from odf.table import Table, TableCell, TableRow
from odf.text import P
from sqlmodel import select

from python.business.fhz_import import (
    AUSLISTEN,
    GEAENDERT,
    IGNORIERT,
    KONFLIKT,
    NEU,
    UNVERAENDERT,
    apply_plan,
    parse_fhz_template,
    plan_import,
)
from python.models import Artikel, FhzProduktgruppe, FhzVorlageZeile, Lieferant, Mwst, Produktgruppe

HEADER = {1: "Bio", 2: "vegan (v)", 3: "Lieferant", 4: "Artikel- nummer", 5: "x",
          6: "Bezeichnung", 7: "Einheit", 10: "Herkunftsland", 11: "VPE",
          12: "je Ein- heit", 15: "MwSt", 17: "Bestell- menge (Stk.)",
          19: "nicht lieferbar", 21: "Anmerkungen"}


def _row(values: dict, strike: bool = False):
    row = TableRow()
    for column in range(24):
        value = values.get(column)
        if isinstance(value, float):
            cell = TableCell(valuetype="float", value=value,
                             stylename="Strike" if strike and column in (4, 6) else None)
        else:
            cell = TableCell(valuetype="string",
                             stylename="Strike" if strike and column in (4, 6) else None)
            if value:
                cell.addElement(P(text=value))
        row.addElement(cell)
    return row


def _template(tmp_path, rows):
    document = OpenDocumentSpreadsheet()
    strike = Style(name="Strike", family="table-cell")
    strike.addElement(TextProperties(textlinethroughstyle="solid"))
    document.automaticstyles.addElement(strike)
    table = Table(name="Sheet1")
    table.addElement(_row(HEADER))
    for labels, values, struck in rows:
        if labels:
            table.addElement(_row({6: labels}))
        table.addElement(_row(values, strike=struck))
    document.spreadsheet.addElement(table)
    path = tmp_path / "Bestellvorlage_FHZ.ods"
    document.save(str(path))
    return parse_fhz_template(path.read_bytes())


@pytest.fixture
def gelaende(session):
    mwst = Mwst(mwst_satz=0.07, dsfinvk_ust_schluessel=2)
    session.add(mwst)
    session.commit()
    session.refresh(mwst)
    lieferant = Lieferant(lieferant_name="El Puente", lieferant_kurzname="EP")
    gruppe = Produktgruppe(produktgruppen_name="Kaffee", mwst_id=mwst.mwst_id)
    session.add(lieferant)
    session.add(gruppe)
    session.commit()
    session.refresh(lieferant)
    session.refresh(gruppe)
    return {"lieferant": lieferant, "gruppe": gruppe, "mwst": mwst}


def _artikel(session, gelaende, nr, preis=8.49, empf=None, menge=250.0, einheit="g",
             vpe=6, setgroesse=1, beliebtheit=2):
    artikel = Artikel(artikel_nr=nr, artikel_name=f"Artikel {nr}", vk_preis=preis,
                      empf_vk_preis=preis if empf is None else empf,
                      menge=menge, einheit=einheit, vpe=vpe,
                      setgroesse=setgroesse, ek_preis=5.0,
                      produktgruppen_id=gelaende["gruppe"].produktgruppen_id,
                      lieferant_id=gelaende["lieferant"].lieferant_id,
                      beliebtheit=beliebtheit)
    session.add(artikel)
    session.commit()
    session.refresh(artikel)
    return artikel


def test_plan_reports_price_change_and_new_article(session, gelaende, tmp_path):
    _artikel(session, gelaende, "AT1-13-120", preis=8.49)
    zeilen = _template(tmp_path, [
        ("Kaffee", {3: "EP", 4: "AT1-13-120", 6: "Oromia gemahlen", 7: "250",
                    8: "g", 10: "Äthiopien", 11: "6", 12: 9.49}, False),
        (None, {3: "EP", 4: "AT1-13-999", 6: "Neuer Kaffee", 7: "500",
                8: "g", 11: "6", 12: 15.0}, False),
    ])

    plan = plan_import(session, zeilen).zeilen

    geaendert, neu = plan
    assert geaendert.status == GEAENDERT
    assert {(a.feld, a.neu) for a in geaendert.aenderungen} == {
        ("empf_vk_preis", 9.49), ("vk_preis", 9.49), ("herkunft", "Äthiopien")}
    assert neu.status == NEU
    assert neu.lieferant_id == gelaende["lieferant"].lieferant_id
    assert {(a.feld, a.neu) for a in neu.aenderungen} == {
        ("menge", 500.0), ("einheit", "g"), ("vpe", 6),
        ("empf_vk_preis", 15.0), ("vk_preis", 15.0)}


def test_plan_keeps_unchanged_rows_and_divides_sets(session, gelaende, tmp_path):
    _artikel(session, gelaende, "SA1-15-204", preis=2.5, empf=12.5, menge=5.0, vpe=6, setgroesse=5)
    zeilen = _template(tmp_path, [
        (None, {3: "EP", 4: "SA1-15-204", 6: "Artikel SA1-15-204", 7: "25",
                8: "g", 11: "6", 12: 12.5}, False),
    ])

    (eintrag,) = plan_import(session, zeilen).zeilen

    assert eintrag.status == UNVERAENDERT
    assert eintrag.aenderungen == []


def test_plan_marks_struck_article_for_delisting(session, gelaende, tmp_path):
    _artikel(session, gelaende, "KO2-13-002", preis=25.99, beliebtheit=1)
    zeilen = _template(tmp_path, [
        (None, {3: "EP", 4: "KO2-13-002", 6: "Artikel KO2-13-002", 7: "1000",
                8: "g", 11: "5", 12: 25.99, 21: "nicht mehr im Sortiment"}, True),
    ])

    (eintrag,) = plan_import(session, zeilen).zeilen

    assert eintrag.status == AUSLISTEN
    assert len(eintrag.aenderungen) == 1
    assert eintrag.aenderungen[0].feld == "beliebtheit"
    assert eintrag.aenderungen[0].neu == -1
    assert "nicht mehr im Sortiment" in eintrag.hinweise


def test_plan_blocks_only_conflicting_duplicates(session, gelaende, tmp_path):
    _artikel(session, gelaende, "A1", preis=3.0)
    zeilen = _template(tmp_path, [
        (None, {3: "EP", 4: "A1", 6: "Artikel A1", 7: "1", 8: "St.", 12: 3.0}, False),
        (None, {3: "EP", 4: "A1", 6: "Artikel A1", 7: "1", 8: "St.", 12: 4.0}, False),
    ])

    plan = plan_import(session, zeilen).zeilen

    assert [eintrag.status for eintrag in plan] == [KONFLIKT, KONFLIKT]
    assert all(eintrag.webshop_url.startswith("https://www.el-puente.de/") for eintrag in plan)


def test_apply_writes_price_version_and_delisting(session, gelaende, tmp_path):
    artikel = _artikel(session, gelaende, "AT1-13-120", preis=8.49)
    gestrichen = _artikel(session, gelaende, "KO2-13-002", preis=25.99, beliebtheit=1)
    zeilen = _template(tmp_path, [
        (None, {3: "EP", 4: "AT1-13-120", 6: "Artikel AT1-13-120", 7: "250",
                8: "g", 10: "Äthiopien", 11: "6", 12: 9.49}, False),
        (None, {3: "EP", 4: "KO2-13-002", 6: "Artikel KO2-13-002", 7: "1000",
                8: "g", 11: "5", 12: 25.99, 21: "nicht mehr im Sortiment"}, True),
    ])
    plan = plan_import(session, zeilen).zeilen

    ergebnisse = apply_plan(session, zeilen, {eintrag.zeile: {} for eintrag in plan})

    assert [ergebnis["status"] for ergebnis in ergebnisse] == ["aktualisiert", "ausgelistet"]

    neu = session.exec(select(Artikel).where(
        Artikel.artikel_nr == "AT1-13-120", Artikel.aktiv == True)).one()  # noqa: E712
    assert float(neu.vk_preis) == 9.49
    assert float(neu.empf_vk_preis) == 9.49
    assert neu.herkunft == "Äthiopien"
    assert session.get(Artikel, artikel.artikel_id).aktiv is False  # old version kept

    ausgelistet = session.get(Artikel, gestrichen.artikel_id)
    assert ausgelistet.beliebtheit == -1
    assert ausgelistet.aktiv is True  # still sellable


def test_apply_creates_new_article_with_chosen_group(session, gelaende, tmp_path):
    zeilen = _template(tmp_path, [
        (None, {3: "EP", 4: "NEU-1", 6: "Neuer Kaffee", 7: "500", 8: "g",
                11: "6", 12: 15.0}, False),
    ])
    (eintrag,) = plan_import(session, zeilen).zeilen
    assert eintrag.status == NEU

    ergebnisse = apply_plan(session, zeilen, {eintrag.zeile: {
        "produktgruppen_id": gelaende["gruppe"].produktgruppen_id}})

    assert ergebnisse[0]["status"] == "angelegt"
    neu = session.exec(select(Artikel).where(Artikel.artikel_nr == "NEU-1")).one()
    assert neu.artikel_name == "Neuer Kaffee"
    assert float(neu.menge) == 500.0
    assert neu.einheit == "g"
    assert float(neu.vk_preis) == 15.0
    assert neu.produktgruppen_id == gelaende["gruppe"].produktgruppen_id


def test_apply_skips_rows_without_approval(session, gelaende, tmp_path):
    _artikel(session, gelaende, "A1", preis=3.0)
    zeilen = _template(tmp_path, [
        (None, {3: "EP", 4: "A1", 6: "Artikel A1", 7: "1", 8: "St.", 12: 4.0}, False),
    ])

    assert apply_plan(session, zeilen, {}) == []
    assert float(session.exec(select(Artikel).where(Artikel.artikel_nr == "A1")).one().vk_preis) == 3.0


def test_plan_ignores_pfand_rows(session, gelaende, tmp_path):
    zeilen = _template(tmp_path, [
        ("Erfrischungsgetränke", {6: "Pfand"}, False),
        (None, {3: "EP", 4: "PFAND1", 6: "Pfand: Flasche 1 l", 7: "1"}, False),
    ])

    (eintrag,) = plan_import(session, zeilen).zeilen

    assert eintrag.status == IGNORIERT


def test_plan_does_not_create_struck_articles(session, gelaende, tmp_path):
    zeilen = _template(tmp_path, [
        (None, {3: "EP", 4: "WEG-1", 6: "Ausgelistet", 7: "100", 8: "g",
                12: 2.0, 21: "nicht mehr im Sortiment"}, True),
    ])

    (eintrag,) = plan_import(session, zeilen).zeilen

    assert eintrag.status == IGNORIERT
    assert "nicht angelegt" in eintrag.hinweise[-1]


def test_snapshot_reports_and_delists_vanished_articles(session, gelaende, tmp_path):
    artikel = _artikel(session, gelaende, "A1", preis=3.0, menge=None, einheit="St.")
    zeilen = _template(tmp_path, [
        (None, {3: "EP", 4: "A1", 6: "Artikel A1", 7: "1", 8: "St.", 12: 3.0}, False),
    ])
    (eintrag,) = plan_import(session, zeilen).zeilen
    apply_plan(session, zeilen, {eintrag.zeile: {}})

    snapshot = session.exec(select(FhzVorlageZeile)).all()
    assert [(zeile.artikel_nr, zeile.artikel_id) for zeile in snapshot] == [("A1", artikel.artikel_id)]

    # The next issue no longer lists A1: it is reported and can be delisted.
    leer = _template(tmp_path, [])
    plan = plan_import(session, leer)
    assert [(e.artikel_nr, e.status) for e in plan.verschwunden] == [("A1", "verschwunden")]

    apply_plan(session, leer, {}, auslisten=[artikel.artikel_id])

    assert session.get(Artikel, artikel.artikel_id).beliebtheit == -1
    assert session.exec(select(FhzVorlageZeile)).all() == []


def test_group_mapping_is_learned_and_proposed(session, gelaende, tmp_path):
    zeilen = _template(tmp_path, [
        ("Kaffee", {3: "EP", 4: "NEU-1", 6: "Neuer Kaffee", 7: "500", 8: "g",
                    11: "6", 12: 15.0}, False),
    ])
    (eintrag,) = plan_import(session, zeilen).zeilen
    assert eintrag.produktgruppen_id is None

    apply_plan(session, zeilen, {eintrag.zeile: {
        "produktgruppen_id": gelaende["gruppe"].produktgruppen_id}})

    mapping = session.get(FhzProduktgruppe, "Kaffee")
    assert mapping.produktgruppen_id == gelaende["gruppe"].produktgruppen_id

    # The next new article in the same block gets the group suggested.
    naechste = _template(tmp_path, [
        ("Kaffee", {3: "EP", 4: "NEU-2", 6: "Noch ein Kaffee", 7: "500", 8: "g",
                    11: "6", 12: 16.0}, False),
    ])
    (vorschlag,) = plan_import(session, naechste).zeilen
    assert vorschlag.produktgruppen_id == gelaende["gruppe"].produktgruppen_id
