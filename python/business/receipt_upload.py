"""Upload receipt PDFs to the public webserver over FTPS (explicit TLS).

The upload runs in a background thread inside the API process: every sale has
already committed its `verkauf_pdf` token, so the worker can retry uploads
without blocking the cashier. A daily pass removes old PDFs from the remote
directory (the authoritative receipts stay in the database/TSE).
"""
from __future__ import annotations

import ftplib
import logging
import posixpath
import ssl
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
_wake_event: threading.Event | None = None
_CLEANUP_INTERVAL = 24 * 60 * 60


def _open_ftp(settings: dict) -> ftplib.FTP_TLS:
    """Open an explicit-TLS FTP session with normal CA certificate validation."""
    context = ssl.create_default_context()
    ftp = ftplib.FTP_TLS(context=context)
    ftp.connect(settings["host"], settings["port"], timeout=15)
    ftp.login(settings["user"], settings["password"])
    ftp.prot_p()
    ftp.set_pasv(True)
    return ftp


def _put_pdf(ftp: ftplib.FTP_TLS, remote_dir: str, token: str, data: bytes) -> str:
    """Upload atomically: temp file first, then rename to `<token>.pdf`."""
    remote = posixpath.join(remote_dir.rstrip("/") or "/", f"{token}.pdf")
    temporary = remote + ".tmp"
    try:
        ftp.storbinary(f"STOR {temporary}", BytesIO(data))
        try:
            ftp.rename(temporary, remote)
        except ftplib.error_perm:
            try:
                ftp.delete(remote)
            except ftplib.error_perm:
                pass
            ftp.rename(temporary, remote)
        try:
            ftp.sendcmd(f"SITE CHMOD 644 {remote}")
        except Exception:
            pass  # permissions are best-effort; the webserver usually reads 0644
        return remote
    except Exception:
        try:
            ftp.delete(temporary)
        except Exception:
            pass
        raise


def _cleanup_ftp(ftp: ftplib.FTP_TLS, remote_dir: str, retention_days: int) -> list[str]:
    """Delete old `.pdf` files and stale `.pdf.tmp` uploads; return their names."""
    if retention_days <= 0:
        return []
    try:
        entries = list(ftp.mlsd(remote_dir, facts=["type", "modify"]))
    except ftplib.error_perm as exc:
        # The upload still works; only the optional retention pass needs MLSD.
        logger.warning("FTPS cleanup skipped (MLSD not available): %s", exc)
        return []

    now = time.time()
    cutoff = now - retention_days * 86400
    deleted = []
    for name, facts in entries:
        if facts.get("type") != "file":
            continue
        modify = facts.get("modify")
        if not modify:
            continue
        try:
            mtime = datetime.strptime(
                modify.split(".", 1)[0], "%Y%m%d%H%M%S"
            ).replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            continue
        if name.endswith(".pdf") and mtime < cutoff:
            ftp.delete(posixpath.join(remote_dir, name))
            deleted.append(name)
        elif name.endswith(".pdf.tmp") and mtime < now - 86400:
            ftp.delete(posixpath.join(remote_dir, name))
            deleted.append(name)
    return deleted


def _close_ftp(ftp: ftplib.FTP_TLS) -> None:
    try:
        ftp.quit()
    except Exception:
        ftp.close()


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

    ftp = _open_ftp(settings)
    uploaded = failed = 0
    try:
        for row in rows:
            verkauf = session.get(Verkauf, row.beleg_nr)
            if verkauf is None:
                row.error = "Verkauf not found"
                session.add(row)
                session.commit()
                failed += 1
                continue
            try:
                data = render_pdf(build_receipt(session, verkauf))
                _put_pdf(ftp, settings["remote_dir"], row.token, data)
            except Exception as exc:  # keep the other receipts moving
                row.error = str(exc)[:1000]
                session.add(row)
                session.commit()
                logger.warning("Receipt %s upload failed: %s", row.beleg_nr, exc)
                failed += 1
                continue
            row.uploaded_at = datetime.now(timezone.utc)
            row.public_url = f"{settings['public_base_url']}/{row.token}.pdf"
            row.error = None
            session.add(row)
            session.commit()
            uploaded += 1
    finally:
        _close_ftp(ftp)
    return {"uploaded": uploaded, "failed": failed, "pending": len(rows) - uploaded}


def cleanup_remote(session: Session, settings: dict | None = None) -> int:
    """Delete expired public PDFs and their `verkauf_pdf` rows."""
    settings = settings or config.receipt_pdf_settings()
    if settings is None or not settings.get("retention_days"):
        return 0
    ftp = _open_ftp(settings)
    try:
        deleted = _cleanup_ftp(
            ftp, settings["remote_dir"], settings["retention_days"]
        )
    finally:
        _close_ftp(ftp)

    tokens = [name[:-4] for name in deleted if name.endswith(".pdf")]
    for token in tokens:
        row = session.exec(
            select(VerkaufPdf).where(VerkaufPdf.token == token)
        ).first()
        if row is not None:
            session.delete(row)
    session.commit()
    return len(deleted)


def kick_upload_worker() -> None:
    """Wake the uploader after a sale instead of waiting for the next interval."""
    if _wake_event is not None:
        _wake_event.set()


def _run_worker(
    stop_event: threading.Event, wake_event: threading.Event, settings: dict
) -> None:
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
                with Session(get_engine()) as session:
                    removed = cleanup_remote(session, settings)
                last_cleanup = now
                if removed:
                    logger.info("Removed %s expired receipt PDFs", removed)
        except Exception:
            logger.exception("Receipt PDF upload/cleanup failed")
        wake_event.wait(settings["interval"])
        wake_event.clear()


def start_upload_worker() -> None:
    """Start the background uploader unless disabled or in training mode."""
    global _worker, _stop_event, _wake_event
    if _worker is not None and _worker.is_alive():
        return
    if config.training_mode():
        logger.info("Receipt PDF upload disabled in training mode")
        return
    settings = config.receipt_pdf_settings()
    if settings is None:
        logger.info("Receipt PDF upload disabled (RECEIPT_PDF_FTPS_HOST not set)")
        return
    _stop_event = threading.Event()
    _wake_event = threading.Event()
    _worker = threading.Thread(
        target=_run_worker, args=(_stop_event, _wake_event, settings),
        name="receipt-upload", daemon=True,
    )
    _worker.start()
    logger.info(
        "Receipt PDF upload started: %s@%s:%s -> %s",
        settings["user"], settings["host"], settings["port"], settings["remote_dir"],
    )


def stop_upload_worker() -> None:
    """Ask the uploader to stop and wait briefly for the current job."""
    global _worker, _stop_event, _wake_event
    if _stop_event is not None:
        _stop_event.set()
    if _wake_event is not None:
        _wake_event.set()
    if _worker is not None:
        _worker.join(timeout=10)
    _worker = None
    _stop_event = None
    _wake_event = None
