## Do this only once

Source: https://fastapi.tiangolo.com/tutorial/

```
python3 -m venv venv
source venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
```

## Run in dev mode

```
source venv/bin/activate
fastapi dev
# (or:)
fastapi dev --port 8080
```

## Run in production mode

Run from the `python/` directory, where the venv lives. `--app-dir ..` puts the
repository root on the import path, so the `python.main` package resolves:

```
venv/bin/uvicorn --app-dir .. python.main:app --host 127.0.0.1 --port 8000 --root-path /api
```

Or from the repository root:

```
python/venv/bin/uvicorn --app-dir . python.main:app --host 127.0.0.1 --port 8000 --root-path /api
```

`--root-path /api` makes generated URLs (`/docs`, `/openapi.json`) match the
nginx prefix; see `../deployment/nginx-wlkserver.conf`. Without nginx, use
`--host 0.0.0.0` and drop `--root-path` for direct access on the LAN.

Without `--app-dir`, or when started from any other directory, uvicorn cannot
find the package and fails with `ModuleNotFoundError: No module named 'python'`.

Keep it at one worker (`--workers 1`, the default): the TSE client serializes
SE-API calls with a per-process lock, so a second worker would break that
guarantee.

For a server, use the systemd unit in `../deployment/wlkserver.service` (its
`WorkingDirectory` is the repository root, so no `--app-dir` is needed there):
adjust its paths and `User`, then from the repository root

```
sudo cp deployment/wlkserver.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now wlkserver
```

## Run tests

```
pytest -q              # whole suite
pytest -q tests/unit   # domain/service tests, no HTTP client
pytest -q tests/api    # endpoint contract tests via TestClient
```

`tests/unit/` calls the business/use-case functions directly; `tests/api/` covers
status codes, payload shapes, auth and filters through the app's test client.

## Configuration

Unlike the Java POS (`config.properties`), the Python API is configured through
**environment variables**. The complete list is the table below; the source of
truth is `python/config.py` (`env()` and the named accessors) plus the feature
modules that call `config.env()` for their own keys. `python/config.py` also
loads the optional `python/.env` via `python-dotenv`; real environment variables
take precedence over `.env`. Values are read on access, not cached, so a changed
variable applies without a restart (except the DB engine, which is created
once). `.env` is git-ignored — never commit secrets. `deployment/README.md`
points here for the production setup.

