"""FHZ price-list endpoints: preview and apply."""
import io
import json

import pytest
from fastapi.testclient import TestClient
from odf.opendocument import OpenDocumentSpreadsheet
from odf.style import Style, TextProperties
from odf.table import Table, TableCell, TableRow
from odf.text import P
from sqlmodel import select

from python.main import app
from python.models import Artikel, FhzVorlageZeile, Lieferant, Mwst, Produktgruppe, User
from python.session import get_session

HEADER = {1: "Bio", 2: "vegan (v)", 3: "Lieferant", 4: "Artikel- nummer", 5: "x",
          6: "Bezeichnung", 7: "Einheit", 10: "Herkunftsland", 11: "VPE",
          12: "je Ein- heit", 15: "MwSt", 17: "Bestell- menge (Stk.)",
          21: "Anmerkungen"}


def _row(values: dict):
    row = TableRow()
    for column in range(24):
        value = values.get(column)
        if isinstance(value, float):
            cell = TableCell(valuetype="float", value=value)
        else:
            cell = TableCell(valuetype="string")
            if value:
                cell.addElement(P(text=value))
        row.addElement(cell)
    return row


def _fhz_datei(rows: list[dict]) -> bytes:
    document = OpenDocumentSpreadsheet()
    strike = Style(name="Strike", family="table-cell")
    strike.addElement(TextProperties(textlinethroughstyle="solid"))
    document.automaticstyles.addElement(strike)
    table = Table(name="Sheet1")
    table.addElement(_row(HEADER))
    for values in rows:
        table.addElement(_row(values))
    document.spreadsheet.addElement(table)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _login(c):
    response = c.post("/auth/login", json={"username": "test", "password": "test"})
    c.headers["Authorization"] = "Bearer " + response.json()["access_token"]


@pytest.fixture
def admin_client(session):
    """Logged-in admin: the price import is admin-only."""
    user = session.exec(select(User).where(User.username == "test")).one()
    user.role = "admin"
    session.add(user)
    session.commit()
    app.dependency_overrides[get_session] = lambda: session
    with TestClient(app) as c:
        _login(c)
        yield c
    app.dependency_overrides.clear()


@pytest.fixture
def client(session):
    app.dependency_overrides[get_session] = lambda: session
    with TestClient(app) as c:
        _login(c)
        yield c
    app.dependency_overrides.clear()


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
    artikel = Artikel(artikel_nr="AT1-13-120", artikel_name="Oromia", vk_preis=8.49,
                      empf_vk_preis=8.49, menge=250.0, einheit="g", vpe=6,
                      produktgruppen_id=gruppe.produktgruppen_id,
                      lieferant_id=lieferant.lieferant_id, beliebtheit=2)
    session.add(artikel)
    session.commit()
    session.refresh(artikel)
    return {"lieferant": lieferant, "gruppe": gruppe, "artikel": artikel}


def _datei(mit_preis: float = 9.49) -> bytes:
    return _fhz_datei([
        {3: "EP", 4: "AT1-13-120", 6: "Oromia", 7: "250", 8: "g",
         10: "Äthiopien", 11: "6", 12: mit_preis},
    ])


def _upload(data: bytes):
    return {"file": ("Bestellvorlage_FHZ.ods", data,
                     "application/vnd.oasis.opendocument.spreadsheet")}


def test_vorschau_reports_changes_without_writing(admin_client, session, gelaende):
    response = admin_client.post("/import/fhz/vorschau", files=_upload(_datei()))

    assert response.status_code == 200
    body = response.json()
    assert len(body["hash"]) == 64
    assert body["zusammenfassung"]["geaendert"] == 1
    (zeile,) = body["zeilen"]
    assert zeile["artikel_nr"] == "AT1-13-120"
    assert zeile["artikel_id"] == gelaende["artikel"].artikel_id
    assert {(a["feld"], a["neu"]) for a in zeile["aenderungen"]} == {
        ("empf_vk_preis", 9.49), ("vk_preis", 9.49), ("herkunft", "Äthiopien")}

    assert float(session.get(Artikel, gelaende["artikel"].artikel_id).vk_preis) == 8.49


def test_anwenden_writes_approved_rows_and_snapshot(admin_client, session, gelaende):
    data = _datei()
    vorschau = admin_client.post("/import/fhz/vorschau", files=_upload(data)).json()
    freigaben = {str(zeile["zeile"]): {} for zeile in vorschau["zeilen"]}

    response = admin_client.post("/import/fhz/anwenden", files=_upload(data), data={
        "hash": vorschau["hash"], "freigaben": json.dumps(freigaben), "auslisten": "[]"})

    assert response.status_code == 200
    assert [ergebnis["status"] for ergebnis in response.json()["ergebnisse"]] == ["aktualisiert"]
    neu = session.exec(select(Artikel).where(Artikel.artikel_nr == "AT1-13-120",
                                             Artikel.aktiv == True)).one()  # noqa: E712
    assert float(neu.vk_preis) == 9.49
    snapshot = session.exec(select(FhzVorlageZeile)).all()
    assert [zeile.artikel_nr for zeile in snapshot] == ["AT1-13-120"]


def test_anwenden_rejects_a_foreign_file(admin_client, session, gelaende):
    response = admin_client.post("/import/fhz/anwenden", files=_upload(_datei()), data={
        "hash": "0" * 64, "freigaben": "{}", "auslisten": "[]"})

    assert response.status_code == 400
    assert "Vorschau" in response.json()["detail"]


def test_import_requires_admin(client, session, gelaende):
    response = client.post("/import/fhz/vorschau", files=_upload(_datei()))

    assert response.status_code == 403
