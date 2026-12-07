import pytest
from fastapi.testclient import TestClient

from python.main import app
from python.session import get_session


@pytest.fixture
def client(session):
    app.dependency_overrides[get_session] = lambda: session
    with TestClient(app) as c:
        r = c.post("/auth/login", json={"username": "test", "password": "test"})
        c.headers["Authorization"] = "Bearer " + r.json()["access_token"]
        yield c
    app.dependency_overrides.clear()


def test_shop_reads_the_receipt_environment(client, monkeypatch):
    monkeypatch.setenv("RECEIPT_NAME", "WELTLADEN BONN")
    monkeypatch.setenv("RECEIPT_PHONE", "0228 123")
    r = client.get("/shop/")
    assert r.status_code == 200
    body = r.json()
    assert body["name"] == "WELTLADEN BONN"
    assert body["phone"] == "0228 123"


def test_shop_requires_login(session):
    app.dependency_overrides[get_session] = lambda: session
    with TestClient(app) as anonymous:
        r = anonymous.get("/shop/")
    app.dependency_overrides.clear()
    assert r.status_code == 401
