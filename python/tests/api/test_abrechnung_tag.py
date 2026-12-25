import pytest
from fastapi.testclient import TestClient

from python.main import app
from python.session import get_session


@pytest.fixture
def client(session):
    app.dependency_overrides[get_session] = lambda: session
    with TestClient(app) as c:
        r = c.post("/auth/login", json={"username": "test", "password": "test"})
        if r.status_code == 200:
            c.headers["Authorization"] = "Bearer " + r.json()["access_token"]
        yield c
    app.dependency_overrides.clear()


def test_flow(client):
    r = client.post("/verkauf/", json={})
    assert r.status_code == 200
    r = client.post("/abrechnung/tag/", json={})
    assert r.status_code == 200
    tid = r.json()["id"]
    r = client.get(f"/abrechnung/tag/{tid}")
    assert r.status_code == 200
    r = client.get("/abrechnung/tag/")
    assert r.status_code == 200
    assert len(r.json()) == 1
    item = r.json()[0]
    assert item["id"] == tid
    assert isinstance(item["mwst"], list)
    assert client.get("/abrechnung/tag/", params={"von": "2000-01-01"}).json() == r.json()
    assert client.get("/abrechnung/tag/", params={"bis": "2000-01-01"}).json() == []
    r = client.get("/abrechnung/tag/offen")
    assert r.status_code == 200


def test_settlement_uses_configured_kasse_id(client, monkeypatch):
    monkeypatch.setenv("DSFINVK_Z_KASSE_ID", "TESTKASSE")
    assert client.post("/verkauf/", json={}).status_code == 200
    r = client.post("/abrechnung/tag/", json={})
    assert r.status_code == 200
    assert r.json()["z_kasse_id"] == "TESTKASSE"


def test_preview_without_sales(client):
    r = client.get("/abrechnung/tag/vorschau")
    assert r.status_code == 200
    body = r.json()
    assert body["open"] is False
    assert body["sales"] == 0
    assert body["expected_balance"] == 0.0
    assert body["mwst"] == []


def _seed_artikel(session, vk_preis=10.0, mwst_satz=0.19):
    from python.models import (
        Artikel,
        Lieferant,
        Mwst,
        Produktgruppe,
    )

    m = Mwst(mwst_satz=mwst_satz, dsfinvk_ust_schluessel=1)
    session.add(m)
    session.commit()
    session.refresh(m)
    pg = Produktgruppe(produktgruppen_name="Abrechnung PG", mwst_id=m.mwst_id)
    session.add(pg)
    session.commit()
    session.refresh(pg)
    l = Lieferant(lieferant_name="Abrechnung Lieferant")
    session.add(l)
    session.commit()
    session.refresh(l)
    a = Artikel(artikel_nr="AB1", artikel_name="Abrechnungsartikel",
                produktgruppen_id=pg.produktgruppen_id, lieferant_id=l.lieferant_id,
                vk_preis=vk_preis)
    session.add(a)
    session.commit()
    session.refresh(a)
    return a


def test_list_includes_count_protocol(client, session):
    a = _seed_artikel(session)
    client.post("/verkauf/", json={
        "verkauf_details": [{"artikel_id": a.artikel_id, "stueckzahl": 1}],
    })
    r = client.post("/abrechnung/tag/", json={
        "zaehlprotokoll": {
            "kommentar": "Kasse stimmt",
            "details": [{"anzahl": 2, "einheit": 10}, {"anzahl": 1, "einheit": 5}],
        }
    })
    assert r.status_code == 200

    eintrag = client.get("/abrechnung/tag/").json()[0]
    proto = eintrag["zaehlprotokolle"][0]
    assert proto["kommentar"] == "Kasse stimmt"
    assert proto["aktiv"] is True
    assert proto["details"] == [{"einheit": 5.0, "anzahl": 1}, {"einheit": 10.0, "anzahl": 2}]
    assert proto["summe"] == 25.0
    assert proto["soll_kassenstand"] == 10.0
    assert proto["differenz"] == 15.0
    # no later manual "Tagesabschluss" booking exists in the web flow yet
    assert proto["tageseinnahmen"] is None
    assert eintrag["mwst"][0]["storno"] == 0.0
    assert eintrag["mwst"][0]["retouren"] == 0.0


