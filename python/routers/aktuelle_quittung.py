"""Local QR display for the latest receipt PDF.

The page is intentionally unauthenticated: it runs on a phone in the shop and
shows only the last receipt, and only once its PDF has been uploaded. nginx
restricts `/aktuelle-quittung` to the local network.
"""
from datetime import datetime, timedelta, timezone
from io import BytesIO

from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import HTMLResponse
from sqlmodel import select

import segno

from .. import config
from ..models import Verkauf, VerkaufPdf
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
  body.blackout { background: #000000; }
  body.blackout main { display: none; }
  main { padding: 1rem; max-width: 34rem; }
  h1 { font-size: 1.4rem; }
  p { margin: 0.75rem 0; }
  #meta { font-size: 1rem; font-weight: 600; }
  #qr { width: 90%; max-width: 300px; display: none; margin: 0 auto; }
  #message { font-size: 1.1rem; }
  #print, #wake {
    padding: 0.55rem 1rem;
    border: 1px solid currentColor;
    border-radius: 0.4rem;
    background: transparent;
    color: inherit;
    font: inherit;
    cursor: pointer;
  }
  #print:disabled, #wake:disabled { opacity: 0.5; cursor: default; }
</style>
</head>
<body>
<main>
  <h1>Quittung hier herunterladen</h1>
  <p id="meta"></p>
  <p id="date"></p>
  <p><img id="qr" alt="QR-Code zur letzten Quittung"></p>
  <p id="message" aria-live="polite">Lade aktuelle Quittung …</p>
  <p><button id="print" type="button" hidden>Stattdessen Beleg drucken</button></p>
  <p><button id="wake" type="button" hidden>Bildschirm wach halten</button></p>
</main>
<script>
  const qr = document.getElementById('qr');
  const meta = document.getElementById('meta');
  const dateLine = document.getElementById('date');
  const message = document.getElementById('message');
  const printButton = document.getElementById('print');
  const wakeButton = document.getElementById('wake');
  const euro = new Intl.NumberFormat('de-DE', { style: 'currency', currency: 'EUR' });
  let wakeLock = null;
  let currentToken = null;
  let requestedFor = null;

  function showMeta(state) {
    meta.textContent = state.beleg_nr != null && state.summe != null
      ? `Beleg Nr. ${state.beleg_nr} · ${euro.format(state.summe)}`
      : '';
    const date = state.verkaufsdatum ? new Date(state.verkaufsdatum) : null;
    if (date && !Number.isNaN(date.getTime())) {
      const weekday = date.toLocaleDateString('de-DE', { weekday: 'short' }).replace('.', '');
      const rest = date.toLocaleString('de-DE', {
        day: '2-digit', month: '2-digit', year: 'numeric',
        hour: '2-digit', minute: '2-digit'
      });
      dateLine.textContent = `${weekday}, ${rest} Uhr`;
    } else {
      dateLine.textContent = '';
    }
  }

  async function refresh() {
    try {
      const response = await fetch('/aktuelle-quittung/status', { cache: 'no-store' });
      const state = await response.json();
      if (state.status === 'hidden') {
        document.body.classList.add('blackout');
        meta.textContent = '';
        dateLine.textContent = '';
        qr.style.display = 'none';
        qr.removeAttribute('src');
        currentToken = null;
        printButton.hidden = true;
        message.textContent = '';
        return;
      }
      document.body.classList.remove('blackout');
      showMeta(state);
      if (state.status === 'ready') {
        if (state.token !== currentToken) {
          qr.src = state.qr;
          currentToken = state.token;
        }
        requestedFor = null;
        printButton.hidden = true;
        qr.style.display = 'block';
        message.textContent = '';
      } else {
        qr.style.display = 'none';
        qr.removeAttribute('src');
        currentToken = null;
        if (state.status === 'pending') {
          requestedFor = null;
          printButton.hidden = true;
          message.textContent = 'Beleg wird vorbereitet …';
        } else if (state.status === 'failed') {
          if (requestedFor !== state.beleg_nr) printButton.hidden = false;
          message.textContent = 'Online-Beleg derzeit nicht verfügbar.';
        } else {
          requestedFor = null;
          printButton.hidden = true;
          message.textContent = 'Noch keine Quittung verfügbar.';
        }
      }
    } catch {
      message.textContent = 'Anzeige momentan nicht verfügbar.';
    }
  }

  printButton.addEventListener('click', async () => {
    printButton.disabled = true;
    try {
      const response = await fetch('/aktuelle-quittung/print', { method: 'POST' });
      if (!response.ok) throw new Error();
      const state = await response.json();
      requestedFor = state.beleg_nr;
      printButton.hidden = true;
      message.textContent = 'Druckauftrag an die Kasse gesendet.';
    } catch {
      message.textContent = 'Druckauftrag konnte nicht gesendet werden.';
    } finally {
      printButton.disabled = false;
    }
  });

  async function keepAwake() {
    try {
      wakeLock = await navigator.wakeLock.request('screen');
      wakeButton.hidden = true;
      wakeLock.addEventListener('release', () => {
        wakeLock = null;
        wakeButton.hidden = false;
      });
    } catch {
      wakeButton.hidden = false;
    }
  }

  if ('wakeLock' in navigator) {
    wakeButton.hidden = false;
    wakeButton.addEventListener('click', keepAwake);
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'visible' && wakeLock === null) {
        void keepAwake();
      }
    });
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