| Variable | Default | Meaning |
|---|---|---|
| `DBHOST`, `DBNAME`, `DBUSER`, `DBPASS` | — | MariaDB connection used by `session.py` (`config.database_url()`) |
| `AUTH_SECRET` (`SECRET_KEY` fallback) | dev placeholder | JWT signing secret — **must** be set in production |
| `AUTH_TOKEN_TTL` | `3600` | JWT lifetime in seconds |
| `CORS_ORIGINS` | SvelteKit dev server (`localhost:5173`, `127.0.0.1:5173`) | Comma-separated allowed browser origins |
| `TRAINING_MODE` | off | `1`/`true`/`yes`/`on` runs the whole instance against the training database |
| `TRAINING_DB_URL` | — | SQLAlchemy URL of the **persistent** training sandbox (a separate MariaDB database); required when `TRAINING_MODE` is set. In-memory SQLite is rejected |
| `TSE_DEVICE_PATH`, `TSE_LIB_PATH` | unset | TSE (cryptovision SE-API) adapter settings |
| `TSE_TIME_ADMIN_PIN` | unset | TimeAdmin PIN, needed for the time update the TSE requires after every power-up |
| `TSE_ID` | unset | TSE number stored in `abrechnung_tag_tse` (Java `bc.TSE_ID`, used by DSFinV-K) |
| `TSE_COMMISSIONING_LOG` | `python/tse_commissioning.jsonl` | JSONL file recording the TSE commissioning steps (no PINs/PUKs) |
| `VAT_ROUNDING_METHOD` | `horizontal` | Receipt VAT rounding: `horizontal` (per position, Java POS) or `vertical` (per VAT rate, e-invoice compatible). Invalid values abort startup |
| `DSFINVK_EXPORT_DIR` | unset | Root directory for the DSFinV-K export written after every Tagesabschluss; per year a `<year>/` folder collects appended CSVs, `index.xml`, the DTD and the TSE export tars. Unset means on-demand only |
| `ABRECHNUNGEN_EXPORT_DIR` | unset | Root directory the settlement ODS exports are copied to on download: `Tagesabrechnungen/<year>/<MM Monat>/`, `Monatsabrechnungen/<year>/`, `Jahresabrechnungen/`. Unset means on-demand only |
| `ABRECHNUNGEN_EXPORT_NAME` | `WL_Bonn` | Shop short name in the settlement export filenames (`Tagesabrechnung_WL_Bonn_2026-12-19_171231.0.ods`), hard-coded `WL_Bonn` in the Java POS |
| `LEXWARE_<NAME>` | Java POS `config.properties` | Metadata of the Lexware import file written with each daily settlement export (`BELEGDATUM_FORMAT`, `BELEGNUMMERNKREIS`, `BUCHUNGSTEXT_*`, `SOLL_KONTO_*`, `HABEN_KONTO_*`, `STEUERSCHLUESSEL_*`, `KOSTENSTELLE_*`, `ZUSATZANGABEN`); defaults in `python/config.py`, see "Settlement exports" |
| `RECEIPT_NAME`, `RECEIPT_PHONE`, `RECEIPT_URL` | `DSFINVK_NAME` / empty | Shop header printed on receipts and receipt PDFs |
| `TSE_SERIAL`, `TSE_SIG_ALGO`, `TSE_ZEITFORMAT`, `TSE_PUBLIC_KEY` | from latest settlement row | Fallbacks for the TSE values on receipt PDFs/TSE QR before the first Tagesabschluss has stored them |
| `RECEIPT_PDF_UPLOAD_ENABLED` | `1` | `0` disables the FTPS upload worker (also forced off in training and tests) |
| `RECEIPT_PDF_FTPS_HOST`, `_PORT`, `_USER`, `_PASSWORD` | unset / `21` | Explicit-TLS FTP target for receipt PDFs; credentials belong in `.env` |
| `RECEIPT_PDF_FTPS_DIR`, `RECEIPT_PDF_PUBLIC_BASE_URL` | unset | Dedicated remote directory and its public URL prefix, e.g. `https://www.weltladen-bonn.org/quittung` |
| `RECEIPT_PDF_UPLOAD_FROM` | — | ISO timestamp; only receipts created at/after this moment are published (prevents backfilling old/test receipts) |
| `RECEIPT_PDF_UPLOAD_INTERVAL` | `60` | Seconds between upload retry passes (minimum 5) |
| `RECEIPT_PDF_RETENTION_DAYS` | `30` | Delete public PDFs older than this once a day; `0` disables cleanup |
| `RECEIPT_QR_VISIBLE_SECONDS` | `120` | How long `/aktuelle-quittung` shows the receipt after a sale or "Online-Quittung"; then the page turns black and status/QR/print are hidden |
| `SOLL_MUENZ_KASSENSTAND`, `SOLL_SCHEIN_KASSENSTAND` | `50.00`, `100.00` | Target coin/note holdings for the Kassenstand reset suggestion |
| `IMAGES_DIR` | unset | Directory with the article pictures (`<artikel_id>.jpg|png|webp`); unset disables the picture endpoints (503) |
| `VORLAGEN_DIR` | `../git/vorlagen` | ODS templates for the exports (`Bestellvorlage_*.ods`, `Inventur.ods`, `Tages-/Monats-/Jahresabrechnung.ods`); a missing template fails that export |
| `DSFINVK_<KEY>` | see below | DSFinV-K Stammdaten (`Z_KASSE_ID`, `TAXONOMIE_VERSION`, `NAME`, `STRASSE`, `PLZ`, `ORT`, `LAND`, `STNR`, `USTID`, `LOC_*`, `KASSE_*`, `TERMINAL_SW_*`); the per-device terminals come from the `terminal` table |