def test_preview_before_and_after_settlement(client, session):
    a = _seed_artikel(session)
    nr = client.post("/verkauf/", json={
        "verkauf_details": [{"artikel_id": a.artikel_id, "stueckzahl": 2}],
    }).json()["beleg_nr"]

    r = client.get("/abrechnung/tag/vorschau")
    body = r.json()
    assert body["open"] is True
    assert body["sales"] == 1
    assert body["cash_sales"] == 1
    assert body["ec_sales"] == 0
    assert body["beleg_nr_von"] == body["beleg_nr_bis"] == nr
    assert body["mwst"][0]["bar_brutto"] == 20.0
    assert body["expected_balance"] == body["current_balance"] == 20.0

    # the settlement matches the preview and only links the current Kassenstand
    r = client.post("/abrechnung/tag/", json={})
    assert r.status_code == 200
    tag = client.get(f"/abrechnung/tag/{r.json()['id']}").json()
    assert float(tag["mwst"][0]["bar_brutto"]) == body["mwst"][0]["bar_brutto"]
    assert tag["kassenstand_id"] == client.get("/kassenstand/aktuell").json()["kassenstand_id"]

    # nothing left open afterwards
    after = client.get("/abrechnung/tag/vorschau").json()
    assert after["open"] is False
    assert after["sales"] == 0
    assert after["expected_balance"] == body["expected_balance"]


def test_preview_counts_storno_and_retoure(client, session):
    from datetime import datetime, timezone
    from python.models import (
        Verkauf,
        VerkaufDetails,
        VerkaufMwst,
    )

    r = client.post("/verkauf/", json={})
    assert r.status_code == 200
    nr = r.json()["beleg_nr"]
    session.add(VerkaufDetails(position=1, stueckzahl=2, ges_preis=20.0,
                               mwst_satz=0.19, beleg_nr=nr))
    session.add(VerkaufMwst(beleg_nr=nr, mwst_satz=0.19,
                            mwst_netto=16.81, mwst_betrag=3.19))
    session.commit()
    assert client.post(f"/verkauf/{nr}/storno").status_code == 200

    # a return (negative position) in a separate cash receipt
    retoure = Verkauf(verkaufsdatum=datetime.now(timezone.utc), ec_zahlung=False)
    session.add(retoure)
    session.commit()
    session.refresh(retoure)
    session.add(VerkaufDetails(position=1, stueckzahl=-1, ges_preis=-5.0,
                               mwst_satz=0.19, beleg_nr=retoure.beleg_nr))
    session.commit()

    body = client.get("/abrechnung/tag/vorschau").json()
    assert body["sales"] == 3
    assert body["stornos"] == 1
    assert body["retouren_summe"] == -5.0
    # cancelled original (19.00 gross) is reported positively
    assert body["storno_summe"] == 20.0
    # sale + storno net to zero cash, plus the -5.00 return
    assert body["mwst"][0]["bar_brutto"] == -5.0
    # per VAT rate: cancelled original 20.00 plus the 5.00 return, like the Java POS
    assert body["mwst"][0]["storno"] == 20.0
    assert body["mwst"][0]["retouren"] == -5.0


def test_preview_subtracts_entnahmen(client):
    client.post("/kassenstand/", json={"neuer_kassenstand": 10.0, "manuell": True})
    r = client.post("/kassenstand/", json={"neuer_kassenstand": 7.0, "manuell": True, "entnahme": True})
    assert r.status_code == 200

    body = client.get("/abrechnung/tag/vorschau").json()
    assert body["current_balance"] == 7.0
    # Entnahmen are reported for the day sheet; the ledger balance already includes
    # them. Negative like the Java POS (the drawer got smaller)
    assert body["entnahmen"] == -3.0
    assert body["expected_balance"] == 7.0

    # the closed settlement's column reports the same Entnahmen
    client.post("/verkauf/", json={})
    assert client.post("/abrechnung/tag/", json={}).status_code == 200
    assert client.get("/abrechnung/tag/").json()[0]["entnahmen"] == -3.0


def test_explicit_settlement_range(client):
    # regression: the explicit-range path used to reference an unset variable
    first = client.post("/verkauf/", json={}).json()["beleg_nr"]
    second = client.post("/verkauf/", json={}).json()["beleg_nr"]

    r = client.post("/abrechnung/tag/", json={
        "beleg_nr_von": first, "beleg_nr_bis": first,
    })
    assert r.status_code == 200
    assert r.json()["beleg_nr_von"] == first
    assert r.json()["beleg_nr_bis"] == first

    # the second receipt is still open and can be settled later
    preview = client.get("/abrechnung/tag/vorschau").json()
    assert preview["open"] is True
    assert preview["beleg_nr_von"] == second


