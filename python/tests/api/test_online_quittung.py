"""Point the QR display at a receipt, regenerating expired PDFs."""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from python import config
from python.main import app
from python.models import Verkauf, VerkaufPdf
from python.routers import verkauf as verkauf_router
from python.session import get_session


@pytest.fixture
def client(session):
    app.dependency_overrides[get_session] = lambda: session
    with TestClient(app) as c:
        r = c.post("/auth/login", json={"username": "test", "password": "test"})
        c.headers["Authorization"] = "Bearer " + r.json()["access_token"]
        yield c
    app.dependency_overrides.clear()


def _sale(session, created_at=None):
    sale = Verkauf(verkaufsdatum=datetime.now(timezone.utc), ec_zahlung=False)
    sale.beleg_nr = None
    session.add(sale)
    session.commit()
    session.refresh(sale)
    return sale


def _row(session, sale, token, age_days):
    created = datetime.now(timezone.utc) - timedelta(days=age_days)
    row = VerkaufPdf(
        beleg_nr=sale.beleg_nr,
        token=token,
        created_at=created,
        displayed_at=created,
        uploaded_at=datetime.now(timezone.utc),
        public_url=f"https://example.test/quittung/{token}.pdf",
    )
    session.add(row)
    session.commit()
    return row


def _settings():
    return {"retention_days": 30}


def test_recent_receipt_is_only_moved_to_the_front(client, session, monkeypatch):
    monkeypatch.setattr(config, "receipt_pdf_settings", _settings)
    kicked = []
    monkeypatch.setattr(verkauf_router, "kick_upload_worker", lambda: kicked.append(True))
    sale = _sale(session)
    row = _row(session, sale, "recent-token", age_days=1)
    old_displayed = row.displayed_at

    response = client.post(f"/verkauf/{sale.beleg_nr}/online-quittung")

    assert response.status_code == 200
    assert response.json()["token"] == "recent-token"
    assert response.json()["status"] == "ready"
    assert kicked == [True]
    session.refresh(row)
    assert row.token == "recent-token"
    assert row.displayed_at > old_displayed


def test_expired_receipt_gets_a_new_token(client, session, monkeypatch):
    monkeypatch.setattr(config, "receipt_pdf_settings", _settings)
    sale = _sale(session)
    _row(session, sale, "expired-token", age_days=40)

    response = client.post(f"/verkauf/{sale.beleg_nr}/online-quittung")

    assert response.status_code == 200
    assert response.json()["status"] == "pending"
    assert response.json()["token"] != "expired-token"
    rows = session.exec(
        select(VerkaufPdf).where(VerkaufPdf.beleg_nr == sale.beleg_nr)
    ).all()
    assert len(rows) == 1
    assert rows[0].token != "expired-token"
    assert rows[0].uploaded_at is None
    assert rows[0].displayed_at is not None


def test_online_receipt_requires_upload_configuration(client, session, monkeypatch):
    monkeypatch.setattr(config, "receipt_pdf_settings", lambda: None)
    sale = _sale(session)

    response = client.post(f"/verkauf/{sale.beleg_nr}/online-quittung")

    assert response.status_code == 503


def test_online_receipt_unknown_sale_is_404(client, session, monkeypatch):
    monkeypatch.setattr(config, "receipt_pdf_settings", _settings)

    assert client.post("/verkauf/999999/online-quittung").status_code == 404
