"""Upload receipt PDFs to the public webserver over SFTP.

The upload runs in a background thread inside the API process: every sale has
already committed its `verkauf_pdf` token, so the worker can retry uploads
without blocking the cashier. A daily pass removes old PDFs from the remote
directory (the authoritative receipts stay in the database/TSE).
"""
from __future__ import annotations

import base64
import hashlib
import logging
import posixpath
import stat
import threading
import time
from datetime import datetime, timezone
from io import BytesIO

from sqlmodel import Session, select

from .. import config
from ..models import Verkauf, VerkaufPdf
from ..session import get_engine
from .receipt import build_receipt, render_pdf

logger = logging.getLogger(__name__)

_worker: threading.Thread | None = None
_stop_event: threading.Event | None = None
_CLEANUP_INTERVAL = 24 * 60 * 60


def _sha256_fingerprint(key) -> str:
    digest = hashlib.sha256(key.asbytes()).digest()
    return "SHA256:" + base64.b64encode(digest).decode("ascii").rstrip("=")


class _FingerprintPolicy:
    """Accept only explicitly pinned host keys (round robin / rotation)."""

    def __init__(self, allowed):
        self.allowed = set()
        for value in allowed:
            value = value.strip()
            if value.upper().startswith("SHA256:"):
                value = value[7:]
            self.allowed.add(("SHA256:" + value).rstrip("="))

    def missing_host_key(self, client, hostname, key):
        import paramiko

        fingerprint = _sha256_fingerprint(key)
        if fingerprint not in self.allowed:
            raise paramiko.SSHException(
                f"host key {fingerprint} for {hostname} is not in "
                "RECEIPT_PDF_SFTP_FINGERPRINTS"
            )


def _open_sftp(settings: dict):
    """Open an SFTP session with strict host-key checking."""
    import paramiko

    client = paramiko.SSHClient()
    if settings.get("fingerprints"):
        client.set_missing_host_key_policy(
            _FingerprintPolicy(settings["fingerprints"])
        )
    else:
        client.load_system_host_keys()
        if settings.get("known_hosts"):
            client.load_host_keys(settings["known_hosts"])
        client.set_missing_host_key_policy(paramiko.RejectPolicy())
    client.connect(
        settings["host"],
        port=settings["port"],
        username=settings["user"],
        password=settings.get("password") or None,
        key_filename=settings.get("key") or None,
        passphrase=settings.get("key_passphrase") or None,
        timeout=15,
        banner_timeout=15,
        auth_timeout=15,
        allow_agent=False,
        look_for_keys=False,
    )
    return client, client.open_sftp()


def _put_pdf(sftp, remote_dir: str, token: str, data: bytes) -> str:
    """Upload atomically: temp file first, then rename to `<token>.pdf`."""
    remote = posixpath.join(remote_dir.rstrip("/") or "/", f"{token}.pdf")
    temporary = remote + ".tmp"
    try:
        sftp.putfo(BytesIO(data), temporary, confirm=True)
        try:
            sftp.posix_rename(temporary, remote)
        except OSError:
            try:
                sftp.remove(remote)
            except OSError:
                pass
            sftp.rename(temporary, remote)
        try:
            sftp.chmod(remote, 0o644)
        except OSError:
            pass
        return remote
    except Exception:
        try:
            sftp.remove(temporary)
        except OSError:
            pass
        raise


def _cleanup_sftp(sftp, remote_dir: str, retention_days: int) -> int:
    """Delete old `.pdf` files and stale `.pdf.tmp` uploads."""
    if retention_days <= 0:
        return 0
    now = time.time()
    cutoff = now - retention_days * 86400
    deleted = 0
    for entry in sftp.listdir_attr(remote_dir):
        if not stat.S_ISREG(entry.st_mode):
            continue
        name = entry.filename
        if name.endswith(".pdf") and entry.st_mtime < cutoff:
            sftp.remove(posixpath.join(remote_dir, name))
            deleted += 1
        elif name.endswith(".pdf.tmp") and entry.st_mtime < now - 86400:
            sftp.remove(posixpath.join(remote_dir, name))
            deleted += 1
    return deleted