def test_backdated_daily_settlement_reopens_month_and_year(client, session):
    a = _seed_artikel(session)
    first = client.post("/verkauf/", json={
        "verkauf_details": [{"artikel_id": a.artikel_id, "stueckzahl": 1}],
    }).json()["beleg_nr"]
    r = client.post("/abrechnung/tag/", json={
        "zeitpunkt": "2026-08-15T12:00:00+00:00",
        "beleg_nr_von": first, "beleg_nr_bis": first,
    })
    assert r.status_code == 200
    assert client.post("/abrechnung/monat/", json={"monat": "2026-08"}).status_code == 200
    assert client.post("/abrechnung/jahr/", json={"jahr": 2026}).status_code == 200
    assert client.get("/abrechnung/monat/offen").json() == []
    assert client.get("/abrechnung/jahr/offen").json() == []

    # a backdated daily settlement inside the settled month invalidates both
    second = client.post("/verkauf/", json={
        "verkauf_details": [{"artikel_id": a.artikel_id, "stueckzahl": 1}],
    }).json()["beleg_nr"]
    r = client.post("/abrechnung/tag/", json={
        "zeitpunkt": "2026-08-20T12:00:00+00:00",
        "beleg_nr_von": second, "beleg_nr_bis": second,
    })
    assert r.status_code == 200

    # the automatic period settlement recreates the finished month with the
    # corrected data (Java `AbrechnungenMonat.insertNewMonths`); the current
    # year stays manual, so it is due again
    assert client.get("/abrechnung/monat/offen").json() == []
    monate = client.get("/abrechnung/monat/").json()
    assert [m["monat"] for m in monate] == ["2026-08-01"]
    assert monate[0]["abrechnung_tag_id_bis"] == r.json()["id"]
    assert client.get("/abrechnung/jahr/").json() == []
    assert client.get("/abrechnung/jahr/offen").json() == [2026]


def test_failed_settlement_rolls_back_everything(client, session, monkeypatch):
    from sqlmodel import select

    from python.business import settlement
    from python.models import (
        AbrechnungTag,
        AbrechnungTagMwst,
        AbrechnungTagTse,
        Zaehlprotokoll,
    )
    from python.schemas import (
        AbrechnungTagCreate,
    )

    a = _seed_artikel(session)
    client.post("/verkauf/", json={
        "verkauf_details": [{"artikel_id": a.artikel_id, "stueckzahl": 1}],
    })

    def boom(*args, **kwargs):
        raise RuntimeError("count protocol failed")

    # the count protocol is the last step of the settlement transaction
    monkeypatch.setattr(settlement, "insert_count_protocol", boom)
    with pytest.raises(RuntimeError):
        settlement.create_daily_settlement(
            session,
            AbrechnungTagCreate(zaehlprotokoll={"kommentar": "Kasse gezaehlt"}),
            user_id=None,
        )

    assert session.exec(select(AbrechnungTag)).all() == []
    assert session.exec(select(AbrechnungTagMwst)).all() == []
    assert session.exec(select(AbrechnungTagTse)).all() == []
    assert session.exec(select(Zaehlprotokoll)).all() == []
    # the receipts are still open for a later settlement
    assert client.get("/abrechnung/tag/vorschau").json()["open"] is True


def test_settlement_writes_abrechnung_tag_tse_row(client, session, monkeypatch):
    from python.models import AbrechnungTagTse

    monkeypatch.setenv("TSE_ID", "7")
    a = _seed_artikel(session)
    client.post("/verkauf/", json={
        "verkauf_details": [{"artikel_id": a.artikel_id, "stueckzahl": 1}],
    })
    r = client.post("/abrechnung/tag/", json={})
    assert r.status_code == 200

    row = session.get(AbrechnungTagTse, r.json()["id"])
    assert row is not None
    assert row.tse_id == 7
    # status columns stay NULL when no TSE is connected (status_values() is None)
    assert row.tse_serial is None
    assert row.tse_cert_i is None


def test_settlement_stores_tse_status_values(client, session, monkeypatch):
    from python.models import AbrechnungTagTse
    from python.utils.tse_client import tse_client

    monkeypatch.setattr(tse_client, "status_values", lambda: {
        "serial_number": "4a3f03a2dec81878b432548668f603d14f7b7f90d230e30c87c1a705dce1c890",
        "signature_algorithm": "ecdsa-plain-SHA256",
        "time_sync_variant": "unixTime",
        "public_key": "BHhWOeisRpPBTGQ1W4VUH95TXx2GARf8e2NYZXJoInjtGqnxJ8sZ3CQpYgjI",
        "certificate": "M" * 1500,
    })
    a = _seed_artikel(session)
    client.post("/verkauf/", json={
        "verkauf_details": [{"artikel_id": a.artikel_id, "stueckzahl": 1}],
    })
    r = client.post("/abrechnung/tag/", json={})
    assert r.status_code == 200

    row = session.get(AbrechnungTagTse, r.json()["id"])
    assert row.tse_serial == "4a3f03a2dec81878b432548668f603d14f7b7f90d230e30c87c1a705dce1c890"
    assert row.tse_sig_algo == "ecdsa-plain-SHA256"
    assert row.tse_time_format == "unixTime"
    assert row.tse_pd_encoding == "UTF-8"
    assert row.tse_public_key == "BHhWOeisRpPBTGQ1W4VUH95TXx2GARf8e2NYZXJoInjtGqnxJ8sZ3CQpYgjI"
    # the certificate is split into the two 1000-char columns (Java :1268-1280)
    assert row.tse_cert_i == "M" * 1000
    assert row.tse_cert_ii == "M" * 500