`python/.env.example` is generated from this table by
`deployment/generate_env_example.py`; do not edit it by hand. It contains
dummy values and leaves optional blocks (training, TSE, FTPS, image/template
dirs) commented out.

`DSFINVK_Z_KASSE_ID` is also the TSE client id (`se_registerClient`, 1-30
bytes): like the Java POS (`Z_KASSE_ID`), the reported cash register id is
mapped to the TSE key, so there is no separate `TSE_CLIENT_ID`. A server
replacement changes the id; the API maps it automatically before the next
signing/export (and in `POST /tse/init` without a body), idempotently and
without a PIN in SE-API v3.1. A terminal switch does not touch the TSE mapping.

Path rules for the receipt upload:

- `RECEIPT_PDF_FTPS_DIR` may be absolute (`/Sites/example.org/quittung`) or
  relative to the FTP login home (`quittung`). Absolute paths are recommended; a
  leading `/` is not required. Trailing slashes are ignored. In a chrooted FTP
  account, `/` is the chroot root, not the host filesystem root.
- `RECEIPT_PDF_PUBLIC_BASE_URL` must be the matching **URL prefix without the
  filename**, e.g. `https://www.weltladen-bonn.org/quittung`; a trailing slash is
  ignored. The worker appends `/<token>.pdf`.
- `RECEIPT_PDF_FTPS_DIR` must already exist and should be reserved for receipt
  PDFs; the daily cleanup deletes every old `.pdf` in it.

Article pictures are files, not DB rows: `PUT /artikel/{id}/bild` (multipart
field `bild`, max. 5 MB, JPEG/PNG/WebP detected by magic bytes) stores
`<id>.<ext>`, `GET /artikel/{id}/bild` serves the bytes with `ETag` and
`DELETE /artikel/{id}/bild` removes them. All three require a login. When
`PATCH /artikel/{id}` creates a new version, the picture is hardlinked to the
new id, so both ids share one file on disk.

`VAT_ROUNDING_METHOD` affects only receipts/sales created from now on (the value
is stored in `verkauf_mwst`); existing sales keep their stored amounts. Invoices
must always use the vertical method (EN 16931 BR-CO-17) — see
`docs/VAT_ROUNDING.md` for the legal background.

## TSE C library

The TSE adapter (`utils/tse_client.py`) calls the cryptovision SE-API through
ctypes. The compiled Linux x86-64 libraries are vendored in
`../assets/SE-API-C/bin/` and committed, so no compiler is needed: `pip install
-r requirements.txt` is the complete setup. The library is loaded from
`TSE_LIB_PATH` if set, otherwise from `assets/SE-API-C/bin/libse-api-c.so`,
otherwise from the system search path (`ldd` must find
`libse-msc-io_linux-x86-64.so` next to it).

The `.c` sources in `assets/SE-API-C/` are only needed to rebuild the binaries,
e.g. for another architecture or a new vendor release:

```
cd assets/SE-API-C
rm -rf build              # build-c-linux.sh refuses to reuse an existing build dir
./build-c-linux.sh        # needs cmake and gcc, writes into bin/
```

Keep the complete `bin/` folder in sync — the main library loads the MSC I/O
shared object at runtime.

## Training mode

The Java POS only redirects the cashier tables to `training_*` tables; editing
articles or discount actions there still changes production master data. The API
instead runs the **whole instance** against a separate, **persistent** database.
It has to be persistent because training receipts are signed on the real TSE:
they consume real transaction numbers and signature counters, so their
`tse_transaction` rows must stay reconcilable after a restart.

```sql
CREATE DATABASE weltladen_training CHARACTER SET utf8 COLLATE utf8_general_ci;
GRANT ALL PRIVILEGES ON weltladen_training.* TO 'kassenadmin'@'localhost';
```

```sh
TRAINING_MODE=1 \
TRAINING_DB_URL='mariadb+mariadbconnector://kassenadmin:PASS@localhost/weltladen_training' \
fastapi run
```

