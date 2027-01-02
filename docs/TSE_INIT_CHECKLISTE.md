# TSE-Inbetriebnahme über die wlkclient-GUI

**Stand:** 2027-01-02. Ablauf für die einmalige Inbetriebnahme der neuen TSE über
die Weboberfläche (`../wlkclient`), inklusive Umzug auf den Produktions-Server
und TSE-Tausch zum Jahreswechsel. Die Server- und Hardware-Schritte stehen
daneben, weil sie nicht über die GUI gehen.

- Fehlerpfade, Teilzustände und Recovery: `concepts/TSE_FAILURE_PATHWAYS.md`
- Server-Konfiguration: `python/README.md`
- Deployment: `deployment/README.md`

Die GUI ist die Ergonomie-Schicht; die Sicherheits-Guards liegen im Server
(Doppelteingabe, Byte-/Charset-Prüfung, Preflight, `RLock`, Refuse bei bereits
initialisierter TSE). Die Initialisierung ist **einmalig**: Die PUKs sind
dauerhaft, es gibt keinen Factory-Reset.

## 0. Vorher festlegen

- [ ] **`TSE_ID` der neuen TSE**: nächste freie Nummer (die Java-POS-TSE nutzt
      z. B. 2, die neue also 3). Steht in `abrechnung_tag_tse`/`tse.csv`, wird
      nicht auf der TSE gespeichert.
- [ ] **Finale `DSFINVK_Z_KASSE_ID`** (1–30 Bytes, ist zugleich TSE-Client-ID).
      Java-Konvention: bei Serverwechsel neue ID, dann beim Finanzamt melden.
      Wenn die alte ID bleibt, bleibt sie auch die Client-ID. **Vor** dem
      Commissioning entscheiden.
- [ ] **Vier Secrets** erzeugen und zweifach notieren: Admin-PIN (8 Zeichen),
      Admin-PUK (10), TimeAdmin-PIN (8), TimeAdmin-PUK (10). TimeAdmin-PIN muss
      in Dev- und Prod-`.env` identisch sein.
- [ ] DSFinV-K-Stammdaten festlegen: `DSFINVK_NAME`, Adresse, `STNR`, `USTID`,
      `DSFINVK_KASSE_*`, `DSFINVK_TERMINAL_SW_*`.
- [ ] Ablaufdatum der alten TSE ermitteln (Java-POS-TSE-Status oder `tse-test`)
      und den Cutover davor legen.

## 1. Dev-Server vorbereiten (nicht GUI)

- [ ] `python/.env`: `TSE_DEVICE_PATH`, `TSE_TIME_ADMIN_PIN`,
      `TSE_ID`, finale `DSFINVK_Z_KASSE_ID`, echte `DSFINVK_*SW_VERSION`.
      `TSE_LIB_PATH` prüfen oder weglassen (gebündelte Lib).
- [ ] `TSE_TIME_ADMIN_PIN=change-me` ist absichtlich 9 Bytes lang und damit
      ungültig: `/tse/init` antwortet mit 400, bis der echte 8-Byte-PIN
      eingetragen ist.
- [ ] `TRAINING_MODE` aus lassen. **Auch im Trainingsmodus signiert eine
      angesteckte echte TSE.** Verkaufs-/Storno-Tests daher nur ohne Gerät
      (Stub).
- [ ] `timedatectl show --property=NTPSynchronized --value` → `yes`.
- [ ] API mit **einem** Worker; Service-User in `dialout`; Gerätepfad stabil.
- [ ] Java POS und andere Gerätezugriffe beenden (`fuser -v /dev/ttyACM*`).
- [ ] Read-only-Hardwarecheck:
      `assets/SE-API-C/bin/tse-test /dev/ttyACM0` (**nicht**
      `se-api-c-test`, das initialisiert selbst).

## 2. GUI: Anmelden, Gerät und Hardware prüfen