def test_settlement_stores_current_tse_signature_counter(client, session, monkeypatch):
    from python.utils.tse_client import tse_client

    monkeypatch.setattr(tse_client, "get_signature_counter", lambda: 99)
    a = _seed_artikel(session)
    client.post("/verkauf/", json={
        "verkauf_details": [{"artikel_id": a.artikel_id, "stueckzahl": 1}],
    })
    r = client.post("/abrechnung/tag/", json={})
    assert r.status_code == 200
    tag = client.get(f"/abrechnung/tag/{r.json()['id']}").json()
    assert tag["last_tse_sig_counter"] == 99


def test_settlement_without_tse_stores_no_signature_counter(client, session):
    a = _seed_artikel(session)
    client.post("/verkauf/", json={
        "verkauf_details": [{"artikel_id": a.artikel_id, "stueckzahl": 1}],
    })
    r = client.post("/abrechnung/tag/", json={})
    assert r.status_code == 200
    tag = client.get(f"/abrechnung/tag/{r.json()['id']}").json()
    assert tag["last_tse_sig_counter"] is None


def test_tse_export_falls_back_to_tx_number(client, session, monkeypatch):
    from python.models import TSETransaction
    from python.utils.tse_client import tse_client

    calls = []
    monkeypatch.setattr(tse_client, "export_partial", lambda **kwargs: calls.append(kwargs) or b"")
    a = _seed_artikel(session)

    first_nr = client.post("/verkauf/", json={
        "verkauf_details": [{"artikel_id": a.artikel_id, "stueckzahl": 1}],
    }).json()["beleg_nr"]
    assert client.post("/abrechnung/tag/", json={}).status_code == 200
    calls.clear()

    session.add(TSETransaction(
        transaction_number=41, beleg_nr=first_nr, training=False,
        transaction_start="2026-01-01T12:00:00.000+01:00",
        process_type="Kassenbeleg-V1",
    ))
    session.commit()
    client.post("/verkauf/", json={
        "verkauf_details": [{"artikel_id": a.artikel_id, "stueckzahl": 1}],
    })
    assert client.post("/abrechnung/tag/", json={}).status_code == 200

    assert calls[0] == {"last_excluded_signature_counter": 0}
    assert calls[1] == {"start_tx_number": 42}


def test_settlement_archives_the_tse_export(client, session, monkeypatch, tmp_path):
    from python.utils.tse_client import tse_client

    monkeypatch.setenv("DSFINVK_EXPORT_DIR", str(tmp_path))
    monkeypatch.setattr(tse_client, "get_signature_counter", lambda: 99)
    monkeypatch.setattr(tse_client, "export_partial", lambda **kwargs: b"TSE-TAR")
    a = _seed_artikel(session)
    client.post("/verkauf/", json={
        "verkauf_details": [{"artikel_id": a.artikel_id, "stueckzahl": 1}],
    })
    assert client.post("/abrechnung/tag/", json={}).status_code == 200

    exports = list(tmp_path.glob("*/tse_export_*_Sig_from_1_to_99.tar"))
    assert [path.read_bytes() for path in exports] == [b"TSE-TAR"]


def test_settlement_accepts_explicit_signature_counter_override(client, session, monkeypatch):
    from python.utils.tse_client import tse_client

    monkeypatch.setattr(tse_client, "get_signature_counter", lambda: 99)
    a = _seed_artikel(session)
    client.post("/verkauf/", json={
        "verkauf_details": [{"artikel_id": a.artikel_id, "stueckzahl": 1}],
    })
    r = client.post("/abrechnung/tag/", json={"last_tse_sig_counter": 5})
    assert r.status_code == 200
    tag = client.get(f"/abrechnung/tag/{r.json()['id']}").json()
    assert tag["last_tse_sig_counter"] == 5
