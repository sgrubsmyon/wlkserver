#!/usr/bin/env python3
"""FHZ-Preisliste einlesen: Änderungen anzeigen und (mit --apply) übernehmen.

Aufruf: ./scripts/fhz_preisimport.py --fhz Bestellvorlage_FHZ.ods --user admin [--apply]

Die Vorlage geht an `POST /import/fhz/vorschau` (nichts wird geschrieben) und
der Plan wird als Tabelle ausgegeben. Mit --apply werden alle Preis-, VPE-,
Mengen- und Einheitenänderungen sowie Auslistungen übernommen; neue Artikel nur,
wenn ihre Produktgruppe aus der gelernten Zuordnung stammt oder per
--produktgruppe angegeben wird. Konflikte, unveränderte und ignorierte Zeilen
bleiben außen vor - dafür ist der Client-Wizard da.
"""
import argparse
import getpass
import json
import os
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ENV_PATH = Path(__file__).resolve().parent.parent / "python" / ".env"


def env(name: str) -> str | None:
    if name in os.environ:
        return os.environ[name]
    for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() == name:
            return value.strip().strip("\"'")
    return None


def api_url() -> str:
    return (env("API_URL") or "http://127.0.0.1:8000").rstrip("/")


def call(path: str, token: str, body: bytes | None = None, content_type: str | None = None) -> dict:
    headers = {"Authorization": f"Bearer {token}"}
    if content_type:
        headers["Content-Type"] = content_type
    request = urllib.request.Request(f"{api_url()}{path}", data=body, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        raise SystemExit(f"{path}: {error.code} {error.read().decode('utf-8', 'replace')}")


def login(user: str, password: str) -> str:
    body = json.dumps({"username": user, "password": password}).encode()
    return call("/auth/login", "", body, "application/json")["access_token"]


def multipart(felder: dict[str, str], datei: Path) -> tuple[bytes, str]:
    """Body for the ODS upload (`file` plus the form fields)."""
    boundary = uuid.uuid4().hex
    teile = []
    for name, value in felder.items():
        teile.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'
            f"{value}\r\n".encode()
        )
    teile.append(
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{datei.name}"\r\n'
        "Content-Type: application/vnd.oasis.opendocument.spreadsheet\r\n\r\n".encode()
    )
    teile.append(datei.read_bytes())
    teile.append(f"\r\n--{boundary}--\r\n".encode())
    return b"".join(teile), f"multipart/form-data; boundary={boundary}"


def wert(value) -> str:
    """Format a plan value for the terminal (German decimals, strings as-is)."""
    if value is None:
        return "–"
    if isinstance(value, bool):
        return "ja" if value else "nein"
    if isinstance(value, float):
        return f"{value:.2f}".replace(".", ",")
    return str(value)


def beschreibe(zeile: dict) -> str:
    aenderungen = ", ".join(
        f"{a['feld']} {wert(a['alt'])} -> {wert(a['neu'])}" for a in zeile["aenderungen"]
    )
    teile = [aenderungen] + zeile["hinweise"]
    return " | ".join(teil for teil in teile if teil)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fhz", required=True, type=Path, help="Pfad zur Bestellvorlage_FHZ.ods")
    parser.add_argument("--user", required=True, help="API-Benutzer (admin)")
    parser.add_argument("--apply", action="store_true", help="Änderungen wirklich schreiben")
    parser.add_argument("--produktgruppe", type=int, default=None,
                        help="Produktgruppe für alle neuen Artikel")
    options = parser.parse_args()

    token = login(options.user, getpass.getpass("Passwort: "))
    body, content_type = multipart({}, options.fhz)
    vorschau = call("/import/fhz/vorschau", token, body, content_type)

    print(f"Vorschau für {options.fhz.name} (Hash {vorschau['hash'][:12]}):")
    zusammenfassung = vorschau["zusammenfassung"]
    print(", ".join(f"{status}: {anzahl}" for status, anzahl in zusammenfassung.items()))

    for zeile in vorschau["zeilen"]:
        if zeile["status"] in ("unveraendert",):
            continue
        print(f"  [{zeile['status']}] {zeile['artikel_nr']} {zeile['artikel_name'][:40]}: {beschreibe(zeile)}")
    for zeile in vorschau["verschwunden"]:
        print(f"  [verschwunden] {zeile['artikel_nr']} {zeile['artikel_name'][:40]}: {beschreibe(zeile)}")

    if not options.apply:
        print("\nNur Vorschau. Mit --apply werden die Änderungen geschrieben.")
        return

    freigaben = {}
    for zeile in vorschau["zeilen"]:
        if zeile["status"] in ("geaendert", "auslisten"):
            freigaben[str(zeile["zeile"])] = {}
        elif zeile["status"] == "neu":
            gruppe = options.produktgruppe or zeile["produktgruppen_id"]
            if gruppe is None:
                print(f"  übersprungen: {zeile['artikel_nr']} (Produktgruppe unbekannt)")
                continue
            freigaben[str(zeile["zeile"])] = {"produktgruppen_id": gruppe}
    auslisten = [zeile["artikel_id"] for zeile in vorschau["verschwunden"]]

    body, content_type = multipart({
        "hash": vorschau["hash"],
        "freigaben": json.dumps(freigaben),
        "auslisten": json.dumps(auslisten),
    }, options.fhz)
    ergebnis = call("/import/fhz/anwenden", token, body, content_type)

    zaehler: dict[str, int] = {}
    for zeile in ergebnis["ergebnisse"]:
        zaehler[zeile["status"]] = zaehler.get(zeile["status"], 0) + 1
        if zeile["status"] == "fehler":
            print(f"  Fehler bei {zeile['artikel_nr']}: {zeile['fehler']}")
    print("Übernommen: " + ", ".join(f"{status}: {anzahl}" for status, anzahl in zaehler.items()))


if __name__ == "__main__":
    main()
