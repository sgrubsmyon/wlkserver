"""Receipt PDF upload worker: FTPS publishing, retries and remote cleanup."""
import time
from datetime import datetime, timedelta, timezone

import pytest
from sqlmodel import select

from python import config
from python.business import receipt_upload
from python.models import Verkauf, VerkaufPdf


class FakeFTP:
    def __init__(self):
        self.files = {}
        self.removed = []
        self.mlsd_entries = []
        self.commands = []

    def storbinary(self, command, flo, blocksize=8192):
        self.files[command.removeprefix("STOR ")] = flo.read()

    def rename(self, source, target):
        self.files[target] = self.files.pop(source)

    def delete(self, path):
        self.removed.append(path)
        self.files.pop(path, None)

    def sendcmd(self, command):
        self.commands.append(command)
        return "200 OK"

    def mlsd(self, path, facts=None):
        return iter(self.mlsd_entries)

    def quit(self):
        pass

    def close(self):
        pass


def _sale(session):
    verkauf = Verkauf(verkaufsdatum=datetime.now(timezone.utc), ec_zahlung=False)
    verkauf.beleg_nr = None
    session.add(verkauf)
    session.commit()
    session.refresh(verkauf)
    row = VerkaufPdf(
        beleg_nr=verkauf.beleg_nr,
        token="tok",
        created_at=datetime.now(timezone.utc),
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return verkauf, row


def _settings():
    return {
        "host": "host",
        "port": 21,
        "user": "user",
        "password": "password",
        "remote_dir": "/public/quittung",
        "public_base_url": "https://example.test/quittung",
        "upload_from": datetime(2020, 1, 1, tzinfo=timezone.utc),
        "interval": 60,
        "retention_days": 30,
    }


def test_upload_pending_publishes_pdf(session, monkeypatch):
    _, row = _sale(session)
    ftp = FakeFTP()
    monkeypatch.setattr(receipt_upload, "_open_ftp", lambda settings: ftp)
    monkeypatch.setattr(receipt_upload, "build_receipt", lambda session, verkauf: object())
    monkeypatch.setattr(receipt_upload, "render_pdf", lambda document: b"%PDF-test")

    result = receipt_upload.upload_pending(session, _settings())

    assert result == {"uploaded": 1, "failed": 0, "pending": 0}
    assert ftp.files["/public/quittung/tok.pdf"] == b"%PDF-test"
    assert ftp.commands == ["SITE CHMOD 644 /public/quittung/tok.pdf"]
    session.refresh(row)
    assert row.uploaded_at is not None
    assert row.public_url == "https://example.test/quittung/tok.pdf"
    assert row.error is None


def test_upload_failure_is_recorded(session, monkeypatch):
    _, row = _sale(session)
    monkeypatch.setattr(receipt_upload, "_open_ftp", lambda settings: FakeFTP())
    monkeypatch.setattr(receipt_upload, "build_receipt", lambda session, verkauf: object())
    monkeypatch.setattr(receipt_upload, "render_pdf", lambda document: b"%PDF-test")
    monkeypatch.setattr(
        receipt_upload, "_put_pdf",
        lambda ftp, remote_dir, token, data: (_ for _ in ()).throw(OSError("denied")),
    )

    result = receipt_upload.upload_pending(session, _settings())

    assert result["failed"] == 1
    session.refresh(row)
    assert row.uploaded_at is None
    assert "denied" in row.error


def test_cleanup_removes_expired_pdfs_and_stale_temps():
    ftp = FakeFTP()
    now = datetime.now(timezone.utc)
    ftp.mlsd_entries = [
        ("old.pdf", {"type": "file", "modify": (now - timedelta(days=40)).strftime("%Y%m%d%H%M%S")}),
        ("new.pdf", {"type": "file", "modify": (now - timedelta(days=1)).strftime("%Y%m%d%H%M%S")}),
        ("old.pdf.tmp", {"type": "file", "modify": (now - timedelta(days=2)).strftime("%Y%m%d%H%M%S")}),
        ("new.pdf.tmp", {"type": "file", "modify": now.strftime("%Y%m%d%H%M%S")}),
    ]

    deleted = receipt_upload._cleanup_ftp(ftp, "/public/quittung", 30)
    assert set(deleted) == {"old.pdf", "old.pdf.tmp"}
    assert set(ftp.removed) == {
        "/public/quittung/old.pdf",
        "/public/quittung/old.pdf.tmp",
    }


def test_cleanup_deletes_the_database_row(session, monkeypatch):
    _, row = _sale(session)
    ftp = FakeFTP()
    now = datetime.now(timezone.utc)
    ftp.mlsd_entries = [
        ("tok.pdf", {"type": "file", "modify": (now - timedelta(days=40)).strftime("%Y%m%d%H%M%S")}),
    ]
    monkeypatch.setattr(receipt_upload, "_open_ftp", lambda settings: ftp)

    assert receipt_upload.cleanup_remote(session, _settings()) == 1
    assert session.exec(
        select(VerkaufPdf).where(VerkaufPdf.token == "tok")
    ).first() is None


def test_partial_ftps_configuration_fails(monkeypatch):
    monkeypatch.setenv("RECEIPT_PDF_UPLOAD_ENABLED", "1")
    monkeypatch.setenv("RECEIPT_PDF_FTPS_HOST", "host")
    monkeypatch.setenv("RECEIPT_PDF_FTPS_USER", "user")
    monkeypatch.delenv("RECEIPT_PDF_FTPS_PASSWORD", raising=False)

    with pytest.raises(RuntimeError, match="incomplete"):
        config.receipt_pdf_settings()


def test_ftps_settings_default_to_port_21(monkeypatch):
    monkeypatch.setenv("RECEIPT_PDF_UPLOAD_ENABLED", "1")
    monkeypatch.setenv("RECEIPT_PDF_FTPS_HOST", "host")
    monkeypatch.setenv("RECEIPT_PDF_FTPS_USER", "user")
    monkeypatch.setenv("RECEIPT_PDF_FTPS_PASSWORD", "password")
    monkeypatch.setenv("RECEIPT_PDF_FTPS_DIR", "/quittung")
    monkeypatch.setenv("RECEIPT_PDF_PUBLIC_BASE_URL", "https://example.test/quittung")
    monkeypatch.setenv("RECEIPT_PDF_UPLOAD_FROM", "2026-12-01T00:00:00+01:00")
    monkeypatch.delenv("RECEIPT_PDF_FTPS_PORT", raising=False)

    settings = config.receipt_pdf_settings()

    assert settings["port"] == 21
    assert settings["remote_dir"] == "/quittung"


def test_upload_from_is_bound_as_naive_utc(monkeypatch):
    monkeypatch.setenv("RECEIPT_PDF_UPLOAD_ENABLED", "1")
    monkeypatch.setenv("RECEIPT_PDF_FTPS_HOST", "host")
    monkeypatch.setenv("RECEIPT_PDF_FTPS_USER", "user")
    monkeypatch.setenv("RECEIPT_PDF_FTPS_PASSWORD", "password")
    monkeypatch.setenv("RECEIPT_PDF_FTPS_DIR", "/quittung")
    monkeypatch.setenv("RECEIPT_PDF_PUBLIC_BASE_URL", "https://example.test/quittung")
    monkeypatch.setenv("RECEIPT_PDF_UPLOAD_FROM", "2026-11-29T00:00:00+01:00")

    settings = config.receipt_pdf_settings()

    assert settings["upload_from"] == datetime(2026, 11, 28, 23, 0)


def test_old_tokens_are_not_published(session, monkeypatch):
    _, row = _sale(session)
    row.created_at = datetime(2019, 1, 1, tzinfo=timezone.utc)
    session.add(row)
    session.commit()
    monkeypatch.setattr(
        receipt_upload, "_open_ftp",
        lambda settings: (_ for _ in ()).throw(AssertionError("must not connect")),
    )

    result = receipt_upload.upload_pending(session, _settings())

    assert result == {"uploaded": 0, "failed": 0, "pending": 0}