def upload_pending(session: Session, settings: dict | None = None, limit: int = 20) -> dict:
    """Publish up to `limit` pending receipt PDFs; returns counters."""
    settings = settings or config.receipt_pdf_settings()
    if settings is None:
        return {"uploaded": 0, "failed": 0, "pending": 0}

    rows = session.exec(
        select(VerkaufPdf)
        .where(
            VerkaufPdf.uploaded_at.is_(None),
            VerkaufPdf.created_at >= settings["upload_from"],
        )
        .order_by(VerkaufPdf.created_at)
        .limit(limit)
    ).all()
    if not rows:
        return {"uploaded": 0, "failed": 0, "pending": 0}

    client, sftp = _open_sftp(settings)
    uploaded = failed = 0
    try:
        for row in rows:
            verkauf = session.get(Verkauf, row.rechnungs_nr)
            if verkauf is None:
                row.error = "Verkauf not found"
                session.add(row)
                session.commit()
                failed += 1
                continue
            try:
                data = render_pdf(build_receipt(session, verkauf))
                _put_pdf(sftp, settings["remote_dir"], row.token, data)
            except Exception as exc:  # keep the other receipts moving
                row.error = str(exc)[:1000]
                session.add(row)
                session.commit()
                logger.warning("Receipt %s upload failed: %s", row.rechnungs_nr, exc)
                failed += 1
                continue
            row.uploaded_at = datetime.now(timezone.utc)
            row.public_url = f"{settings['public_base_url']}/{row.token}.pdf"
            row.error = None
            session.add(row)
            session.commit()
            uploaded += 1
    finally:
        try:
            sftp.close()
        finally:
            client.close()
    return {"uploaded": uploaded, "failed": failed, "pending": len(rows) - uploaded}


def cleanup_remote(settings: dict | None = None) -> int:
    """Delete expired public PDFs; returns the number of removed files."""
    settings = settings or config.receipt_pdf_settings()
    if settings is None or not settings.get("retention_days"):
        return 0
    client, sftp = _open_sftp(settings)
    try:
        return _cleanup_sftp(sftp, settings["remote_dir"], settings["retention_days"])
    finally:
        try:
            sftp.close()
        finally:
            client.close()


def _run_worker(stop_event: threading.Event, settings: dict) -> None:
    last_cleanup = 0.0
    while not stop_event.is_set():
        try:
            with Session(get_engine()) as session:
                result = upload_pending(session, settings)
            if result["uploaded"] or result["failed"]:
                logger.info(
                    "Receipt PDF upload: %s uploaded, %s failed",
                    result["uploaded"], result["failed"],
                )
            now = time.monotonic()
            if settings["retention_days"] and now - last_cleanup >= _CLEANUP_INTERVAL:
                removed = cleanup_remote(settings)
                last_cleanup = now
                if removed:
                    logger.info("Removed %s expired receipt PDFs", removed)
        except Exception:
            logger.exception("Receipt PDF upload/cleanup failed")
        stop_event.wait(settings["interval"])


def start_upload_worker() -> None:
    """Start the background uploader unless disabled or in training mode."""
    global _worker, _stop_event
    if _worker is not None and _worker.is_alive():
        return
    if config.training_mode():
        logger.info("Receipt PDF upload disabled in training mode")
        return
    settings = config.receipt_pdf_settings()
    if settings is None:
        logger.info("Receipt PDF upload disabled (RECEIPT_PDF_SFTP_HOST not set)")
        return
    _stop_event = threading.Event()
    _worker = threading.Thread(
        target=_run_worker, args=(_stop_event, settings),
        name="receipt-upload", daemon=True,
    )
    _worker.start()
    logger.info(
        "Receipt PDF upload started: %s@%s:%s -> %s",
        settings["user"], settings["host"], settings["port"], settings["remote_dir"],
    )


def stop_upload_worker() -> None:
    """Ask the uploader to stop and wait briefly for the current job."""
    global _worker, _stop_event
    if _stop_event is not None:
        _stop_event.set()
    if _worker is not None:
        _worker.join(timeout=10)
    _worker = None
    _stop_event = None
