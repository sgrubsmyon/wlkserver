"""Receipt PDF upload worker: publishing, retries and remote cleanup."""
import stat
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from python import config
from python.business import receipt_upload
from python.models import Verkauf, VerkaufPdf


class FakeSFTP:
    def __init__(self):
        self.files = {}
        self.removed = []
        self.attrs = []

    def putfo(self, flo, path, confirm=True):
        self.files[path] = flo.read()

    def posix_rename(self, source, target):
        self.files[target] = self.files.pop(source)

    def chmod(self, path, mode):
        pass

    def remove(self, path):
        self.removed.append(path)
        self.files.pop(path, None)

    def listdir_attr(self, path):
        return self.attrs

    def close(self):
        pass


class FakeClient:
    def close(self):
        pass


def _sale(session):
    verkauf = Verkauf(verkaufsdatum=datetime.now(timezone.utc), ec_zahlung=False)
    verkauf.rechnungs_nr = None
    session.add(verkauf)
    session.commit()
    session.refresh(verkauf)
    row = VerkaufPdf(
        rechnungs_nr=verkauf.rechnungs_nr,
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
        "port": 22,
        "user": "user",
        "password": "password",
        "key": None,
        "key_passphrase": None,
        "known_hosts": None,
        "remote_dir": "/public/quittung",
        "public_base_url": "https://example.test/quittung",
        "upload_from": datetime(2020, 1, 1, tzinfo=timezone.utc),
        "interval": 60,
        "retention_days": 30,
    }


def test_upload_pending_publishes_pdf(session, monkeypatch):
    _, row = _sale(session)
    sftp = FakeSFTP()
    monkeypatch.setattr(receipt_upload, "_open_sftp", lambda settings: (FakeClient(), sftp))
    monkeypatch.setattr(receipt_upload, "build_receipt", lambda session, verkauf: object())
    monkeypatch.setattr(receipt_upload, "render_pdf", lambda document: b"%PDF-test")

    result = receipt_upload.upload_pending(session, _settings())

    assert result == {"uploaded": 1, "failed": 0, "pending": 0}
    assert sftp.files["/public/quittung/tok.pdf"] == b"%PDF-test"
    session.refresh(row)
    assert row.uploaded_at is not None
    assert row.public_url == "https://example.test/quittung/tok.pdf"
    assert row.error is None


def test_upload_failure_is_recorded(session, monkeypatch):
    _, row = _sale(session)
    monkeypatch.setattr(
        receipt_upload, "_open_sftp", lambda settings: (FakeClient(), FakeSFTP())
    )
    monkeypatch.setattr(receipt_upload, "build_receipt", lambda session, verkauf: object())
    monkeypatch.setattr(receipt_upload, "render_pdf", lambda document: b"%PDF-test")
    monkeypatch.setattr(
        receipt_upload, "_put_pdf",
        lambda sftp, remote_dir, token, data: (_ for _ in ()).throw(OSError("denied")),
    )

    result = receipt_upload.upload_pending(session, _settings())

    assert result["failed"] == 1
    session.refresh(row)
    assert row.uploaded_at is None
    assert "denied" in row.error


def test_cleanup_removes_expired_pdfs_and_stale_temps():
    sftp = FakeSFTP()
    now = time.time()
    sftp.attrs = [
        SimpleNamespace(
            filename="old.pdf", st_mode=stat.S_IFREG | 0o644, st_mtime=now - 40 * 86400
        ),
        SimpleNamespace(
            filename="new.pdf", st_mode=stat.S_IFREG | 0o644, st_mtime=now - 86400
        ),
        SimpleNamespace(
            filename="old.pdf.tmp", st_mode=stat.S_IFREG | 0o644, st_mtime=now - 2 * 86400
        ),
        SimpleNamespace(
            filename="new.pdf.tmp", st_mode=stat.S_IFREG | 0o644, st_mtime=now - 60
        ),
    ]

    assert receipt_upload._cleanup_sftp(sftp, "/public/quittung", 30) == 2
    assert set(sftp.removed) == {
        "/public/quittung/old.pdf",
        "/public/quittung/old.pdf.tmp",
    }


def test_fingerprint_policy_accepts_only_pinned_keys():
    import paramiko

    key = paramiko.RSAKey.generate(1024)
    allowed = receipt_upload._sha256_fingerprint(key)
    receipt_upload._FingerprintPolicy([allowed]).missing_host_key(
        None, "host", key
    )

    other = paramiko.RSAKey.generate(1024)
    with pytest.raises(paramiko.SSHException, match="not in"):
        receipt_upload._FingerprintPolicy([allowed]).missing_host_key(
            None, "host", other
        )


def test_fingerprints_are_parsed(monkeypatch):
    monkeypatch.setenv("RECEIPT_PDF_UPLOAD_ENABLED", "1")
    monkeypatch.setenv("RECEIPT_PDF_SFTP_HOST", "host")
    monkeypatch.setenv("RECEIPT_PDF_SFTP_USER", "user")
    monkeypatch.setenv("RECEIPT_PDF_SFTP_PASSWORD", "password")
    monkeypatch.setenv("RECEIPT_PDF_SFTP_DIR", "/quittung")
    monkeypatch.setenv("RECEIPT_PDF_PUBLIC_BASE_URL", "https://example.test/quittung")
    monkeypatch.setenv("RECEIPT_PDF_UPLOAD_FROM", "2026-12-01T00:00:00+01:00")
    monkeypatch.setenv(
        "RECEIPT_PDF_SFTP_FINGERPRINTS", "SHA256:abc=, SHA256:def"
    )

    settings = config.receipt_pdf_settings()

    assert settings["fingerprints"] == ("SHA256:abc=", "SHA256:def")


def test_partial_sftp_configuration_fails(monkeypatch):
    monkeypatch.setenv("RECEIPT_PDF_UPLOAD_ENABLED", "1")
    monkeypatch.setenv("RECEIPT_PDF_SFTP_HOST", "host")
    monkeypatch.setenv("RECEIPT_PDF_SFTP_USER", "user")
    monkeypatch.delenv("RECEIPT_PDF_SFTP_PASSWORD", raising=False)
    monkeypatch.delenv("RECEIPT_PDF_SFTP_KEY", raising=False)

    with pytest.raises(RuntimeError, match="incomplete"):
        config.receipt_pdf_settings()


def test_old_tokens_are_not_published(session, monkeypatch):
    _, row = _sale(session)
    row.created_at = datetime(2019, 1, 1, tzinfo=timezone.utc)
    session.add(row)
    session.commit()
    monkeypatch.setattr(
        receipt_upload, "_open_sftp",
        lambda settings: (_ for _ in ()).throw(AssertionError("must not connect")),
    )

    result = receipt_upload.upload_pending(session, _settings())

    assert result == {"uploaded": 0, "failed": 0, "pending": 0}