- [ ] `/login` → Admin-Anmeldung.
- [ ] Sidebar → **Terminaldaten** (`/terminaldaten`): Bezeichnung,
      `TERMINAL_ID`, Marke, Modell, Seriennr eintragen → **Gerät
      freischalten** bzw. **Speichern**. Das ist die Kassen-/DSFinV-K-Zuordnung,
      nicht die TSE. `TERMINAL_SW_BRAND`/`TERMINAL_SW_VERSION` sind
      Server-Vorgaben und nicht pro Gerät editierbar.
- [ ] Sidebar → **TSE** (`/tse/status`).
- [ ] „Modus: **Hardware** – Gerät geöffnet“ (nicht „Stub“), Gerätepfad und
      API-Version plausibel.
- [ ] Zustand: LCS **1 (nicht initialisiert)**, PIN-State ≠ 0,
      Initialisiert „Nein“, Zeitfehler „–“, Client registriert
      „unbekannt/Nein“.
- [ ] Client-ID auf der Seite = geplante `DSFINVK_Z_KASSE_ID`, Länge 1–30 Byte.
- [ ] „Die TSE ist nicht erreichbar“: erst Gerätepfad/Rechte klären, nicht
      weiter.

## 3. GUI: Init-Seite und Vorprüfung

- [ ] Oben erscheint „**Die TSE ist noch nicht initialisiert**“ →
      **Jetzt initialisieren** (`/tse/init`). Fehlt der Link (z. B. Gerät nicht
      erreichbar), URL direkt aufrufen; `/tse/init` hat keinen Sidebar-Eintrag.
- [ ] Status-Alert und Client-ID prüfen; das Formular ist nur freigeschaltet,
      wenn die TSE bereit ist.
- [ ] Alle vier Werte **unmaskiert** eingeben (Monospace, zum Vergleich mit der
      Papiernotiz) und jeweils in „wiederholen“ erneut eintragen.
- [ ] Häkchen „Ich habe alle vier Werte notiert und geprüft. Die PUKs sind
      dauerhaft.“
- [ ] **Vorprüfung** klicken (schreibt nichts).
- [ ] Im Ergebnis prüfen: `ok: true`, `clock_error: null`,
      `can_commission: true`, `client_id` = geplante Kassen-ID,
      `client_id_length` 1–30, `serial_number` = gelieferte TSE,
      `already_set: []`, `needs_confirm_stored_puks: []`, `expected_writes` =
      PUKs/PINs + `se_initialize` + `se_updateTime` + `se_registerClient`.
- [ ] Bei 400 (`time_admin_pin must equal TSE_TIME_ADMIN_PIN`):
      Server-`.env` korrigieren, Seite neu laden.
- [ ] Bei nicht-leerem `already_set`/`needs_confirm_stored_puks`: **stoppen**,
      `concepts/TSE_FAILURE_PATHWAYS.md` (Recovery-Matrix) lesen. Das Häkchen
      „PUKs bereits gespeichert“ nur setzen, wenn das sicher die gespeicherten
      Werte sind.

## 4. GUI: Initialisieren (einmalig)

- [ ] „Jetzt initialisieren“ ist erst nach bestandener Vorprüfung **für genau
      diese Werte** freigeschaltet. Jede Änderung an Wert, Wiederholung oder
      Checkbox sperrt den Button wieder; dann erneut vorprüfen.
- [ ] Button öffnet den Bestätigungsdialog: **TSE-Seriennummer**,
      **Client-ID** mit Byte-Länge und alle vier Werte unmaskiert. Werte
      Zeichen für Zeichen mit der Notiz vergleichen.
- [ ] **Endgültig initialisieren** genau einmal klicken. Während des Requests
      sind Formular und Buttons deaktiviert; Escape schließt den Dialog nicht.
- [ ] Ergebnis: `status: "initialized"`, `transport_state: false`,
      `pin_state: 0`, `life_cycle_state: 3`, `client_registered: true`,
      `serial_number` = neue TSE, `certificate_expiration` weit in der Zukunft.
