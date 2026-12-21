"""ESC/POS receipt bytes for the client-side print agent."""
import pytest
from fastapi.testclient import TestClient

from python.main import app
from python.models import Artikel, Lieferant, Mwst, Produktgruppe
from python.session import get_session


@pytest.fixture
def client(session):
    app.dependency_overrides[get_session] = lambda: session
    with TestClient(app) as c:
        r = c.post("/auth/login", json={"username": "test", "password": "test"})
        c.headers["Authorization"] = "Bearer " + r.json()["access_token"]
        yield c
    app.dependency_overrides.clear()


def _seed_artikel(session):
    mwst = Mwst(mwst_satz=0.19, dsfinvk_ust_schluessel=1)
    session.add(mwst)
    session.commit()
    session.refresh(mwst)
    pg = Produktgruppe(produktgruppen_name="PG", mwst_id=mwst.mwst_id)
    session.add(pg)
    session.commit()
    session.refresh(pg)
    lieferant = Lieferant(lieferant_name="Hofladen")
    session.add(lieferant)
    session.commit()
    session.refresh(lieferant)
    artikel = Artikel(
        artikel_nr="A1", artikel_name="Apfel", produktgruppen_id=pg.produktgruppen_id,
        lieferant_id=lieferant.lieferant_id, vk_preis=10.0,
    )
    session.add(artikel)
    session.commit()
    session.refresh(artikel)
    return artikel


def test_escpos_receipt_renders_sale(client, session, monkeypatch):
    monkeypatch.setenv("RECEIPT_NAME", "WELTLADEN BONN")
    monkeypatch.setenv("RECEIPT_PHONE", "Telefon: 0228 / 69 70 52")
    monkeypatch.setenv("RECEIPT_URL", "www.weltladen-bonn.org")
    monkeypatch.setenv("DSFINVK_STRASSE", "Maxstraße 36")
    monkeypatch.setenv("DSFINVK_PLZ", "53111")
    monkeypatch.setenv("DSFINVK_ORT", "Bonn")
    artikel = _seed_artikel(session)

    r = client.post("/verkauf/", json={
        "ec_zahlung": False,
        "kunde_gibt": 25.0,
        "verkauf_details": [{"artikel_id": artikel.artikel_id, "stueckzahl": 2}],
    })
    assert r.status_code == 200
    nr = r.json()["beleg_nr"]

    r = client.get(f"/verkauf/{nr}/escpos")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/octet-stream"
    body = r.content
    assert body.startswith(b"\x1b@\x1bt\x13")
    assert body.endswith(b"\x1dV\x00")
    text = body.decode("cp858")
    assert "WELTLADEN BONN" in text
    assert "Maxstraße 36, 53111 Bonn" in text
    assert f"Belegnummer:{nr:>19}" in text
    assert "Apfel" in text
    assert "2 x" in text
    assert "19%" in text
    assert "BAR" in text
    assert "Rückgeld" in text
    assert "--- TSE" in text


def test_escpos_receipt_shows_the_voucher_number(client, session):
    gutschein = _seed_artikel(session)
    gutschein.artikel_nr = "GUTSCHEIN"
    gutschein.artikel_name = "Gutschein"
    gutschein.vk_preis = 10.0
    session.add(gutschein)
    session.commit()

    r = client.post("/verkauf/", json={
        "verkauf_details": [{"artikel_id": gutschein.artikel_id, "stueckzahl": 1}],
    })
    assert r.status_code == 200
    text = client.get(f"/verkauf/{r.json()['beleg_nr']}/escpos").content.decode("cp858")
    assert "Gutschein Nr. 200" in text


def test_escpos_missing_receipt_is_404(client):
    assert client.get("/verkauf/999999/escpos").status_code == 404
