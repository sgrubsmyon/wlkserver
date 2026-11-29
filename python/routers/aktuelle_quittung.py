"""Local QR display for the latest receipt PDF.

The page is intentionally unauthenticated: it runs on a phone in the shop and
shows only the last receipt, and only once its PDF has been uploaded. nginx
restricts `/aktuelle-quittung` to the local network.
"""
from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import HTMLResponse
from sqlmodel import select

import segno

from ..models import VerkaufPdf
from ..session import SessionDep

router = APIRouter(tags=["aktuelle-quittung"])

_PAGE = """<!doctype html>
<html lang="de">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Aktuelle Quittung</title>
<style>
  body {
    margin: 0;
    min-height: 100vh;
    display: flex;
    align-items: center;
    justify-content: center;
    background: #eeeeee;
    color: #222222;
    font-family: system-ui, sans-serif;
    text-align: center;
  }
  main { padding: 1rem; max-width: 34rem; }
  h1 { font-size: 1.4rem; }
  p { margin: 0.75rem 0; }
  #qr { width: 90%; max-width: 300px; display: none; margin: 0 auto; }
  #message { font-size: 1.1rem; }
</style>
</head>
<body>
<main>
  <h1>Quittung hier herunterladen</h1>
  <p><img id="qr" alt="QR-Code zur letzten Quittung"></p>
  <p id="message" aria-live="polite">Lade aktuelle Quittung …</p>
</main>
<script>
  const qr = document.getElementById('qr');
  const message = document.getElementById('message');
  let currentToken = null;

  async function refresh() {
    try {
      const response = await fetch('/aktuelle-quittung/status', { cache: 'no-store' });
      const state = await response.json();
      if (state.status === 'ready') {
        if (state.token !== currentToken) {
          qr.src = state.qr;
          currentToken = state.token;
        }
        qr.style.display = 'block';
        message.textContent = '';
      } else {
        qr.style.display = 'none';
        qr.removeAttribute('src');
        currentToken = null;
        message.textContent = state.status === 'pending'
          ? 'Beleg wird vorbereitet …'
          : state.status === 'failed'
            ? 'Beleg derzeit nicht verfügbar. Bitte an der Kasse nachfragen.'
            : 'Noch keine Quittung verfügbar.';
      }
    } catch {
      message.textContent = 'Anzeige momentan nicht verfügbar.';
    }
  }

  refresh();
  setInterval(refresh, 3000);
</script>
</body>
</html>
"""


def _headers() -> dict[str, str]:
    return {
        "Cache-Control": "no-store",
        "X-Robots-Tag": "noindex, nofollow",
        "Referrer-Policy": "no-referrer",
    }


@router.get("/aktuelle-quittung", response_class=HTMLResponse)
def read_aktuelle_quittung() -> HTMLResponse:
    """Display page; polling keeps it on the latest uploaded receipt."""
    return HTMLResponse(_PAGE, headers=_headers())


@router.get("/aktuelle-quittung/status")
def read_aktuelle_quittung_status(session: SessionDep) -> dict:
    """Latest sale only; the QR appears after its PDF upload succeeded."""
    row = session.exec(
        select(VerkaufPdf)
        .order_by(VerkaufPdf.created_at.desc(), VerkaufPdf.rechnungs_nr.desc())
    ).first()
    if row is None:
        return {"status": "none"}
    if row.uploaded_at is None or not row.public_url:
        return {"status": "failed" if row.error else "pending"}
    return {
        "status": "ready",
        "token": row.token,
        "url": row.public_url,
        "qr": f"/aktuelle-quittung/qr.svg?token={row.token}",
    }


@router.get("/aktuelle-quittung/qr.svg")
def read_aktuelle_quittung_qr(token: str, session: SessionDep) -> Response:
    """QR code of the public PDF URL, only for an uploaded receipt token."""
    row = session.exec(
        select(VerkaufPdf).where(
            VerkaufPdf.token == token,
            VerkaufPdf.uploaded_at.is_not(None),
            VerkaufPdf.public_url.is_not(None),
        )
    ).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Quittung not found")
    svg = segno.make(row.public_url, error="m").svg_inline(scale=1, border=4)
    return Response(content=svg, media_type="image/svg+xml", headers=_headers())