- [ ] Danach ist das Formular gesperrt; ein zweiter Init-Versuch ist über die
      GUI nicht möglich.

## 5. GUI: Nachkontrolle

- [ ] Seite neu laden bzw. `/tse/status`: LCS **3 (aktiv)**, PIN-State **0**,
      Zeitfehler „–“, „Client registriert: Ja“, Mandantenzahl ≥ 1, Serial und
      Zertifikatslaufzeit korrekt.
- [ ] API-Dienst neu starten, `/tse/status` erneut prüfen.
- [ ] Falls LCS **2 (Zeit nicht gesetzt)**: Alert „… Uhrzeit ist nicht
      gesetzt“ → **Jetzt Zeit setzen**. Danach wieder LCS 3, Zeitfehler „–“.
      Das beweist den `TSE_TIME_ADMIN_PIN`.
- [ ] Optional: `/tse/status` → **Client registrieren** →
      `registered: true` mit der erwarteten Client-ID.
- [ ] `python/tse_commissioning.jsonl` sichern (JSONL, keine PINs/PUKs).

## 6. Auf Dev nicht signieren

- [ ] **Keine** Verkäufe, Stornos oder TSE-Exporte mit der echten TSE auf Dev –
      auch nicht im Trainingsmodus. Sonst stehen Signaturen im dauerhaften
      TSE-Log, die in der Prod-DSFinV-K fehlen.
- [ ] Für den Verkaufsdurchlauf die TSE abziehen (Stub) oder den Testverkauf
      erst auf Prod machen.

## 7. Prod-Umzug und Jahreswechsel

- [ ] Prod-`.env` neu aus `.env.example` (nicht die Dev-Datei kopieren): DB,
      **neues** `AUTH_SECRET`, `TSE_DEVICE_PATH`, finale
      `DSFINVK_Z_KASSE_ID`, identischer `TSE_TIME_ADMIN_PIN`, `TSE_ID`,
      `DSFINVK_*`, `DSFINVK_EXPORT_DIR`, `TSE_COMMISSIONING_LOG`.
- [ ] Migrationen inkl. `10_terminal`; Backups von DB, `.env`,
      Exportverzeichnis.
- [ ] Letzten Tagesabschluss im **Java POS** mit der alten TSE buchen; alten
      TSE-Export und DSFinV-K archivieren (Aufbewahrung, nicht löschen);
      Java POS stoppen.
- [ ] Alte TSE abziehen, neue anstecken, `tse-test` read-only.
- [ ] API starten, Admin-Login, **Terminaldaten** für die Kassen anlegen bzw.
      Geräte binden.
- [ ] `/tse/status`: Hardware, Serial = neue TSE, LCS 2 → **Jetzt Zeit setzen**;
      sonst registriert sich die Client-ID automatisch beim ersten Signieren
      oder Export.
- [ ] `GET /tse/status`: Serial, Zertifikat gültig bis,
      `client_registered: Ja` prüfen.
- [ ] **Ein** Testverkauf + Storno im GUI; `tse_transaction.signature_base64`
      gefüllt, `tse_error: null`, Zähler erhöht.
- [ ] Ersten Tagesabschluss im wlkserver buchen: `abrechnung_tag_tse` mit
      neuer `TSE_ID`/Serial, `tse_export_…tar` und `dsfinvk_<id>.zip` im
      Exportverzeichnis, `transactions_tse.csv` enthält den Testverkauf.
- [ ] Neue TSE (Serial/Zertifikat) und ggf. neue Kassen-ID beim Finanzamt
      melden; alte TSE als ausgemustert dokumentieren.

## 8. Rollback

- [ ] Nur **vor** Ablauf des alten Zertifikats: neue TSE ab, alte TSE an,
      Java POS starten.
- [ ] Nach Ablauf kein Weg zurück: Der Java POS nutzt SE-API v2.3, die neue TSE
      benötigt v3.1. Deshalb den API-Stand vorher vollständig verifizieren und
      das Fenster vor dem Ablauf nutzen.
