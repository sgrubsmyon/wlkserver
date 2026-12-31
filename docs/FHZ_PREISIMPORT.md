# FHZ-Preisimport

Die FHZ-Bestellvorlage (`Bestellvorlage_FHZ.ods`) ist gleichzeitig die
Preisliste des Lieferanten: Lieferant, Artikel-Nr., Bezeichnung, Menge/Einheit,
Herkunft, VPE und der empfohlene Endverkaufspreis („je Einheit“). Sie erscheint
mehrmals pro Jahr. Dieser Import liest sie ein, vergleicht sie mit der Datenbank
und schreibt nur die bestätigten Änderungen.

Ersetzt den alten Ablauf (DB-Export → CSV → `git/preisaenderung.py` → mehrere
CSV-Dateien → LibreOffice → Java-POS-Import von Hand).

## Wie die beiden Werkzeuge zusammenhängen

Es gibt **zwei Eintrittspunkte in denselben Code** – keinen Zwang, sie zu
kombinieren:

```
Browser-Wizard  /artikel/preisimport ─┐
                                      ├─► POST /import/fhz/vorschau ─► business/fhz_import.plan_import()
scripts/fhz_preisimport.py ───────────┘                                        │
                                                                               ▼
                                      POST /import/fhz/anwenden ─► business/fhz_import.apply_plan()
```

- Beide schicken die ODS-Datei an dieselben zwei Endpunkte; die Fachlogik
  (Parsen, Vergleich, Produktgruppen, Set-Preise, Snapshot) liegt einmal in
  `python/business/fhz_import.py`.
- Beide können **allein** benutzt werden: Der Wizard prüft und schreibt selbst,
  das Skript prüft und schreibt selbst. „Erst im Wizard freigeben, dann mit dem
  Skript ausführen“ ist **nicht** nötig – der Plan wird beim Anwenden aus der
  Datei neu berechnet, es gibt keinen gespeicherten Freigabe-Zustand auf dem
  Server.
- Der einzige gemeinsame Zustand liegt in der Datenbank und wird von jedem
  Anwenden geschrieben, egal woher es kommt: `fhz_vorlage_zeile` (Snapshot der
  zuletzt übernommenen Ausgabe) und `fhz_produktgruppe` (gelernte Zuordnung
  FHZ-Blockpfad → Produktgruppe). Die Werkzeuge sind also austauschbar, auch
  abwechselnd über mehrere Preisrunden.
- Unterschied: Der Wizard erlaubt Zeile für Zeile entscheiden und Lieferant/
  Produktgruppe für neue Artikel auswählen. Das Skript übernimmt pauschal alle
  Änderungen und Auslistungen (neue Artikel nur mit bekannter Produktgruppe) –
  gedacht für die wiederkehrende Runde ohne Handarbeit.

Das `hash`-Feld verbindet Vorschau und Anwenden: Der Anwenden-Aufruf muss die
Datei mitschicken, deren Vorschau man gesehen hat (sonst 400). Beide Werkzeuge
machen das automatisch, solange man in einem Lauf bleibt. Vorschau im Wizard und
Anwenden per Skript gemischt ist deshalb nicht vorgesehen – einfach ein Werkzeug
pro Durchlauf wählen.

## Was der Plan pro Zeile entscheidet

| Status | Bedeutung | Wird geschrieben mit Freigabe |
| --- | --- | --- |
| `unveraendert` | alles stimmt | nein (Freigabe aktualisiert nur den Snapshot) |
| `geaendert` | Preis/VPE/Menge/Einheit/Herkunft bzw. „nicht lieferbar“ weicht ab | ja |
| `auslisten` | in der Vorlage durchgestrichen | `beliebtheit = -1` (Artikel bleibt kassierbar) |
| `neu` | Artikel-Nr. unbekannt | legt einen Artikel an (Lieferant + Produktgruppe nötig) |
| `konflikt` | Artikel-Nr. kommt mehrfach mit abweichenden Daten vor | nein – Vorlage korrigieren |
| `ignoriert` | Pfandzeile, durchgestrichener neuer Artikel, identische Dublette | nein |
| `verschwunden` | war in der letzten Ausgabe, fehlt jetzt | `beliebtheit = -1` auf Freigabe |

Weitere Regeln:

- `empf_vk_preis` = FHZ-Preis der Packung, `vk_preis` = Preis pro Stück
  (÷ `setgroesse`, Sonderfall GEPA-Mini-Täfelchen: +2,40 € EK-Aufschlag).
- `menge` = Vorlagenmenge ÷ `setgroesse`; Einheiten werden auf `g`/`ml`
  normalisiert (kg/l in der Vorlage wird umgerechnet).
- Artikelnamen werden **nie** überschrieben, nur als Hinweis gemeldet.
- Bezeichnungen aus der Vorlage werden beim Einlesen bereinigt: Zeilenumbrüche
  (eigene Absätze, `<text:line-break>`) werden zu `", "`, damit aus
  „… entkoffeiniert“ + „Bohnen“ der Name „… entkoffeiniert, Bohnen“ wird. Text in
  Text-Spans (Fettdruck o. ä.) zählt dabei mit.