On startup the API creates the schema in the sandbox (from `models/tables.py`), mirrors
the production users (authentication and the `user_id` attributes need them)
and seeds a short test catalog. The catalog is only seeded when the sandbox has
no articles yet; startup never wipes existing training data, and `POST
/training/reset` (below) is the only reset. The catalog covers:

| Article | Purpose |
|---|---|
| `T-19`, `T-7`, `T-0` | fixed prices at 19 %, 7 % and 0 % VAT |
| `T-VAR` | variable price (send `ges_preis` on the sale line) |
| `T-PFAND` | product group with a deposit; the Pfand line is added automatically |
| `T-AKTION` | 19 % article with an active 10 % discount action |
| `RABATT1`, `RABATT2`, `ANPASSUNG`, `ANZAHLUNG`, `ANZAHLAUFLOES`, `GUTSCHEIN`, `GUTSCHEINEINLOES`, `PFAND` | internal articles required by the sale workflows |

Sales, storno, vouchers, installments, counting protocols and all three
settlements write to the sandbox; `POST /training/reset` (admin only, training
mode only) clears it and seeds the catalog again. TSE exports and the automatic
DSFinV-K files are skipped in training mode (the DSFinV-K download endpoint
still works on sandbox data).

The training instance needs access to the production database for the user
mirror. Never point `TRAINING_DB_URL` at the production database — startup
refuses a matching non-SQLite URL. The legacy `training_*` tables of the Java
POS are not used by the API anymore and are dropped by
`migrations/05_drop_training_tables/`.

## DSFinV-K export

`GET /export/dsfinvk/{abrechnung_tag_id}` builds the DSFinV-K files of one
Tagesabschluss (`cashpointclosing.csv`, `location.csv`, `cashregister.csv`,
`slaves.csv`, `pa.csv`, `vat.csv`, `tse.csv`, `businesscases.csv`,
`transactions_tse.csv` plus the official `index.xml` and DTD) and returns them
as a ZIP archive. Training receipts (`training = TRUE`, from the training
database) are never included in `transactions_tse.csv`.
`POST /abrechnung/tag` also appends the DSFinV-K CSVs and writes the incremental
TSE export (`tse_export_<date>_Sig_from_<from>_to_<to>.tar`, Java
`AbrechnungenTag.exportTSELog()`) to the year folder `<year>/` of
`DSFINVK_EXPORT_DIR` when that variable is set: a new year gets its own folder
with fresh CSV files (header row first), and later settlements only append rows.

`slaves.csv` writes one row per `terminal` table row with that device's
`TERMINAL_ID`, brand, model and serial number; the software fields are the
deployment-wide `DSFINVK_TERMINAL_SW_BRAND`/`_SW_VERSION`. A shop with no
approved terminals exports the file with only its header.

The Stammdaten come from `DSFINVK_*` environment variables; the shop's name,
address and tax numbers must be configured for a usable export (defaults match
the Java POS: `Z_KASSE_ID=YLUE036019`, `TAXONOMIE_VERSION=2.2`,
`KASSE_SW_BRAND=Weltladenkasse`, `KASSE_BASISWAEH_CODE=EUR`). Unconfigured
fields are exported empty. The column order, delimiters and number formatting
are read from `python/assets/dsfinvk/index.xml`.

## Settlement exports (ODS and Lexware)

`GET /export/abrechnung/{tag|monat|jahr}/{id}/ods` fills
`Tages-/Monats-/Jahresabrechnung.ods` from `VORLAGEN_DIR` and returns it with the
filename `<title>_<ABRECHNUNGEN_EXPORT_NAME>_<YYYY-MM-DD_hhmmss.0>.ods` (local
time of the settlement, like Java `Abrechnungen.export()`). A browser download
cannot choose the folder, so the same file is also written to
`ABRECHNUNGEN_EXPORT_DIR` (see the table above) when that variable is set: the
server copy is the one to upload to Nextcloud or hand to the tax office. No
export click is needed: `POST /abrechnung/tag` writes the files of the new daily
settlement right away, the following `Tagesabschluss` Kassenstand booking (the
"Kassenstand zurücksetzen" dialog) rewrites them so the cash takings row is
included, and new month/year settlements are written when they are created. The
client offers the new daily settlement for printing automatically once that
dialog is closed. Training mode never writes files.

