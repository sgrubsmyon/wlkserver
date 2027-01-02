# Weltladenkasse API - Detailed TODO List

> **Sync note**: This document and `concepts/IMPLEMENTATION_PLAN.md` must be kept in sync. When implementation progress changes, update both files so new sessions without prior memory see a consistent status.

> **Last Updated**: 2026-11-17  
> **Status**: Phases 1-5 implemented at router level (TSE export adapter untested without hardware); main Phase 6/7 flows wired (see "Business Logic Wiring Gaps" for what remains); **all 2026-10-28 audit gaps #1-#7 are done (DSFinV-K export, sale auxiliary lines, Anzahlung split, month/year invalidation, Zählprotokoll lifecycle, `abrechnung_tag_tse`/signature counter, training sandbox database), see "Business-logic gaps"; edge-case validation pass done (2026-10-31), sale-side TSE signing wired (2026-11-01); only the client-side price-tag export remains as a minor divergence**; TSE commissioning safety checklist open before the one-shot live run (`concepts/TSE_FAILURE_PATHWAYS.md`), the client GUI for login/TSE status/TSE init exists since 2026-11-14; auth enforced on all endpoints (admin role for admin operations); parity audit of the remaining low-priority endpoints done and resolved (see "Parity Audit"), Bestellung positions + date filter implemented; bar_brutto aggregation matches Java; sale workflow (validation, automatic discounts, all four modes, Pfand/RABATT/Aufschlag/Gutschein-Einlösung positions, Anzahlung creation/resolution), storno (payment-mode parity, cash payout, settlement lock, rollback, attribution), cash register (payment, balance validation, end-of-day preview) complete; validation framework finished (model constraints + `ensure_*` helpers in use); voucher redemption uses the Java balance calculation; search/filter/pagination/sorting finished for all list endpoints; Bestellung CSV import supports positions; CSV exports (orders, inventory, settlement, articles) and template-filled ODS exports for orders, inventory and daily/monthly/yearly settlements; CORS configured; core `/training` endpoints; integration tests incl. concurrency; same-origin nginx deployment and script automation documented as planned; VAT module Java-parity checked, 100% tested, rounding method configurable; test coverage 90%; MariaDB test run green; deployment artifacts (nginx/TLS/systemd/backup) and the full documentation set (`docs/`) are in place

---

## 📋 Legend
- `[x]` = Already implemented and working
- `[✅]` = Completed and tested
- `[⏳]` = In progress
- `[ ]` = Not yet started / Missing
- `🔴` = High Priority
- `🟡` = Medium Priority
- `🟢` = Low Priority

---

## 🏗️ Core Infrastructure & Existing Functionality