- Preise und Versionierung: Eine Preisänderung deaktiviert die alte
  Artikelzeile und legt eine neue an – die Historie bleibt erhalten.
- Durchgestrichene Zeilen zählen nur über Bezeichnung/Artikel-Nr.;
  durchgestrichene Preise bedeuten „Fest-Rabatt“/„nur komplette VPE“.

## Checkliste für eine Preisrunde

Voraussetzung: Migration `migrations/12_fhz_import/` ist eingespielt, man ist
als `admin` angemeldet, die neue `Bestellvorlage_FHZ.ods` liegt vor.

1. **Datei prüfen** – es ist die aktuelle Ausgabe des FHZ (Titelzeile mit
   Stand/Datum), und es ist die *Bestellvorlage*, nicht eine selbst bearbeitete
   Kopie.
2. **Vorschau laden** – Wizard: `/artikel/preisimport` → Datei wählen →
   „Vorschau“; Skript: `./scripts/fhz_preisimport.py --fhz <datei> --user <admin>`.
3. **Zusammenfassung lesen** – Anzahl Änderungen, Auslistungen, neue Artikel,
   Konflikte. Bei `konflikt`-Zeilen: doppelte Artikel-Nr. in der Vorlage; die
   Zeile verlinkt über „Link zum Webshop“ direkt in die Artikelsuche des
   Lieferanten (bekannte Shops: El Puente, GEPA, Globo, WeltPartner, Frida
   Feeling, Fairtrade Center Breisgau, legal&lecker/Libera Terra/CTM,
   Bingenheimer Saatgut). Nummer dort recherchieren und den Artikel im Client
   unter *Artikel → bearbeiten* korrigieren (oder die Vorlage reklamieren). Die
   übrigen Zeilen laufen trotzdem durch.
4. **Änderungen durchsehen** – Wizard: Tabelle zeigt nur Änderungen (Häkchen
   „nur Änderungen zeigen“); auffällige Preissprünge, geänderte Einheiten und
   `prüfen`-Hinweise (fehlende Menge/Einheit, abweichender Name) kontrollieren
   und ggf. die Zeile abwählen.
5. **Neue Artikel** – Wizard: je Zeile Lieferant und Produktgruppe wählen (die
   Produktgruppe wird für den FHZ-Blockpfad gemerkt). Skript: nur mit gelernter
   Zuordnung oder `--produktgruppe <ID>`; sonst bleibt der Artikel unangetastet.
6. **Auslistungen prüfen** – Liste „Nicht mehr in der Vorlage“ (Snapshot) und
   die durchgestrichenen Zeilen; abwählen, was nur vorübergehend fehlt.
7. **Übernehmen** – Wizard: „N Zeilen übernehmen“; Skript: `--apply`. Ergebnis-
   meldung (aktualisiert/angelegt/ausgelistet/Fehler) lesen; Fehlerzeilen
   einzeln nachziehen.
8. **Stichprobe in der DB/Kasse** – zwei, drei geänderte Artikel im Client
   ansehen (Preis, Menge/Einheit), einen ausgelisteten Artikel auf
   `beliebtheit = -1` prüfen. Ein zweiter Vorschau-Lauf auf dieselbe Datei muss
   jetzt fast nur noch `unveraendert` zeigen (Snapshot und Preise sind aktuell).
9. **Preisschilder** – der Preisschilder-Export ist noch nicht implementiert
   (`concepts/TODO.md`, „ODT text exports“). Bis dahin die geänderten
   Sortimentsartikel von Hand über *Artikel* filtern; die Regel für die Anzeige
   ist `utils/einheiten.anzeige` (ab 1000 g/ml → kg/l).

## Skript

```
./scripts/fhz_preisimport.py --fhz Bestellvorlage_FHZ.ods --user admin            # nur Vorschau
./scripts/fhz_preisimport.py --fhz Bestellvorlage_FHZ.ods --user admin --apply    # schreiben
./scripts/fhz_preisimport.py --fhz ... --user admin --apply --produktgruppe 42    # neue Artikel in Gruppe 42
```

Das Passwort wird abgefragt; die API-Adresse kommt aus `API_URL` (Default
`http://127.0.0.1:8000`), sonst wie `scripts/download_images.py` aus
`python/.env`.

## Wizard

`/artikel/preisimport` (Sidebar „Preisimport“, nur `admin`): Datei wählen →
Vorschau → Tabelle mit Häkchen (Änderungen und Auslistungen vorausgewählt) →
„N Zeilen übernehmen“. Grün = neue Artikel, orange = Auslistung, rot = Konflikt.

## Zurücknehmen

- Preisänderung: alte Artikelversion ist nur deaktiviert und bleibt in der DB
  (`artikel.bis`, `aktiv = 0`).
- Auslistung: im Client die `beliebtheit` des Artikels wieder setzen.
- Snapshot: wird bei jedem Anwenden ersetzt; ein „Zurück“ gibt es nicht – vor
  einer großen Runde ein DB-Backup ziehen (`migrations/`-Skripte machen das
  automatisch, der Import selbst nicht).