Daily settlements additionally get the import file of *Lexware Buchhaltung plus*
next to the ODS (`<same name>.txt`, Java
`AbrechnungenTag.writeLexwareCSVFile`): semicolon-separated, quoted text,
decimal comma, ISO-8859-1, one header row, zero rows omitted. Rows are the card
payments (`SUM(brutto) - SUM(bar_brutto)`), one revenue row per VAT rate and the
cash takings (counted drawer minus the following "Tagesabschluss" balance). A VAT
rate below 14 % counts as the reduced rate. Accounts, tax keys, booking texts,
`Belegnummernkreis`, cost centres and the date format come from the `LEXWARE_*`
environment variables; their defaults are the Java POS `config.properties` values
(`config.lexware()` in `python/config.py`).

## Receipt PDFs (paperless)

Every completed sale and storno writes a random `secrets.token_urlsafe(32)`
token to `verkauf_pdf` (`migrations/06_verkauf_pdf/`).
`GET /quittung/{token}.pdf` renders the stored receipt as an 80 mm PDF without
login, with `Cache-Control: no-store`, `X-Robots-Tag: noindex` and
`Referrer-Policy: no-referrer`. The token is the capability — treat it like a
password and do not log it.

The receipt layout is built once in `business/receipt.py` as a
`ReceiptDocument` and rendered as ESC/POS (printer) or PDF (`reportlab`). The
PDF adds the DSFinV-K TSE QR code (`V0;<clientID>;<processType>;<processData>;
...;<signature>;<publicKey>`, drawn with `segno`); it is omitted when the TSE
transaction failed or the signature/public key are not available yet.

`verkauf_pdf` also carries the display/print state:
`displayed_at` orders the QR page, `print_requested_at`/`print_printed_at` drive
the print queue. `POST /verkauf/{nr}/online-quittung` (login required) points
the display at that receipt and, if the row is missing or older than
`RECEIPT_PDF_RETENTION_DAYS`, creates a fresh token so the worker regenerates
and uploads the PDF. The daily cleanup deletes both the remote `.pdf` and its
`verkauf_pdf` row.

### FTPS upload and retention

`business/receipt_upload.py` runs a background thread inside the API process.
It uses **explicit FTPS** (`AUTH TLS` on port 21, `PROT P` for the data
channel) with `ssl.create_default_context()`, so the server certificate is
validated against the normal CA store. There are no SSH host keys or
fingerprint lists to maintain.

It publishes pending PDFs atomically (`<token>.pdf.tmp` then rename), sets
`uploaded_at` and `public_url`, and retries failed rows on the next pass. A
completed sale wakes the worker immediately (no wait for the next interval);
`RECEIPT_PDF_UPLOAD_INTERVAL` only controls retry passes. The remote directory
must already exist; set `RECEIPT_PDF_PUBLIC_BASE_URL` to its public URL prefix.
A certificate error or rejected login leaves the receipt pending and is
retried, so nothing is lost.

Use a directory reserved for receipt PDFs: the daily cleanup deletes every old
`.pdf` there and the matching `verkauf_pdf` row, so a later online request can
regenerate it. Set `RECEIPT_PDF_UPLOAD_FROM` to the go-live timestamp so
existing/test receipts are not backfilled. Once a day the worker also deletes
`.pdf` files older than `RECEIPT_PDF_RETENTION_DAYS` and `.pdf.tmp` files older
than one day. Training mode and the test suite never upload. A partially
configured FTPS target aborts startup instead of silently leaving receipts
unpublished.

Example:

