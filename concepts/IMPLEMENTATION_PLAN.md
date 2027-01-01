# Weltladenkasse API - Implementation Plan

> **Sync note**: This document and `concepts/TODO.md` must be kept in sync. When implementation progress changes, update both files so new sessions without prior memory see a consistent status.

## Overview

This document outlines the comprehensive implementation plan to complete the FastAPI backend for the Weltladenkasse POS system. The goal is to port all business logic from the existing Java Swing POS application (`../git/src/org/weltladen_bonn/pos/`) to the new Python FastAPI backend.

**Design principle**: The API must respect bookkeeping integrity and the SQL grants in `../git/mysql/grants.sql`. Where the SQL user (`mitarbeiter`) has no UPDATE or DELETE grant on a table, the API does not expose update or delete endpoints for it. Corrections are done by adding new entries (e.g. Storno), not by modifying existing ones.

## Current Status Summary

### ✅ Already Implemented
- **Database Models**: All core tables have SQLModel definitions in `python/models/tables.py` (`user_id` columns on all 8 transaction tables, nullable `artikel.bio`/`artikel.vegan`, migration `migrations/04_artikel_bio_vegan/`, and `artikel.kommentare` TEXT notes, migration `migrations/09_artikel_kommentare/`). The Java `training_*` models were removed: training mode now uses a separate sandbox database with the same schema. Base units are grams and millilitres like in the FHZ list (`artikel.menge` is `DECIMAL(11,5)`, migration `migrations/11_einheiten_g_ml/` converts the old kg/l rows). Every write path normalizes kg/l input to g/ml (`utils/einheiten.normalisiere` in the article create/update schemas, the CSV import and the FHZ parser), so the database only ever holds g/ml. For the printer-facing output `utils/einheiten.anzeige` turns 1000 g/ml and more back into kg/l - used by the receipt today and meant for the price tags. Per-user display preferences (`user.fontscale`, `user.sidebar_collapsed`) are in the canonical `deployment/create_db.sql` since migration `migrations/13_user_prefs/`; before that a fresh install or test DB failed with "Unknown column 'user.fontscale'" (2026-12-30). The same pass brought the rest of the canonical schema back in line with production (2026-12-30): the `terminal` table and the `verkauf.terminal_id` / `tse_transaction.terminal_id` columns from migration `migrations/10_terminal/` were missing, `user.pref_theme` defaults to `'light'`, and the `user`/`anmeldung`/`terminal` tables are `utf8mb4` like the migrations create them. The `user_id` columns are plain `INT` (as migration 02 created them) instead of `UNSIGNED`, which is what the migrated `kasse` carries.
- **CRUD Operations**: All planned entities have CRUD functionality, including Bestellung positions (`details` embedded in the order payload) and the order types `LM`/`KHW`/`IVT`/`FHZ` (default `LM`; `IVT` holds the inventory count, `FHZ` is a fixed supplier template export). Article pictures are files in `IMAGES_DIR` (`GET`/`PUT`/`DELETE /artikel/{id}/bild`, hardlinked across article versions) plus `POST /artikel/{id}/bild/online`, which reuses the supplier shop lookups of `scripts/download_images.py` (`POST /artikel/bild/online?artikel_nr=&lieferant_id=` returns the same bytes without writing them, for the client's new-article form); not BLOBs
- **Business Logic**: Modules under `python/business/` are wired into the main flows (VAT, sale workflow incl. vouchers/discounts and detail validation, storno incl. voucher/installment reversal and kassenstand reversal, cash-register side-effects incl. balance validation, DSFinV-K export, TSE signing of every sale/storno + TSE export + settlement TSE metadata best-effort, training sandbox). VAT module and sale workflow are Java-parity checked and fully tested. The 2026-10-28 audit gaps #1-#7 are closed, as is the edge-case validation pass (2026-10-31); remaining work is the untested TSE hardware adapter (see 5.1).
- **User self-service**: own preferences (theme, font scale for low-vision users, sidebar state) and password change in `routers/auth.py`; admin user deletion in `routers/users.py` (guarded)
- **Sales overview**: `GET /verkauf/uebersicht` serves the client's Verkäufe page (today/older split at the last `abrechnung_tag`, totals and VAT per receipt)
- **Cart preview**: `python/routers/warenkorb.py` exposes stateless `POST /warenkorb/hinzufuegen|leergut|rabatt|summen` endpoints for the GUI; they reuse `business.sale_workflow.expand_details`/`receipt_discount_rows`, the same expansion `POST /verkauf` uses
- **API Structure**: Clean FastAPI structure with proper routing
- **Auth**: Per-user accounts (bcrypt + JWT), login auditing (readable via admin-only `GET /auth/anmeldungen`), `user_id` attribution on transaction endpoints, SQL migration in `migrations/02_user_auth/`; all data endpoints (reads included) require `require_user`, admin endpoints require role `admin`, login has rate limiting, refresh/logout supported
- **Terminals (per-device client data)**: a `terminal` row holds the `TERMINAL_*` values of one device (`migrations/10_terminal/`). The device identifies itself with a random token the client keeps in an httpOnly cookie and sends as `X-Terminal-Token`; the API stores only its SHA-256 hash. `GET /terminal/current` answers 404 while the device is unapproved, so the client locks itself until an admin enters the data on `/terminaldaten`. Admin-only `POST/PATCH /terminal`, `POST /terminal/{id}/bind|reset` and `DELETE /terminal/{id}` manage the rows (`python/routers/terminal.py`). A terminal approved without a `dsfinvk_terminal_id` is restricted (`restricted` in `TerminalPublic`, derived, no DB column): `require_full_access` rejects `/tse`, `POST /verkauf`, storno and the daily settlement with 403, while inventory, orders and master data remain available. Entering the terminal data lifts the restriction, removing it restores it; approval by an admin is still required. `verkauf.terminal_id` and `tse_transaction.terminal_id` attribute receipts to the device; no fingerprint is used, since browsers expose no stable hardware identity

### 🎯 What Needs to be Done
- Validate against a real MariaDB instance: done (2026-11-17, `TEST_DATABASE_URL` + `deployment/create_test_db.sh`; the full suite is green on both backends)
- CORS configured in `python/main.py` via `CORS_ORIGINS` (defaults to the SvelteKit dev server); keep the OpenAPI schema stable
- Add integration tests for complete sales/storno/settlement workflows (coverage target 80% reached)
- All 2026-10-28 audit gaps and the edge-case validation pass are closed; the remaining work is the untested TSE hardware adapter and the documentation/production items - see "Business-logic gaps (2026-10-28 audit)" below
- Documentation done (2026-11-17): `docs/API.md` + generated `docs/API_REFERENCE.md`, generated `docs/DATABASE.md`, `docs/MIGRATION_JAVA_TO_API.md`, docstrings across `python/`

> **Note**: The Phase sections below contain the original plan text (some "Current" states are outdated). The authoritative per-endpoint status is in `concepts/TODO.md`; the priority matrix and success criteria below are kept up to date.

### 🔎 Parity audit of remaining low-priority items (2026-10-22)
See the "Parity Audit" section in `concepts/TODO.md`. The optional per-sale installment lookup, per-date/per-period settlement lookups and the zaehlprotokoll validation were removed as not needed for Java parity; Bestellung positions were the only real functional gap and are now implemented (positions embedded in the order payload). The remaining testing/documentation/production items are quality tasks, not functional gaps.

### 🧩 Business-logic gaps (2026-10-28 audit)

Audit of `python/` against the Java POS (`../git/src/org/weltladen_bonn/pos/`). All seven functional gaps are closed; the TSE adapter itself is still untested without hardware. Sale-side TSE signing was not part of this audit and was closed separately (2026-11-01, see 5.1).

| # | Gap | Java reference | Current API state |
|---|-----|----------------|-------------------|
| 1 | ✅ **DSFinV-K export** written on every Tagesabschluss (Stammdaten, `Z_GV_Typ`, `transactions_tse.csv`, `index.xml`) | `kasse/DSFinVKCSV.java`, `AbrechnungenTag.writeIntoDSFinVKCSVFiles()` | **Done (2026-10-30)**: `python/business/dsfinvk_export.py` builds the same files from the official `index.xml` and `GET /export/dsfinvk/{id}` returns a ZIP; the Stammdaten come from `DSFINVK_*` env vars, and `POST /abrechnung/tag` appends the CSV rows to the settlement year's `<year>/` folder in `DSFINVK_EXPORT_DIR` when set (new year = new folder with fresh, header-only CSVs plus `index.xml`/DTD, like Java `DSFinVKCSV.writeToCSV`; 2026-12-23). Training receipts (`training = TRUE`) are excluded from `TSE_Transaktionen`. **Done (2026-12-18)**: `slaves.csv` writes one row per `terminal` row (`dsfinvk_terminal_id`, `brand`, `modell`, `seriennr`); only the deployment-wide `DSFINVK_TERMINAL_SW_BRAND`/`_SW_VERSION` remain env vars |
| 2 | ✅ **Sale auxiliary lines**: Pfand auto-line, separate RABATT line, Preisanpassung/Aufschlag, Gutschein-Einlösung (Anzahlung in #3, done) | `Kassieren.checkForPfand()`, `addRabattRow()`, `artikelRabattierenAbsolut()`, `gutscheinEinloesungHinzufuegen()`, `anzahlungHinzufuegen()` | **Done (2026-10-28)**: `build_sale_details` in `sale_workflow.py` expands Pfand, per-action RABATT, `rabatt_absolut`/ANPASSUNG, `beleg_rabatt_relativ` per VAT rate and `gutschein_einloesung_nr` into positions; discount lines carry `position = NULL` + `rabatt_id` |
| 3 | ✅ **Anzahlung creation**: split the paid amount across the basket VAT rates, zero all non-Anzahlung line prices, write `anzahlung_details` from the positions, resolve an open deposit in a normal sale | `Kassieren.anzahlungHinzufuegen()`, `maybeInsertIntoAnzahlung()`, `maybeInsertAufloesungIntoAnzahlung()` | **Done (2026-10-28)**: `anzahlung_betrag` splits/zeroes in `apply_anzahlung` and writes the row + `anzahlung_details` in `write_anzahlung`; `anzahlung_aufloesen_nr` re-adds the open deposit and books the negative ANZAHLAUFLOES lines; `POST /anzahlung` stays as raw CRUD |
| 4 | ✅ **Daily settlement invalidates month/year settlements** covering its period | `AbrechnungenTag.deleteAbrechnungIfNeedBe()` called from `insertTagesAbrechnung()` | **Done (2026-10-28)**: `_invalidate_period_settlements` in `abrechnung_tag.py` deletes the covering `abrechnung_monat`/`abrechnung_jahr` rows and their `_mwst` rows after writing the daily settlement; covered by `test_backdated_daily_settlement_reopens_month_and_year` |
| 5 | ✅ **Zählprotokoll lifecycle**: counting happens before the settlement, is linked to it, previous counts are set `aktiv = FALSE` | `AbrechnungenTag.insertZaehlprotokoll()` / `setZaehlprotokollInactive()` | **Done (2026-10-28)**: `POST /abrechnung/tag` accepts `zaehlprotokoll` and inserts it afterwards via `insert_count_protocol`, which deactivates the previous active count of the settlement; `POST /zaehlprotokoll` still requires an existing settlement |
| 6 | ✅ **`abrechnung_tag_tse` row** with the TSE status values; `last_tse_sig_counter` stores the counter *after* the export | `AbrechnungenTag.insertTagesAbrechnung()`, `WeltladenTSE.updateTSEStatusValues()` | **Done (2026-10-30, status getters 2026-11-10)**: `POST /abrechnung/tag` inserts the row (`tse_id` from `TSE_ID`), stores the current counter and falls back to the TX-number export. The status columns (serial, signature algorithm, time format, `UTF-8` processData encoding, public key, certificate split into `tse_cert_i`/`ii`) are filled from `tse_client.status_values()` (Java `updateTSEStatusValues` parity) and stay `NULL` without a reachable TSE |
| 7 | ✅ **Training mode as a mode**: every cashier table access is rerouted to `training_*` | `WindowContent.tableForMode()` | **Done (2026-10-30)**: `TRAINING_MODE` + `TRAINING_DB_URL` run the whole instance against a sandbox database (schema from `models/tables.py`, users mirrored, short catalog seeded only when empty, `POST /training/reset` as the only wipe); this also sandboxes master-data edits, which the Java `training_*` tables did not. TSE exports / automatic DSFinV-K writes are skipped. **Persistence (2026-11-01)**: the sandbox must be a MariaDB database (in-memory SQLite is rejected), because training receipts are signed on the TSE |

**Minor divergences (fix opportunistically, no phase needed):**
- ✅ Voucher numbering: `gutschein_nr` is assigned by the backend (`business/voucher_logic.next_gutschein_nr`) for sale-created and standalone vouchers; the single `gutschein_counter` row (`migrations/03_gutschein_counter/`) is locked `FOR UPDATE` until commit, so concurrent creators cannot pick the same number. Clients cannot pass a number. `peek_gutschein_nr` reads the next number without consuming it, so the cart row of a `GUTSCHEIN` article already shows "Gutschein Nr. N" (the number the cashier writes on the paper voucher), while the number is only assigned when the sale is booked; a cancelled cart leaves it free (2026-12-21). Each cart row sends its number back as a claim (`VerkaufDetailsCreate.gutschein_nr`); `create_sale` assigns one number per voucher under `VOUCHER_LOCK` and rejects the booking if a claim is no longer free, so two registers cannot write the same number on paper. `gutschein_offset` numbers several vouchers in one cart consecutively, and every voucher of a multi-voucher sale consumes its own number. (Java filters to sale-linked rows, but redemption rows carry that link too, so the practical difference is only manually/legacy numbered vouchers.)
- ✅ `create_verkauf` writes sale, details, VAT, voucher and Kassenstand in one transaction (single commit, locks held until it); a failing write rolls the receipt back.
- ✅ Receipt-level discount ("Rabatt auf Beleg", one RABATT line per VAT rate) is available as `beleg_rabatt_relativ` on `POST /verkauf/` (done). A price-negated return (`Rückgabe`) adds no Pfand line and is not part of the discount base, so the booked total equals the cart preview (2026-12-21).
- ✅ Special articles are detected by their master-data `artikel_nr` (`RABATT1`, `RABATT2`, `ANPASSUNG`, `ANZAHLUNG`, `ANZAHLAUFLOES`, `GUTSCHEINEINLOES`, `GUTSCHEIN`), which matches the Java `WindowContent` IDs 1, 2, 3, 4, 5, 6, 7 in production.
- ✅ Kassenstand reset suggestion: `POST /kassenstand/zuruecksetzen/vorschau` (`business/cash_register.kassenstand_reset_suggestion`) mirrors `KassenstandZuruecksetzenDialog.showHeader` with the targets from `SOLL_MUENZ_KASSENSTAND`/`SOLL_SCHEIN_KASSENSTAND`. It derives both buckets as signed changes plus a signed notes↔coins `tausch` instead of Java's two sign branches, so under-filled drawers are covered; the client guide is `docs/KASSENSTAND_UND_ABRECHNUNG.md`.
- ✅ Receipt printing (2026-11-27): `GET /verkauf/{beleg_nr}/escpos` returns ESC/POS bytes (`business/receipt.py`) with the Java `Quittung.printQuittungWithEscPos` layout (CP858, 31-char Font-B rows, VAT table, payment, storno and TSE block). The client asks whether a paper receipt is wanted and only then forwards the bytes to `../wlkclient/print-agent/`, which prints via CUPS raw passthrough (`lp -o raw`) or direct device write (switchable), so the receipt printer stays on the client PC.
- ✅ Shop data (2026-12-07): `GET /shop/` returns name/address/phone/url from the same environment source as the receipt header (`RECEIPT_NAME`, `DSFINVK_*`, `RECEIPT_PHONE`, `RECEIPT_URL`; `business/receipt.shop_lines`). The client uses the name for the greeting on the customer display, so the shop name is not duplicated in the client config.
- ✅ Paperless receipt, step 1 (2026-11-28): `business/receipt.py` builds one `ReceiptDocument` and renders it as ESC/POS or as an 80 mm PDF (first one for the printer, second one for digital receipts; the PDF adds the DSFinV-K TSE QR code). Each sale/storno also writes a random token to `verkauf_pdf` (`migrations/06_verkauf_pdf/`), and `GET /quittung/{token}.pdf` serves the PDF without login (`no-store`, `noindex`, `no-referrer`).
- ✅ Paperless receipt, step 2 (2026-11-29): `business/receipt_upload.py` runs an **FTPS** upload worker in the API lifespan (off in training/tests), using stdlib `ftplib.FTP_TLS` with explicit TLS (`AUTH TLS`, `PROT P`) and normal CA certificate validation; no SSH host keys or fingerprints. PDFs are rendered from the shared `ReceiptDocument`, uploaded atomically via `.pdf.tmp` + rename, and the row gets `uploaded_at`/`public_url`; each sale/storno wakes the worker immediately, `RECEIPT_PDF_UPLOAD_INTERVAL` only controls retries, and a daily pass deletes public PDFs older than `RECEIPT_PDF_RETENTION_DAYS` (via `MLSD`, skipped when unavailable). Config is `RECEIPT_PDF_FTPS_*` + `RECEIPT_PDF_PUBLIC_BASE_URL`; `RECEIPT_PDF_UPLOAD_FROM` excludes old/test receipts, and partial config aborts startup. The real FTPS host is still to be verified.
- ✅ Paperless receipt, step 3 (2026-11-29): `GET /aktuelle-quittung` serves an unauthenticated HTML page for the phone at the counter (h1 "Quittung hier herunterladen", receipt number, total and sale date/time above the QR `<img>` with `width:90%; max-width:300px`), polling `/aktuelle-quittung/status` every 3 s; `/aktuelle-quittung/qr.svg?token=…` draws the QR with `segno`. It always shows the displayed sale and only publishes a QR after `uploaded_at`/`public_url` are set (`pending`/`failed` otherwise), with `no-store`/`noindex`. The receipt is visible only for `RECEIPT_QR_VISIBLE_SECONDS` (default 120) after the sale or "Online-Quittung"; then the page is black, status returns `hidden`, QR is 404 and print is 409. nginx restricts `^~ /aktuelle-quittung` to RFC1918/LAN ranges. Tests in `tests/api/test_aktuelle_quittung.py`.
- ✅ Paperless receipt, step 4 (2026-11-29): `POST /aktuelle-quittung/print` queues the displayed receipt; the POS client polls `/print-requests/next`, prints via its local agent and acknowledges done/failed. The failure state says "Online-Beleg derzeit nicht verfügbar" and offers "Stattdessen Beleg drucken". `POST /verkauf/{nr}/online-quittung` displays any receipt and regenerates a missing/expired token (`displayed_at`, migration `migrations/07_verkauf_pdf_display/`); the Verkäufe tables have reprint/online buttons, and FTPS cleanup deletes the matching `verkauf_pdf` row. The page offers a Screen Wake Lock button; `docs/AKTUELLE_QUITTUNG.md` covers LAN restriction, kiosk/charger/screen timeout, print fallback and retention. Tests in `tests/api/test_online_quittung.py` and the client suite.
- ✅ Paperless receipt, legal constraints (BMF FAQ `FAQ-steuergerechtigkeit-belegpflicht.html`, questions 5/6): the electronic receipt is always created and offered; paper is only an additional medium. The QR display shows the last displayed sale even if paper was printed, only after the transaction is finished and the PDF is actually downloadable; on upload failure the print button queues a paper receipt through the POS. "Nein" at the client's paper prompt means "digital am QR-Display", not "kein Beleg".
- ✅ Beleg naming (2026-11-29): a sale at the counter is a "Beleg", never a "Rechnung" - real invoices (paper, XRechnung/ZUGFeRD) will be a separate feature. The DB column `verkauf.rechnungs_nr` became `beleg_nr` (`migrations/08_beleg_nr/`, also `rechnungs_nr_von/bis`, `anzahlung.anzahlung_in_rech_nr`/`aufloesung_in_rech_nr`, the indexes and the RABATT2 article name); models, schemas, routers, receipt labels ("Belegnummer:") and the client (`beleg_nr`, `beleg_rabatt_relativ`, "Beleg-Nr. von/bis") follow.
- Price-tag export (`PreisschilderExport`, ODT templates) is client-side output. The ODT text exports are postponed until their Java templates use placeholder markers instead of jOpenDocument fields; `utils/odt.render_odt_template` implements the replacement. The ODS spreadsheet exports are implemented (see Phase 7).

All functional audit gaps and the edge-case validation pass are done; the only remaining functional item is the untested TSE adapter (5.1). Tracking: `concepts/TODO.md` → "Business-logic gaps".

---

## Phase 1: Complete Existing CRUD Operations (High Priority)

### 1.1 MwSt (VAT/Tax) - Add Admin-Only Operations
**Current**: Read-only endpoints in `python/routers/mwst.py`  
**Target**: Read-only for regular users + Admin-only CRUD with authorization

**Rationale**: VAT rates change very rarely and should not be modifiable by regular users. Only authorized administrators should be able to create, update, or delete VAT rates.

**Files to modify:**
- `python/routers/mwst.py` - Add POST, PUT/PATCH, DELETE endpoints with admin authorization
- Add validation for mwst_satz (must be between 0 and 1)
- Add business logic for VAT rate constraints
- **Add authentication/authorization layer** (see Phase 7.4 below)

**Java reference**: VAT-related logic in `../git/src/org/weltladen_bonn/pos/kasse/RechnungsGrundlage.java`

### 1.2 Pfand (Deposit) - Add Admin-Only Operations  
**Current**: Read-only endpoints in `python/routers/pfand.py`  
**Target**: Read-only for regular users + Admin-only CRUD with authorization

**Rationale**: Deposit rates/items change very rarely and should not be modifiable by regular users. Only authorized administrators should be able to create, update, or delete deposit items.

**Files to modify:**
- `python/routers/pfand.py` - Add POST, PUT/PATCH, DELETE endpoints with admin authorization
- Add validation for artikel_id (must reference existing article)
- Add business logic for deposit value calculation
- **Add authentication/authorization layer** (see Phase 7.4 below)

**Java reference**: Deposit logic in various files in `../git/src/org/weltladen_bonn/pos/`

### 1.3 Verkauf (Sale) - No Update Functionality (By Design)
**Current**: Create, Read, Storno in `python/routers/verkauf.py`  
**Target**: Keep as-is. **No update endpoint for the `verkauf` table will ever be added.**

**Rationale**: Bookkeeping integrity requires that entries in the `verkauf` table are immutable once created. Corrections are made by performing a Storno (reversing entry via `POST /verkauf/{beleg_nr}/storno`, which creates a new sale referencing the original via `storno_von`) and, if needed, by creating a new corrected sale afterwards. This CR + Storno pattern is complete; a full CRUD would make no sense here and would endanger the consistency of the books.

**Files to modify:** None. (The Storno logic itself is enhanced in Phase 6.3 without changing the endpoint surface.)

### 1.4 Related Tables: No Dedicated Endpoints
**Decision**: There will be **no separate endpoints** for `verkauf_mwst` and `verkauf_details`. Entries in these tables must always exist together with an entry in `verkauf`, so they are modified exclusively as "side-effects" of the `python/routers/verkauf.py` endpoints (sale creation, storno). No changes needed - keep things as they are.

---

## Phase 2: Add Missing Core Business Tables (High Priority)

### 2.1 Kassenstand (Cash Register Balance)
**Priority**: 🔴 HIGH - Essential for POS operations

**Database table**: `kassenstand` (lines 125-135 in `../git/mysql/generateDB.sql`)

**Model fields:**
- kassenstand_id (PK)
- buchungsdatum (DATETIME, not null)
- neuer_kassenstand (DECIMAL(13,2), not null)
- manuell (BOOLEAN, default FALSE)
- entnahme (BOOLEAN, default FALSE)
- beleg_nr (FK to verkauf, nullable)
- kommentar (VARCHAR(70))

**Required endpoints (CR only - no update, no delete; the SQL user has only INSERT grant on `kassenstand`):**
- GET /kassenstand - List cash register balances with filtering, we need a filter "belege=true|false" that shows belege (default false, belege not shown, which means there is a "WHERE manuell = TRUE" filter on the query)
- GET /kassenstand/{id} - Get single entry
- POST /kassenstand - Create new cash register entry
- GET /kassenstand/aktuell - Get current cash register balance
- List entries include `user_id` and the resolved `username` (used by the client's Kassenstand page)

**Business logic from Java:**
- Cash register balance tracking in `../git/src/org/weltladen_bonn/pos/kasse/Kasse.java`
- Balance validation and change calculation in `../git/src/org/weltladen_bonn/pos/kasse/Kassieren.java`
- Integration with sales and storno operations
- Kassenstand setting and view in `../git/src/org/weltladen_bonn/pos/kasse/Kassenstand.java`
- Kassenstand table must be updated as part of the AbrechnungTag process (see below)

**Files to create:**
- `python/models/tables.py` - Add Kassenstand models
- `python/routers/kassenstand.py` - Create + Read endpoints (CR, no U and no D)
- `tests/test_kassenstand.py` - Tests for kassenstand functionality

### 2.2 Gutschein (Voucher/Gift Certificate)
**Priority**: 🟡 MEDIUM - Important for customer loyalty

**Database table**: `gutschein` (lines 156-166 in `../git/mysql/generateDB.sql`)

**Model fields:**
- gutschein_id (PK)
- gutschein_nr (UNIQUE, not null)
- datum (DATETIME, not null)
- gutschein_in_vd_id (FK to verkauf_details, nullable)
- einloesung_in_vd_id (FK to verkauf_details, nullable)
- restbetrag (DECIMAL(13,2), not null)

**Required endpoints (CR only - no update, no delete; the SQL user has only INSERT grant on `gutschein`):**
- GET /gutschein - List vouchers with filtering
- GET /gutschein/{id} - Get single voucher
- POST /gutschein - Create new voucher
- POST /gutschein/{id}/einloesen - Redeem voucher (link to sale detail; technically an INSERT in SQL, not a delete)
- GET /gutschein/ausstehend - List outstanding vouchers
- GET /gutschein/eingeloest - List redeemed vouchers

**Business logic from Java:**
- `../git/src/org/weltladen_bonn/pos/kasse/GutscheinEinloesenDialog.java` - Voucher redemption logic
- Voucher creation in `../git/src/org/weltladen_bonn/pos/kasse/Kassieren.java` (articles 6 and 7 are voucher-related)
- Balance tracking and validation

**Files to create:**
- `python/models/tables.py` - Add Gutschein models
- `python/routers/gutschein.py` - Create + Read endpoints + redemption logic (no update, no delete)

**Status: ✅ Done (2026-10-26).** Redemption logic lives in
`python/business/voucher_logic.py` and mirrors the Java POS:
- the balance is `MIN(restbetrag)` over all rows of the voucher number (the table is
  append-only), the start value is `MAX(restbetrag)`; the row passed to the endpoint
  is only used to identify the voucher, never as the balance
- the redeemed amount comes from the linked sale position (`abs(ges_preis)`),
  an explicit `betrag`, or the requested new `restbetrag`; it must be positive, must
  not exceed the balance, and a sale position can redeem only once
- `gutschein_in_vd_id` is copied from the creation row, the redemption row is
  appended with the new balance and attributed to the authenticated user
- redemption is serialized (process lock + `SELECT ... FOR UPDATE`) so parallel
  redemptions cannot overspend a voucher
- Covered by `python/tests/test_gutschein.py` (partial redemption, balance across
  rows, sale-position linking, over-redemption, double redemption, mismatch checks);
  `business/voucher_logic.py` is at 100 % coverage

### 2.3 Anzahlung (Deposit/Installment Payment)
**Priority**: 🟡 MEDIUM - Important for installment sales

**Database tables**: 
- `anzahlung` (lines 137-145 in `../git/mysql/generateDB.sql`)
- `anzahlung_details` (lines 146-154 in `../git/mysql/generateDB.sql`)

**Model fields (Anzahlung):**
- anzahlung_id (PK)
- datum (DATETIME, not null)
- anzahlung_in_beleg_nr (FK to verkauf, not null)
- aufloesung_in_beleg_nr (FK to verkauf, nullable)

**Model fields (AnzahlungDetails):**
- ad_id (PK)
- beleg_nr (FK to verkauf, not null)
- vd_id (FK to verkauf_details, not null)
- ges_preis (DECIMAL(13,2), not null)

**Required endpoints (CR only - no update, no delete; the SQL user has only INSERT grants on `anzahlung*`):**
- GET /anzahlung - List installments
- GET /anzahlung/{id} - Get single installment
- POST /anzahlung - Create new installment
- POST /anzahlung/{id}/aufloesen - Resolve installment (technically an INSERT in SQL, not a delete)
- GET /anzahlung/offen - List open installments
- GET /anzahlung/aufgeloest - List resolved installments

**Business logic from Java:**
- `../git/src/org/weltladen_bonn/pos/kasse/AnzahlungAufloesDialog.java` - Installment resolution
- `../git/src/org/weltladen_bonn/pos/kasse/AnzahlungNeuDialog.java` - Installment creation
- Integration with sales workflow in `../git/src/org/weltladen_bonn/pos/kasse/Kassieren.java`

**Files to create:**
- `python/models/tables.py` - Add Anzahlung and AnzahlungDetails models
- `python/routers/anzahlung.py` - Create + Read endpoints + resolution logic (no update, no delete)

**Status: ✅ Done.** CR/R + open/resolved lists are in `python/routers/anzahlung.py`; the sale integration (VAT split, zeroing, `anzahlung_details`, resolution positions) is in `python/business/sale_workflow.py` (`apply_anzahlung`/`write_anzahlung`) and covered by `python/tests/test_sale_workflow.py`.

---

## Phase 3: Add Accounting/Settlement Tables (Medium Priority)

### 3.1 Abrechnung Tag (Daily Settlement)
**Priority**: 🔴 HIGH - Essential for accounting

**Database tables**:
- `abrechnung_tag` (lines 180-193 in `../git/mysql/generateDB.sql`)
- `abrechnung_tag_mwst` (lines 194-201 in `../git/mysql/generateDB.sql`)
- `abrechnung_tag_tse` (lines 202-214 in `../git/mysql/generateDB.sql`)

**Required endpoints (CR only - no update, no delete; the SQL user has only INSERT grants on `abrechnung_tag*`):**
- GET /abrechnung/tag - List daily settlements
- GET /abrechnung/tag/{id} - Get single daily settlement
- POST /abrechnung/tag - Create daily settlement. This single endpoint performs the complete Tagesabschluss (aggregating the day's sales, VAT aggregation, linking the current Kassenstand entry, running the automatic incremental TSE export, linking counting protocols) - there is no separate "finalize" step. The counted cash is recorded beforehand as a manual `POST /kassenstand` entry; `GET /abrechnung/tag/vorschau` returns the same figures read-only for the cashier. The stored `z_kasse_id` comes from the payload or `DSFINVK_Z_KASSE_ID` (2026-12-04), so the settlement and its DSFinV-K export carry the same cash register ID. After a successful daily settlement the client fetches `POST /kassenstand/zuruecksetzen/vorschau` with the counted denominations, shows the withdrawal/exchange hints in a modal and books the prefilled target balance (150.00 by default) via `POST /kassenstand/` with comment `Tagesabschluss` (2026-12-04).
- GET /abrechnung/tag/offen - Check for incomplete daily settlements

The list endpoints of all three settlement levels (`/abrechnung/tag`, `/monat`, `/jahr`) return each row together with its `_mwst` rows (`mwst` key) and accept `von`/`bis` (ISO date) filters, so the Abrechnungen page builds one column per settlement from a single request (`business.settlement.settlement_uebersicht`). Daily settlements additionally carry their count protocols (`zaehlprotokolle`: newest first, with detail rows, counted sum, Soll-Kassenstand and the Java `Bar-Tageseinnahmen` comparison) and the booking user's `username` for the Abrechnungen table (2026-12-04).

**Business logic from Java:**
- `../git/src/org/weltladen_bonn/pos/kasse/AbrechnungenTag.java` - Daily settlement logic (incl. `exportTSELog()` for the automatic TSE export)
- `../git/src/org/weltladen_bonn/pos/kasse/Abrechnungen.java` - Base settlement functionality
- VAT aggregation and reporting
- TSE integration (see Phase 5.1: the Tagesabschluss triggers a partial TSE export by signature counter, with fallback by TX number)

**Files to create:**
- `python/models/tables.py` - Add AbrechnungTag, AbrechnungTagMwst, AbrechnungTagTse models
- `python/routers/abrechnung_tag.py` - Create + Read endpoints

### 3.2 Abrechnung Monat (Monthly Settlement)
**Priority**: 🟡 MEDIUM - For monthly accounting

**Database tables**:
- `abrechnung_monat` (lines 242-250 in `../git/mysql/generateDB.sql`)
- `abrechnung_monat_mwst` (lines 251-258 in `../git/mysql/generateDB.sql`)

**Required endpoints (at most CRD - no updates, since the SQL user has no UPDATE grant; see note on the DELETE grant below):**
- GET /abrechnung/monat - List monthly settlements
- GET /abrechnung/monat/{id} - Get single monthly settlement
- POST /abrechnung/monat - Create monthly settlement (from daily settlements). If a settlement for the month already exists, it is deleted first and recreated (mirrors the Java behavior, see note below).
- GET /abrechnung/monat/offen - Check for incomplete monthly settlements: returns the months that have already passed but do not yet have an AbrechnungMonat

**Note - not user-initiated**: In the Java POS, AbrechnungMonat is not created from user initiative but automatically (`AbrechnungenMonat.insertNewMonths`): every month before the current one that has daily settlements and no monthly settlement is created when the settlement tabs are opened. The API does the same in `settle_finished_periods` at the end of `POST /abrechnung/tag` (2026-12-26): with every daily settlement - in practice with the first one of a new month - all finished, still unsettled months get their monthly settlement, and all past years with monthly settlements their yearly one (best-effort, logged on failure). No cron job or systemd timer is needed. `POST /abrechnung/monat` stays for the current month and corrections, and `GET /abrechnung/monat/offen` lists what is still due.

**Note - DELETE grant**: The SQL user has DELETE grant on `kasse.abrechnung_monat` (and `abrechnung_monat_mwst`). Checked in the Java code: `AbrechnungenTag.deleteAbrechnungIfNeedBe()` (lines 1004-1006, 1322 in `AbrechnungenTag.java`) deletes an existing monthly/yearly settlement for a period before recreating it (i.e. redoing a settlement, e.g. after a correction). This is why the DELETE grant exists. The API therefore only needs DELETE as an internal step of re-running `POST /abrechnung/monat` (delete existing + recreate, in one transaction), not as a standalone endpoint.

**Files to create:**
- `python/models/tables.py` - Add AbrechnungMonat, AbrechnungMonatMwst models
- `python/routers/abrechnung_monat.py` - Create + Read endpoints (+ internal delete-and-recreate)

### 3.3 Abrechnung Jahr (Yearly Settlement)
**Priority**: 🟡 LOW - For yearly accounting

**Database tables**:
- `abrechnung_jahr` (lines 269-277 in `../git/mysql/generateDB.sql`)
- `abrechnung_jahr_mwst` (lines 278-285 in `../git/mysql/generateDB.sql`)

**Required endpoints (at most CRD - no updates, since the SQL user has no UPDATE grant; see note on the DELETE grant below):**
- GET /abrechnung/jahr - List yearly settlements
- GET /abrechnung/jahr/{id} - Get single yearly settlement
- POST /abrechnung/jahr - Create yearly settlement (from monthly settlements). If a settlement for the year already exists, it is deleted first and recreated (mirrors the Java behavior).
- GET /abrechnung/jahr/offen - Check for incomplete yearly settlements: returns the past years that do not yet have an AbrechnungJahr

**Note - not user-initiated**: Like the monthly settlement, this is not created from user initiative in the Java POS; it happens automatically. The endpoint is meant to be called by a cron job or by the POS GUI in the background at startup (which can use `GET /abrechnung/jahr/offen` to determine whether anything is due).

**Note - DELETE grant**: Same as for the monthly settlement: the SQL user has DELETE grant on `kasse.abrechnung_jahr` (and `abrechnung_jahr_mwst`), used by `AbrechnungenTag.deleteAbrechnungIfNeedBe()` to delete an existing yearly settlement before recreating it. DELETE is only needed as an internal step of re-running `POST /abrechnung/jahr`, not as a standalone endpoint.

**Files to create:**
- `python/models/tables.py` - Add AbrechnungJahr, AbrechnungJahrMwst models
- `python/routers/abrechnung_jahr.py` - Create + Read endpoints (+ internal delete-and-recreate)

---

## Phase 4: Add Supporting Tables (Medium-Low Priority)

### 4.1 Zaehlprotokoll (Counting Protocol)
**Priority**: 🟡 MEDIUM - For cash counting and reconciliation

**Database tables**:
- `zaehlprotokoll` (lines 215-223 in `../git/mysql/generateDB.sql`)
- `zaehlprotokoll_details` (lines 224-231 in `../git/mysql/generateDB.sql`)

**Required endpoints (CRU - no delete, since the SQL user has no DELETE grant):**
- GET /zaehlprotokoll - List counting protocols
- GET /zaehlprotokoll/{id} - Get single protocol
- POST /zaehlprotokoll - Create new counting protocol
- PATCH /zaehlprotokoll/{id} - Update an existing counting protocol (the SQL user has UPDATE grant)
- GET /zaehlprotokoll/abrechnung/{abrechnung_tag_id} - Get protocols for settlement

**Business logic from Java:**
- `../git/src/org/weltladen_bonn/pos/kasse/ZaehlprotokollDialog.java` - Counting protocol creation

**Files to create:**
- `python/models/tables.py` - Add Zaehlprotokoll, ZaehlprotokollDetails models
- `python/routers/zaehlprotokoll.py` - Create, Read, Update endpoints (CRU, no D)

**Status: ✅ Done.** The lifecycle is wired into `POST /abrechnung/tag` (`zaehlprotokoll` payload) and `insert_count_protocol` deactivates previous active counts of a settlement; `POST /zaehlprotokoll` remains for an existing settlement.

### 4.2 Bestellung (Order/Purchase Order)
**Priority**: 🟢 LOW - For supplier ordering

**Database tables**:
- `bestellung` (lines 287-294 in `../git/mysql/generateDB.sql`)
- `bestellung_details` (lines 295-304 in `../git/mysql/generateDB.sql`)

**Required endpoints (full CRUD - the SQL user has INSERT, UPDATE, DELETE grants on `bestellung*`):**
- GET /bestellung - List orders
- GET /bestellung/{bestell_nr} - Get single order incl. its positions (`bestellung_details`); the positions carry the joined article fields (`artikel_name`, `artikel_nr`, `lieferant_kurzname`, `vk_preis`, `vpe`, `beliebtheit`) for the client's order view `GET /bestellung/{bestell_nr}`, PATCH and DELETE take an optional `typ` because `(bestell_nr, typ)` is the DB key and legacy data repeats numbers; the list selects columns instead of ORM rows so the identity map cannot merge such rows, orders are listed newest first and `GET /bestellung/anzahl` returns the filtered count for server-side paging (2026-12-02); the list also returns `positionen` (correlated count of `bestellung_details`) for the client table (2026-12-03).
- POST /bestellung - Create new order incl. positions (the Java POS always saves header + positions together, see `Bestellen.abschliessen()`)
- PATCH /bestellung/{bestell_nr} - Update order; a supplied `details` list replaces all positions
- DELETE /bestellung/{bestell_nr} - Delete order incl. its positions

**Note - no separate position endpoints**: `bestellung_details` is only ever written/read together with its order (Java deletes and recreates the whole order on edit), so positions are embedded in the order payload instead of separate `POST/DELETE .../Position` endpoints. See the parity audit in `concepts/TODO.md`.

**Business logic from Java:**
- `../git/src/org/weltladen_bonn/pos/besteller/Bestellen.java` - Order creation
- `../git/src/org/weltladen_bonn/pos/besteller/Bestellung.java` - Order management
- `../git/src/org/weltladen_bonn/pos/besteller/BestellAnzeige.java` - Order display

**Files to create:**
- `python/models/tables.py` - Add Bestellung, BestellungDetails models
- `python/routers/bestellung.py` - CRUD endpoints

---

## Phase 5: Add TSE Integration (Medium Priority for German Compliance)

### 5.1 TSE Transaction Support
**Priority**: 🔴 HIGH - Legal requirement for German cash registers

**Database table**: `tse_transaction` (lines 306-321 in `../git/mysql/generateDB.sql`) - local log of TSE operations (transaction number, signature counter, signature in base64, process data)

**Required endpoints:**
- GET /tse/transaction - List TSE transactions
- GET /tse/transaction/{id} - Get single transaction
- POST /tse/transaction - Create TSE-signed transaction
- GET /tse/status - Get TSE status
- POST /tse/init - Initialize TSE
- POST /tse/init/preflight - Read-only check of what `/tse/init` would write (gap G10)
- POST /tse/unblock - Unblock a blocked Admin/TimeAdmin PIN with its PUK (admin-only, recovery matrix)
- POST /tse/export/full - Full export of all TSE transaction data (mirrors `exportFullTransactionData()` in Java)
- POST /tse/export/partial - Partial export, with a request body selecting the criterion:
  - by TX number range (mirrors `exportPartialTransactionDataByTXNumber(filename, startTXNumber, endTXNumber, maxRecords)`)
  - by date range (mirrors `exportPartialTransactionDataByDate(filename, startDate, endDate, maxRecords)`)
  - by signature counter (mirrors `exportPartialTransactionDataBySigCounter(filename, lastExcludedSignatureCounter, maxRecords)`)
- POST /tse/export/delete - Partial export (up to a given signature counter) followed by deletion of the stored TSE data up to the highest exported signature counter (mirrors the "TSE-Log exportieren und löschen" flow in `TSEStatus.java`, which calls `deletePartialTransactionDataBySigCounter()`); admin-only since 2026-11-13 (gap G12)

The export endpoints return the generated `.tar` file as a file download (in Java the file is written to a local export directory, e.g. `tse_export_<date>_Sig_from_X_to_Y.tar`).

**Automatic export during daily settlement**: The Tagesabschluss (Phase 3.1) automatically performs an incremental partial TSE export by signature counter (since the previous settlement), with a fallback by TX number - see `AbrechnungenTag.exportTSELog()` (lines 1097-1145 in `AbrechnungenTag.java`). Like Java, the export bytes are written next to the CSVs into the settlement year's folder of `DSFINVK_EXPORT_DIR` as `tse_export_<date>_Sig_from_<from>_to_<to>.tar` (TX fallback `tse_export_<date>_Tx_from_<from>_to_<to>.tar`); the signature counter read before the export is stored as `last_tse_sig_counter` for the next settlement (`_export_tse_log` in `business/settlement.py`, 2026-12-18).

**Receipt signing (done 2026-11-01).** Every sale and every storno is wrapped in one TSE transaction, like the Java POS: `Kassieren.java:1814` `tse.startTransaction()` when the first item is added, `:2148` `tse.finishTransaction(belegNr, steuer_*, zahlungen)`. `business/tse_signing.sign_receipt` (called from `sale_workflow.create_sale` and `storno_logic.storno_sale` after the receipt commit) signs with the process type `Kassenbeleg-V1` and the process data `Beleg^<gross per VAT rate>^<amount>:<Bar|Unbar>` (`WeltladenTSE.renderProcessData`, DSFinV-K Anhang I: 19 / 7 / 10.7 / 5.5 / 0 %, payments sorted cash-first); the storno sends the refund as `Bar`, like `insertStornoIntoTSE`. Training mode signs the same way with `training = TRUE` and the `AVTraining^` prefix. The `tse_transaction` row is written best-effort: a missing or failing TSE leaves the receipt untouched and stores the problem in `tse_error` (Java's behavior when the TSE has failed).

**Commissioning (Inbetriebnahme, done 2026-11-02, v3.1 flow 2026-11-12).** `utils/tse_client.py` follows the vendor test program (`assets/SE-API-C/se-api-c-test/se_api_test.c`, `firstBootTest`) step by step, keeping the SE-API names: `se_getPinStatus` (transport state), `se_initializePuk` + `se_unblockUser(PUK, newPIN)` per user (PINs exactly 8, PUKs exactly 10 bytes; PUKs are immutable once set; this replaces the deprecated `se_initializePinValues`, v3.1 `se_api.h:414`), `se_authenticateUser("Admin")`, `se_initialize`, `se_authenticateUser("TimeAdmin")` + `se_updateTime` + `se_logOut("TimeAdmin")`, `se_registerClient(DSFINVK_Z_KASSE_ID)` (the reported cash register id, Java `Z_KASSE_ID`, is the TSE client id; a changed id, e.g. after a server replacement, is mapped automatically before the next signing/export and by `ensure_ready`, idempotent and without a PIN in v3.1) and `se_logOut("Admin")`. **API version:** every call/prototype is checked against the bundled C headers in `assets/SE-API-C/se-api-c/include/` (the shipped library reports `cryptovision SE-API v3.1`, which the newly purchased TSE requires); the Java POS uses the older Java SE-API v2.3 and serves only as a behavioural reference. `POST /tse/init` runs this sequence when given a `TSEInitializeRequest` body and only opens the device plus refreshes the time when called without one. Terminology: `se_initialize` is one step of the commissioning, not the whole procedure - the PINs/PUKs are set before it, the time and the client mapping after it. `se_updateTime` "MUST be done on every power-up" (vendor comment) and a TSE in LCS `noTime` rejects transactions with `ErrorTimeNotSet`, so `_ensure_open` re-authenticates TimeAdmin whenever `se_getTimeSyncInterval` has expired; the PIN comes from `TSE_TIME_ADMIN_PIN` in the server's `.env` (the TSE is shared by several POS clients, so the PIN never leaves the server). `se_close` runs on app shutdown. Fixed on the way: `_ensure_open` no longer requires `se_initialize()` to succeed - that call returns `ErrorSECommunicationFailed` on an already initialized TSE (`se_api.h:445`), so on real hardware every signing call fell back to the `DUMMY_SIGNATURE` stub. `status()` now reports `pin_state`, `life_cycle_state` and `time_error`.

**Commissioning safety (open, analysed 2026-11-12).** The new production TSE can be commissioned exactly once: PUKs are permanent, a wrong PUK can block it permanently, and a "successful but wrong" run (mangled PIN, wrong clock, `.env` mismatch) is the worst outcome. `concepts/TSE_FAILURE_PATHWAYS.md` enumerates every failure pathway (catastrophic / recoverable / initialised-but-wrong / fail-safe) and the recovery matrix. The current implementation already fails safely on most hardware errors (invalid length, missing device, `se_initializePuk`/`se_unblockUser`/`se_initialize` errors leave the TSE uninitialised or resumable), but the analysis found gaps to close before the live run: (1) `POST /tse/init` is admin-only since 2026-11-13 (gap G1, was user-only) and refuses an already commissioned TSE before any authentication (gap G4, 2026-11-13), pointing to `ensure_ready` for a time refresh; (2) the TimeAdmin PIN is taken from the request at init but from `TSE_TIME_ADMIN_PIN` afterwards, so a mismatch burns a PIN retry on every restart and can block the PIN — closed since 2026-11-13 (gap G2): init returns 400 before touching the device unless the body value equals `.env`; (3) the router validates characters, not ASCII bytes, and does not reject whitespace/control characters — closed since 2026-11-13 (gap G5): all four values are checked by UTF-8 byte count and only printable, non-whitespace ASCII is accepted before any device access; (4) there is no lock around SE-API calls, so a double submit can interleave PUK/PIN writes with different values — closed since 2026-11-13 (gap G7): every public `TSEClient` operation runs under a reentrant lock, so commissioning, sales, exports and time syncs are serialized per process (one uvicorn worker is still required); (5) a retry with a different PUK after a partial write calls `se_unblockUser` with an unverified PUK and can block it permanently — closed since 2026-11-13 (gap G6): such a partial state is refused before any write unless the request explicitly passes `confirm_stored_puks=true`, and the response lists the fields already set; (6) **done 2026-11-13:** `_ensure_time` checks `pin_state == 0` and LCS `noTime`/`active` before authenticating TimeAdmin, so a call on a transport-state TSE reports "not ready" instead of burning PIN retries (covered by unit tests); (7) `unblockResult`/`remainingRetries` are discarded — closed since 2026-11-13 (gap G8): unblock failures report the named `se_unblock_result_t` (`unblock_result`) and authentication failures report `remaining_retries` in the response, stopping at the first failure; (8) no read-only preflight endpoint, no server-side record of commissioning progress (without the secrets), and no repair endpoint for `se_unblockUser` — the progress record is closed since 2026-11-13 (gap G9): each step is appended as JSON (no PINs/PUKs) to `TSE_COMMISSIONING_LOG` (default `python/tse_commissioning.jsonl`); the preflight is closed since 2026-11-13 (gap G10): `POST /tse/init/preflight` (admin-only, same value validation as init) opens the device read-only and reports API version, device path, `pin_state`, LCS, client id and length, `TSE_TIME_ADMIN_PIN` presence, server time, already-set fields, PUKs needing `confirm_stored_puks` and the exact expected writes; the repair endpoint is closed since 2026-11-13: `POST /tse/unblock` (admin-only) unblocks a blocked Admin/TimeAdmin PIN with its PUK, keeping TimeAdmin at `TSE_TIME_ADMIN_PIN`; (9) the server clock is not checked — closed since 2026-11-13 (gap G11): `initialize()` refuses before any write unless `timedatectl` reports `NTPSynchronized=yes`, and `POST /tse/init/preflight` reports the clock state via `clock_error`. These are tracked in `TODO.md` ("TSE commissioning safety"). The recommended order is: close the server-side gaps, add the client login + TSE init screen with double-entry and confirmation (done 2026-11-14 in `../wlkclient`: httpOnly-cookie login, TSE status alert, admin-only init page with preflight, masked double-entry, written-down confirmation and greying-out; it removes the human-error pathways but is not the safety layer; a commissioned TSE in LCS `noTime` gets its own WARN with a "set time now" button, and the TimeAdmin PIN is re-read from `.env` on each sync so no API restart is needed after correcting it; the alert distinguishes library, device and life-cycle states and the new `/tse/unblock` page repairs a blocked Admin/TimeAdmin PIN via `POST /tse/unblock` with masked double-entry; `POST /tse/register-client` and the `/tse/status` management page cover client registration, exports (partial with date or counter range) and the full status (mode stub/hardware, device error with path, LCS, per-PIN blocked/retries, TSE certificate and counters). `GET /tse/status` reports the blocked state learned from authentication results, because the TSE has no read-only blocked-PIN query), rehearse against the stub, then check the hardware with the read-only vendor tool `assets/SE-API-C/bin/tse-test <device>` (never `se-api-c-test`, which runs `firstBootTest`) and do the single live attempt with the written-down values.

**Cart lifecycle (done 2026-11-02).** A Vorgang now spans the cashier process instead of being started and finished in one call. `utils/tse_client.py` splits `create_transaction` into `start_transaction` and `finish_transaction` (process type and process data stay empty at start, per DSFinV-K Anhang I, S. 115). `business/tse_signing.py` stores the transaction as an *open* `tse_transaction` row and offers three operations: `start_transaction` (`POST /tse/transaction/start`, called when the first article is added to the cart; it aborts a leftover open transaction first, like `WeltladenTSE.startTransaction:1613`), `abort_transaction` (`POST /tse/transaction/{id}/abbruch`, process data `AVBelegabbruch^0.00_0.00_0.00_0.00_0.00^` and process type `Kassenbeleg-V1`, mirroring `WeltladenTSE.cancelTransaction:1825`, which `Kassieren.stornieren:2200` and the removal of the last item `:2683` trigger) and the finish inside `sign_receipt`, used by `POST /verkauf/` when the request carries `tse_transaction_id`. Start and end times are the TSE `logTime` values; `_end_after` guarantees `TSE_TA_ENDE` does not precede `TSE_TA_START` so the DSFinV-K export stays valid. Aborted transactions are exported in `TSE_Transaktionen` with an empty `BON_ID`, as the DSFinV-K requires. Without `tse_transaction_id` a sale still starts and finishes in one go (scripted bookings; the storno path, like Java `insertStornoIntoTSE`).

**Persistent training database (done 2026-11-01).** Training receipts are signed on the real TSE (`training = TRUE`, `AVTraining^`), so they consume real transaction numbers and signature counters and their `tse_transaction` rows must survive restarts. `TRAINING_DB_URL` therefore has to be a persistent MariaDB database; `config.training_db_url()` rejects in-memory SQLite, and `python/README.md` documents the `weltladen_training` schema and its grants. The rows live in the separate training DB, and `TSE_Transaktionen` additionally filters `training = TRUE`, so no training receipt can reach a DSFinV-K export (Java's `DSFinVKCSV.java:921` only filters by time window).

**Business logic from Java:**
- `../git/src/org/weltladen_bonn/pos/kasse/WeltladenTSE.java` - Complete TSE integration (incl. all export/delete methods)
- `../git/src/org/weltladen_bonn/pos/kasse/TSEStatus.java` - Manual export dialogs ("TSE-Log exportieren", "TSE-Log exportieren und löschen")
- `../git/src/org/weltladen_bonn/pos/kasse/TSEInitDialog.java` - TSE initialization
- `../git/src/org/weltladen_bonn/pos/kasse/TSETarFile.java` - TSE file handling

**TSE library for Python (open question resolved)**: There is **no Python TSE library** for the TSE in use - it is a cryptovision/D-Trust SEAPI TSE (the Java POS uses `com.cryptovision.SEAPI.TSE`), and the vendor only provides Java and C APIs. The easiest way to use it from the Python API is to wrap the **C library via CPython**, isolated in a single adapter module (e.g. `python/utils/tse_client.py`) so the rest of the code only sees a clean Python interface:
- **`ctypes`** (standard library, no build step) as first choice - sufficient if the C API is a flat set of functions with simple parameters and status-code returns, which is typical for this kind of API.
- **`cffi`** if cleaner header/struct handling is wanted (ABI mode works without a C compiler, API mode needs one).
- **Cython** only if the C API is more complex (callbacks, complex structs) or typed bindings are desired - at the cost of a build step.
- Fallback if wrapping the C API proves impractical: run the existing Java SEAPI in a small Java helper (CLI or thin HTTP service) - works, but requires running a JVM on the server.

**Files to create:**
- `python/models/tables.py` - Add TSETransaction model
- `python/routers/tse.py` - TSE transaction + export endpoints
- `python/utils/tse_client.py` - Adapter module wrapping the TSE C API (ctypes/cffi)

---

## Phase 6: Port Core Business Logic from Java POS

### 6.1 VAT Calculation and Aggregation
**Source**: `../git/src/org/weltladen_bonn/pos/kasse/RechnungsGrundlage.java`  
**Target**: Business logic module in Python

**Key methods to port:**
- `calculateVAT(BigDecimal brutto, BigDecimal steuersatz)` - Calculate VAT amount
- `calculateMwStValuesInRechnung()` - Aggregate VAT per tax rate
- `getAllCurrentMwstValuesByID()` - Get current VAT values by ID

**Implementation:**
- Create `python/business/vat_calculator.py`
- Use Python's `Decimal` for precise financial calculations
- Handle rounding according to German tax laws
- Add comprehensive unit tests

**Status: ✅ Done (2026-10-25).** The module is Java-parity checked:
- `calculate_vat` mirrors `WindowContent.calculateVAT` (divide by `1 + rate` to 10 decimal places HALF_UP, multiply by the rate, round to cents HALF_UP like `BaseClass.priceFormatterIntern`); supports negative storno amounts, 0 % rates and string/percent input
- `calculate_mwst_values_in_beleg` aggregates per rate and returns rates sorted ascending like the Java `TreeMap`; items without a rate are booked at 0 %
- `get_all_current_mwst_values_by_id` maps MwSt IDs to `[rate, netto, betrag, brutto]` and matches rates numerically, so DECIMAL(6,5) values such as `0.19000` match `0.19` (the previous string comparison silently dropped those rows)
- Wired into sale creation (`calculate_mwst_summary`) and the Abrechnung Tag response (`mwst_nach_id`); `python/tests/test_vat_calculator.py` covers the module at 100 %

**Rounding (research result 2026-10-25):** German law does not prescribe a rounding
mode for VAT amounts on invoices (§ 14 UStG only requires the rate and the tax amount;
§ 33 UStDV has no rule). EuGH C-484/06 leaves the method to the Member States subject
to neutrality/proportionality, and German practice rounds commercially to cents. The
Java POS chose `RoundingMode.HALF_UP` explicitly, so the Python module keeps HALF_UP.
The per-document method is configurable for receipts via `VAT_ROUNDING_METHOD`
(`horizontal` = per position, Java POS default; `vertical` = per VAT rate, EN 16931
BR-CO-17); the setting is read per request and invalid values abort startup. Sales
created under a method store its result in `verkauf_mwst`. Invoices must always use
the vertical method (`method="vertical"`), independent of the receipt setting.
Details and sources: `docs/VAT_ROUNDING.md`.

### 6.2 Sale Creation with Proper VAT Handling
**Source**: `../git/src/org/weltladen_bonn/pos/kasse/Kassieren.java`, `../git/src/org/weltladen_bonn/pos/kasse/RechnungsGrundlage.java`  
**Target**: Enhance existing sale creation

**Key functionality:**
- Automatic VAT rate determination from articles
- Proper VAT calculation for mixed tax rate sales
- Validation of financial values
- Integration with voucher and discount handling
- Customer display integration logic

**Implementation:**
- Enhance `python/routers/verkauf.py` with VAT calculation
- Add validation for financial calculations
- Add business logic module for sale workflow

**Status: ✅ Done (2026-10-25).**
- VAT rate comes from the article's product group (`artikel.produktgruppe.mwst`); mixed-rate receipts are aggregated via `calculate_mwst_summary` using the configured rounding method (see 6.1)
- Validation runs before anything is written: `stueckzahl != 0`, the article and (if passed) the discount must exist; a discount that exceeds the line price is rejected
- Discounts mirror Java `Kassieren.checkForRabatt`: currently active actions are selected automatically (article-specific or a product group with `NULL` sub/subsub as wildcard, inside the `von..bis` window); an explicit `rabatt_id` overrides the automatic selection and is validated for existence, validity and applicability. All four modes are applied in Java order: absolute → relative → buy-X-get-Y-free → quantity-relative. Auto-applied discounts are stored in `verkauf_details.rabatt_id` when exactly one action applies
- Voucher creation on GUTSCHEIN articles and `user_id` attribution remain in `python/routers/verkauf.py`
- Customer-display integration is not applicable (there is no customer display in the web client; the Java code only pushes strings to a separate device)
- Covered by `python/tests/test_sale_workflow.py`; the dead duplicate sale-creation helper in the business module was removed, the router is the single sale implementation
- **Sale auxiliary lines (2026-10-28):** the sale now appends the Java auxiliary positions: a Pfand line (`Kassieren.checkForPfand`), one RABATT line per discount action (`addRabattRow`), a manual `rabatt_absolut` discount or ANPASSUNG/Aufschlag line (`artikelRabattierenAbsolut`), one receipt-level RABATT line per VAT rate (`beleg_rabatt_relativ`, `belegRabattierenRelativ`) and a negative Gutschein-Einlösung position (`gutschein_einloesung_nr`, `gutscheinEinloesungHinzufuegen`). Artikel lines keep their full price; discount lines have `position = NULL` and carry the `rabatt_id`. Implemented in `build_sale_details` (`python/business/sale_workflow.py`), covered by `python/tests/test_sale_workflow.py`. The client shows the voucher redemption as a `KassierArtikel` row with a delete icon: removing it clears the redemption from the cart before booking, and the voucher balance is only reduced by `POST /verkauf/` (2026-12-21).
- **Anzahlung (2026-10-28):** `anzahlung_betrag` splits the deposit across the basket's VAT rates, appends one ANZAHLUNG position per rate and zeroes the other positions, keeping their original prices in `anzahlung_details` (`Kassieren.anzahlungHinzufuegen` / `maybeInsertIntoAnzahlung`). `anzahlung_aufloesen_nr` re-adds an open deposit's positions and books one negative ANZAHLAUFLOES line per rate plus the `anzahlung` resolution row (`AnzahlungAufloesDialog` / `maybeInsertAufloesungIntoAnzahlung`); double resolution is rejected. Implemented in `apply_anzahlung` / `write_anzahlung`.

### 6.3 Advanced Storno Logic
**Source**: Various Java files in `../git/src/org/weltladen_bonn/pos/kasse/`  
**Target**: Enhance existing storno functionality

**Current implementation**: Basic storno with inverted entries  
**Missing functionality:**
- TSE transaction handling for storno
- Voucher handling in storno
- Installment handling in storno
- Comprehensive validation for storno operations
- Prevent storno of already storniert sales

**Status: ✅ Done (2026-10-26).**
- Inverted entries match Java `HeutigeRechnungen.insertStornoIntoVerkauf` (position, `artikel_id`, `rabatt_id`, `mwst_satz` copied; quantity, price and VAT negated), written in one transaction with rollback; the storno receipt, its voucher/installment reversal and the cash payout are committed together (voucher lock → Kassenstand lock, same order as sale creation)
- The storno receipt mirrors the **original payment mode** (Java: `ec_zahlung = !zahlMod.equals("Bar")`)
- The refund is paid out in cash: Java `insertStornoIntoTSE` always sends the payment type "Bar" ("Weltladen can only pay back in bar, even in case of EC payment"), so a reversing Kassenstand entry is written for cash and EC stornos; `cash_refund=false` only covers the edge case that a card charge was not executed
- **Only receipts that are not yet part of a completed Tagesabschluss can be storniert**: a receipt inside any `abrechnung_tag` range is rejected with `400` and a message naming the settlement, because a finished settlement is immutable
- Vouchers created in the receipt are invalidated (`restbetrag = 0`, creation position kept) and open installments are resolved against the storno receipt, mirroring `maybeInsertStornoIntoGutschein` / `maybeInsertStornoIntoAnzahlung`
- Storno sale and TSE transaction carry the `user_id` of the authenticated user
- Additional validation: original exists and is not itself a storno and has no storno yet
- TSE signing remains best-effort (adapter untested without hardware)
- Covered by `python/tests/test_verkauf_storno.py` and `python/tests/test_storno_logic.py`

### 6.4 Cash Register Operations
**Source**: `../git/src/org/weltladen_bonn/pos/kasse/Kasse.java`, `../git/src/org/weltladen_bonn/pos/kasse/Kassieren.java`  
**Target**: Business logic for cash register operations

**Key functionality:**
- Payment processing (cash, EC card)
- EC payment threshold check (`Kassieren.java` line 44: `private final BigDecimal ecSchwelle = new BigDecimal("10.00");` - warning that the total is below 10.00 when paying by EC card, see `Kassieren.java` line 2512)
- End-of-day procedures
- Integration with kassenstand
- Training mode support

(No cash drawer management: there is no automatic cash drawer opened via the POS software.)

**Status: ✅ Done (2026-10-26).**
- Change calculation and EC threshold warning are part of sale creation (`process_payment`, `ec_payment_threshold_check`; the API surfaces the warning, the Java UI asks for confirmation)
- Kassenstand: cash sales/stornos append entries, manual entries and Entnahmen are validated, and concurrent updates are serialized (process lock + `SELECT ... FOR UPDATE`)
- End-of-day: `end_of_day_procedure` is now a real preview of the open period and is exposed as `GET /abrechnung/tag/vorschau`; `POST /abrechnung/tag` uses the same `aggregate_period`/`open_period_range` helpers, so preview and settlement cannot drift
- Java parity fix: the settlement **links the current Kassenstand entry** (`AbrechnungenTag.insertTagesAbrechnung` uses the highest `kassenstand_id`) instead of inventing a closing entry. The old auto-entry double-counted cash sales and Entnahmen because the ledger already contains them; the counted cash is recorded as a manual Kassenstand entry before closing
- Fixed while extracting the shared aggregation: settlements with an explicit `beleg_nr_von/bis` crashed on an unset variable, and `storno_summe` now reports the cancelled original amounts positively like Java `prepareStmtStornos`
- `storno_retouren_by_rate` aggregates the cancelled original receipts and the returned article values per VAT rate (two grouped queries per settlement column, mirroring Java `prepareStmtStornos`/`prepareStmtRetouren`) and is merged into the `mwst` rows of `GET /abrechnung/tag|monat|jahr` and of the open-period preview; the Abrechnungen table lists them as "Storno (0/7/19 % MwSt)" (positive) and "Retouren (...)" (negative, like the receipt) rows, blue when the value is not zero. Retouren count article lines with negative quantity (Java POS) or a negative total (API "Rückgabe") and skip the internal product groups 1–8 (Intern, Rabatt, Gutschein, Pfand). Below them the table shows "Entnahmen": `cash_withdrawals` now takes the settlement's own Kassenstand entry as an upper bound, so each closed daily settlement reports its period's manual withdrawals. Like Java the value is negative (`neuer_kassenstand` minus the balance before each withdrawal) and red when not zero; the closing "Tagesabschluss" reset counts as `entnahme = FALSE` and is therefore never an Entnahme
- Training mode: `TRAINING_MODE` + `TRAINING_DB_URL` run the instance against a separate persistent sandbox database (`python/business/training.py`; in-memory SQLite is rejected because training receipts are signed on the TSE); TSE exports are skipped

---

## Phase 7: Add Utility and Helper Functionality

### 7.1 Import/Export Functionality
**Priority**: 🟢 LOW - For data migration and backup

**Required endpoints:**
- POST /import/artikel - Import articles from CSV/Excel
- GET /export/artikel - Export articles to CSV/Excel
- POST /import/bestellung - Import orders (incl. positions)
- GET /export/abrechnung - Export accounting data
- GET /export/bestellung - Export orders (VK list, mirrors Java `writeBestellung`)
- GET /export/inventur - Export inventory counts (`typ = IVT`, EK valuation, mirrors Java `writeInventur`)

Product pictures from the supplier shops (2026-12-28): `scripts/download_images.py --lieferant ep|gepa|globo|wp|frida|ftc|lul --user <name>` walks `/artikel/?lieferant_id=&offset=&limit=` (the existing pagination is enough, no API change) and downloads the largest available picture: EP/GEPA via the Magento suggest API (EP: drop `/cache/<hash>/` from the thumbnail URL = original; GEPA: drop the query parameters), Globo via the Shopware 5 search (`og:image` of the detail page, else the listing tile without `_200x200`), wp via Shopify's `search/suggest.json` (`width=2048`), Frida Feeling and FairTradeCenter Breisgau via the JTL search `<index.php?qs=<nr>>` (an exact match redirects to the product page, `og:image`; Frida checks the SKU and switches `/lg/` → `/xl/`, FTC skips the SKU check because the size variants carry their own numbers in our DB, and takes `lg` = 1000x1000 as its largest picture), legal&lecker via the Gambio search (`advanced_search_result.php?keywords=`; the `info_images` filenames start with the article number, `original_images` is the largest variant; the same lookup also covers Libera Terra (`LT`) and CTM's `LT…` numbers), Bingenheimer Saatgut via Magento GraphQL (`/de/graphql`, product lookup by SKU; the shop SKU is the bare variety number while our DB numbers also carry the trade packaging code `N`/`U`/`NSO` without the packing unit count, e.g. `K61N` from `K61 N05`, so the suffix is stripped before the lookup). Files are stored as `<artikel_id>.<ext>` in `IMAGES_DIR`; existing pictures are skipped (`--test` stops after 10 pictures). The old PHP proxies and `shop.weltpartner.de` paths from `../wlobs` are dead; articles no longer listed in a shop stay without a picture.

**ODS/spreadsheet exports (implemented 2026-11-17):** - `GET /export/bestellung/{bestell_nr}/ods?typ=LM|KHW` fills `Bestellvorlage_<typ>.ods` (date, KW, positions)
- `GET /export/inventur/{bestell_nr}/ods` fills `Inventur.ods` (headline, EK/VAT valuation)
- `GET /export/abrechnung/{tag|monat|jahr}/{id}/ods` fills `Tages-/Monats-/Jahresabrechnung.ods` (totals, VAT per rate; daily adds stornos/retouren, Entnahmen, the Zählprotokoll block and the booking user's name in C1). Repeated template rows (`table:number-rows-repeated`) are indexed as displayed (split on demand like LibreOffice/jOpenDocument), so the fixed layout holds: 3 VAT rows + 1 blank per rate, then stornos/retouren/entnahmen, then a 14-denomination count block with the balances below it; money cells without a template format reuse the template's currency style (2026-12-25). Download filename and archived copy use `<title>_<ABRECHNUNGEN_EXPORT_NAME>_<YYYY-MM-DD_hhmmss.0>.ods` (default `WL_Bonn`, Java `Abrechnungen.export()`); a browser download cannot pick the folder, so every download is also written to `ABRECHNUNGEN_EXPORT_DIR` as `<Tages|Monats|Jahres>abrechnungen/[<year>/[<MM Monat>/]]<that name>` (best-effort, skipped in training mode) - not only on the download but automatically: `POST /abrechnung/tag` writes the new daily settlement (`write_settlement_export`), the following `Tagesabschluss` Kassenstand booking rewrites it with the cash takings row (`refresh_last_settlement_export`), and new month/year settlements are written when created. The client starts the ODS download of the new Tagesabrechnung automatically when the reset dialog is closed (Java `export(0)` after the dialog). Daily settlements additionally get the Lexware Buchhaltung plus import file `<same name>.txt` (2026-12-26)
- Lexware import (2026-12-25): `export_lexware` in `python/business/template_export.py` mirrors Java `AbrechnungenTag.writeLexwareCSVFile` - semicolon-separated, quoted text, decimal comma, ISO-8859-1, header row, zero rows omitted: card payments (`SUM(brutto) - SUM(bar_brutto)`), one revenue row per VAT rate (below 14% = reduced, `LEXWARE_BUCHUNGSTEXT_ERLOESE` with `{{MWST}}`, Soll/Haben accounts and tax key per rate) and the cash takings (newest count protocol minus the next manual `Tagesabschluss` balance). Columns, accounts, texts and tax keys come from the `LEXWARE_*` env vars (`config.lexware()`, defaults = Java `config.properties`)
- Client: the "Artikel" page (`/artikel`) searches all text fields (including supplier and comments) and shows a collapsible product-group tree in a scrollable themed box; a collapsed group shows `n_artikel_rekursiv` and lists its subgroups' articles, an expanded one shows `n_artikel` and lists only its own articles. Results (`/artikel/suche?q=…`, `/artikel/produktgruppe/{id}[?rekursiv=true]`) render a server-side sortable/filterable/paginated DataTable of all article fields plus joined names (FK ids hidden, picture column with hover preview, inactive/sortiment toggles), select rows with click/shift-click and edit one or many at `/artikel/bearbeiten/{ids}` with filterable product-group/supplier dropdowns; only changed fields are sent, and batch patches ignore per-article "No changes". The single-article edit page shows the picture at 300 px (gray placeholder when missing) with buttons for the supplier shop lookup, a file upload and the device camera; all three end up as `<artikel_id>.<ext>` in `IMAGES_DIR`. The "Neuer Artikel" button in the footer opens `/artikel/neu` - from the article table and from the product-group tree on `/artikel` - and renders the same form component (`svelte-kit/src/lib/ArtikelFormular.svelte`) with empty fields and posts a full `ArtikelCreate` payload on save; coming from `/artikel/produktgruppe/{id}` it preselects that group, otherwise the group (like supplier, article number and name) must be chosen because it is mandatory. The picture of a new article stays in memory (upload, camera or a `POST /artikel/bild/online` download that returns the bytes instead of storing them) and is uploaded as `<artikel_id>.<ext>` once the created id is known. The table's footer also offers "Ähnlichen Artikel hinzufügen" (`?vorlage=<ids>`, only enabled with a marked article): it opens the same empty form prefilled with the marked articles' values, except `artikel_nr` and `barcode`, which have to stay unique. The back button on result and edit pages restores the search term, expanded groups, table page, table search and filters (2026-12-28/30)
- Cached article counters (2026-12-29): `zaehle_neu` in `python/routers/artikel.py` recounts `produktgruppe.n_artikel` (own group), `n_artikel_rekursiv` (group + subgroups via `toplevel/sub/subsub`) and `lieferant.n_artikel` for the group, its parent groups and the supplier (Java `updateNArtikelInProduktgruppeFor`/`updateNArtikelRekursivRecursivelyInProduktgruppeFor`/`updateNArtikelInLieferantFor`). It runs in `create_artikel` and `delete_artikel_intern` (hence also on the versioning path of `update_artikel`, where it nets out) and after the CSV import. No NULL backfill yet: rows with `n_artikel IS NULL` stay stale until an article in that group changes
- Client: the "Bestellungen ansehen" tab offers a per-order ODS download (`file-text` button); it calls the order endpoint for `LM`/`KHW`/`FHZ` and the inventory endpoint for `IVT` (2026-12-03). The `FHZ` export (`Bestellvorlage_FHZ.ods`) matches each position by supplier and article number, writes only the `Bestellmenge (Stk.)` cell and appends missing articles as a table after the template content; the client lists them in a modal (2026-12-04). Supplier labels are normalized to letters and digits before comparing them with the shop's supplier name and short name (the template writes `Welt\nPartner`, `Fairkauf Handelsk.`, `Sonnenglas`), and the article number, unique in the template, decides when no supplier matches (2026-12-29). A busy box with an indeterminate progress bar shows while the file is generated. `utils/ods.py` clones template nodes with a `deepcopy` memo for odfpy's parent/sibling/document links (a plain deepcopy copied the whole document per cell: ~1 min for 14 articles, now ~0.5 s). The settlement ODS exports (daily/monthly/yearly) use the same busy box and dismissible toast via `lib/download.ts` (2026-12-03); all transient success notices (settlements, sales, cash register, orders, users, password) use the shared floating, dismissible `lib/Toast.svelte` instead of layout-shifting alerts (2026-12-04)
- Performance (2026-12-21): `latest_kassenstand`/`last_settlement` used SQLModel's `.first()` without `LIMIT`, which loaded the whole ledger (52k rows) and made `GET /abrechnung/tag` take ~50 s (and every sale/balance change a few seconds). With `.limit(1)` plus a SQL-only `cash_withdrawals` and `selectinload` in `GET /verkauf/uebersicht`, the Abrechnungen page is ~0.2 s and the sales list ~0.2 s instead of ~2.5 s
- Zählprotokoll editing: the settlement table shows the "Bearbeiten" button in the row right below the active count's comment (Java `addEditButton`), opens the count modal prefilled from that protocol and saves through `POST /zaehlprotokoll/`, which appends a new protocol and deactivates the previous one
- Templates come from `VORLAGEN_DIR` (default `../git/vorlagen`); `business/template_export.py` writes cells with `odfpy`, keeping the LibreOffice styles
- **Postponed:** ODT text exports (price tags, receipt) - their templates still contain jOpenDocument fields and must be reworked to placeholder markers; `utils/odt.render_odt_template` is ready for that
- **FHZ price import (started 2026-12-29):** the FHZ order template is also read back as the price-change list (it carries supplier, article number, quantity/unit/package, VPE, origin and the `je Einheit` recommended price). `business/fhz_import.py` parses it (`fhz_layout` finds the header labels like the export and is shared with it; block headings in the "Bezeichnung" column become a display-only group path, since the file's nesting is hand-typed and ambiguous), `plan_import()` diffs against the database with the same matching rules as the export and returns one entry per row (`unverändert`/`geändert`/`neu`/`konflikt`/`auslisten`/`ignoriert` plus field diffs and hints); `apply_plan()` writes only the approved rows through `routers.artikel.create_artikel`/`update_artikel`, so price changes keep the version history and one broken row does not stop the import (2026-12-30). Endpoints `POST /import/fhz/vorschau` (file in, plan JSON with hash, vanished rows and a status count, no writes, admin only) and `POST /import/fhz/anwenden` (file + preview hash + approvals) are implemented; no server-side session state, so the thin `scripts/fhz_preisimport.py` and the client's `/artikel/preisimport` wizard ("Preisimport" in the sidebar, admin only: upload, preview table with checkboxes, supplier/product-group pickers for new articles) share the same logic. Two tables carry the state: `fhz_vorlage_zeile` (snapshot of the last applied issue, migration `migrations/12_fhz_import/`) and `fhz_produktgruppe` (learned block-path → group mapping). How the two entry points fit together and the step-by-step checklist are documented in `docs/FHZ_PREISIMPORT.md`: both the wizard and the script are separate front ends to the same two endpoints and either one can do a whole round alone; the snapshot and the group mapping are the only shared state. Open: the price-tag export for the changed sortiment articles (ODT export postponed) and resolving template duplicates inside the wizard (the number has to be fixed in the article editor first). Rules: `empf_vk_preis` and `vk_preis` follow the FHZ price (divided by `setgroesse`, special case for the GEPA mini tablets), article names/VAT are never overwritten but reported, template duplicates only block the affected rows, and an FHZ group path learned into a small table proposes the product group for new articles. Articles that drop out of the template get `beliebtheit = -1` automatically (never deleted, `aktiv` stays true so they remain sellable), either immediately because the row is struck through - the FHZ strikes an article in one issue and removes it in the next, so this is 6 months earlier than waiting for the removal - or via the snapshot table that records the parsed rows of the previous issue, because scoping "delisted" by "supplier appears in the template" would hit ~18k handicraft articles of El Puente/GEPA/WeltPartner; the first run therefore only delists struck rows. The parser (`parse_fhz_template`) is implemented with tests in `tests/unit/test_fhz_import.py`: it resolves `style:text-line-through-style` through cell, paragraph and span styles (`_Stricken`), reading only the name/number cells because struck prices mean "Fest-Rabatt"/"nur komplette VPE"; 109 of the 1159 rows of the current template are struck, 98 of them annotated "nicht mehr im Sortiment", the rest "Preis freibleibend", "z.Zt. nicht lieferbar", "Saisonprodukt" or similar. Plan/apply are covered by `tests/unit/test_fhz_plan.py`

**Business logic from Java:**
- `../git/src/org/weltladen_bonn/pos/ArtikelImport.java` - Article import functionality
- `../git/src/org/weltladen_bonn/pos/ArtikelExport.java` - Article export functionality
- `../git/src/org/weltladen_bonn/pos/kasse/CSVExport.java` - CSV export for various data

**Files to create:**
- `python/routers/import_export.py` - Import/export endpoints
- `python/utils/csv_import.py` - CSV import utilities
- `python/utils/csv_export.py` - CSV export utilities

### 7.2 Search and Filter Enhancements
**Priority**: 🟢 LOW - Improve usability

**Enhancements:**
- Advanced filtering for all list endpoints
- Full-text search capabilities
- Pagination improvements
- Sorting options

**Status: ✅ Done (2026-10-27).**
- Every list endpoint supports `offset` + `limit` with `limit <= 100`
- Catalog search: `artikel`, `lieferant`, `produktgruppe` and `mwst` support `search_string` (space-separated terms, each must occur) plus their specific filters; `artikel` also searches shortname/number/origin/barcode/supplier name and shortname/comments, and a numeric term matches the exact `artikel_id`; `GET /artikel/uebersicht` combines the search with `produktgruppen_id` (optionally `rekursiv` incl. all subgroups), `aktiv_only` and `sortiment_only`, sorts by a whitelisted column and returns `{artikel, gesamt}` for the client's server-side DataTable (2026-12-28)
- `rabattaktion`: `search_string`, `artikel_id`, `produktgruppen_id`, `current_only`, typed `von`/`bis`. Fixed the default list dropping open-ended actions (`bis IS NULL`), matching the Java filter `bis != von OR bis IS NULL`
- `bestellung`: `typ` (LM/KHW/IVT/FHZ) in addition to the date range and `search_string` (the order's articles must match all terms in name or number); `kassenstand`: date range on `buchungsdatum`; `anzahlung`: filter by the two sale numbers; `zaehlprotokoll`: `abrechnung_tag_id`; `tse/transaction`: `beleg_nr`; `users`: role/active/username search
- Sorting: `verkauf` already had `desc`; the settlement lists accept `desc=true` for newest-first
- Covered by `python/tests/test_filters.py`

### 7.3 Validation and Error Handling
**Priority**: 🔴 HIGH - Essential for data integrity

**Status**: ✅ Done. Numeric fields that must not be negative are constrained in the models (Pydantic `ge`/`le`/`gt`, so invalid input yields 422); the `ensure_*` helpers in `python/utils/validation.py` cover the rules models cannot express and are used by the Rabattaktion router (cross-field rules, incl. the merged state on PATCH), the CSV import (negative prices, `ek_rabatt` outside 0-1) and voucher redemption. Foreign keys are checked explicitly in the create/update endpoints (Verkauf, Gutschein, Anzahlung, Bestellung, Pfand, Zaehlprotokoll, Rabattaktion). No future-date rule is needed: all transaction timestamps are server-set and a Rabattaktion may legitimately start in the future.

### 7.4 Authentication and Authorization
**Priority**: 🔴 HIGH - Essential for security

**Current state:**
- Authentication is very basic and done entirely with MySQL users: there are only two - `kassenadmin` (full privileges) and `mitarbeiter` (restricted privileges, see `../git/mysql/grants.sql`).
- The Java POS asks for the DB password (`../git/src/org/weltladen_bonn/pos/DBConnection.java`, password dialog).
- There are no per-user accounts, no record of who logged in when, and no way to look up which transaction was done by which person.

**Target: proper user account management**
- **Per-user accounts**: Every user has their own account and password. This requires a new `user` table (does not exist in the current schema): `user_id`, `username` (unique), `password_hash` (bcrypt), `role` (`admin` or `mitarbeiter`), `active`.
- **Roles**: admin vs. regular user (mitarbeiter). Sensitive operations (MwSt/Pfand CRUD, user management) are admin-only.
- **Login auditing**: A new `anmeldung` table (`user_id` FK, `login_time`, `logout_time`) registers who logged in when, so logins can be looked up later.
- **Transaction attribution**: Add a nullable `user_id` FK column to the transaction tables (`verkauf`, and as appropriate `kassenstand`, `anzahlung`, `gutschein`, `zaehlprotokoll`, `abrechnung_tag`, `bestellung`, `tse_transaction` - exact list to be decided) so it can later be looked up which transaction was done by which user. Existing rows stay NULL (they cannot be attributed retroactively). This requires a one-time `ALTER TABLE` migration (SQL script in `../git/mysql/`).
- **Session management**: The login endpoint issues a JWT/session token carrying the user's identity and role; proper token expiration; logout records the logout time.
- **MySQL side**: The API process connects with the service account(s) (e.g. `kassenadmin`); per-user authorization is enforced at the API level, not by switching MySQL users.

**Required Implementation:**
- Add authentication middleware/dependencies for FastAPI
- Add authorization system with user roles (admin vs. regular user)
- Protect sensitive endpoints (MwSt POST/PUT/PATCH/DELETE, Pfand POST/PUT/PATCH/DELETE, user management)
- Add admin-only user management endpoints (create, update, deactivate users, reset passwords)
- Implement JWT or session-based authentication

**Files to create:**
- `python/routers/auth.py` - Authentication endpoints (login, logout, token refresh)
- `python/routers/users.py` - Admin-only user management endpoints
- `python/dependencies.py` - Dependency for authorization checks
- `python/models/tables.py` - Add User and Anmeldung models (new tables) + `user_id` columns on transaction tables
- `python/utils/auth.py` - Authentication utilities (password hashing, token generation)
- SQL migration script (new `user`/`anmeldung` tables + `user_id` columns) in `../git/mysql/`

**Security considerations:**
- Use secure password hashing (bcrypt or similar)
- Implement proper token expiration
- Add rate limiting for authentication endpoints
- Transport security on the LAN: see below

**Transport security: HTTPS on the local network**

The API and Web App (GUI) will only be accessible on the local network. Two viable options:

*Option 1 (recommended): HTTPS with an internal (self-signed) certificate*
- Generate a small internal CA plus a server certificate for the server's LAN hostname. Easiest with `mkcert` (creates a local CA, signs the certificate, and provides the CA cert for client trust), or manually with `openssl`.
- Terminate TLS in a small reverse proxy (Caddy or nginx) in front of the FastAPI app, or configure uvicorn directly with the certificate.
- Install the internal CA certificate on the client devices (POS PCs, possibly mobile devices), which then trust the server.
- Note: public CAs (Let's Encrypt) do not work on a private LAN because the domain cannot be publicly verified - but a self-signed internal CA works perfectly fine within the LAN.

*Option 2: plain HTTP on a trusted, isolated LAN*

Security pitfalls of using unencrypted HTTP within a local network:
- All traffic is in clear text: any device that can sniff the network segment (any device on the same flat network, ARP spoofing / man-in-the-middle, switch port mirroring) can read passwords, session tokens and all sales data.
- An active attacker on the LAN can forge or tamper with API requests (no integrity protection of the channel).
- The risk is significantly higher if customer/guest WiFi shares the network segment with the POS, if the POS runs over WiFi (wireless eavesdropping reaches beyond the shop), or if an infected/compromised device is connected to the network.
- If staying on plain HTTP, mitigations: dedicated VLAN/segment for the POS devices (no access from guest/customer networks), wired POS connections, firewall rules restricting API access to the POS devices, and still keep strong application-level authentication with auditing.

**Recommendation**: Use HTTPS with an internal CA certificate (Option 1) - the setup cost is small (one-time) and it removes the clear-text pitfalls entirely. Plain HTTP (Option 2) is only acceptable if the LAN is a managed, isolated segment without guest access.

**Production topology: same-origin behind nginx (implemented 2026-11-17)**

The API and the SvelteKit client are served from **one origin** behind nginx:

- The client is a standalone **Bun** server (`@sveltejs/adapter-bun`, `bun run build` → `bun ./build`) on `127.0.0.1:3000`; it serves pages, assets and the `/api` proxy route that turns the httpOnly login cookie into the bearer token.
- nginx terminates TLS and proxies everything to it; `/api` must not be routed straight to uvicorn (it would answer 401), only `/aktuelle-quittung` goes to the API directly (LAN-restricted, no login).
- FastAPI/Uvicorn listens on `127.0.0.1:8000` only, so the API is reachable exclusively through nginx/the client.
- Run Uvicorn with `--root-path /api` so the generated OpenAPI schema and `/docs` produce correct URLs behind the prefix.
- nginx terminates TLS with the internal CA certificate (Option 1 above) and redirects/blocks plain HTTP.
- Because frontend and API share an origin, **CORS is not exercised in production**. The `CORS_ORIGINS` allowlist stays for the Vite dev server (`:5173`) and for any deployment where the client is served from a different host; it remains irrelevant for scripts.
- This is a deployment-time arrangement, not an API change. Caddy or Uvicorn with a certificate directly are equivalent alternatives; the nginx variant is the one implemented, in `deployment/`: `nginx-wlkserver.conf` (site), `make_tls_cert.sh` (internal CA + server certificate), `backup_db.sh` + `wlkserver-backup.service`/`.timer` (daily dumps with retention), and the step-by-step guide in `deployment/README.md`. `wlkserver.service` binds `127.0.0.1` with `--root-path /api`. A fresh-install guide for Ubuntu (MariaDB packages, database users, `deployment/create_db.sql`, venv/.env, systemd unit) is in `deployment/README.md`.

**Calling the API from automation scripts (planned use case)**

Scripts (cron jobs for price changes, supplier article imports, settlement creation) are not browsers, so **CORS never applies** to them - a same-origin deployment behind nginx changes nothing on the script side.

- **Authentication**: scripts call `POST /auth/login` and send `Authorization: Bearer <access_token>`. Use a dedicated service account (not a person's account) so the `anmeldung` audit shows what automation did. Admin-only endpoints require an admin JWT; the shared `ADMIN_TOKEN` stopgap has been retired.
- **Token lifetime**: tokens expire, so a scheduled job should log in at the start of every run and re-authenticate on `401`. A long-lived machine token could be added later if per-run logins prove impractical.
- **TLS**: scripts must verify the internal CA (e.g. `REQUESTS_CA_BUNDLE=/path/ca.pem` or `verify=...`), never disable verification. Use the public origin (`https://<host>/api/...`); `http://127.0.0.1:8000` still works on the server itself but bypasses TLS.
- **Idempotency**: `POST` creates new rows, so a blind retry of a sale or settlement creates duplicates. Jobs should check state first (e.g. `GET /abrechnung/monat/offen`, `GET /abrechnung/jahr/offen` list the periods still due) instead of retrying blindly; price updates use `PUT/PATCH` and are safe to repeat.
- **Concurrency with the POS**: Kassenstand updates are read-modify-write and serialized by a process lock plus `SELECT ... FOR UPDATE` (MariaDB). Keep the API at a single worker process while the POS is in use; with multiple workers correctness then relies on the DB row lock.
- **Monthly/yearly settlements** need no scheduled job: `POST /abrechnung/tag` settles finished periods automatically (`settle_finished_periods`, like the Java POS). The `/offen` endpoints list what is still due (current month/year, corrections).

**Java reference**: The existing (basic) authentication in the Java POS is in `../git/src/org/weltladen_bonn/pos/DBConnection.java` (password dialog) - to be replaced by the API-level user accounts described above.

---

## Separation of Concerns (planned)

The `routers/` + `business/` split exists, but the layers still leak. Findings (2026-10-31) and the steps that close them:

| Leak | Where |
|------|-------|
| Business logic inside endpoints | `routers/abrechnung_tag.py` `POST /` (period detection, TSE export, DSFinV-K file write, month/year invalidation, count protocol), `routers/verkauf.py` `POST /` (whole sale assembly) |
| Domain layer speaks HTTP | `HTTPException` in `business/*` (fixed in step 1) |
| Domain layer owns SQL | `sqlmodel.select` / `Session` in `business/*` |
| Transaction control and side effects in routers | several `commit()` per endpoint, file writes, imports inside function bodies |
| No schema/table boundary | `models.py` mixed ORM tables with `Public`/`Create`/`Update` DTOs; routers hand-shaped dicts (**fixed in step 4**) |
| Duplicated query logic | `offset`/`limit`/`order_by` + filter blocks copied in 18 places |
| Config scattered | `os.environ` reads in `session.py`, `vat_calculator.py`, `cash_register.py`, `dsfinvk_export.py` |

Target layering: router (HTTP, auth, serialization) → service/use case (orchestration + one transaction) → domain (pure rules such as `vat_calculator`) → persistence (queries). Deliberately **not** targeted: ports/adapters, a DI container, or one repository class per table — four layers are enough for a shop POS.

- [x] **1. Domain errors instead of HTTP errors**: `python/business/errors.py` (`DomainError` = 400, `NotFoundError` = 404) replaces `fastapi.HTTPException` in `cash_register`, `sale_workflow`, `storno_logic`, `voucher_logic`, `dsfinvk_export`; `main.py` registers one handler that maps them to `{"detail": ...}` with the original status codes, so API behaviour is unchanged. Tests for those modules now expect `DomainError`.
- [x] **2. Thin routers** (2026-10-31): the flows moved out of the endpoints into use cases — `sale_workflow.create_sale` (sale + positions + VAT + voucher + Anzahlung + Kassenstand in one transaction, returns `(verkauf, change, ec_warning)`), `storno_logic.storno_sale` (transaction, TSE signing), `business/settlement.py` `create_daily_settlement` (period, TSE export, TSE status row, month/year invalidation, count protocol, DSFinV-K write, response values) plus `last_settlement`/`invalidate_period_settlements`. `POST /verkauf/`, `POST /verkauf/{nr}/storno` and `POST /abrechnung/tag` now parse → call → serialize; the token decode/deprecated `bearer_scheme` handling in `abrechnung_tag` and `gutschein` is gone (the use case gets `user_id` from `require_user`). `POST /gutschein/{id}/einloesen` already delegated to `voucher_logic.redeem_voucher`.
- [x] **3. One transaction per use case** (2026-10-31): the sale and storno use cases already booked everything in one transaction; the daily settlement now does too — `create_daily_settlement` flushes between its steps (settlement row, VAT rows, TSE status row, month/year invalidation, count protocol) and commits once, rolling back on failure, so no partial settlement can exist (`test_failed_settlement_rolls_back_everything`). `count_protocol.insert_count_protocol` and `settlement.invalidate_period_settlements` no longer commit internally (`commit=False` / caller-owned). `POST /abrechnung/monat|jahr` (delete-and-recreate) also commit once at the end instead of per step. Note: explicit `with session.begin():` blocks are not usable here — the auth dependency has already autobegun the request's session transaction, so the codebase uses the explicit flush/commit/rollback pattern. The storno's TSE row remains a separate best-effort commit after the receipt transaction (the signature needs the committed receipt number).
- [x] **4. Split tables from schemas** (2026-10-31): `python/models.py` is now the package `python/models/` — `tables.py` holds the `table=True` classes and their column bases (plus `BESTELLUNG_TYPEN` and the UTC datetime listeners), `__init__.py` re-exports them, so `from ..models import Artikel` still works. The 58 DTOs moved to `python/schemas/__init__.py` (`Public`/`Create`/`Update`/`Details`/`Einloesen`…), which imports the column bases from `models.tables` — one direction only, no cycle. All routers/business modules/tests import DTOs from `..schemas`. Response assembly is centralised in `python/schemas/serializers.py`: `verkauf_public(row, include_details, include_mwst)` replaces the three copies of the `model_dump()`/`update={artikel_name…}` block in `routers/verkauf.py`.
- [x] **5. Shared list helper** (2026-10-31): `python/utils/pagination.py` `paginate(session, selection, offset, limit, *order_by)` replaces the duplicated `offset`/`limit`/`order_by` tails in all 18 list endpoints (single- and multi-column sorting; the master-data lists pass no order).
- [x] **6. Settings module** (2026-10-31): `python/config.py` is the only module that reads environment variables (`env()` for the keyed groups plus named accessors: `training_mode`, `database_url`, `training_db_url`, `auth_secret`, `auth_token_ttl`, `cors_origins`, `tse_id`, `tse_lib_path`, `tse_device_path`, `tse_client_id`, `dsfinvk_export_dir`). It also owns the single `load_dotenv()` call (previously both `session.py` and `dependencies.py`). `session.py`, `main.py`, `utils/auth.py`, `utils/tse_client.py` and the business modules now import it; values stay read-on-access, so tests/scripts can still change them at runtime.
- [x] **7. Repository layer only where it pays** (2026-10-31): `python/repositories/__init__.py` holds just the queries that more than one service needs — `latest_kassenstand(for_update=…)` (balance read / `/kassenstand/aktuell` / settlement link), `open_receipt_range(after_nr)` (first+last receipt in one query instead of two), `sales_between(von, bis)` (settlement aggregation and DSFinV-K `Umsatz`), `voucher_rows(nr, for_update=…)` (redemption lock and the sale flow's creation row) and `storno_of(nr)` (storno duplicate check and installment reversal). Everything else stays a plain `session.get`/`select` in its service — no per-table repository classes.
- [x] **8. Test re-alignment** (2026-11-01): the suite is split by intent — `python/tests/unit/` (domain/service tests that call business functions or router functions directly, no `TestClient`, no app import; 151 tests) and `python/tests/api/` (contract tests through `TestClient`: status codes, payload shapes, auth, filters, CORS; 124 tests). Mixed modules were split along that line (`mwst`, `pfand`, `kassenstand`, `auth`, `dsfinvk`, `training`, `verkauf_storno`), the app-lifespan training-sandbox tests live in `tests/api/test_training_sandbox.py`, and both directories are packages (`__init__.py`) so identical module basenames do not collide. Count and coverage are unchanged (275 passed).

Steps 1-3 are what "proper separation of concerns" means for the success criteria; 4-5 (and the optional 6-8) are hygiene.

---

## Implementation Priority Matrix

| Priority | Category | Items | Estimated Effort | Status |
|----------|----------|-------|------------------|--------|
| 🔴 HIGH | Core CRUD | MwSt, Pfand admin CRUD with auth (Verkauf stays update-free by design) | 2-3 days | ✅ Done |
| 🔴 HIGH | Core Tables | Kassenstand (CR), Gutschein (CR), Anzahlung (CR) | 3-4 days | ✅ Done |
| 🔴 HIGH | Validation | Comprehensive input validation | 1-2 days | ✅ Done |
| 🔴 HIGH | Security | User accounts, authentication and authorization | 2-3 days | ✅ Done |
| 🟡 MEDIUM | Accounting | Abrechnung Tag (CR), Monat (CRD), Jahr (CRD) | 3-5 days | ✅ Done |
| 🟡 MEDIUM | Business Logic | VAT calculation, sale creation, sale auxiliary lines, Anzahlung split | 2-3 days | ✅ VAT + per-line discounts + auxiliary lines + Anzahlung split done |
| 🟡 MEDIUM | Accounting follow-ups | Month/year invalidation on daily settlement, zaehlprotokoll lifecycle, DSFinV-K export | 2-4 days | ✅ Done (audit #1, #4, #5) |
| 🟡 MEDIUM | TSE | TSE transaction support + export endpoints | 2-3 days | ⏳ Adapter untested without hardware |
| 🟡 MEDIUM | Supporting | Zaehlprotokoll (CRU), Bestellung (CRUD incl. positions) | 2-3 days | ✅ Done |
| 🟢 LOW | Utilities | Import/Export, Search | 1-2 days | ✅ Done (CSV, ODS templates and filters done; ODT text exports postponed) |

---

## Recommended Implementation Order

### Week 1: Foundation Completion
1. **Complete existing endpoints** (Phase 1)
   - Add admin-only operations for MwSt and Pfand with authorization
   - (Verkauf: no update functionality - keep Create/Read/Storno as-is)
2. **Add core validation** across all existing endpoints
3. **Implement authentication/authorization** (Phase 7.4)
   - Add user accounts (new `user` table) with per-user passwords
   - Add login auditing and transaction attribution
   - Add authentication middleware
   - Add authorization system with user roles
   - Protect sensitive endpoints

### Week 2: Core Business Tables
1. **Kassenstand** - Cash register balance management (CR)
2. **Gutschein** - Voucher management (CR)
3. **Anzahlung** - Installment payment management (CR)

### Week 3: Accounting System
1. **Abrechnung Tag** - Daily settlement (CR, incl. automatic TSE export)
2. **Abrechnung Monat** - Monthly settlement (CRD, + `/offen` endpoint)
3. **Abrechnung Jahr** - Yearly settlement (CRD, + `/offen` endpoint)

### Week 4: Supporting Features
1. **Zaehlprotokoll** - Counting protocols (CRU)
2. **Bestellung** - Order management (CRUD)
3. **TSE Integration** - Technical Security Equipment (incl. export endpoints)

### Week 5: Business Logic Porting
1. **VAT Calculator** - Core financial calculations
2. **Sale Workflow** - Enhanced sale creation with business logic
3. **Storno Enhancements** - Advanced refund functionality

### Week 6: Utilities and Finalization
1. **Import/Export** - Data migration tools
2. **Search Enhancements** - Improved search functionality
3. **Comprehensive Testing** - Full test coverage
4. **Documentation** - Complete API documentation

---

## Testing Strategy

### Unit Tests
- Each endpoint should have unit tests
- Test edge cases and error conditions
- Test business logic calculations
- Test data validation

### Integration Tests
- Test complete workflows (e.g., sale creation with VAT calculation)
- Test cross-entity relationships
- Test database constraints
- Implemented in `python/tests/test_integration.py` (sale → kassenstand → Abrechnung Tag/Monat/Jahr, storno with voucher/installment, parallel sales)
- MariaDB run (2026-12-30): after `kasse_test` was rebuilt from the current `deployment/create_db.sql` (it was missing `artikel.kommentare`, `user.fontscale`/`sidebar_collapsed` and the FHZ tables, so the suite died with "Unknown column ..."), the full suite runs green there as well. It found one real issue: `settlement_uebersicht` sorted only by `zeitpunkt`, and MariaDB stores `TIMESTAMP` with second precision, so two settlements in the same second had no stable order (`test_filters.py::test_settlement_lists_can_be_sorted_newest_first` failed when run alone); `id` is now the tie-break. Never run two pytest processes against `kasse_test` at the same time - they truncate each other's tables and produce dozens of bogus failures


### Test Coverage Target
- Minimum 80% code coverage
- All critical paths tested
- All business logic validated
- Current: 90% (238 tests passing, measured 2026-10-27)

### Real Database Tests
- Tests default to in-memory SQLite, which does not enforce foreign keys and ignores `UNSIGNED`/`YEAR`/`TIMESTAMP` semantics
- `TEST_DATABASE_URL` switches the `session` fixture to MariaDB and truncates all tables before each test. `deployment/create_test_db.sh` creates `kasse_test` from `deployment/create_db.sql` (generateDB.sql + migrations 01-13), `python/run_tests_mariadb.sh` runs the suite
- Done 2026-11-17: 333 passed on both backends. Findings fixed: `DELETE /bestellung/{nr}` deleted the parent before its detail rows (`_delete_details` now bulk-deletes), a storno test's voucher row was inserted before its sale detail, and 18 tests relied on SQLite's disabled FKs (new `master_data` fixture)
- Done: `tests/api/test_concurrency.py` (2026-11-21) disables the process locks and runs 4 parallel sales and 4 parallel voucher issuances on separate MariaDB connections (distinct receipts, consistent balance, distinct numbers), and asserts that a held `SELECT ... FOR UPDATE` blocks a second connection (lock wait timeout) until rollback. `test_concurrent_sales_are_consistent` remains the single-process SQLite case.

### Test Files
Existing: `test_mwst.py`, `test_pfand.py`, `test_kassenstand.py`, `test_gutschein.py`, `test_anzahlung.py`, `test_abrechnung_tag.py`, `test_abrechnung_monat.py`, `test_abrechnung_jahr.py`, `test_zaehlprotokoll.py`, `test_bestellung.py` (incl. positions), `test_auth.py`, `test_vat_calculator.py`, `test_verkauf_storno.py`, `test_tse.py`, `test_sale_workflow.py`, `test_storno_logic.py`, `test_import_export.py`, smoke tests for Phases 2-5, `test_timestamps.py`.

Still missing: none for the planned workflows; new endpoints should keep adding integration coverage.

---

## Documentation Requirements

All six are met (2026-11-17):

1. **API Documentation**: `docs/API.md` (overview) and `docs/API_REFERENCE.md`
   (all 125 operations, generated from the OpenAPI schema); `/docs` and
   `/redoc` remain available at runtime
2. **Code Documentation**: module and function docstrings across routers,
   business services, models, schemas and utils
3. **Business Logic Documentation**: `concepts/IMPLEMENTATION_PLAN.md`
   (Java-to-API mapping, settlement and TSE flow), `docs/VAT_ROUNDING.md`,
   `docs/KASSENSTAND_UND_ABRECHNUNG.md`
4. **Migration Guide**: `docs/MIGRATION_JAVA_TO_API.md`
5. **Setup Instructions**: `deployment/README.md` (systemd, TLS, nginx,
   backups, training instance) and `python/README.md` (development)
6. **Database Schema Documentation**: `docs/DATABASE.md` (generated from
   `deployment/create_db.sql`)

---

## Success Criteria

- [x] All database tables have corresponding models and endpoints (training tables have core sale endpoints)
- [x] Bookkeeping integrity: no update/delete endpoints for immutable tables (verkauf, kassenstand, gutschein, anzahlung, abrechnung_tag)
- [ ] All business logic from Java POS is ported to API (2026-10-28 audit gaps #1-#7, edge-case validation and ODS exports done; open: ODT text exports after the template rework, client-side Preisschilder export, untested TSE hardware adapter)
- [x] Per-user accounts with login auditing and transaction attribution
- [x] Comprehensive validation and error handling
- [x] 80%+ test coverage (83%)
- [x] Complete API documentation (`docs/API.md` + generated `docs/API_REFERENCE.md`)
- [ ] Working integration with existing database (suite runs green on MariaDB `kasse_test`; production data is exercised at cutover, see `docs/MIGRATION_JAVA_TO_API.md`)
- [ ] Ready for frontend client development (CORS/proxy configured, OpenAPI schema stability to keep)
- [ ] All existing functionality preserved and enhanced

---

## File Structure Target

```
python/
├── __init__.py
├── main.py                    # FastAPI app setup
├── session.py                 # Database session management
├── models/                    # ORM tables only (SQLModel `table=True` + column bases)
│   ├── __init__.py            # re-exports the table classes
│   └── tables.py
├── config.py                  # NEW: the only place that reads environment variables
├── schemas/                   # API schemas (Public/Create/Update/Details)
│   ├── __init__.py
│   └── serializers.py         # response assembly (e.g. `verkauf_public`)
├── repositories/              # Read queries shared by several services
│   └── __init__.py
├── business/                  # Business logic modules
│   ├── __init__.py
│   ├── errors.py              # NEW: DomainError/NotFoundError (mapped to HTTP in main.py)
│   ├── vat_calculator.py      # VAT calculation logic
│   ├── sale_workflow.py      # Sale creation workflow (create_sale use case)
│   ├── storno_logic.py        # Storno/refund logic (storno_sale use case)
│   ├── settlement.py          # NEW: Daily settlement use case
│   └── cash_register.py       # Cash register operations
├── routers/                   # FastAPI route definitions
│   ├── __init__.py
│   ├── artikel.py
│   ├── lieferant.py
│   ├── produktgruppe.py
│   ├── mwst.py
│   ├── pfand.py
│   ├── rabattaktion.py
│   ├── verkauf.py
│   ├── auth.py                # NEW: Authentication endpoints
│   ├── users.py               # NEW: Admin user management endpoints
│   ├── kassenstand.py         # NEW: Cash register (CR)
│   ├── gutschein.py           # NEW: Vouchers (CR)
│   ├── anzahlung.py           # NEW: Installments (CR)
│   ├── abrechnung_tag.py      # NEW: Daily settlements (CR)
│   ├── abrechnung_monat.py    # NEW: Monthly settlements (CRD)
│   ├── abrechnung_jahr.py     # NEW: Yearly settlements (CRD)
│   ├── zaehlprotokoll.py      # NEW: Counting protocols (CRU)
│   ├── bestellung.py          # NEW: Orders (CRUD)
│   ├── tse.py                 # NEW: TSE integration (incl. export)
│   └── import_export.py       # NEW: Data import/export
├── utils/                     # Utility functions
│   ├── __init__.py
│   ├── auth.py                # NEW: Authentication utilities
│   ├── csv_import.py          # CSV import utilities
│   ├── csv_export.py          # CSV export utilities
│   ├── tse_client.py          # NEW: TSE C API adapter (ctypes/cffi)
│   └── validation.py          # Input validation utilities
└── tests/                     # Test files
    ├── conftest.py
    ├── test_*.py              # Existing tests
    └── test_*.py              # NEW: Tests for all new functionality
```

Note: There are deliberately **no** `routers/verkauf_mwst.py` and `routers/verkauf_details.py` - these tables are only modified as side-effects of the `verkauf.py` endpoints.

---

## Dependencies and Prerequisites

### Python Dependencies (already in requirements.txt or need to add)
- `fastapi` - Web framework
- `sqlmodel` - SQLAlchemy + Pydantic models
- `pymysql` or `mariadb` - MySQL/MariaDB connector
- `bcrypt` - Password hashing
- `python-jose` or `pyjwt` - JWT tokens (or session-based alternative)
- `pytest` - Testing framework
- `httpx` - Async HTTP client for testing
- TSE C API (cryptovision/D-Trust SEAPI) wrapped via `ctypes` (or `cffi`/Cython) - there is no Python TSE library, only Java and C APIs

### Database Requirements
- MySQL 5.7+ or MariaDB 10.2+
- Database schema from `../git/mysql/generateDB.sql`
- Appropriate user permissions (see `../git/mysql/grants.sql`)
- One-time migration: new `user`/`anmeldung` tables + `user_id` columns on transaction tables

---

## Migration Considerations

### From Java POS to API
1. **Data Migration**: Existing data can be used as-is (same database schema)
2. **Functionality Migration**: Port business logic incrementally
3. **UI Migration**: Frontend can be developed separately using the API
4. **Training Mode**: The API uses a separate persistent sandbox database (`TRAINING_MODE` + `TRAINING_DB_URL`, in-memory SQLite is rejected) instead of the Java `training_*` tables, so master-data edits are sandboxed too and the signed training receipts stay reconcilable

### Backward Compatibility
- Maintain compatibility with existing database
- Ensure all existing data relationships are preserved
- Add migration scripts if schema changes are needed (the `user`/`anmeldung` tables with `user_id` columns in `migrations/02_user_auth/`, the `gutschein_counter` table in `migrations/03_gutschein_counter/`)

---

## Next Steps

1. **Real database validation**: done (2026-11-17); MariaDB row-lock concurrency covered by `tests/api/test_concurrency.py` (2026-11-21)
2. **Frontend readiness**: CORS is configured via `CORS_ORIGINS`; keep the OpenAPI schema stable
3. **Integration tests**: done in `test_integration.py` (workflows, cross-entity effects, concurrent sales)
4. **Coverage**: target reached; remaining gaps: tse_client.py 44%, users 33%, rabattaktion 33%
5. **Validation**: done (model constraints + `ensure_*` helpers wired, see TODO "Validation Framework")
6. **Remaining business logic** (2026-10-28 audit, see above): none; #1-#7 done
7. **Training mode**: run the second instance via `deployment/wlkserver-training.service` (`TRAINING_MODE=1`, port 8001, `TRAINING_DB_URL` from `.env`); `POST /training/reset` reseeds the sandbox
8. **Import/Export**: CSV exports for Bestellung and Inventur exist; ODS exports for orders, inventory and settlements are implemented (templates from `VORLAGEN_DIR`). ODT text exports wait for the placeholder rework
9. **Documentation**: done (2026-11-17): `docs/API.md`, `docs/API_REFERENCE.md`, `docs/DATABASE.md`, `docs/MIGRATION_JAVA_TO_API.md`, docstrings across `python/`; deployment in `deployment/` (nginx/TLS/backups/training unit)
10. **Zeitzonen-Fix (2026-12-13)**: Migration 01 lief in einer MariaDB-Session mit `SYSTEM`-Zeitzone (Europe/Berlin) und hat die Zeitstempel zweimal verschoben — einmal beim Schreiben der berechneten UTC-Werte, einmal beim `ALTER TABLE ... MODIFY TIMESTAMP`. Jetzt setzen **beide** Schritte die Session auf `+00:00` (`migrate_datetime_to_timestamp.py` und `datetime_to_timestamp.sql`); Ergebnis: Dump `17:14:45` (CET) → `16:14:45` UTC, Dump `12:09:02` (CEST) → `10:09:02` UTC. Die lokale DB-Kopie wurde repariert und gegen den Live-Dump geprüft (61463 Verkäufe, 0 Abweichungen)
