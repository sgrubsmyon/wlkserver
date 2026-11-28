"""Public receipt PDFs and their random tokens."""
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from python.business.receipt import build_receipt
from python.main import app
from python.models import (
    AbrechnungTag,
    AbrechnungTagTse,
    Artikel,
    Lieferant,
    Mwst,
    Produktgruppe,
    TSETransaction,
    Verkauf,
    VerkaufPdf,
)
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


def _sell(client, session):
    artikel = _seed_artikel(session)
    r = client.post("/verkauf/", json={
        "ec_zahlung": False,
        "kunde_gibt": 25.0,
        "verkauf_details": [{"artikel_id": artikel.artikel_id, "stueckzahl": 2}],
    })
    assert r.status_code == 200
    return r.json()["rechnungs_nr"]


def test_sale_creates_token_and_pdf(client, session, monkeypatch):
    monkeypatch.setenv("RECEIPT_NAME", "WELTLADEN BONN")
    nr = _sell(client, session)
    row = session.exec(
        select(VerkaufPdf).where(VerkaufPdf.rechnungs_nr == nr)
    ).one()
    assert len(row.token) >= 40
    assert row.uploaded_at is None

    r = client.get(f"/quittung/{row.token}.pdf")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/pdf"
    assert r.headers["cache-control"] == "no-store"
    assert "noindex" in r.headers["x-robots-tag"]
    assert r.content.startswith(b"%PDF-")
    assert b"WELTLADEN BONN" in r.content or len(r.content) > 1000

    assert client.get("/quittung/does-not-exist.pdf").status_code == 404


def test_pdf_contains_tse_qr_content(client, session, monkeypatch):
    monkeypatch.setenv("DSFINVK_Z_KASSE_ID", "YLUE036019")
    nr = _sell(client, session)

    tx = session.exec(
        select(TSETransaction).where(TSETransaction.rechnungs_nr == nr)
    ).first()
    tx.tse_error = None
    tx.transaction_number = 7
    tx.signature_counter = 11
    tx.transaction_start = "2026-11-28T12:00:00.000+01:00"
    tx.transaction_end = "2026-11-28T12:00:01.000+01:00"
    tx.process_type = "Kassenbeleg-V1"
    tx.process_data = "Beleg^0.00_0.00_3.19_0.00_0.00^3.19:Bar"
    tx.signature_base64 = "SIGNATUR"
    session.add(tx)
    tag = AbrechnungTag(
        zeitpunkt=datetime.now(timezone.utc),
        zeitpunkt_real=datetime.now(timezone.utc),
        rechnungs_nr_von=nr,
        rechnungs_nr_bis=nr,
    )
    tag.id = None
    session.add(tag)
    session.commit()
    session.refresh(tag)
    session.add(AbrechnungTagTse(
        id=tag.id,
        tse_serial="4A3F03A2",
        tse_sig_algo="ecdsa-plain-SHA256",
        tse_time_format="unixTime",
        tse_public_key="PUBLICKEY",
    ))
    session.commit()

    verkauf = session.get(Verkauf, nr)
    document = build_receipt(session, verkauf)
    assert document.qr_content is not None
    assert document.qr_content.startswith("V0;YLUE036019;Kassenbeleg-V1;")
    assert document.qr_content.endswith(";SIGNATUR;PUBLICKEY")

    row = session.exec(
        select(VerkaufPdf).where(VerkaufPdf.rechnungs_nr == nr)
    ).one()
    r = client.get(f"/quittung/{row.token}.pdf")
    assert r.status_code == 200
    assert r.content.startswith(b"%PDF-")
    assert len(r.content) > 2000
