"""Local QR display for the latest uploaded receipt."""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from python.main import app
from python.models import Verkauf, VerkaufDetails, VerkaufPdf
from python.session import get_session


@pytest.fixture
def client(session):
    app.dependency_overrides[get_session] = lambda: session
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def _receipt(session, nr, token, uploaded=True, error=None, created_at=None, summe=None):
    created = created_at or datetime.now(timezone.utc)
    sale = Verkauf(verkaufsdatum=created, ec_zahlung=False)
    sale.beleg_nr = nr
    session.add(sale)
    if summe is not None:
        session.add(VerkaufDetails(
            position=1, stueckzahl=1, ges_preis=summe, mwst_satz=0.19,
            beleg_nr=nr,
        ))
    row = VerkaufPdf(
        beleg_nr=nr,
        token=token,
        created_at=created,
        displayed_at=created,
        uploaded_at=datetime.now(timezone.utc) if uploaded else None,
        public_url=f"https://example.test/quittung/{token}.pdf" if uploaded else None,
        error=error,
    )
    session.add(row)
    session.commit()
    return row


def test_page_is_available_without_login(client):
    response = client.get("/aktuelle-quittung")

    assert response.status_code == 200
    assert "Quittung hier herunterladen" in response.text
    assert 'id="qr"' in response.text
    assert "Stattdessen Beleg drucken" in response.text
    assert "Bildschirm wach halten" in response.text
    assert "Online-Beleg derzeit nicht verfügbar" in response.text
    assert 'id="date"' in response.text
    assert "body.blackout" in response.text
    assert response.headers["cache-control"] == "no-store"
    assert "noindex" in response.headers["x-robots-tag"]


def test_status_without_receipt(client):
    assert client.get("/aktuelle-quittung/status").json() == {"status": "none"}


def test_pending_receipt_has_no_qr(client, session):
    _receipt(session, 1, "pending-token", uploaded=False)

    status = client.get("/aktuelle-quittung/status").json()
    assert status["status"] == "pending"
    assert status["beleg_nr"] == 1
    assert status["summe"] == 0.0
    assert status["verkaufsdatum"] is not None
    assert client.get("/aktuelle-quittung/qr.svg?token=pending-token").status_code == 404


def test_failed_receipt_is_reported(client, session):
    _receipt(session, 1, "failed-token", uploaded=False, error="login failed")

    status = client.get("/aktuelle-quittung/status").json()
    assert status["status"] == "failed"
    assert status["beleg_nr"] == 1
    assert status["summe"] == 0.0
    assert status["verkaufsdatum"] is not None


def test_ready_receipt_has_qr_meta_and_uses_only_latest(client, session):
    now = datetime.now(timezone.utc)
    _receipt(session, 1, "old-token", created_at=now - timedelta(seconds=30))
    _receipt(session, 2, "new-token", created_at=now, summe=12.5)

    status = client.get("/aktuelle-quittung/status").json()
    assert status["status"] == "ready"
    assert status["token"] == "new-token"
    assert status["beleg_nr"] == 2
    assert status["summe"] == 12.5
    assert status["verkaufsdatum"] is not None
    assert status["url"] == "https://example.test/quittung/new-token.pdf"

    qr = client.get(status["qr"])
    assert qr.status_code == 200
    assert qr.headers["content-type"].startswith("image/svg+xml")
    assert "<svg" in qr.text
    assert 'xmlns="http://www.w3.org/2000/svg"' in qr.text
    assert client.get("/aktuelle-quittung/qr.svg?token=old-token").status_code == 200
    assert client.get("/aktuelle-quittung/qr.svg?token=unknown").status_code == 404


def test_receipt_hides_after_the_visibility_window(client, session, monkeypatch):
    monkeypatch.setattr("python.config.receipt_qr_visible_seconds", lambda: 120)
    _receipt(
        session, 1, "expired-token",
        created_at=datetime.now(timezone.utc) - timedelta(minutes=5),
    )

    assert client.get("/aktuelle-quittung/status").json() == {"status": "hidden"}
    assert client.get("/aktuelle-quittung/qr.svg?token=expired-token").status_code == 404
    assert client.post("/aktuelle-quittung/print").status_code == 409


def test_print_request_is_queued_and_acknowledged(client, session):
    _receipt(session, 1, "print-token")
    login = client.post("/auth/login", json={"username": "test", "password": "test"})
    client.headers["Authorization"] = "Bearer " + login.json()["access_token"]

    requested = client.post("/aktuelle-quittung/print")
    assert requested.status_code == 200
    assert requested.json()["beleg_nr"] == 1

    next_request = client.get("/print-requests/next").json()
    assert next_request["beleg_nr"] == 1
    assert client.post("/print-requests/1/done").status_code == 200
    assert client.get("/print-requests/next").json() is None