### Database Models (python/models/tables.py)
- [x] Lieferant models (Base, Table, Public, Update)
- [x] MwSt models (Base, Table, Public, Create, Update)
- [x] Pfand models (Table, Public, Create, Update)
- [x] Produktgruppe models (Base, Table, Public, Create, Update)
- [x] Artikel models (Base, Table, Public, Create, Update) incl. nullable `bio`/`vegan` flags (migration `migrations/04_artikel_bio_vegan/`) and the nullable `kommentare` TEXT notes (migration `migrations/09_artikel_kommentare/`, shown read-only on the client's Bestellen page)
- [x] Basiseinheiten g/ml statt kg/l (2026-12-30) - wie in der FHZ-Vorlage rechnet die Kasse jetzt in Gramm und Millilitern; `artikel.menge` wuchs dafür auf `DECIMAL(11,5)` (vorher `DECIMAL(8,5)`, also max. 999,99999 - zu klein für 1800 g). Migration `migrations/11_einheiten_g_ml/` (Backup, `artikel.menge` × 1000 für Zeilen mit `einheit` `kg`/`l`, dann `kg`→`g` und `l`→`ml`, ebenso `produktgruppe.std_einheit`; idempotent, weil danach keine kg/l-Zeile übrig ist, und wendet sich auch auf `kasse_training` an). `business/receipt.py` `_format_menge` zeigt die gespeicherte Menge ab 1000 g/ml als kg/l an ("1800 g" → "1,8 kg"); dieselbe Regel liegt als `utils/einheiten.anzeige` bereit, damit die noch nicht gebauten Preisschilder sie ebenfalls nutzen. Client-Dropdown der Artikel-Bearbeitung bietet `St.`/`g`/`ml`. `deployment/create_db.sql` (Schema + Seed) und `docs/DATABASE.md` sind nachgezogen. kg/l dringt an keiner Schreibstelle mehr in die DB: `utils/einheiten.normalisiere` rechnet es (samt Menge × 1000) in `ArtikelCreate`/`ArtikelUpdate` (Pydantic-Validator, ohne Menge → 422), im CSV-Import und im FHZ-Parser um; `produktgruppe.std_einheit` wird ebenfalls normalisiert. Achtung: die alte Java-POS erwartet weiterhin kg/l
- [x] Kanonisches Schema wieder mit der Produktions-DB synchronisiert (2026-12-30) - `deployment/create_db.sql` fehlten Teile von Migration `migrations/10_terminal/`: die Tabelle `terminal` (Gerät mit gehashtem Token) und die Spalten `verkauf.terminal_id` / `tse_transaction.terminal_id` samt Fremdschlüsseln. Beim Abgleich per `information_schema` kamen dazu: `user.pref_theme` hat wie in Produktion `DEFAULT 'light'`, `user`/`anmeldung`/`terminal` sind `utf8mb4` (so legt Migration 02 sie an) und alle `user_id`-Spalten sind `INT` statt `INTEGER(10) UNSIGNED` - die migrierte `kasse` hat `int(11)`, und ein abweichendes Vorzeichen hätte die Fremdschlüssel auf `user` gesprengt. Geprüft mit einem Lauf gegen `kasse_test` und Diff der Spalten, Indizes und Fremdschlüssel gegen `kasse`; `docs/DATABASE.md` neu generiert (jetzt 32 Tabellen, `terminal` dokumentiert)
- [x] Migration 13: Anzeige-Einstellungen pro Benutzer (2026-12-30) - `user.fontscale` und `user.sidebar_collapsed` (für `PATCH /auth/me`, Fontscale und Sidebar-Zustand) standen nur in den SQLModel-Klassen und in der lokalen DB, nicht in `deployment/create_db.sql`. Frische Installationen und `kasse_test` liefen deshalb in `Unknown column 'user.fontscale'`. Beides ist jetzt im kanonischen Schema, plus Migration `migrations/13_user_prefs/` (`ADD COLUMN IF NOT EXISTS`, anwendbar auf `kasse` und `kasse_training`, bereits vorhandene Spalten bleiben unberührt). `kasse_test` wurde aus `create_db.sql` neu aufgebaut (Tabellen gedroppt und Schema ohne `DROP/CREATE DATABASE`/`GRANT` eingespielt, weil `deployment/create_test_db.sh` root-Rechte braucht); die MariaDB-Suite lief danach bis auf einen Test grün, der in SQLite ungeprüfte Fremdschlüssel nutzte (jetzt mit `master_data`)
- [x] Artikel pictures as files in `IMAGES_DIR` (not BLOBs): `GET`/`PUT`/`DELETE /artikel/{id}/bild`, JPEG/PNG/WebP checked by magic bytes, hardlink to the new id on versioning; `POST /artikel/{id}/bild/online` reuses the per-supplier lookups of `scripts/download_images.py` (unknown supplier 400, no hit 404, shop error 502); `POST /artikel/bild/online?artikel_nr=&lieferant_id=` returns the same picture bytes without storing them, so the new-article form can upload it after saving (2026-12-30); no thumbnail/embedding in list responses (2026-12-29)
- [x] Rabattaktion models (Base, Table, Public, Create, Update)
- [x] Verkauf models (Base, Table, Public, Create)
- [x] VerkaufMwst models (Base, Table, Public, Create)
- [x] VerkaufDetails models (Base, Table, Public, Create)
- [x] Kassenstand models (Table, Public, Create)
- [x] Gutschein models (Table, Public, Create, Einloesen)
- [x] Anzahlung models (Table, Public, Create, Details)
- [x] AbrechnungTag models (Table, Public, Create, Mwst, Tse)
- [x] AbrechnungMonat models (Table, Public, Create, Mwst)
- [x] AbrechnungJahr models (Table, Public, Create, Mwst)
- [x] Zaehlprotokoll models (Table, Public, Create, Update, Details)
- [x] Bestellung models (Table, Public, Create, Update, Details)
- [x] TSETransaction models (Table, Public, Create)
- [x] Training table models added (Table-only) for all training_* tables (step 6)
- [x] User model (Table, Public, Create, Update) - Phase 7.4
- [x] Anmeldung model (Table) - Phase 7.4 (login auditing)
- [x] `user_id` FK column added to gutschein, zaehlprotokoll, bestellung, tse_transaction models (step 4)
- [x] SQL migration script created in `migrations/02_user_auth/` (user_auth.sql + migrate_user_auth.py + migrate.sh) (step 4)
- [x] Auth utils switched to bcrypt + PyJWT (step 4)
- [x] Auth router logout/me now read token from Authorization header (step 4)
- [x] Per-user auth enforcement on transaction endpoints (require_user enforced) - done

### Existing Router Functionality
- [x] Artikel router - Full CRUD with advanced versioning logic; `GET /artikel/uebersicht` returns one server-side DataTable page plus `gesamt` (filters `aktiv_only`, `sortiment_only`, `search_string`, `produktgruppen_id`, `rekursiv`; whitelisted `order_by`/`order_dir`); `rekursiv` includes the articles of all subgroups; `search_string` also matches `lieferant_name`, `lieferant_kurzname`, `kommentare` and the exact `artikel_id` for numeric terms (2026-12-28); the cached counters `produktgruppe.n_artikel`/`n_artikel_rekursiv` and `lieferant.n_artikel` are recounted on `POST /artikel/`, `DELETE /artikel/{id}` and the CSV import, covering the group, its parent groups and the supplier (2026-12-29)
- [x] Client (`../wlkclient`): Artikel page with search over all text fields (incl. supplier and comments), a collapsible product-group tree (badge shows `n_artikel_rekursiv` when collapsed and `n_artikel` when expanded, clicking follows the same rule) in a scrollable themed box, server-side sortable/filterable/paginated DataTable (picture column with hover preview), shift multi-select and single/batch edit form with filterable product-group/supplier dropdowns; the single-article edit page shows the picture at 300 px (placeholder when missing) with "Bild online suchen", upload and camera capture; `/artikel/neu` reuses the same form (`$lib/ArtikelFormular.svelte`) empty, preselects the product group when coming from `/artikel/produktgruppe/{id}`, requires product group/supplier/article number/name and keeps the chosen picture in memory until the new `artikel_id` is known (then `PUT /artikel/{id}/bild`); its button sits in the footer of the article table and of the product-group tree on `/artikel`, next to "Ähnlichen Artikel hinzufügen" (enabled with a marked article, prefills the form from it via `?vorlage=`, leaving only `artikel_nr` and `barcode` empty because they must stay unique); the result pages have a back button that restores the search term, expanded groups, table page and filters (2026-12-28/30)
- [x] Lieferant router - Full CRUD with deactivation pattern
- [x] Produktgruppe router - Full CRUD with deactivation pattern
- [x] MwSt router - Admin-only CRUD (POST/PUT/PATCH/DELETE) + read
- [x] Pfand router - Admin-only CRUD (POST/PUT/PATCH/DELETE) + read
- [x] Rabattaktion router - Full CRUD with date validation and update restrictions
- [x] Verkauf router - Create, Read, Storno functionality; `GET /verkauf/uebersicht` lists sales split at the last daily settlement (`nur_heute`, optional `von`/`bis`) with sums, 7 %/19 % VAT and username; `GET /verkauf/{nr}` details include `artikel_nr`, `lieferant_kurzname`, `artikel_vk_preis` (2026-11-18)
- [x] Kassenstand router - CR + /aktuell + belege filter
- [x] Gutschein router - CR + redemption + ausstehend/eingeloest
- [x] Anzahlung router - CR + aufloesen + offen/aufgeloest + details
- [x] AbrechnungTag router - CR + /offen (basic Tagesabschluss aggregation)
- [x] AbrechnungMonat router - CRD (delete-and-recreate) + /offen
- [x] AbrechnungJahr router - CRD (delete-and-recreate) + /offen
- [x] Zaehlprotokoll router - CRU + /abrechnung/{id}
- [x] Bestellung router - CRUD incl. positions (`details` on create/update, returned by GET single); `GET /bestellung/{bestell_nr}` joins the article fields (`artikel_name`, `artikel_nr`, `lieferant_kurzname`, `vk_preis`, `vpe`, `beliebtheit`) so the client renders an order without N+1 calls (2026-12-01) `GET /bestellung/{bestell_nr}`, PATCH and DELETE take an optional `typ` because `(bestell_nr, typ)` is the DB key and legacy data repeats numbers; the list selects columns instead of ORM rows so the identity map cannot merge such rows, orders are listed newest first and `GET /bestellung/anzahl` returns the filtered count for server-side paging (2026-12-02); the list also returns `positionen` for the client table (2026-12-03).
- [x] TSE router - transaction CRUD + status/init + export endpoints (stub adapter)
- [x] User self-service - `PATCH /auth/me` (own `pref_theme`, `fontscale`, `sidebar_collapsed`; columns added to `migrations/02_user_auth`), `POST /auth/passwort` (change own password, current one required) and admin `DELETE /users/{id}` (refused for the own account, the last active admin and accounts with bookkeeping references) (2026-11-17)
- [x] Warenkorb router - stateless cart preview: `/hinzufuegen` (article + Pfand + active Rabattaktion), `/leergut` (negative Pfand row), `/rabatt` (per-article and receipt-level discount rows), `/summen` (subtotal, VAT split, discounts, change); shares `expand_details`/`receipt_discount_rows` with `POST /verkauf` so the preview cannot diverge from the receipt (2026-11-17). Eine Rückgabe (negative Preiszeile) erzeugt keine Pfandzeile mehr und zählt nicht zur Rabatt-auf-Beleg-Basis, damit `zu_zahlen` der Warenkorb-Summe dem gebuchten Beleg entspricht (2026-12-21)
- [x] Main API setup with all routers included
- [x] Database session management
- [x] Test infrastructure (conftest.py, smoke tests Phase 2-5)

---

## 🔴 HIGH PRIORITY - Complete Existing CRUD Operations

### Phase 1: Missing CRUD for Existing Models

- [x] **MwSt Admin-Only CRUD Completion** - `python/routers/mwst.py`
- [x] POST /mwst - Create new VAT rate with validation - **ADMIN ONLY**
- [x] PUT /mwst/{mwst_id} - Update VAT rate - **ADMIN ONLY**
- [x] PATCH /mwst/{mwst_id} - Update VAT rate - **ADMIN ONLY**
- [x] DELETE /mwst/{mwst_id} - Delete VAT rate (with constraints check) - **ADMIN ONLY**
- [x] Add authentication/authorization dependency (admin role required)
- [x] `MwstBase.mwst_satz` has `ge=0, le=1` constraint (`models/tables.py`) - done

- [x] **Pfand Admin-Only CRUD Completion** - `python/routers/pfand.py`
- [x] POST /pfand - Create new deposit item - **ADMIN ONLY**
- [x] PUT /pfand/{pfand_id} - Update deposit item - **ADMIN ONLY**
- [x] PATCH /pfand/{pfand_id} - Update deposit item - **ADMIN ONLY**
- [x] DELETE /pfand/{pfand_id} - Delete deposit item (with constraints check) - **ADMIN ONLY**
- [x] Add authentication/authorization dependency (admin role required)

**Verkauf: No Update Functionality (By Design)** - `python/routers/verkauf.py`
- [x] No update endpoint for verkauf (bookkeeping integrity)
- [x] Create/Read/Storno complete; Storno logic enhanced later (Phase 6)

**Dedicated Related Table Endpoints (Not Planned)**
- [x] No separate endpoints for verkauf_mwst / verkauf_details

---

## 🔴 HIGH PRIORITY - Core Business Tables

### Phase 2: Missing Core Tables

- [x] **Kassenstand** - models + router + smoke tests
- [x] GET /kassenstand (belege filter)
- [x] GET /kassenstand/{id}
- [x] POST /kassenstand
- [x] GET /kassenstand/aktuell
(no /kassenstand/letzte endpoint needed; /kassenstand/aktuell covers it)
- [x] GET /kassenstand returns `user_id` and the resolved `username` (used by the client's Kassenstand page)
- [x] `update_kassenstand_for_sale` wired into sale creation + storno (cash only) - Phase 6 (step 1)
- [x] Advanced business logic (balance validation) - `validate_balance_change` rejects Entnahmen that increase the balance or exceed it; wired into POST /kassenstand
- [x] Non-negative validation on `neuer_kassenstand` enforced via `ge=0` model constraint (`models/tables.py`)

- [x] **Gutschein** - models + router + smoke tests
- [x] GET /gutschein
- [x] GET /gutschein/{id}
- [x] POST /gutschein
- [x] POST /gutschein/{id}/einloesen
- [x] GET /gutschein/ausstehend
- [x] GET /gutschein/eingeloest
- [x] /gutschein/ausstehend now returns restbetrag_anfang (initial amount) for partial-redemption detection - done
- [x] GET /gutschein/verkauf/{beleg_nr} - not needed for Java parity (see Parity Audit)
- [x] Advanced redemption calculation - `python/business/voucher_logic.py` mirrors Java `GutscheinEinloesenDialog.queryForGutschein` + `Kassieren.maybeInsertEinloesungIntoGutschein`: balance = `MIN(restbetrag)` over all rows of the `gutschein_nr` (append-only family, not the passed row), start value = `MAX(restbetrag)`; amount is derived from the linked sale position (`abs(ges_preis)`), an explicit `betrag` or the requested new `restbetrag`; must be positive and may not exceed the balance; a sale position can redeem only once; `gutschein_in_vd_id` is copied from the creation row; the redeemed row is attributed to the user. `restbetrag_anfang` in `/ausstehend` now uses `MAX(restbetrag)` (Java semantics). Redemptions are serialized with a process lock + `SELECT ... FOR UPDATE`

- [x] **Anzahlung** - models + router + smoke tests
- [x] GET /anzahlung
- [x] GET /anzahlung/{id}
- [x] POST /anzahlung
- [x] POST /anzahlung/{id}/aufloesen
- [x] GET /anzahlung/offen
- [x] GET /anzahlung/aufgeloest
- [x] POST /anzahlung/details

---

## 🟡 MEDIUM PRIORITY - Accounting System

### Phase 3: Settlement Tables

- [x] **Abrechnung Tag** - models + router + smoke tests
- [x] GET /abrechnung/tag
- [x] GET /abrechnung/tag/{id}
- [x] POST /abrechnung/tag (Tagesabschluss: period since the last settlement, VAT/`bar_brutto` aggregation, storno/retouren reporting, links the current Kassenstand entry)
- [x] The daily settlement's `z_kasse_id` defaults to `DSFINVK_Z_KASSE_ID` (2026-12-04)
- [x] Client: after the count protocol is submitted with the daily settlement, a reset modal shows the `POST /kassenstand/zuruecksetzen/vorschau` hints and books the prefilled target balance as a manual `Tagesabschluss` entry (2026-12-04)
- [x] GET /abrechnung/tag/offen
- [x] GET /abrechnung/tag/vorschau (read-only preview of the open Tagesabschluss)
- [x] GET /abrechnung/tag|monat|jahr return each settlement with its `_mwst` rows and accept `von`/`bis` date filters (used by the client's Abrechnungen page)
- [x] GET /abrechnung/tag returns each settlement's `zaehlprotokolle` with detail rows, counted sum, Soll-Kassenstand and Bar-Tageseinnahmen (Java `AbrechnungenTag.queryZaehlprotokoll`)
- [x] Zählprotokoll bearbeiten: the Abrechnungen table renders a "Bearbeiten" button directly below the active count's comment row; it reopens the count modal prefilled with that protocol (counts, Soll-Kassenstand, comment), and saving posts a new protocol via `POST /zaehlprotokoll/`, which deactivates the previous one (Java `setZaehlprotokollInactive` + `insertZaehlprotokoll`), so the newest count is on top and older ones stay as "Inaktives Zählprotokoll"
- [x] GET /abrechnung/tag returns the booking user's `username` for the Abrechnungen table (2026-12-04)
- [x] Automatic incremental TSE export (best-effort) wired into POST /abrechnung/tag - step 3
- [x] Stornos/retouren handled in mwst + bar aggregation; entnahmen subtracted from closing balance (step 5)
- [x] `GET /abrechnung/{tag,monat,jahr}/` adds storno (cancelled original receipts, positive) and retouren (returned article value, negative like the receipt) per VAT rate to each `mwst` row; the client shows them as "Storno (x% MwSt)" / "Retouren (x% MwSt)" rows, blue when not zero
- [x] `GET /abrechnung/tag/` returns each settlement's `entnahmen` (manual withdrawals booked between the previous settlement's and its own Kassenstand entry, Java `prepareStmtEntnahmen`, bounded by `cash_withdrawals`); negative like the Java POS (the drawer got smaller), the closing "Tagesabschluss" entry is no Entnahme. The client shows an "Entnahmen" row above the export button, red when not zero
- [x] Full Java aggregation parity (storno/retouren reporting in abrechnung response) - items 5-8
- [x] kassenstand entry validation during Tagesabschluss (provided `kassenstand_id` must exist)
- [x] TSE status row written by `POST /abrechnung/tag`

- [x] **Abrechnung Monat** - models + router + smoke tests
- [x] GET /abrechnung/monat
- [x] GET /abrechnung/monat/{id}
- [x] POST /abrechnung/monat (delete-and-recreate)
- [x] GET /abrechnung/monat/offen

- [x] **Abrechnung Jahr** - models + router + smoke tests
- [x] GET /abrechnung/jahr
- [x] GET /abrechnung/jahr/{id}
- [x] POST /abrechnung/jahr (delete-and-recreate)
- [x] GET /abrechnung/jahr/offen

---

## 🟡 MEDIUM PRIORITY - Supporting Features

### Phase 4: Supporting Tables

- [x] **Zaehlprotokoll** - models + router + smoke tests
- [x] GET /zaehlprotokoll
- [x] GET /zaehlprotokoll/{id}
- [x] POST /zaehlprotokoll
- [x] PATCH /zaehlprotokoll/{id}
- [x] GET /zaehlprotokoll/abrechnung/{abrechnung_tag_id}

- [x] **Bestellung** - models + router + smoke tests
- [x] GET /bestellung
- [x] GET /bestellung/{bestell_nr}
- [x] POST /bestellung
- [x] PATCH /bestellung/{bestell_nr}
- [x] DELETE /bestellung/{bestell_nr}
- [x] Positions saved/read together with the order (`details` in POST/PATCH, returned by GET /bestellung/{bestell_nr}) - matches Java "Bestellung abschließen"
- [x] No separate position endpoints needed (Java always saves the whole order, see parity audit)
- [x] Date filter on `GET /bestellung` (`von`/`bis` params) - done
- [x] `typ` restricted to the order values `LM` (Lebensmittel), `KHW` (Kunsthandwerk), `IVT` (Inventur) and `FHZ` (fixed FHZ supplier template); defaults to `LM` like the Java order form; invalid values are rejected by API (422) and CSV import (400)

---

## 🟡 MEDIUM PRIORITY - German Compliance (TSE)

### Phase 5: TSE Integration

- [x] **TSE Transaction Support** - models + router + smoke tests (stub adapter)
- [x] GET /tse/transaction
- [x] GET /tse/transaction/{id}
- [x] POST /tse/transaction
- [x] GET /tse/status
- [x] POST /tse/init
- [x] POST /tse/export/full
- [x] POST /tse/export/partial
- [x] POST /tse/export/delete
- [x] POST /tse/certificates - items 12
- [x] GET /tse/transaction/verkauf/{beleg_nr} - items 12
- [⏳] TSE C library (libse-api-c.so) wraps open/init/start/finish/export/delete via ctypes; untested without hardware (Phase 5)
- [x] Automatic incremental TSE export in daily settlement - wired into POST /abrechnung/tag (step 3); the export is written as `tse_export_<date>_Sig_from_<from>_to_<to>.tar` (or `_Tx_from_...` on the TX fallback) to the settlement year's folder of `DSFINVK_EXPORT_DIR` like Java `exportTSELog()` (2026-12-18, year folders 2026-12-23)
- [x] Export endpoints now call tse_client.export_full/partial/export_and_delete (fallback to placeholder when no data/device) - step 2
- [x] `export_and_delete` now calls se_deleteStoredDataUpTo (up to current signature counter) - items 9-11
- [x] Export endpoints now call tse_client (fallback to placeholder) - done
- [x] Partial export honors tx number range, date range (converted to epoch), sig counter, max_records - items 9-11
- [x] POST /tse/certificates, GET /tse/transaction/verkauf/{beleg_nr} implemented - items 12

---

## 🟡 MEDIUM PRIORITY - Business Logic Porting

### Phase 6: Core Business Logic from Java (main flows wired; gaps below)

- [x] VAT Calculation Module (python/business/vat_calculator.py) - complete and Java-parity checked
- [x] `calculate_vat` mirrors `WindowContent.calculateVAT` (divide to 10 places HALF_UP, multiply, round to cents HALF_UP); handles negative storno amounts, 0 % rates and string/percent inputs
- [x] `calculate_netto` / `calculate_total` (dicts, tuples, objects; skips missing prices)
- [x] `calculate_mwst_values_in_beleg` aggregates per rate and returns rates sorted ascending like the Java `TreeMap`; missing rates are booked at 0 %
- [x] `get_all_current_mwst_values_by_id` maps MwSt IDs to `[rate, netto, betrag, brutto]`; rates are matched numerically so DB values like `0.19000` match `0.19` (previous string comparison silently dropped them)
- [x] Used by sale creation (`calculate_mwst_summary`) and the Abrechnung Tag response (`mwst_nach_id`); `tests/test_vat_calculator.py` covers the module at 100 %
- [x] Rounding mode researched (2026-10-25): no German statutory rounding rule for VAT on invoices (§ 14 UStG / § 33 UStDV); EuGH C-484/06 leaves the method to the Member States; commercial rounding to cents (`ROUND_HALF_UP`) is the practice and matches the Java POS' explicit `RoundingMode.HALF_UP`. Details/sources: `docs/VAT_ROUNDING.md`
- [x] Rounding method configurable for receipts via `VAT_ROUNDING_METHOD` (`horizontal` = per position, Java POS default; `vertical` = per VAT rate, EN 16931 BR-CO-17). Read per request from the environment, invalid values abort startup; stored in `verkauf_mwst` for new sales. Invoices must always pass `method="vertical"` explicitly
- [x] Sale Workflow Enhancements (python/business/sale_workflow.py) - complete
- [x] `validate_detail` runs before any write (rejects `stueckzahl == 0`, unknown `artikel_id`, unknown `rabatt_id`)
- [x] `determine_mwst_satz` derives the rate via `artikel.produktgruppe.mwst`; VAT for discounts always comes from the article
- [x] `determine_ges_preis` covers explicit price, article price and `variabler_preis` articles (no derived price)
- [x] Discount handling now mirrors Java `Kassieren.checkForRabatt`: currently active actions are selected **automatically** (article-specific or via matching product group with `NULL` as wildcard, within the `von..bis` window); an explicitly passed `rabatt_id` overrides automatic selection and is validated (exists, active, applies to the article); all four modes are supported in Java order: absolute, relative, buy-X-get-Y-free, quantity-relative; a discount exceeding the line price is rejected; negative quantities (storno) get no discount
- [x] Automatically applied discounts are recorded in `verkauf_details.rabatt_id` when exactly one action applies (bookkeeping attribution)
- [x] EC threshold helper delegates to `cash_register.ec_payment_threshold_check` (no duplicate implementation)
- [x] Dead duplicate sale-creation path (`create_verkauf`/`create_sale` in the module, unused by the API) removed - the router remains the single sale implementation
- [x] Covered by tests/test_sale_workflow.py (auto/explicit discounts, group wildcards, date windows, all four modes, rejections, router-level attribution)
- [x] Storno Logic Enhancements (python/business/storno_logic.py) - complete
- [x] Inverted sale/mwst/details entries identical to Java `HeutigeRechnungen.insertStornoIntoVerkauf` (position, artikel, rabatt, mwst copied; stueckzahl/ges_preis/mwst negated)
- [x] Storno receipt mirrors the **original payment mode** (Java: `ec_zahlung = !zahlMod.equals("Bar")`)
- [x] Refund to the customer is always in cash (Java `insertStornoIntoTSE` sends "Bar" even for EC sales: "Weltladen can only pay back in bar"), so the reversing Kassenstand entry is written for cash **and** EC stornos by default; `cash_refund=false` remains only for the edge case that a card charge was not executed
- [x] Voucher cancellation (restbetrag 0, creation position kept) and open-installment resolution against the storno receipt (Java `maybeInsertStornoIntoGutschein` / `maybeInsertStornoIntoAnzahlung`)
- [x] TSE transaction for the storno (best-effort, still untested without hardware); process type `Kassenbeleg-V1` and the Java process data (refund always `Bar`), `user_id` attribution on both the storno sale and the TSE row
- [x] Validation: original must exist, must not be a storno, must not already have a storno
- [x] **Storno is only allowed for receipts not yet part of a completed Tagesabschluss**: a receipt whose `beleg_nr` falls into any `abrechnung_tag` range is rejected with `400` and a clear message naming the settlement; a finished settlement is immutable
- [x] Single transaction with rollback - the storno receipt, its voucher/installment reversal and the cash payout are booked in one commit (locks held until it, lock order voucher → Kassenstand like sale creation); a failure leaves none of them behind (`test_storno_rolls_back_receipt_voucher_and_cash_on_failure`)
- [x] Covered by tests/test_verkauf_storno.py and tests/test_storno_logic.py (payment modes, cash payout, settlement guard, rollback, attribution, voucher/installment handling); storno_logic.py at 94 %
- [x] Cash Register Operations (python/business/cash_register.py) - complete
- [x] Payment processing: `calculate_change`, `process_payment` (change + EC warning) and `ec_payment_threshold_check` (10 EUR threshold, Java `ecSchwelle`) wired into sale creation
- [x] Kassenstand integration: every cash sale/storno appends an entry; manual entries and Entnahmen are validated (`validate_balance_change`); balance updates are serialized (process lock + `SELECT ... FOR UPDATE`)
- [x] End-of-day: `end_of_day_procedure` is now a real read-only preview of the open period and exposed as `GET /abrechnung/tag/vorschau` (period range since the last settlement, sales/cash/EC/storno counts, VAT per rate, `bar_brutto`, storno/retouren sums, withdrawctions, current and expected balance). `POST /abrechnung/tag` reuses the same aggregation (`aggregate_period`/`open_period_range`), so preview and settlement cannot drift apart
- [x] Java parity for the closing balance: the settlement now **links the current Kassenstand entry** (highest id) instead of inventing a new one. The old auto-entry double-counted cash sales and Entnahmen (the ledger already contains them); the counted cash is recorded as a manual Kassenstand entry before closing, like the Java POS
- [x] Fixed while extracting: explicit `beleg_nr_von/bis` settlements crashed on an unset `last` variable; `storno_summe` now reports the cancelled original amounts positively (Java `prepareStmtStornos`) instead of summing the negative storno rows
- [x] `is_training_mode` reads `TRAINING_MODE`; the training flow itself lives in `/training`
- [x] Covered by tests/test_abrechnung_tag.py (preview before/after settlement, stornos/retouren, Entnahmen, explicit range), tests/test_kassenstand.py and tests/test_integration.py; cash_register.py at 90 %

---

## 🔴 HIGH PRIORITY - Business Logic Wiring Gaps (modules exist but not integrated)

### Cash Register (`python/business/cash_register.py`)
- [x] `update_kassenstand_for_sale` wired into `verkauf.py` create (cash only) and storno (cash refund) → per-sale kassenstand entries (manuell=False) now created
- [x] `ec_payment_threshold_check` invoked in sale creation → EC warning surfaced in response (`ec_warning` field on VerkaufPublic)
- [x] `process_payment` wired into sale creation (change + EC warning) - items 5-8 (helper available)
- [x] `end_of_day_procedure` implemented (basic summary) - step 5
- [x] `is_training_mode` reads TRAINING_MODE env var - items 5-8
- [x] Training sale endpoints under `/training` write to the `training_*` tables (see Production Readiness)

### Sale Workflow (`python/business/sale_workflow.py`)
- [x] `check_ec_payment_threshold` invoked in sale endpoint (EC warning surfaced)
- [x] Voucher creation integrated into sale creation (GUTSCHEIN article creates Gutschein) - items 1-4
- [x] Discount handling integrated in determine_ges_preis: all four Java modes (absolute, relative, buy-X-get-Y-free, quantity-relative), automatic selection of active actions incl. product-group wildcards, explicit `rabatt_id` override with date/match validation, negative-result rejection - items 1-4
- [x] `require_user` enforced on all transaction create/mutate endpoints (step 4 enforcement follow-up)
- [x] **TSE signing for sales** (2026-11-01): every sale is wrapped in one TSE transaction like the Java POS (`Kassieren.java:1814` `startTransaction()` when the first item is added, `:2148` `finishTransaction(...)`), process type `Kassenbeleg-V1` (`WeltladenTSE.java:117`) and process data `Beleg^<gross per VAT rate>^<amount>:<Bar|Unbar>` (`renderProcessData`, DSFinV-K order 19/7/10.7/5.5/0 %, cash first). `business/tse_signing.sign_receipt` is called by `sale_workflow.create_sale` and `storno_logic.storno_sale` after the receipt commit and writes the `tse_transaction` row (both the TSE and the DB row, `user_id` from the token, `tse_error` when the TSE fails); the storno now uses the same process type/process data as Java `insertStornoIntoTSE` (refund always `Bar`, covered by `test_storno_signs_the_tse_refund_as_cash_even_for_ec_sales`). Training mode signs too (`training=TRUE`, `AVTraining^` prefix).
- [x] **TSE Inbetriebnahme** (2026-11-02, v3.1 flow 2026-11-12): `utils/tse_client.py` mirrors the SE-API sequence from the vendor's `se_api_test.c firstBootTest()`: `se_getPinStatus` (transport state), `se_initializePuk` + `se_unblockUser(adminPUK, adminPIN)` per user (PINs 8 chars, PUKs 10 chars, PUKs immutable once set; the v3.1 replacement for the deprecated `se_initializePinValues`), Admin auth, `se_initialize`, TimeAdmin auth + `se_updateTime` + `se_logOut` ("MUST be done on every power-up", TimeAdmin is auto-logged-out after 2 s), `se_registerClient(DSFINVK_Z_KASSE_ID)` (treated as success on `ErrorERSalreadyMapped`; a changed id after a server replacement is mapped automatically before the next signing/export, `ensure_ready` maps too, no PIN needed in v3.1) and `se_logOut(Admin)`. All SE-API calls are checked against the bundled C headers `assets/SE-API-C` (library reports `cryptovision SE-API v3.1`, required by the new TSE); the Java POS uses the older Java SE-API v2.3 and is only a behavioural reference, not the API reference. `POST /tse/init` with a body runs that sequence once (`TSEInitializeRequest`), without a body it only opens the device and refreshes the time (`ensure_ready`). The TimeAdmin PIN lives in `TSE_TIME_ADMIN_PIN` (server-side `.env`, the TSE is shared by several POS clients), not in the client; `_ensure_open` refreshes the time when `se_getTimeSyncInterval` expired. `se_close` runs on app shutdown. Fixed on the way: `_ensure_open` no longer requires `se_initialize()` to succeed - it returns `ErrorSECommunicationFailed` on an already initialized TSE, which made every signing call fall back to the `DUMMY_SIGNATURE` stub on real hardware
- [x] **Cart TSE lifecycle** (2026-11-02): `tse_client.create_transaction` was split into `start_transaction`/`finish_transaction`, so a Vorgang spans the cashier process instead of being started and finished in the same call. `POST /tse/transaction/start` starts the basket transaction (first article added to the cart) and stores an open `tse_transaction` row; `POST /tse/transaction/{id}/abbruch` aborts it with process data `AVBelegabbruch^0.00_0.00_0.00_0.00_0.00^` (`WeltladenTSE.cancelTransaction`) when the customer leaves without buying; `POST /verkauf/` with `tse_transaction_id` finishes that transaction (`Kassenbeleg-V1`, `beleg_nr` set). `start_transaction` aborts a leftover open transaction first, like Java `startTransaction()`. Times come from the TSE `logTime`; `_end_after` keeps `TSE_TA_ENDE` after `TSE_TA_START` (DSFinV-K). Aborts appear in the DSFinV-K `TSE_Transaktionen` export with `BON_ID` empty, as they must. Without `tse_transaction_id` a sale still starts and finishes in one go (scripted bookings, stornos at the counter, like Java `insertStornoIntoTSE`)

### TSE commissioning safety — must be done before the one-shot live run (analysed 2026-11-12)

Full analysis: `concepts/TSE_FAILURE_PATHWAYS.md`. The production TSE can only be commissioned once; PUKs are permanent and a wrong PUK can block it forever. The current implementation fails *safely* on most hardware errors (no write) but has gaps that can leave unknown secrets or burn PIN retries:

- [x] `POST /tse/init` admin-only: **done (2026-11-13)**, the endpoint now depends on `require_admin` (`routers/tse.py`, `tests/api/test_tse.py::test_tse_init_requires_admin`, gap G1). **G4 done (2026-11-13)**: `initialize()` refuses an already commissioned TSE (`pin_state == 0` with LCS `noTime`/`active`) before any authentication, so no TimeAdmin retry is burned; the message points to `POST /tse/init` without a body (`ensure_ready`) for a time refresh (`utils/tse_client.py`, `tests/unit/test_tse_client.py::test_recommissioning_an_initialized_tse_is_refused`)
- [x] Single source of truth for the TimeAdmin PIN: **done (2026-11-13)**, `POST /tse/init` returns 400 before opening the device unless `time_admin_pin` equals `TSE_TIME_ADMIN_PIN` (and the variable is set), and passes the configured value to `initialize()` (`routers/tse.py`, gap G2)
- [x] Byte-accurate validation before opening the device: **done (2026-11-13)**, `_credential_bytes` in `routers/tse.py` checks the UTF-8 byte count (not character count) and accepts only printable, non-whitespace ASCII (`0x21`–`0x7E`) for all four values before any device access (gap G5; a mangled but length-valid PIN used to pass commissioning and fail only when a human typed it). Tests in `tests/api/test_tse.py`
- [x] Read-only preflight endpoint (`POST /tse/init/preflight`): **done (2026-11-13)**, requires admin, validates the four body values exactly like `/tse/init` (byte length, charset, `.env` match) and reports library version, device path, `pin_state`, LCS, client id and length, `TSE_TIME_ADMIN_PIN` presence, server time, the fields already set, the PUKs needing `confirm_stored_puks` and the exact expected writes — without writing to the TSE (`utils/tse_client.py::preflight`, `routers/tse.py`, tests in `tests/unit/test_tse_client.py` and `tests/api/test_tse.py`, gap G10)
- [x] `threading.RLock` around SE-API calls: **done (2026-11-13)**, every public `TSEClient` operation takes a reentrant lock (`_locked` decorator), so commissioning, sales, exports and time syncs cannot interleave on the single device handle; nested calls are safe (`utils/tse_client.py`, `tests/unit/test_tse_client.py::test_se_api_calls_are_serialized`, gap G7). Still required: one uvicorn worker (the lock is per process)
- [x] Partial-state policy: **done (2026-11-13)**, `initialize()` refuses before any write when a PIN is in transport state but its PUK is already set, unless the request passes the explicit `confirm_stored_puks=true`; the response lists the fields already set. A retry with a wrong PUK can block the PUK permanently (`unblockPinIsBlocked`), gap G6 (`utils/tse_client.py`, `routers/tse.py`, tests in `tests/unit/test_tse_client.py`)
- [x] Guard `_ensure_time` on `pin_state == 0` and LCS `noTime`/`active` (2026-11-13): `_ensure_time` now checks `se_getPinStatus` and `se_getLifeCycleState` before authenticating TimeAdmin, so `POST /tse/init` without a body, a sale or `status()` can no longer burn TimeAdmin retries on a transport-state TSE; it reports `TSE not ready for a time update (pin_state=…, lcs=…)` instead. Covered by `tests/unit/test_tse_client.py` (skip before commissioning, update when due, no device access before the sync interval)
- [x] Report `unblockResult` and `remainingRetries` instead of only the result code, and stop on the first failure: **done (2026-11-13)**, `se_unblockUser` failures carry the named enum (`unblock_result`, e.g. `unblockPinIsBlocked`) and authentication failures carry `remaining_retries` in the response; there is no retry loop (`utils/tse_client.py`, tests in `tests/unit/test_tse_client.py`, gap G8)
- [x] Record commissioning progress server-side (which fields were set, timestamps, client id — never the secrets) so a retry knows what happened: **done (2026-11-13)**, `TSEClient._record_progress` appends one JSON line per step to `TSE_COMMISSIONING_LOG` (default `python/tse_commissioning.jsonl`): start with `pin_state`, each `puk_set`/`pin_set`, `tse_initialized`, `time_set`, `client_registered` and `commissioning_finished` with the serial number. PINs and PUKs are never written (gap G9; `utils/tse_client.py`, `config.py`, test in `tests/unit/test_tse_client.py`)
- [x] Validate the server clock before commissioning: **done (2026-11-13)**, `initialize()` refuses before any write unless `timedatectl` confirms NTP synchronisation (`_clock_error`), and the preflight reports `clock_error`; a skewed clock would be signed into every later TSE log and cannot be corrected (`utils/tse_client.py`, tests in `tests/unit/test_tse_client.py`, gap G11)
- [x] `POST /tse/export/delete` → `require_admin` (deletes TSE log data): **done (2026-11-13)**, the endpoint now depends on `require_admin`, so a cashier cannot destroy the evidence of a commissioning run (`routers/tse.py`, `tests/api/test_tse.py::test_tse_export_delete_requires_admin`, gap G12)
- [x] Repair endpoint for `se_unblockUser` (Admin/TimeAdmin) so a lost or blocked PIN is recoverable with the PUK: **done (2026-11-13)**, `POST /tse/unblock` (admin-only) takes `user`, `puk` and `new_pin`, validates them like init and sets TimeAdmin back to `TSE_TIME_ADMIN_PIN`; the response reports `unblock_result` and the run is recorded as `pin_unblocked`. A wrong PUK can still block it permanently, so the PUK cannot be verified beforehand (`utils/tse_client.py::unblock_user`, `routers/tse.py`, tests in `tests/unit/test_tse_client.py` and `tests/api/test_tse.py`)
- [ ] Verify/determine on hardware: whether `se_registerClient` needs Admin auth on a resumed commissioning (the already-commissioned path does not authenticate Admin), and whether a transport-state TimeAdmin auth counts as a failed attempt
- [x] Client GUI (`../wlkclient`): login + TSE init with masked double-entry, "I wrote the PUKs down" confirmation, preflight button and per-field result: **done (2026-11-14)**, SvelteKit login (httpOnly cookie, global guard, `/me` profile) and a TSE status alert in the layout plus a `/tse/init` page. The page is admin-only, shows the read-only preflight state, greys out the form unless `can_commission`, uses masked double-entry for all four values, requires the "values written down" confirmation, offers a preflight button and shows the raw result. A time-only failure (LCS `noTime`) is reported separately and gets a "Jetzt Zeit setzen" button (`POST /tse/init?force=true`, admin-only); `config.tse_time_admin_pin()` re-reads the value from `python/.env`, so a corrected TimeAdmin PIN works without restarting the API. The global alert also names the life-cycle state and distinguishes a missing library, an unreachable device and non-recoverable states; `/tse/unblock` covers the PIN-repair path with masked double-entry of the PUK and the new PIN, linked from the time-failure alerts and the init page, an admin-only registration action and `/tse/status` (mode stub/hardware, LCS, PIN state and blocked PINs, device path/error, client registration + re-registration, full/partial/certificate export downloads (partial with date or transaction-counter range), serial, certificate and counters); `GET /tse/status` reports `mode`, `device_error`, `client_registered` and per-PIN `blocked`/`remaining_retries` (blocked is learned from auth results — the TSE has no read-only blocked query), `POST /tse/register-client` is new, and a blocked PIN gets a global alert. It is the ergonomics layer; the server guards above remain the safety layer
- [ ] Live-run protocol: `.env` complete + restart, NTP check, Java POS closed, vendor read-only check `assets/SE-API-C/bin/tse-test <device>` (never `se-api-c-test`), written-down values, two-person entry, single submit, post-run `GET /tse/status` + restart + test sale

### Storno (`python/business/storno_logic.py`)
- [x] `handle_storno_voucher` implemented (cancels linked vouchers) - items 1-4
- [x] `handle_storno_installment` implemented (resolves open installments against storno) - items 1-4
- [x] TSE transaction handling for storno (best-effort) - items 1-4
- [x] Reversing kassenstand entry for storno (step 1)
- [x] `get_all_current_mwst_values_by_id` used in abrechnung_tag response (mwst_nach_id) - items 5-8

### Abrechnung Tag (`python/routers/abrechnung_tag.py`)
- [x] Stornos/retouren handled via negative entries; entnahmen subtracted (step 5)
- [x] Automatic incremental TSE export performed (best-effort) - step 3; the tar is archived to `DSFINVK_EXPORT_DIR/<year>/` (`tse_export_<date>_Sig_from_<from>_to_<to>.tar`, TX-number fallback `_Tx_from_...`, like Java `AbrechnungenTag.exportTSELog()`, 2026-12-18)
- [x] `bar_brutto` aggregation matches Java: SUM(ges_preis) over non-EC sales per VAT rate, storno/retour included via negative values - done

### Auth / Transaction Attribution
- [x] Per-user auth enforced on transaction create/mutate endpoints
- [x] `user_id` auto-populated from JWT on all transaction tables
- [x] logout/me read token from Authorization header
- [x] SQL migration script created in migrations/02_user_auth/
- [x] Per-device terminals (2026-12-17): `terminal` table with the `TERMINAL_*` values of one device (`migrations/10_terminal/`), device token in the client's httpOnly cookie sent as `X-Terminal-Token`, only its SHA-256 hash stored; `GET /terminal/current` (404 = unapproved device), admin-only `GET/POST /terminal`, `PATCH/DELETE /terminal/{id}`, `POST /terminal/{id}/bind|reset` in `python/routers/terminal.py`; `terminal_id` attribution on `verkauf`/`tse_transaction`; the client locks unapproved devices and offers `/terminaldaten` to admins. No browser fingerprint is used (unstable and no hardware identity)
- [x] Restricted terminals without terminal data (2027-01-01): a device can be approved with only its name; `TerminalPublic.restricted` is derived from a missing `dsfinvk_terminal_id` (no new column). `require_full_access` in `python/dependencies.py` rejects TSE work (all `/tse` routes, `POST /verkauf`, `POST /verkauf/{beleg_nr}/storno`, `POST /abrechnung/tag`) with 403 for such a device; stock/order/master-data routes stay usable and requests without a device token remain unrestricted for scripts. The client hides the TSE pages and redirects them to `/bestellen`, skips the TSE status poll and shows a 10 s toast after login; `/terminaldaten` explains the restriction and lists "Zugriff" as `eingeschränkt`/`voll`. Editing the terminal data lifts or restores the restriction, approval by an admin stays required

## 🔴 Business-logic gaps (2026-10-28 audit)

Audit of `python/` against the Java POS (`../git/src/org/weltladen_bonn/pos/`). All seven functional gaps are closed; the TSE adapter itself is still untested without hardware. Sale-side TSE signing was not part of this audit and was closed separately (2026-11-01, see "Sale Workflow" above). `concepts/IMPLEMENTATION_PLAN.md` mirrors this list with the full Java references.

### #1 DSFinV-K export ✅ Done (2026-10-30)
- [x] Export the DSFinV-K modules the Java POS writes on every Tagesabschluss: `Stamm_Abschluss`/`Orte`/`Kassen`/`Terminals`/`Agenturen`/`USt`/`TSE`, `Z_GV_Typ` (Anfangsbestand, Umsatz, Pfand, PfandRückzahlung, Rabatt, Aufschlag, MehrzweckgutscheinKauf/-Einlösung) and `TSE_Transaktionen`, plus `index.xml` and the DTD (`python/business/dsfinvk_export.py`, column order and CSV formatting parsed from the official `index.xml`). `TSE_Transaktionen` only includes production receipts: rows with `training = TRUE` are filtered out (Java's time-window query in `DSFinVKCSV.java:921` does not filter them)
- [x] Downloadable ZIP per settlement: `GET /export/dsfinvk/{abrechnung_tag_id}`; `POST /abrechnung/tag` additionally appends the CSV rows to the year's folder `DSFINVK_EXPORT_DIR/<year>/` when configured (best-effort, like `writeIntoDSFinVKCSVFiles(id)` and Java `DSFinVKCSV.writeToCSV`: header written once per new year file, no ZIP on disk; 2026-12-23)
- [x] German legal export (KassensichV/DSFinV-K, GoBD retention); Stammdaten come from `DSFINVK_*` env vars
- The `Z_GV_Typ` buckets follow the Java SQL conditions; Pfand is recognised via the `pfand` master data (the API creates its sale lines in #2), Rabatt/Aufschlag/Gutschein via the special articles `RABATT1`/`RABATT2`/`ANPASSUNG`/`GUTSCHEIN`/`GUTSCHEINEINLOES`. Two deliberate fixes vs. Java: the opening balance is the first manual cash-in after the *previous settlement's* `kassenstand_id` (Java compares it to `beleg_nr = tag_id - 1`), and the first settlement exports all TSE transactions up to its time (Java's `id - 1` subquery yields none)
- Refs: `kasse/DSFinVKCSV.java`, `AbrechnungenTag.writeIntoDSFinVKCSVFiles()`. Implementation: `python/business/dsfinvk_export.py`, `python/routers/import_export.py`, hook in `python/routers/abrechnung_tag.py`, tests in `python/tests/test_dsfinvk.py` (6 tests)
- [x] `Terminals.csv` uses the single `DSFINVK_TERMINAL_*` env block, while sales carry `verkauf.terminal_id`: **done (2026-12-18)**, `slaves.csv` writes one row per `terminal` row (`dsfinvk_terminal_id`, `brand`, `modell`, `seriennr`); only the deployment-wide `DSFINVK_TERMINAL_SW_BRAND`/`_SW_VERSION` stay in `.env`

### #2 Sale auxiliary lines ✅ Done (2026-10-28)
- [x] Pfand auto-line: article whose product group has a `pfand` entry gets the deposit article as an extra position (`Kassieren.checkForPfand`, `queryPfandArtikelID`); Leergut/return uses negative quantity
- [x] Separate RABATT line per discount instead of folding it into the line price (`addRabattRow`, `artikelRabattierenAbsolut/Relativ`) and the Aufschlag/Preisanpassung variant (`preisanpassungArtikelID = 3`); per-line `rabatt_absolut` (positive discount, negative Aufschlag)
- [x] ✅ Receipt-level discount ("Rabatt auf Beleg"): `beleg_rabatt_relativ` on `POST /verkauf/`, one RABATT line per VAT rate (`belegRabattierenRelativ`); articles that already have a discount are excluded like Java
- [x] Gutschein-Einlösung as a sale position (`gutschein_einloesung_nr`/`_betrag` on `POST /verkauf/`, `gutscheinEinloesungHinzufuegen`, `maybeInsertEinloesungIntoGutschein`) instead of only the separate `POST /gutschein/{id}/einloesen`. Client (2026-12-21): the `KassierArtikel` row of the redemption has a delete icon that clears the redemption from the cart (`store.gutschein = null`) before booking; the balance is only reduced by `POST /verkauf/` and a second sale ("doppelt zur Zahlung") is rejected there against the current balance
- [x] ✅ Gutscheinnummer im Kassiervorgang (2026-12-21): `business/voucher_logic.peek_gutschein_nr` liest die nächste Nummer, ohne sie zu vergeben (`/warenkorb/hinzufuegen` nennt die `GUTSCHEIN`-Zeile deshalb schon "Gutschein Nr. N"); vergeben wird sie erst in `create_sale` (`next_gutschein_nr`), ein abgebrochener Vorgang lässt sie also frei. `GET /verkauf/{beleg_nr}` löst `gutschein_nr` auch für die Kaufposition auf (`gutschein_in_vd_id`), damit Warenkorb, Beleg (ESC/POS und PDF: "Gutschein Nr. N") und Verkäufe-Seite dieselbe Nummer zeigen. Nebenläufigkeit (2026-12-21): die Warenkorb-Zeile schickt ihre Nummer als Anspruch mit (`VerkaufDetailsCreate.gutschein_nr`), `create_sale` vergibt je Gutschein eine Nummer unter `VOUCHER_LOCK` und bricht mit 400 ab, wenn der Anspruch nicht mehr frei ist ("Gutscheinnummer N wurde inzwischen vergeben"), sodass keine Nummer zweimal auf Papier landet; `gutschein_offset` an `/warenkorb/hinzufuegen` nummeriert mehrere Gutscheine eines Warenkorbs fortlaufend, und ein Verkauf mit mehreren Gutscheinen verbraucht jetzt auch mehrere Nummern (vorher nur eine, wodurch die nächste Vergabe eine bereits benutzte Nummer wiederverwendet hätte)
- [x] Anzahlung/Anzahlungsauflösung positions are handled by #3 (done)
- Special articles are detected by `artikel_nr` (`RABATT1`, `RABATT2`, `ANPASSUNG`, `GUTSCHEINEINLOES`); a missing master-data article is a `400`. Discount lines carry `position = NULL` and the `rabatt_id`, like Java `addRabattRow`.
- Refs: `kasse/Kassieren.java`. Implementation: `python/business/sale_workflow.py` (`build_sale_details`), `python/routers/verkauf.py`

### #3 Anzahlung creation split ✅ Done (2026-10-28)
- [x] When a sale contains the Anzahlung article: split the paid amount across the basket's VAT rates (`Kassieren.anzahlungHinzufuegen`), zero `ges_preis` of all non-Anzahlung positions, keep the original prices in `anzahlung_details` (`maybeInsertIntoAnzahlung`), then create the `anzahlung` row; API input is `anzahlung_betrag` on `POST /verkauf/`
- [x] Anzahlungsauflösung in a normal sale: `anzahlung_aufloesen_nr` re-adds the open deposit's positions with their original prices and books a negative ANZAHLAUFLOES line plus `aufloesung_in_beleg_nr` (`AnzahlungAufloesDialog`, `maybeInsertAufloesungIntoAnzahlung`) instead of only `POST /anzahlung/{id}/aufloesen`; double resolution is rejected
- [x] Keep `POST /anzahlung` as the raw CRUD endpoint for scripts
- A sale cannot create and resolve an Anzahlung at the same time (`400`); `anzahlung_details` may hold negative original prices for discount lines.
- Refs: `Kassieren.anzahlungHinzufuegen`, `maybeInsertIntoAnzahlung`, `maybeInsertAufloesungIntoAnzahlung`. Implementation: `python/business/sale_workflow.py` (`apply_anzahlung`, `write_anzahlung`), `python/routers/verkauf.py`

### #4 Daily settlement invalidates month/year settlements ✅ Done (2026-10-28)
- [x] `POST /abrechnung/tag` deletes the `abrechnung_monat`/`abrechnung_jahr` rows (and their `_mwst` rows) covering the new settlement's `zeitpunkt` (`_invalidate_period_settlements`, mirroring `AbrechnungenTag.deleteAbrechnungIfNeedBe()`, called after the daily settlement is written) so the next `POST /abrechnung/monat|jahr` recreates them
- [x] Regression test: settle August, settle the month and year, add a backdated daily settlement in August, month and year must be due again (`test_backdated_daily_settlement_reopens_month_and_year`)
- Refs: `AbrechnungenTag.deleteAbrechnungIfNeedBe()`. Target: `python/routers/abrechnung_tag.py`

### #5 Zählprotokoll lifecycle ✅ Done (2026-10-28)
- [x] Allow counting *before* the settlement: `POST /abrechnung/tag` accepts `zaehlprotokoll` (kommentar + details) and inserts it after the settlement like `insertZaehlprotokoll(id)`; `POST /zaehlprotokoll` still requires an existing `abrechnung_tag_id`
- [x] Previous protocols of the same settlement are set to `aktiv = FALSE` before a new one is inserted (`setZaehlprotokollInactive`), mirroring Java's "deactivate old + insert new" edit; shared helper `insert_count_protocol`
- A `POST /zaehlprotokoll` without `abrechnung_tag_id` returns `400` (the nested field in the settlement payload is optional and its id is ignored)
- Refs: `AbrechnungenTag.insertZaehlprotokoll()`, `setZaehlprotokollInactive()`. Implementation: `python/business/count_protocol.py`, `python/routers/zaehlprotokoll.py`, `python/routers/abrechnung_tag.py`

### #6 `abrechnung_tag_tse` + TSE signature counter ✅ Done (2026-10-30)
- [x] Insert one `AbrechnungTagTse` row per settlement (all TSE status columns nullable when no device is present), as `insertTagesAbrechnung` always does; `tse_id` comes from the `TSE_ID` env var (Java `bc.TSE_ID`)
- [x] Store the signature counter *after* the export (the current TSE counter, `tse_client.get_signature_counter()`), not the previous value; an explicit `last_tse_sig_counter` in the request still overrides both the export start and the stored value for scripts/manual exports. Without a TSE the counter stays `NULL` (Java `lastSigCounter = null`), so nothing is re-exported
- [x] Add the TX-number fallback of `exportTSELog()`: when the sig-counter export returns no data, export from the previous settlement's last TX number + 1 (`_last_settled_tx_number`; starts at TX 1 instead of Java's TX 2 when no previous TX exists)
- [x] TSE status columns filled by the settlement (2026-11-10): `tse_client.status_values()` wraps `se_exportSerialNumbers`, `se_exportPublicKey`, `se_getSignatureAlgorithm` (ASN.1 OID → `ecdsa-plain-SHA*` name), `se_getTimeSyncVariant`, `se_getCertificateExpirationDate` plus display-only getters (unique/certification/firmware id, log memory, wear indicator, client/transaction counters); the certificate is picked from the `se_exportCertificates` tar by hex-serial prefix (Java `TSEUntar.exportCertificate`) and split at 1000 chars into `tse_cert_i`/`tse_cert_ii`. All columns stay `NULL` without a reachable TSE (Java stores NULLs when `tse.inUse()` is false); the DSFinV-K `tse.csv` reads the row
- Refs: `AbrechnungenTag.insertTagesAbrechnung()`, `exportTSELog()`, `WeltladenTSE.updateTSEStatusValues()`. Implementation: `python/routers/abrechnung_tag.py`, `python/business/settlement.py` (`_tse_status_row`), `python/utils/tse_client.py` (`status_values`); tests in `python/tests/api/test_abrechnung_tag.py` (row, current counter, no-TSE `NULL`, status values, explicit override, TX fallback) and `python/tests/unit/test_tse_client.py` (OID + serial parsing)

### #7 Training mode as a real mode ✅ Done (2026-10-30)
- [x] `TRAINING_MODE` now runs the whole API instance against a separate **persistent** training database (`TRAINING_DB_URL`, a MariaDB database; in-memory SQLite is rejected by `config.training_db_url()`), created from `models/tables.py` on startup and seeded with a short catalog (`python/business/training.py`). The catalog is seeded only when the sandbox has no articles yet, so a restart never wipes training data (`POST /training/reset` is the only reset). Persistence is required because training receipts are signed on the real TSE (transaction numbers and signature counters keep advancing), so their `tse_transaction` rows must survive restarts. This is stricter than the Java `tableForMode()` rerouting: every table - transactions *and* master data - is sandboxed, so editing articles/discounts/Pfand/VAT/orders in training cannot touch production
- [x] Production users are mirrored into the sandbox on startup and on reset (authentication + `user_id` foreign keys); `POST /training/reset` (admin, training mode only) clears the sandbox and reseeds
- [x] Seeded catalog covers the POS test cases: 0/7/19 % VAT, fixed and variable prices, a deposit article + a product group with Pfand, the special discount/voucher/deposit articles, and one active 10 % discount action. Variable-price sales use the new `VerkaufDetailsCreate.ges_preis` line total
- [x] TSE exports and the automatic DSFinV-K file writes are skipped in training; sales and stornos still sign the real TSE with `training=TRUE` and the `AVTraining^` prefix (written to the sandbox `tse_transaction`), and the DSFinV-K download endpoint works on sandbox data
- [x] The old `/training/verkauf` endpoints and the `training_*` table models are superseded by the sandbox database and were removed; the legacy Java tables are dropped by `migrations/05_drop_training_tables/` and `deployment/create_db.sql` no longer creates them
- [x] Sandbox is a persistent MariaDB database (2026-11-01): training receipts are signed on the real TSE (`training=TRUE`, `AVTraining^`), so their `tse_transaction` rows must survive restarts; `config.training_db_url()` rejects in-memory SQLite (`test_training_db_url_must_be_persistent`), and `python/README.md` documents the `weltladen_training` schema and grants
- Refs: `WindowContent.tableForMode()`, `MainWindow.isInTrainingMode()`. Implementation: `python/session.py` (engine selection), `python/business/training.py` (schema, user mirror, seed, reset), `python/routers/training.py` (status/reset), startup hook in `python/main.py`; tests in `python/tests/test_training.py`

### Minor divergences (opportunistic)
- [x] Voucher numbering: `gutschein_nr` is assigned by the backend for both the sale flow and `POST /gutschein`; clients can no longer pass a number. The single `gutschein_counter` row (`migrations/03_gutschein_counter/`) is seeded from `MAX(gutschein_nr)` and locked with `SELECT ... FOR UPDATE` until the transaction commits (`business/voucher_logic.next_gutschein_nr`), so concurrent creators cannot pick the same number. The global maximum is kept (production has no null-linked vouchers >= 200; the Java filter only excludes rows not linked to a sale position)
- [x] `create_verkauf` writes sale, details, VAT, voucher and Kassenstand in one transaction (single commit; the voucher and Kassenstand locks are held until it). A failing write rolls the whole receipt back (`test_failed_sale_rolls_back_everything`)
- [x] Special articles are detected by documented `artikel_nr` values (`RABATT1`, `RABATT2`, `ANPASSUNG`, `GUTSCHEINEINLOES`, `GUTSCHEIN`) instead of the Java `WindowContent` IDs; they match the production master data
- [x] Edge-case validation (2026-10-31): `POST /verkauf/` rejects a cash sale whose `kunde_gibt` is below the total (negative change), a client-set `storno_von` (stornos only via `POST /verkauf/{beleg_nr}/storno`, mirroring `HeutigeRechnungen.insertStornoIntoVerkauf`) and `gutschein_einloesung_betrag` without `gutschein_einloesung_nr` (was silently ignored). Attribution now always comes from the token: the payload `user_id` field of `VerkaufCreate` can no longer book a receipt for another user. Invalid `von`/`bis` dates on `GET /verkauf/` and `GET /bestellung/` are a `422` instead of a `500` (typed as `datetime` like `/kassenstand`). Covered by `test_sale_rejects_invalid_edge_cases` in `tests/test_integration.py`
- [x] Kassenstand reset suggestion (2026-10-31): `POST /kassenstand/zuruecksetzen/vorschau` returns the Java `KassenstandZuruecksetzenDialog` suggestion (`bc.sollMuenzKassenstand`/`sollScheinKassenstand` from `SOLL_MUENZ_KASSENSTAND`/`SOLL_SCHEIN_KASSENSTAND`). Instead of Java's two branches it reports both buckets as signed changes plus a signed `tausch` (notes↔coins), derived as `tausch = min(-need_notes, ceil_note(need_coins))` / `-floor_note(min(need_notes, -need_coins))`, so an under-filled drawer (negative `entnahme`) with a wrong coin/note split is covered and the target (100 € notes / 50 € coins) is always reached. Unknown denominations are a `400`, missing ones count zero (Java NPEs). Client guide: `docs/KASSENSTAND_UND_ABRECHNUNG.md`; tests in `tests/test_kassenstand.py` (fixtures + property test over drawer states)
- [x] Receipt printing (2026-11-27): `GET /verkauf/{beleg_nr}/escpos` returns the receipt as an ESC/POS byte stream (`business/receipt.py`, CP858, 31-char Font-B layout, VAT/payment/TSE block like `Quittung.printQuittungWithEscPos`). The client forwards the bytes to the localhost print agent (`../wlkclient/print-agent/`, CUPS raw passthrough or direct device write, switchable) only when the customer asks for a paper receipt; printing itself stays on the client. Shop header from `RECEIPT_NAME`/`RECEIPT_PHONE`/`RECEIPT_URL` plus `DSFINVK_NAME`/`STRASSE`/`PLZ`/`ORT`; TSE serial from `TSE_SERIAL` or the latest settlement row
- [x] Paperless receipt step 1 (2026-11-28): one shared `ReceiptDocument` is built from the sale and rendered both as ESC/POS and as an 80 mm PDF (`reportlab`; `segno` draws the DSFinV-K TSE QR code `V0;<clientID>;<processType>;<processData>;...;<signature>;<publicKey>`). Every sale and storno gets a random `secrets.token_urlsafe(32)` row in `verkauf_pdf` (migration `migrations/06_verkauf_pdf/`); `GET /quittung/{token}.pdf` renders the PDF without login with `no-store`, `noindex` and `no-referrer`. Still open: FTPS upload worker (done in step 2), retention cleanup and the `/aktuelle-quittung` QR display page
- [x] Shop data (2026-12-07): `GET /shop/` liefert Name/Adresse/Telefon/URL aus derselben Env-Quelle wie der Quittungskopf (`RECEIPT_NAME`, `DSFINVK_*`, `RECEIPT_PHONE`, `RECEIPT_URL`; `business/receipt.shop_lines`). Der Client nutzt den Namen für den Gruß auf dem Kundendisplay, damit der Shopname nicht doppelt gepflegt werden muss
- [x] Paperless receipt step 2 (2026-11-29): background **FTPS** upload worker in `business/receipt_upload.py` (started from the FastAPI lifespan, disabled in training/tests), using stdlib `ftplib.FTP_TLS` with explicit TLS (`AUTH TLS`, `PROT P`) and normal CA certificate validation; no SSH host keys/fingerprints. Uploads atomically (`.pdf.tmp` then rename), sets `uploaded_at`/`public_url`, is woken immediately after each sale/storno (`kick_upload_worker`; `RECEIPT_PDF_UPLOAD_INTERVAL` only controls retries), and deletes remote PDFs older than `RECEIPT_PDF_RETENTION_DAYS` once a day (via `MLSD`; skipped when unavailable). Config via `RECEIPT_PDF_FTPS_*`/`RECEIPT_PDF_PUBLIC_BASE_URL`; `RECEIPT_PDF_UPLOAD_FROM` prevents backfilling old/test receipts; a partial config aborts startup. Tests use a fake FTPS client; the real host is still to be verified
- [x] Paperless receipt step 3 (2026-11-29): `GET /aktuelle-quittung` serves an unauthenticated HTML page (h1 "Quittung hier herunterladen", QR `<img>` with `width:90%; max-width:300px`, receipt number, total and sale date/time above it) for a phone at the counter. It polls `/aktuelle-quittung/status` every 3 s; `/aktuelle-quittung/qr.svg?token=…` generates the QR server-side with `segno`. Only the displayed sale is shown, and only after `uploaded_at`/`public_url` are set (`pending`/`failed` otherwise); responses are `no-store`/`noindex`. The receipt is visible for `RECEIPT_QR_VISIBLE_SECONDS` (default 120) after the sale or "Online-Quittung"; then the page is completely black, status returns `hidden`, QR is 404 and print is 409. nginx restricts `^~ /aktuelle-quittung` to RFC1918/LAN ranges. Tests in `tests/api/test_aktuelle_quittung.py`
- [x] Paperless receipt step 4 (2026-11-29): `POST /aktuelle-quittung/print` queues a print of the displayed receipt; the logged-in POS client polls `/print-requests/next`, prints through its local agent and acknowledges `/print-requests/{nr}/done|failed`. The page shows "Online-Beleg derzeit nicht verfügbar" plus "Stattdessen Beleg drucken" on failure. `POST /verkauf/{nr}/online-quittung` points the display at any receipt, regenerating a missing/expired token (`displayed_at`, migration `migrations/07_verkauf_pdf_display/`); the Verkäufe tables get reprint/online buttons. Daily FTPS cleanup now also deletes the matching `verkauf_pdf` row. The page has a Screen Wake Lock button; `docs/AKTUELLE_QUITTUNG.md` covers LAN restriction, kiosk mode, charger/screen timeout, print fallback and retention. Tests in `tests/api/test_online_quittung.py` and the client suite
- [x] Paperless receipt, legal constraints (BMF FAQ `FAQ-steuergerechtigkeit-belegpflicht.html`, questions 5/6): the electronic receipt is always created and offered; paper is only an additional medium. `/aktuelle-quittung` shows the last displayed sale even when paper was printed, only publishes a QR once the PDF is downloadable, and on upload failure offers the "Stattdessen Beleg drucken" fallback through the POS print queue
- [x] Beleg naming (2026-11-29): a sale at the counter is a "Beleg", never a "Rechnung" — real invoices (paper, XRechnung/ZUGFeRD) will be a separate feature. `verkauf.rechnungs_nr` is now `beleg_nr` (`migrations/08_beleg_nr/`, incl. `rechnungs_nr_von/bis`, `anzahlung.anzahlung_in_rech_nr`/`aufloesung_in_rech_nr`, the index names and the RABATT2 article name "Rabatt auf Beleg"); API fields (`beleg_nr`, `beleg_rabatt_relativ`, `GET /kassenstand/?belege=true`), the printed "Belegnummer:" line and the client follow
- [ ] Price-tag export (`PreisschilderExport`, ODT templates) is client-side output. The ODT text exports are postponed: their Java templates still use jOpenDocument fields, so they need placeholder markers (`__TODAY__`, ...) first; `utils/odt.render_odt_template` already implements the replacement. The ODS spreadsheet exports are done (see Phase 7)

## 🟢 LOW PRIORITY - Utilities and Enhancements

### Phase 7: Data Import/Export, Validation, Auth

- [x] Import/Export Functionality - `import_bestellung_from_csv` imports positions (`artikel_id`/`stueckzahl`/`position`, rows grouped by order header) with validation; `import_artikel` maps all Artikel fields; CSV exports for artikel, abrechnung, bestellung (VK order list) and inventur (EK valuation, mirrors Java `writeInventur`); session dependency fixed (step 7)
- [x] ODS/Spreadsheet export (2026-11-17) - `python/business/template_export.py` fills the Java POS templates from `VORLAGEN_DIR` with `odfpy` (`utils/ods.py`: coordinate writes, row cloning from a model row, cell styles kept). `GET /export/bestellung/{bestell_nr}/ods?typ=` (`Bestellvorlage_<typ>.ods`: date, KW, positions), `GET /export/inventur/{bestell_nr}/ods` (`Inventur.ods`: headline, EK/VAT calculations like `BestellAnzeige.writeInventur`) and `GET /export/abrechnung/{tag|monat|jahr}/{id}/ods` (`Tages-/Monats-/Jahresabrechnung.ods`: date, number, totals, VAT per rate; the daily export adds stornos/retouren per rate, Entnahmen, the active Zählprotokoll with Soll/Kassenstand/Differenz/Bar-Einnahmen and the booking user's name in C1). Tests in `tests/api/test_spreadsheet_export.py`. Repeated template rows (`table:number-rows-repeated`) are indexed as the user sees them (split on demand, like LibreOffice/jOpenDocument), so the daily settlement keeps the template's fixed layout: 3 VAT rows + 1 blank per rate, then Storno/Retouren/Entnahmen, and a fixed 14-denomination count block with the balances below it; money cells without a template format reuse the template's currency style (2026-12-25). `FHZ` uses `Bestellvorlage_FHZ.ods`: it matches supplier + article number, writes only `Bestellmenge (Stk.)`, appends missing articles as a table and returns their list in `X-Missing-Articles` for the client modal (2026-12-04); supplier labels are compared with the shop's supplier name and short name after dropping everything but letters and digits, so the template's own spelling (`Welt\nPartner`, `Fairkauf Handelsk.`, `Sonnenglas`) still hits the row, and when no supplier matches the article number decides, which is unique in the template (2026-12-29). Client download button in the "Bestellungen ansehen" tab (2026-12-03, `LM`/`KHW`/`FHZ` → order endpoint, `IVT` → inventory endpoint) with a busy progress box; `utils/ods.py` deep-copies nodes without following odfpy's `parentNode`/sibling/`ownerDocument` links, which had copied the whole document per cell and made a 14-article export take ~1 minute (now ~0.5 s); the settlement ODS exports use the same busy box and dismissible toast (`lib/download.ts`, 2026-12-03); transient success notices across the client use the shared floating, dismissible `lib/Toast.svelte` (2026-12-04)
- [x] Automatic monthly/yearly settlements (2026-12-26) - the aggregation moved from the routers into `business/settlement.py` (`settle_month`, `settle_year`); `settle_finished_periods` runs at the end of `POST /abrechnung/tag` and settles every finished month (and past year) that is still open, like Java `AbrechnungenMonat.insertNewMonths` does when the settlement tabs open. The first daily settlement of a new month/year therefore closes the previous period; no cron job or timer needed. `POST /abrechnung/monat|jahr` remains for the current period and corrections. Tests: `tests/api/test_abrechnung_monat.py` (`test_finished_month_is_settled_automatically`), `tests/api/test_abrechnung_jahr.py` (`test_finished_year_is_settled_automatically`)
- [x] Settlement export archive + Lexware import file (2026-12-25) - every `GET /export/abrechnung/{kind}/{id}/ods` download is also written to `ABRECHNUNGEN_EXPORT_DIR` (`Tagesabrechnungen/<year>/<MM Monat>/`, `Monatsabrechnungen/<year>/`, `Jahresabrechnungen/`; download filename and archive name `<title>_<ABRECHNUNGEN_EXPORT_NAME>_<YYYY-MM-DD_hhmmss.0>.ods` (`ABRECHNUNGEN_EXPORT_NAME` defaults to the hard-coded `WL_Bonn`, like Java `Abrechnungen.export()`; the browser picks the download folder, so the server copy is the reliable one), best-effort and not in training mode). Daily settlements also get the Lexware Buchhaltung plus import file next to it (`<same name>.txt`, Java `AbrechnungenTag.writeLexwareCSVFile`): card payments, one revenue row per VAT rate (reduced below 14 %) and the cash takings, zero rows omitted; semicolon-separated, quoted text, decimal comma, ISO-8859-1, header row. Metadata from the `LEXWARE_*` env vars via `config.lexware()` (defaults = Java `config.properties`). Written automatically, not only on download: `POST /abrechnung/tag` writes the new settlement (`write_settlement_export`), the closing `Tagesabschluss` Kassenstand booking rewrites it with the cash row (`refresh_last_settlement_export`), month/year settlements when created; the client starts the ODS download of the new Tagesabrechnung automatically when the reset dialog closes. Tests in `tests/api/test_spreadsheet_export.py`
- [x] Produktbilder aus den Lieferanten-Shops (2026-12-28) - `scripts/download_images.py --lieferant ep|gepa|globo|wp|frida|ftc|lul --user <name>` holt über `/artikel/?lieferant_id=&offset=&limit=` (vorhandene Pagination, keine API-Änderung nötig) alle Artikel eines Lieferanten und lädt das größte verfügbare Bild: EP/GEPA über die Magento-Suggest-API (EP: `/cache/<hash>/` aus der Thumbnail-URL entfernen = Original; GEPA: Query-Parameter entfernen), Globo über die Shopware-5-Suche (`og:image` der Detailseite, sonst Produktkachel ohne `_200x200`), wp über Shopifys `search/suggest.json` (`width=2048`), Frida Feeling und FairTradeCenter Breisgau über die JTL-Suche `<index.php?qs=<nr>>` (exakter Treffer leitet auf die Produktseite um, `og:image`; Frida mit SKU-Prüfung und `/lg/` → `/xl/`, FTC ohne SKU-Prüfung, weil die Größenvarianten in unserer DB eigene Nummern haben, und mit `lg` = 1000x1000 als größtem Bild), legal&lecker über die Gambio-Suche (`advanced_search_result.php?keywords=`; die `info_images`-Dateinamen beginnen mit der Artikelnummer, `original_images` ist davon die größte Variante; deckt als Alias auch Libera Terra (`LT`) und die `LT…`-Nummern von CTM ab), Bingenheimer Saatgut über Magento-GraphQL (`/de/graphql`, Produktsuche per SKU; Shop-SKU ist die reine Sortennummer, unsere DB-Nummern tragen zusätzlich den Verpackungscode des Handels `N`/`U`/`NSO` ohne die Stückzahl, z. B. `K61N` aus `K61 N05`, daher wird vor dem Lookup der Suffix abgeschnitten). Ablage als `<artikel_id>.<ext>` in `IMAGES_DIR`, vorhandene Bilder werden übersprungen (`--test` bricht nach 10 Bildern ab). Die alten PHP-Proxys und `shop.weltpartner.de`-Pfade aus `../wlobs` funktionieren nicht mehr; nicht mehr im Shop gelistete Artikel bleiben ohne Bild
- [ ] ODT text exports (postponed) - `PreisschilderExport` (price tags) and Quittung use jOpenDocument fields in their templates. Rework the templates to placeholder strings and use `utils/odt.render_odt_template` (already implemented and tested); same for any future text document. When the price tags are built: show `menge` in g/ml, but kg/l from 1000 upwards (`utils/einheiten.anzeige`, like the receipt)
- [x] FHZ-Vorlage einlesen (2026-12-30) - `python/business/fhz_import.py` parst `Bestellvorlage_FHZ.ods` (dieselbe Datei, die der Bestellexport füllt): `fhz_layout` findet den Header über die Labels (geteilt mit `template_export`, `ods.row_text` liefert die Zelltexte), `parse_fhz_template` liest je Artikel Lieferant, Artikel-Nr., Bezeichnung, Menge/Einheit/Verpackung, Herkunft, VPE, `je Einheit` (empf. Endverkaufspreis), MwSt, Bio/vegan, Bestandsortiment, `nicht lieferbar`, Anmerkungen und den Blockpfad aus den Überschriften in Spalte "Bezeichnung" (Hinweis, keine belastbare Hierarchie: die Datei ist handgetippt, `Alkoholische Getränke > Rotwein > Südafrika` vs. `Rosé > Südafrika`). **Durchgestrichene Schrift ist auslesbar**: `style:text-line-through-style` steht je nach Zelle im Zellstil, im Absatzstil oder im Text-Span (`_Stricken` löst die Stil-Parent-Kette auf, Attribute über `TextProperties`); ausgewertet werden nur Bezeichnung und Artikel-Nr., denn durchgestrichene Preise bedeuten "Fest-Rabatt"/"nur komplette VPE" (30 solche Zeilen) und nicht Auslistung. In der aktuellen Vorlage sind 109 Artikel durchgestrichen, davon 98 mit Anmerkung "nicht mehr im Sortiment", der Rest "Preis freibleibend", "z.Zt. nicht lieferbar", "Saisonprodukt", "wg. hoher Kakaopreise …". Tests: `tests/unit/test_fhz_import.py`
- [x] FHZ-Import: Plan und Anwenden (2026-12-30) - `plan_import` matcht die Vorlagenzeilen wie der Export (Lieferant normalisiert + Artikel-Nr., sonst Nr. allein) und liefert je Zeile einen Status (`unveraendert`/`geaendert`/`neu`/`konflikt`/`auslisten`/`ignoriert`) mit Feld-Diffs (`empf_vk_preis` = Packungspreis, `vk_preis` = Preis ÷ `setgroesse`, `menge` = Vorlagenmenge ÷ `setgroesse`, dazu `einheit`, `vpe`, `herkunft`, `lieferbar` bei „nicht lieferbar“) und Hinweisen (Vorlagenname weicht ab = nur melden, Einheit fehlt, Preis fehlt). Durchgestrichene Zeilen werden `auslisten` (`beliebtheit = -1`), bereits ausgelistete nur gemeldet; Dubletten blockieren nur ihre eigenen Zeilen (identische Kopien werden übersprungen), Pfandzeilen und durchgestrichene neue Artikel werden ignoriert. `apply_plan(session, zeilen, freigaben)` schreibt nur freigegebene Zeilen und nutzt dafür `routers.artikel.create_artikel`/`update_artikel` (Versionslogik, Preis-Historie bleibt); neue Artikel brauchen `lieferant_id`/`produktgruppen_id` in der Freigabe, Fehler einer Zeile stoppen den Rest nicht. Tests: `tests/unit/test_fhz_plan.py`
- [x] FHZ-Preisänderungs-Import: Endpunkte, Snapshot, Skript, GUI (2026-12-30) - `POST /import/fhz/vorschau` (admin, ODS-Upload → Plan als JSON mit `hash`, `zeilen`, `verschwunden`, `zusammenfassung`, schreibt nichts) und `POST /import/fhz/anwenden` (gleiche Datei + `hash` + `freigaben`/`auslisten` als Formularfelder; fremde Datei → 400). `scripts/fhz_preisimport.py --fhz <datei> --user <admin> [--apply] [--produktgruppe ID]` zeigt den Plan und übernimmt mit `--apply` alle Preis-/VPE-/Mengen-/Einheitenänderungen und Auslistungen; neue Artikel nur mit bekannter Produktgruppe. Client-Seite `/artikel/preisimport` (Sidebar-Eintrag "Preisimport", nur admin): Datei wählen, Vorschau, Tabelle mit Häkchen (Änderungen/Auslistungen vorausgewählt, Umschalter "nur Änderungen zeigen"), Lieferant- und Produktgruppen-Auswahl für neue Artikel, "N Zeilen übernehmen" mit Toast. Anleitung inkl. Checkliste: `docs/FHZ_PREISIMPORT.md` (Skript und Wizard sind zwei Eintrittspunkte in dieselbe Serverlogik, jedes kann allein den ganzen Lauf machen). Zwei neue Tabellen (Migration `migrations/12_fhz_import/`, auch in `deployment/create_db.sql` und `docs/DATABASE.md`): `fhz_vorlage_zeile` = Snapshot der zuletzt übernommenen Vorlagenzeilen (Artikel, die still aus der Liste verschwinden, erscheinen als `verschwunden` und können ausgelistet werden; Vergleich über die Artikel-Nr., damit Versionierungen nicht stören) und `fhz_produktgruppe` = gelernte Zuordnung FHZ-Blockpfad → `produktgruppe`. Snapshot wird geschrieben, sobald eine Datei mit mindestens einer Freigabe übernommen wird. Noch offen: Preisschilder-Export der geänderten Sortimentsartikel (ODT-Export zurückgestellt) und Konfliktauflösung direkt im Wizard (doppelte Artikel-Nr. müssen vorher im Artikel-Editor korrigiert werden). Tests: `tests/unit/test_fhz_plan.py`, `tests/api/test_fhz_import.py`
- [x] Search and Filter Enhancements - complete for all list endpoints
- Catalog: `artikel` (aktiv_only, search_string over name/shortname/number/origin/barcode, barcode, artikel_nr, artikel_name, lieferant_id, produktgruppen_id), `lieferant` and `produktgruppe` (aktiv_only, search_string, name/parent filters), `mwst` (search_string) - already present, now documented as the pattern
- `rabattaktion`: search_string (Aktionsname), `artikel_id`/`produktgruppen_id`, `current_only` (running now), typed `von`/`bis`, `exclude_deleted`. Fixed a bug where open-ended actions (`bis IS NULL`) vanished from the default list (Java keeps them: `bis != von OR bis IS NULL`)
- `bestellung`: `typ` filter (validated against LM/KHW/IVT/FHZ) on top of the existing `von`/`bis`, plus `search_string` matching the articles of the order's positions (name or number, all space separated terms must occur in the same article)
- `kassenstand`: `von`/`bis` on `buchungsdatum` (plus the existing `belege` filter)
- `anzahlung`: `anzahlung_in_beleg_nr` / `aufloesung_in_beleg_nr`
- `zaehlprotokoll`: `abrechnung_tag_id` on the list endpoint
- `tse/transaction`: `beleg_nr` filter and bounded `limit`
- `users`: `role`, `active`, `search_string`, sorted by username
- Sorting: `verkauf` already had `desc`; settlement lists (`abrechnung/tag|monat|jahr`) can now be sorted newest-first with `desc=true`
- Pagination: every list endpoint now uses `offset` + `limit` with `limit <= 100` (TSE list was unbounded before)
- Covered by tests/test_filters.py (all new filters, the open-ended Rabattaktion regression, settlement ordering, invalid type rejection)
- [x] Validation Framework - model-level constraints on all numeric inputs where negatives/zero are invalid (Artikel, Rabattaktion, Verkauf.kunde_gibt, Kassenstand, Gutschein, AnzahlungDetails, ZaehlprotokollDetails, Mwst 0-1, BestellungDetails.stueckzahl, ZaehlprotokollDetails, User role); `ensure_*` helpers in `utils/validation.py` are used for the rules models cannot express: cross-field Rabattaktion rules (quantity discount needs a threshold, `bis > von`, merged state on PATCH), CSV import values (negative prices, `ek_rabatt` outside 0-1) and voucher amounts. Future dates need no rule (only Rabattaktion may start in the future, timestamps are server-set). Covered by tests/test_validation.py
- [x] Authentication and Authorization System (per-user accounts, login auditing, transaction attribution) - HIGH PRIORITY
  - Models + login/logout/refresh/me + user CRUD exist; `GET /auth/anmeldungen` (admin only) exposes the login audit
  - All data endpoints (reads included) require a logged-in user; only `/auth/login` is public
  - `require_user` enforced on all transaction create/mutate endpoints (step 4 enforcement follow-up)
  - `user_id` now populated from auth token in all transaction create endpoints (step 4 follow-up)
  - logout/me/refresh read the token from the Authorization header; logout invalidates the token (step 4)
  - Admin endpoints require a JWT for an active user with role `admin`; the shared `ADMIN_TOKEN` stopgap was removed
  - Failed logins are rate limited (5 per minute per client and username)
  - Password hashing switched to bcrypt; JWT switched to PyJWT (step 4)
  - SQL migration script created in migrations/02_user_auth/ (step 4)
  - user_id columns added to all 8 transaction table models (step 4)
- [x] Transport security (HTTPS on LAN) - documented in python/README.md (step 7)

---

## 🧱 Separation of Concerns (planned)

The `routers/` + `business/` split exists, but the layers still leak. Full findings, target layering and rationale: `concepts/IMPLEMENTATION_PLAN.md`, section "Separation of Concerns".

- [x] **1. Domain errors instead of HTTP errors** (2026-10-31): `python/business/errors.py` (`DomainError` = 400, `NotFoundError` = 404) replaces `fastapi.HTTPException` in `cash_register.py`, `sale_workflow.py`, `storno_logic.py`, `voucher_logic.py`, `dsfinvk_export.py`; `main.py` maps them to `{"detail": ...}` with the same status codes, so API behaviour is unchanged. Tests for those modules expect `DomainError`
- [x] **2. Thin routers** (2026-10-31): `POST /verkauf/`, `POST /verkauf/{nr}/storno` and `POST /abrechnung/tag` now only parse → call → serialize. New use cases: `sale_workflow.create_sale`, `storno_logic.storno_sale`, `business/settlement.py` (`create_daily_settlement`, `last_settlement`, `invalidate_period_settlements`). The `bearer_scheme`/`decode_token` detour in `abrechnung_tag.py` and `gutschein.py` is gone (the use case gets `user_id` from `require_user`); `POST /gutschein/{id}/einloesen` already delegated to `voucher_logic.redeem_voucher`
- [x] **3. One transaction per use case** (2026-10-31): `create_daily_settlement` flushes between its steps (settlement row, VAT rows, TSE status row, month/year invalidation, count protocol) and commits once with rollback on failure — no partial settlement (`test_failed_settlement_rolls_back_everything`). `insert_count_protocol` and `invalidate_period_settlements` no longer commit internally; `POST /abrechnung/monat|jahr` also commit once. Explicit `with session.begin():` is not usable because `require_user` has already autobegun the request transaction, so the pattern is flush/commit/rollback. The storno's TSE row stays a separate best-effort commit (the signature needs the committed receipt number)
- [x] **4. Split tables from schemas** (2026-10-31): `python/models.py` became the package `python/models/` (`tables.py` = `table=True` classes + column bases + `BESTELLUNG_TYPEN` + UTC datetime listeners, `__init__.py` re-exports them) and `python/schemas/__init__.py` holds the 58 DTOs (one-way import: schemas → models.tables). Routers/business/tests import DTOs from `..schemas`. Response assembly is centralised in `python/schemas/serializers.py` (`verkauf_public`) instead of three copies of the `model_dump()`/article-merge block in `routers/verkauf.py`
- [x] **5. Shared list helper** (2026-10-31): `python/utils/pagination.py` `paginate(session, selection, offset, limit, *order_by)` replaces the duplicated `offset`/`limit`/`order_by` tails in all 18 list endpoints (single- and multi-column sorting, no order for the master-data lists)
- [x] **6. Settings module** (2026-10-31): `python/config.py` is the only place that reads environment variables (`env()` plus named accessors for training mode, DB URL, auth secret/TTL, CORS, TSE and DSFinV-K export dir) and the only `load_dotenv()` call; `session.py`, `main.py`, `utils/auth.py`, `utils/tse_client.py` and the business modules import it. Reads stay on access, so runtime changes still apply
- [x] **7. Repository layer only where it pays** (2026-10-31): `python/repositories/__init__.py` with the five queries used by more than one service — `latest_kassenstand` (optionally `FOR UPDATE`), `open_receipt_range`, `sales_between`, `voucher_rows` (optionally `FOR UPDATE`) and `storno_of`. Everything else stays a plain `session.get`/`select`; no per-table repository classes
- [x] **8. Test re-alignment** (2026-11-01): `python/tests/unit/` = domain/service tests calling business functions directly (no `TestClient`, no app import, 151 tests); `python/tests/api/` = contract tests through `TestClient` (status codes, payloads, auth, filters, CORS, 124 tests). Mixed modules (`mwst`, `pfand`, `kassenstand`, `auth`, `dsfinvk`, `training`, `verkauf_storno`) were split along that line; both dirs are packages so identical basenames do not collide; still 275 tests, all green

Steps 1-3 are what the "Proper separation of concerns" criterion below means; 4-8 are hygiene.

---

## 📚 Documentation Tasks

- [x] API Documentation Enhancement (2026-11-17) - `docs/API.md` is the hand-written overview (base URL incl. the `/api` nginx prefix, authentication, error format, pagination/filter conventions, endpoint groups); `docs/API_REFERENCE.md` documents all 125 operations with parameters, request bodies, responses and access level, generated from the OpenAPI schema by `docs/generate_api_reference.py`. `/docs` and `/redoc` remain available
- [x] Code Documentation (2026-11-17) - every module and every function in `python/routers`, `python/business`, `python/models`, `python/schemas`, `python/utils` and `python/repositories` has a docstring; endpoint docstrings double as OpenAPI descriptions
- [x] Migration Documentation (2026-11-17) - `docs/MIGRATION_JAVA_TO_API.md`: what changes, prerequisites, freeze/backup, schema migrations 01-05, accounts, configuration, sandbox dry run, cutover, TSE, behavioural differences, script automation, rollback, verification checklist
- [x] Setup and Deployment - dev/prod start and auth in `python/README.md`; `deployment/README.md` has the fresh-install guide (Ubuntu packages, MariaDB users, `deployment/create_db.sql`, venv/.env, bootstrap admin password), the systemd units (`wlkserver.service`, `wlkserver-training.service` + `wlkserver-backup.timer`), TLS via the internal CA (`make_tls_cert.sh`), the same-origin nginx site (`nginx-wlkserver.conf`) and the backup/restore procedure (`backup_db.sh`). Script-automation rules are documented in `concepts/IMPLEMENTATION_PLAN.md` (Phase 7.4)
- [x] Database Schema Documentation (2026-11-17) - `docs/DATABASE.md`: conventions (append-only bookkeeping, article versioning, money/VAT/timestamp rules, special articles, training), all 28 tables with columns, types, defaults, primary keys and foreign keys, generated from `deployment/create_db.sql` by `docs/generate_db_reference.py`

---

## 🧪 Testing Tasks

### MariaDB run

- [x] Die Suite gegen `kasse_test` ist grün (2026-12-30) - nachdem `kasse_test` aus dem aktuellen `deployment/create_db.sql` neu gebaut wurde (vorher fehlten `artikel.kommentare`, `user.fontscale`/`sidebar_collapsed` und die `fhz_*`-Tabellen, daher `Unknown column ...`), laufen `tests/api` und `tests/unit` auf MariaDB durch; die SQLite-Suite ohnehin. Ein echter Fund dabei: `business/settlement.py` sortierte Abschlüsse nur nach `zeitpunkt`, und MariaDB speichert `TIMESTAMP` sekundengenau - zwei Abschlüsse in derselben Sekunde hatten keine stabile Reihenfolge (`test_filters.py::test_settlement_lists_can_be_sorted_newest_first` fiel allein aus, im Dateikontext nicht). Jetzt ist `id` zweites Sortierkriterium. Wichtig für künftige Läufe: nie zwei pytest-Prozesse gleichzeitig gegen `kasse_test` laufen lassen, sonst truncaten sie sich gegenseitig die Tabellen und es entstehen Dutzende scheinbarer Fehler

### Unit Tests

Test layout (step 8): `python/tests/unit/` holds domain/service tests that call business functions directly (no `TestClient`, no app import), `python/tests/api/` holds endpoint contract tests through `TestClient`. Mixed modules were split along that line.

- [x] `test_mwst.py`
- [x] `test_pfand.py`
- [x] `test_phase2_smoke.py`
- [x] `test_phase3_smoke.py`
- [x] `test_phase4_smoke.py`
- [x] `test_phase5_smoke.py`
- [x] `test_kassenstand.py`
- [x] `test_gutschein.py`
- [x] `test_anzahlung.py`
- [x] `test_abrechnung_tag.py`
- [x] `test_abrechnung_monat.py`
- [x] `test_abrechnung_jahr.py`
- [x] `test_zaehlprotokoll.py`
- [x] `test_bestellung.py` (incl. positions/details)
- [x] `test_tse.py`
- [x] `test_auth.py`
- [x] `test_vat_calculator.py`
- [x] `test_verkauf_storno.py` (storno flow)
- [x] `test_sale_workflow.py`
- [x] `test_storno_logic.py`
- [x] `test_tse_signing.py` (DSFinV-K process data format, training prefix)
- [x] `test_import_export.py`

### Integration Tests

- [x] Complete workflows (`test_integration.py`: sale → kassenstand → Tagesabschluss → Monat → Jahr; EC sale without cash)
- [x] Cross-entity relationships (Gutschein sale + Anzahlung reversed by storno; Bestellung positions reference Artikel)
- [x] Concurrent operations (4 parallel sales produce distinct receipts and a consistent running Kassenstand)

### Test Coverage Target

- [x] Achieve 80%+ coverage (measured 90% on 2026-10-27, 238 tests passing)

---

## 🔎 Parity Audit 2026-10-22 (completed)

The imported low-priority endpoint ideas were checked against the Java POS (`../git/src/org/weltladen_bonn/pos/`) and the open items were updated accordingly:

- **Removed as not needed** (no Java equivalent, so no parity value):
  - per-sale installments lookup (`GET /anzahlung/verkauf/{beleg_nr}`) - `AnzahlungAufloesDialog` starts from the open installments grouped by `anzahlung_in_beleg_nr`; `/anzahlung/offen` + `/{id}/details` + `GET /verkauf/{beleg_nr}` already cover the flow.
  - per-date/per-period settlement lookups (`/abrechnung/tag/heute`, `/abrechnung/tag/{date}`, `/abrechnung/monat/{jahr}/{monat}`, `/abrechnung/jahr/{jahr}`) - `Abrechnungen.java` only shows paginated lists of all settlements; the list endpoints already return the date/month/year.
  - balanced-protocol validation for zaehlprotokoll - not a Java feature: `ZaehlprotokollDialog` shows the difference to the target balance and accepts any count after confirmation; the difference is explained via `kommentar`.
- **Fixed real gap**: Bestellung positions - no API path wrote `bestellung_details`, so orders had no positions. Positions are now embedded in POST/PATCH (`details`) and returned by `GET /bestellung/{bestell_nr}`; separate position endpoints are not needed because the Java POS always saves the whole order at once.
- **Fixed by integration tests (2026-10-24)**: `GET /anzahlung/offen` kept resolved installments because the table is append-only (now matches Java `HAVING COUNT(*) = 1`); concurrent sales could overwrite each other's Kassenstand balance (now serialized with a process lock + `SELECT ... FOR UPDATE`).

The remaining imported items are quality/production tasks, tracked below.

---

## 🏭 Production Readiness Findings (2026-10-22)

- [x] **Integration against a real MariaDB** (2026-11-17) - `python/tests/conftest.py` switches to MariaDB when `TEST_DATABASE_URL` is set (refuses a database name without `test`, `create_all(checkfirst=True)` keeps an existing schema's real DDL) and truncates all tables before each test; `deployment/create_test_db.sh` creates `kasse_test` as root from the canonical schema (NOT `../git/mysql/generateDB.sql`, which lacks migrations 01-05) with the test/training database section stripped, and `python/run_tests_mariadb.sh` runs the suite (asks for the `kassenadmin` password). Full suite green on both backends (333 passed each). Findings: `DELETE /bestellung/{nr}` deleted the parent before its detail rows (SQLite hid the FK violation) - `_delete_details` now bulk-deletes; a storno unit test inserted a `Gutschein` before its sale detail in one flush; 18 tests relied on SQLite's disabled FKs via the model defaults `lieferant_id=1`/`produktgruppen_id=8` - the new `master_data` fixture seeds those rows.
- [x] MariaDB concurrency test (2026-11-21) - `tests/api/test_concurrency.py` (skipped without `TEST_DATABASE_URL`) runs 4 parallel sales and 4 parallel voucher issuances, each request on its own MariaDB connection, with the in-process `KASSENSTAND_LOCK`/`VOUCHER_LOCK` monkeypatched away: only the row locks may serialize them (distinct receipts, balance 140, voucher numbers 200-203). A direct test holds `SELECT ... FOR UPDATE` on the latest `kassenstand` row and asserts a second connection times out (`innodb_lock_wait_timeout=1`), then succeeds after rollback - verified to fail when `with_for_update()` is removed. The SQLite concurrency test in `test_integration.py` still covers the single-process case.
- [x] **Frontend readiness** - CORS is configured in `python/main.py` (`CORS_ORIGINS` env var, defaults to the SvelteKit dev server on port 5173); `GET /bestellung` has a date filter. Keep the OpenAPI schema stable for the generated client.
- [x] **Training mode** - `TRAINING_MODE` + `TRAINING_DB_URL` run the whole API instance against a separate persistent sandbox database (schema created from `models/tables.py`, production users mirrored, short catalog seeded only when the sandbox is empty, `POST /training/reset` clears and reseeds); a restart never wipes training data. In-memory SQLite is rejected: training receipts are signed on the TSE, so their rows must survive restarts. Every table is sandboxed, including master-data edits, which the Java POS `training_*` tables did not cover. TSE exports and automatic DSFinV-K writes are skipped (audit #7).
- [x] **Deployment** (2026-11-17) - setup, HTTPS and auth are documented in `python/README.md` and `deployment/README.md` (nginx/TLS/backups included); the Java-POS migration guide is `docs/MIGRATION_JAVA_TO_API.md` and the schema reference is `docs/DATABASE.md`.
- [x] **Same-origin deployment behind nginx** (2026-11-17, client runtime 2026-12-07: **Bun**) - Der Client läuft als eigenständiger Bun-Server (`@sveltejs/adapter-bun`, `bun run build` → `bun ./build`) auf `127.0.0.1:3000` und liefert Seiten, Assets und die `/api`-Proxy-Route (Cookie → Bearer-Token); `deployment/nginx-wlkserver.conf` proxiet alles dorthin und terminiert TLS mit der internen CA, `deployment/wlkclient.service` startet den Bun-Server. `/api` darf nicht direkt auf `127.0.0.1:8000` zeigen (sonst 401), nur `/aktuelle-quittung` geht direkt an die API. `deployment/wlkserver.service` now binds localhost with `--root-path /api`; `deployment/make_tls_cert.sh` creates the internal CA and server certificate (SAN for hostname/IP); `deployment/backup_db.sh` plus `wlkserver-backup.service`/`.timer` dump the DB daily with retention. `deployment/README.md` documents steps 6 (nginx/TLS/client build/firewall) and 7 (backups, including the separately backed-up `.env`/TSE secrets) plus the client-side name resolution of `wlk.example.lan` with `dnsmasq` (router as DHCP/DNSv6 source, IP fallback via the certificate SAN). CORS now only matters for the Vite dev server.
- [ ] **Script automation (planned)** - future cron/scripts (price changes, supplier article imports, settlement creation) call the API over the same-origin nginx URL; CORS is irrelevant for them. They authenticate via `POST /auth/login` with a dedicated service account (visible in the `anmeldung` audit), verify the internal CA, re-login on `401`, and check state (`GET /abrechnung/monat/offen`, `GET /abrechnung/jahr/offen`) before creating because `POST`s are not idempotent. Kassenstand writes require a single API worker (process lock) or rely on `SELECT ... FOR UPDATE` in MariaDB.

---

## 🎯 Final Success Criteria Checklist

### Core Functionality

- [x] Most database tables have corresponding models and endpoints (Phase 1-5)
- [x] All database tables have models (training tables now have core sale endpoints)
- [ ] All business logic from Java POS ported (Phase 6) - all 2026-10-28 audit gaps (#1-#7), the edge-case validation pass and the ODS spreadsheet exports are done; open are the ODT text exports (price tags, receipt; templates need placeholder rework), the client-side Preisschilder export and the untested TSE hardware adapter
- [x] Comprehensive validation and error handling (Phase 7) - model constraints + wired `ensure_*` helpers (see Validation Framework)
- [x] Per-user accounts with login auditing (Phase 7.4) - models + endpoints + migration + enforcement complete
- [x] Transaction attribution via user_id (all 8 transaction tables have the column; populated from token where present) (step 4 follow-up)
- [x] Proper separation of concerns (steps 1-3 of "Separation of Concerns" done; steps 4-7 are optional hygiene)

### Quality Assurance

- [x] 80%+ test coverage (90% achieved)
- [x] All endpoints documented (`docs/API_REFERENCE.md`, generated from the OpenAPI schema)
- [x] All code documented (module and function docstrings across routers, business, models, schemas, utils)

### Documentation

- [x] Complete API documentation (`docs/API.md` + `docs/API_REFERENCE.md`)
- [x] Migration guide (`docs/MIGRATION_JAVA_TO_API.md`)
- [x] Setup instructions (`deployment/README.md`, `python/README.md`)

### Production Readiness

- [ ] Working integration with existing database
- [ ] Ready for frontend client development
- [ ] Ready for production deployment (concurrent Kassenstand updates are serialized per process; multi-worker setups rely on `SELECT ... FOR UPDATE`)

---

## 📊 Summary Statistics

### Models Status
- **Models Implemented**: 35+ table models (Phase 1-5 + User + Anmeldung + training tables)
- **Models Missing**: none (training tables have core sale endpoints, see `/training`)

### Endpoints Status
- **Routers Implemented**: 19 routers (incl. auth, users, import_export)
- **Phase 1-5 endpoints**: implemented; the optional per-date/per-period lookup and balanced-protocol items were dropped as not needed for Java parity (see "Parity Audit")
- **Phase 6/7**: main sale/storno/settlement flows wired; per-user auth enforced on all endpoints, admin operations require the `admin` role (shared `ADMIN_TOKEN` removed)

### Business Logic Status
- **Business Logic Ported**: CRUD + settlement aggregation + VAT/sale-workflow/storno/cash-register modules wired into the endpoints; VAT module is Java-parity checked and fully tested
- **Business Logic NOT wired**: TSE hardware (adapter untested)
- **Remaining Java logic**: only the untested TSE hardware adapter and the ODT text exports (price tags/receipt; postponed until their templates use placeholder markers); audit gaps #1-#7, the edge-case validation pass and the ODS exports are closed

### Testing Status
- **Test Files**: 43, split into `tests/unit/` (176 domain/service tests) and `tests/api/` (177 contract tests; 3 of them need `TEST_DATABASE_URL`)
- **Test Coverage**: 90% measured with pytest-cov (target 80% achieved)

---

## 🚀 Recommended Next Steps

1. **Real database validation**: done (2026-11-17, full suite green on `kasse_test`); concurrency with only the DB row locks is covered by `tests/api/test_concurrency.py` (2026-11-21)
2. **Frontend readiness**: CORS is configured via `CORS_ORIGINS` (defaults to the SvelteKit dev server); keep the OpenAPI schema stable
3. **Integration tests**: done in `test_integration.py` (workflows, cross-entity effects, concurrent sales); MariaDB row-lock concurrency in `test_concurrency.py`
4. **Coverage**: target 80%+ reached; remaining gaps: tse_client.py 44%, users 33%, rabattaktion 33%
5. **Validation**: done (model constraints + `ensure_*` helpers wired, see Validation Framework)
6. **Remaining business logic**: none from the 2026-10-28 audit, the edge-case validation pass or the ODS exports; open are the untested TSE hardware adapter and the postponed ODT text exports (see "Business-logic gaps")
7. **Training mode**: the sandbox database covers every operation; run the second instance via `deployment/wlkserver-training.service` (sets `TRAINING_MODE=1`, port 8001, uses `TRAINING_DB_URL` from `.env`)
8. **Import/Export**: CSV exports for Bestellung and Inventur exist; ODS exports for orders, inventory and settlements are implemented (`GET /export/.../ods`, templates in `VORLAGEN_DIR`). ODT text exports wait for the placeholder rework
9. **Documentation**: done (2026-11-17): `docs/API.md`, `docs/API_REFERENCE.md`, `docs/DATABASE.md`, `docs/MIGRATION_JAVA_TO_API.md`, docstrings, `deployment/README.md`
10. **Zeitzonen-Fix (2026-12-13)**: Migration 01 lief in einer MariaDB-Session mit `SYSTEM`-Zeitzone (Europe/Berlin) und hat die Zeitstempel zweimal verschoben — einmal beim Schreiben der berechneten UTC-Werte, einmal beim `ALTER TABLE ... MODIFY TIMESTAMP`. Jetzt setzen **beide** Schritte die Session auf `+00:00` (`migrate_datetime_to_timestamp.py` und `datetime_to_timestamp.sql`); Ergebnis: Dump `17:14:45` (CET) → `16:14:45` UTC, Dump `12:09:02` (CEST) → `10:09:02` UTC. Die lokale DB-Kopie wurde repariert und gegen den Live-Dump geprüft (61463 Verkäufe, 0 Abweichungen).

---

*This TODO list reflects the current implementation state as of 2026-11-17 (completeness check against IMPLEMENTATION_PLAN.md).*