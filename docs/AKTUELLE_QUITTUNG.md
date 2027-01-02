# Aktuelle Quittung (phone at the counter)

`/aktuelle-quittung` is a small, unauthenticated page that shows the receipt
currently selected for the customer: receipt number, total, sale date/time and
a QR code pointing to the public PDF. It polls every 3 seconds, so a new sale
appears without reloading the page. Each sale also wakes the FTPS worker
immediately, so normally only the upload and the 3-second poll remain.

**Privacy timeout:** the receipt is visible for `RECEIPT_QR_VISIBLE_SECONDS`
(default 120, i.e. 2 minutes) after the sale or after clicking "Online-Quittung"
in the Verkäufe page. After that the page turns completely black; the status
endpoint returns no receipt data, the QR endpoint returns 404 and the print
endpoint returns 409. The page keeps polling invisibly, so the next sale or the
next "Online-Quittung" action makes it visible again.

## URLs

- Dev server (FastAPI, not Vite): `http://<dev-host>:8000/aktuelle-quittung`
- Production behind nginx: `https://<server-name>/aktuelle-quittung`
- The QR points to `RECEIPT_PDF_PUBLIC_BASE_URL/<token>.pdf` (FTPS upload).

## LAN-only access

The page has no login, so nginx must restrict it to the shop LAN:

```nginx
location ^~ /aktuelle-quittung {
    allow 127.0.0.1;
    allow 10.0.0.0/8;
    allow 172.16.0.0/12;
    allow 192.168.0.0/16;
    deny all;
    proxy_pass http://127.0.0.1:8000;
    ...
}
```

See `deployment/nginx-wlkserver.conf`. Adjust the `allow` ranges if the shop LAN
uses a different subnet. Never expose this path through a public reverse proxy:
the token in a displayed receipt is a capability URL.

## Phone / kiosk setup

1. Use a dedicated phone or tablet with a kiosk browser (e.g. Fully Kiosk
   Browser or Chromium in kiosk mode) and open the LAN URL above.
2. Disable the lock screen, automatic display timeout and battery optimisation
   for the browser; keep the charger connected.
3. Start the browser automatically after boot where possible.
4. For HTTPS with the internal CA, install
   `wlkserver-ca.crt` (downloaded from `http://<server>/wlkserver-ca.crt`, see
   `../deployment/README.md`) on the phone. Alternatively use the page over
   HTTP on an isolated LAN (the QR itself still points to the public HTTPS
   PDF).
5. Use the **"Bildschirm wach halten"** button once. It uses the Screen Wake
   Lock API. The API is only available in a secure context (HTTPS or
   `localhost`); on plain HTTP use the operating system's "stay awake" setting
   instead. The button reappears if the browser releases the lock.
6. Landscape orientation is not required; the page is centred and uses a
   maximum QR width of 300 px.

The page does not need camera access. Customers scan the QR with their own
phone.

## Failure fallback

The QR is only shown after the PDF upload succeeded. While the upload runs the
page says "Beleg wird vorbereitet …". If it fails it says
"Online-Beleg derzeit nicht verfügbar." and offers **"Stattdessen Beleg
drucken"**:

1. The button calls `POST /aktuelle-quittung/print` and queues the displayed
   receipt.
2. A logged-in POS client polls `/print-requests/next`, fetches the ESC/POS
   bytes and prints through its local print agent, then acknowledges the
   request.
3. If no POS client is logged in, the request waits; the Verkäufe page also has
   a direct reprint button.

## Retention and regeneration

- The FTPS worker deletes public PDFs older than
  `RECEIPT_PDF_RETENTION_DAYS` (default 30) and removes the matching
  `verkauf_pdf` row.
- The Verkäufe page ("Beleg" column) can reprint any receipt or point the QR
  page at it (`POST /verkauf/{nr}/online-quittung`).
- If the receipt has no row or its row is older than the retention period, a
  fresh token is created and the worker regenerates/uploads the PDF.
  `displayed_at` decides which receipt the page shows; a new sale becomes
  current automatically.

## Verification

```sh
curl -s http://127.0.0.1:8000/aktuelle-quittung/status
# {"status":"ready", "beleg_nr":..., "summe":..., "verkaufsdatum":...}

curl -s -o /tmp/qr.svg \
  "http://127.0.0.1:8000/aktuelle-quittung/qr.svg?token=<token>"
head -c 60 /tmp/qr.svg   # must start with <svg xmlns="http://www.w3.org/2000/svg"
```
