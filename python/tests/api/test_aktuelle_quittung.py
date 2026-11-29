"""Local QR display for the latest uploaded receipt."""
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from python.main import app
from python.models import Verkauf, VerkaufPdf
from python.session import get_session


@pytest.fixture
def client(session):
    app.dependency_overrides[get_session] = lambda: session
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def _receipt(session, nr, token, uploaded=True, error=None, created_at=None):
    sale = Verkauf(verkaufsdatum=datetime.now(timezone.utc), ec_zahlung=False)
    sale.rechnungs_nr = nr
    session.add(sale)
    row = VerkaufPdf(
        rechnungs_nr=nr,
        token=token,
        created_at=created_at or datetime.now(timezone.utc),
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
    assert response.headers["cache-control"] == "no-store"
    assert "noindex" in response.headers["x-robots-tag"]


def test_status_without_receipt(client):
    assert client.get("/aktuelle-quittung/status").json() == {"status": "none"}


def test_pending_receipt_has_no_qr(client, session):
    _receipt(session, 1, "pending-token", uploaded=False)

    assert client.get("/aktuelle-quittung/status").json() == {"status": "pending"}
    assert client.get("/aktuelle-quittung/qr.svg?token=pending-token").status_code == 404


def test_failed_receipt_is_reported(client, session):
    _receipt(session, 1, "failed-token", uploaded=False, error="login failed")

    assert client.get("/aktuelle-quittung/status").json() == {"status": "failed"}


def test_ready_receipt_has_qr_and_uses_only_latest(client, session):
    _receipt(
        session, 1, "old-token", created_at=datetime(2026, 1, 1, tzinfo=timezone.utc)
    )
    _receipt(
        session, 2, "new-token", created_at=datetime(2026, 1, 2, tzinfo=timezone.utc)
    )

    status = client.get("/aktuelle-quittung/status").json()
    assert status["status"] == "ready"
    assert status["token"] == "new-token"
    assert status["url"] == "https://example.test/quittung/new-token.pdf"

    qr = client.get(status["qr"])
    assert qr.status_code == 200
    assert qr.headers["content-type"].startswith("image/svg+xml")
    assert "<svg" in qr.text
    assert client.get("/aktuelle-quittung/qr.svg?token=old-token").status_code == 200
    assert client.get("/aktuelle-quittung/qr.svg?token=unknown").status_code == 404