```env
RECEIPT_PDF_FTPS_HOST=webh05.biohost.net
RECEIPT_PDF_FTPS_PORT=21
RECEIPT_PDF_FTPS_USER=...
RECEIPT_PDF_FTPS_PASSWORD=...
RECEIPT_PDF_FTPS_DIR=/Sites/www.example.org/quittung
RECEIPT_PDF_PUBLIC_BASE_URL=https://www.example.org/quittung
RECEIPT_PDF_UPLOAD_FROM=2026-12-01T00:00:00+01:00
```

### Aktuelle Quittung (QR display)

`GET /aktuelle-quittung` serves a small HTML page for a phone at the counter:
the displayed receipt as a server-generated QR code (`segno`), no login. It
shows receipt number, total and sale date/time above the QR, polls
`/aktuelle-quittung/status` every 3 seconds and updates without a reload. The
receipt is visible for `RECEIPT_QR_VISIBLE_SECONDS` (default 120) after the
sale or the "Online-Quittung" action; after that the page is completely black
and status/QR/print return no receipt data. The QR is only shown when the PDF
has actually been uploaded; before that it says
"Beleg wird vorbereitet …", and on an upload error
"Online-Beleg derzeit nicht verfügbar." plus a "Stattdessen Beleg drucken"
button. That button queues `POST /aktuelle-quittung/print`; the logged-in POS
client polls `/print-requests/next`, prints the receipt through its local
print agent and acknowledges `/print-requests/{nr}/done` (or `/failed`).
`GET /aktuelle-quittung/qr.svg?token=…` returns the SVG for an uploaded token
only. All page/status/QR responses use `Cache-Control: no-store` and
`X-Robots-Tag: noindex`.

The page is **not** protected by authentication. It must be restricted to the
local network in nginx (`location ^~ /aktuelle-quittung`, `allow` the RFC1918
ranges, `deny all`), as in `deployment/nginx-wlkserver.conf`. A phone outside
the shop LAN must not be able to read the latest receipt token. Phone/kiosk
setup, wake lock and retention details are in `../docs/AKTUELLE_QUITTUNG.md`.

## Admin access

Admin-only endpoints (POST/PATCH/DELETE on `/mwst` and `/pfand`, all `/users`
writes and `GET /auth/anmeldungen`) require a JWT for a user with role `admin`.
The API should run as the `kassenadmin` DB user (see
`concepts/IMPLEMENTATION_PLAN.md`, Phase 7.4) so that admin operations
like DELETE are permitted by the database grants.

## Authentication

Per-user accounts are stored in the `user` table (see `migrations/02_user_auth/`).
Login via `POST /auth/login` with `{username, password}` returns a JWT bearer
token and records a row in `anmeldung`. All endpoints except `/auth/login`
require `Authorization: Bearer <token>`. `POST /auth/refresh` issues a new
token, `POST /auth/logout` records the logout and invalidates the token, and
`GET /auth/me` returns the current user. `GET /auth/anmeldungen` (admin only)
lists the login audit. Failed logins are rate limited (5 per minute per
client and username).

## User administration

There is no public registration and no self-service password reset. The auth
migration (`migrations/02_user_auth/user_auth.sql`) bootstraps one admin:
username `admin`, password `changeme` — change it immediately. All other
accounts are created by an admin.

Authenticate first (`POST /auth/login`), then send
`Authorization: Bearer <token>` to the user endpoints (writes require `admin`,
reads are available to every logged-in user):

| Action | Endpoint |
|---|---|
| Create user | `POST /users/` with `{"username", "password", "role", "active"}` |
| List / read users | `GET /users/`, `GET /users/{user_id}` |
| Update user | `PATCH /users/{user_id}` (`username`, `role`, `active`, `password`) |
| Deactivate user | `POST /users/{user_id}/deactivate` (no delete endpoint) |
| Reset password | `POST /users/{user_id}/reset-password?new_password=...` |

Roles are `mitarbeiter` (normal POS operations and reads) and `admin`
(additionally MwSt/Pfand/user management and `GET /auth/anmeldungen`). Set or
change a role with `POST /users/` or `PATCH /users/{user_id}`. Deactivating a
user blocks existing tokens on the next request. Passwords are bcrypt-hashed;
the only password rule currently is non-empty.