def _current_row(session) -> VerkaufPdf | None:
    return session.exec(
        select(VerkaufPdf).order_by(
            VerkaufPdf.displayed_at.desc(),
            VerkaufPdf.created_at.desc(),
            VerkaufPdf.beleg_nr.desc(),
        )
    ).first()


def _expired(row: VerkaufPdf) -> bool:
    """True after RECEIPT_QR_VISIBLE_SECONDS from the last display action."""
    if row.displayed_at is None:
        return True
    shown = row.displayed_at
    if shown.tzinfo is None:
        shown = shown.replace(tzinfo=timezone.utc)
    return (
        datetime.now(timezone.utc) - shown
        > timedelta(seconds=config.receipt_qr_visible_seconds())
    )


def _receipt_meta(session, row: VerkaufPdf) -> dict:
    verkauf = session.get(Verkauf, row.beleg_nr)
    summe = None
    verkaufsdatum = None
    if verkauf is not None:
        summe = round(
            sum(float(d.ges_preis or 0) for d in (verkauf.verkauf_details or [])), 2
        )
        verkaufsdatum = verkauf.verkaufsdatum
    return {
        "beleg_nr": row.beleg_nr,
        "summe": summe,
        "verkaufsdatum": verkaufsdatum,
    }


@router.get("/aktuelle-quittung/status")
def read_aktuelle_quittung_status(session: SessionDep) -> dict:
    """Latest displayed sale; the QR appears after its PDF upload succeeded."""
    row = _current_row(session)
    if row is None:
        return {"status": "none"}
    if _expired(row):
        return {"status": "hidden"}
    data = _receipt_meta(session, row)
    if row.uploaded_at is None or not row.public_url:
        data["status"] = "failed" if row.error else "pending"
        return data
    data.update({
        "status": "ready",
        "token": row.token,
        "url": row.public_url,
        "qr": f"/aktuelle-quittung/qr.svg?token={row.token}",
    })
    return data


@router.post("/aktuelle-quittung/print")
def request_print(session: SessionDep) -> dict:
    """Queue a print job for the currently displayed receipt."""
    row = _current_row(session)
    if row is None or _expired(row):
        raise HTTPException(status_code=409, detail="Keine Quittung verfügbar")
    row.print_requested_at = datetime.now(timezone.utc)
    row.print_printed_at = None
    session.add(row)
    session.commit()
    return {"status": "requested", "beleg_nr": row.beleg_nr}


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
    if row is None or _expired(row):
        raise HTTPException(status_code=404, detail="Quittung not found")
    buffer = BytesIO()
    segno.make(row.public_url, error="m").save(
        buffer, kind="svg", scale=1, border=4, xmldecl=False
    )
    return Response(content=buffer.getvalue(), media_type="image/svg+xml", headers=_headers())