## Terminals (per-device client data)

Each client device (laptop, tablet, …) has a `terminal` row
(`migrations/10_terminal/`) holding its `TERMINAL_*` values, because they differ
per device and cannot come from a build-time environment variable; `slaves.csv`
of the Tagesabschluss exports one row per terminal. The device
identifies itself with a random token the client keeps in an httpOnly cookie
and sends as `X-Terminal-Token`; the table stores only its SHA-256 hash. There
is no browser fingerprint: browsers expose no stable hardware identity, so it
would misfire after OS/browser updates and still miss a hardware swap.

| Action | Endpoint |
|---|---|
| Data of the calling device | `GET /terminal/current` (404 = device not approved) |
| List terminals | `GET /terminal/` (admin) |
| Create terminal and bind this device | `POST /terminal/` (admin) |
| Replace a terminal's data | `PATCH /terminal/{terminal_id}` (admin) |
| Bind this device to an existing terminal | `POST /terminal/{terminal_id}/bind` (admin) |
| Unbind the device (needs a new approval) | `POST /terminal/{terminal_id}/reset` (admin) |
| Delete a terminal | `DELETE /terminal/{terminal_id}` (admin) |

`TERMINAL_SW_BRAND` and `TERMINAL_SW_VERSION` are served by the API and not
stored per device. `verkauf.terminal_id` and `tse_transaction.terminal_id`
record which device booked a receipt; they stay empty for scripted sales
without a device token. The client locks an unknown device after login: an
admin enters the data on `/terminaldaten`, a non-admin sees a hint and can only
log out.

## Transport security (HTTPS on the LAN)

The API and web app are intended for a local network. For production use an
internal CA certificate and terminate TLS in nginx, which also serves the
SvelteKit client and proxies the API under `/api/` (same origin, so CORS is not
involved). The files and step-by-step guide are in `deployment/`:
`nginx-wlkserver.conf`, `make_tls_cert.sh`, `README.md`. Plain HTTP is only
acceptable on a managed, isolated POS VLAN.

## Database migration

Run `migrations/02_user_auth/migrate.sh` (as kassenadmin) to create the
`user`/`anmeldung` tables and add `user_id` columns, then
`migrations/03_gutschein_counter/migrate.sh` to create and seed the
`gutschein_counter` row used for server-side voucher numbers,
`migrations/06_verkauf_pdf/migrate.sh` to create the `verkauf_pdf` token table,
and `migrations/07_verkauf_pdf_display/migrate.sh` to add the display/print
state. Back up first.

## Testing

```
source venv/bin/activate
pytest -q
```

The suite defaults to a fresh in-memory SQLite database. To run it against
MariaDB, create the disposable `kasse_test` database once
(`../deployment/create_test_db.sh`, asks for sudo) and run
`./run_tests_mariadb.sh` (asks for the `kassenadmin` password). The script sets
`TEST_DATABASE_URL`; set it manually only for a different test database. This is
the only test-only environment variable, and the receipt upload is always
disabled in tests.

Coverage (optional): `pip install pytest-cov && pytest --cov=python --cov-report=term-missing`

## Documentation

The docs live in `../docs/`: `API.md` (overview, auth, errors, conventions),
`API_REFERENCE.md` (all endpoints, generated from the OpenAPI schema),
`DATABASE.md` (schema and bookkeeping rules), `KASSENSTAND_UND_ABRECHNUNG.md`,
`MIGRATION_JAVA_TO_API.md`, `VAT_ROUNDING.md` and `TSE_INIT_CHECKLISTE.md`
(step-by-step TSE commissioning through the client GUI, including the move to
production and the TSE exchange). Deployment is covered by
`../deployment/README.md`.

Regenerate the generated files after changing endpoints or the schema:

```
python/venv/bin/python ../docs/generate_api_reference.py
python/venv/bin/python ../docs/generate_db_reference.py
```

* https://fastapi.tiangolo.com/tutorial/bigger-applications/#another-module-with-apirouter
* https://fastapi.tiangolo.com/tutorial/sql-databases/
