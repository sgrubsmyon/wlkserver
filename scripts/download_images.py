#!/usr/bin/env python3
"""Lade für alle Artikel eines Lieferanten das größte Produktbild aus dem Webshop.

Aufruf: ./scripts/download_images.py --lieferant ep --user admin [--test]

Die Bilder werden als <artikel_id>.<ext> in IMAGES_DIR abgelegt (aus python/.env).
Bereits vorhandene Bilder werden übersprungen; --test bricht nach 10 Bildern ab.
"""
import argparse
import getpass
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ENV_PATH = Path(__file__).resolve().parent.parent / "python" / ".env"
UA = "wlkserver-image-download/1.0"  # kein Browser-UA: bingenheimersaatgut.de (Anubis) blockt die
TIMEOUT = 30
PAGE_SIZE = 100

# Webshop-Namen in der DB, die zu --lieferant gehören (Name oder Kurzname)
ALIASES = {
    "ep": {"ep", "el puente"},
    "gepa": {"gepa", "gepa/and."},
    "globo": {"globo"},
    "wp": {"wp", "dwp", "weltpartner"},
    "frida": {"frida", "frida feeling"},
    "ftc": {"ftc", "fairtrade center breisgau"},
    "lul": {"l&l", "legal&lecker", "legal & lecker", "lt", "libera terra", "ctm"},
    "bingenheim": {"bingenheim", "bingenheimer saatgut", "bingenheimer saatgut ag"},
}

BILD_TYPES = ("jpg", "png", "webp")


def env(name: str) -> str | None:
    """Wert aus python/.env (einfaches KEY=VALUE, keine Interpolation nötig)."""
    if name in os.environ:  # echte Umgebungsvariable hat Vorrang
        return os.environ[name]
    for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() == name:
            return value.strip().strip("\"'")
    return None


def fetch(url: str, payload: dict | None = None, token: str | None = None) -> bytes:
    headers = {"User-Agent": UA}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as response:
        return response.read()


def api_url() -> str:
    return (env("API_URL") or "http://127.0.0.1:8000").rstrip("/")


def api_get(path: str, token: str, **params) -> list | dict:
    url = f"{api_url()}{path}?{urllib.parse.urlencode(params)}"
    return json.loads(fetch(url, token=token))


def login(user: str, password: str) -> str:
    data = json.loads(fetch(f"{api_url()}/auth/login", {"username": user, "password": password}))
    return data["access_token"]


def lieferant_ids(token: str, name: str) -> list[int]:
    """IDs aller Lieferanten, deren Name/Kurzname zu --lieferant passt."""
    aliases = ALIASES[name]
    ids, offset = [], 0
    while True:
        page = api_get("/lieferant/", token, offset=offset, limit=PAGE_SIZE)
        for l in page:
            if (l["lieferant_name"] or "").strip().casefold() in aliases or \
               (l["lieferant_kurzname"] or "").strip().casefold() in aliases:
                ids.append(l["lieferant_id"])
        if len(page) < PAGE_SIZE:
            return ids
        offset += PAGE_SIZE


def artikel_seite(token: str, lieferant_id: int, offset: int) -> list[dict]:
    # aktiv_only ist hier gewünscht; lieferbar spielt keine Rolle
    return api_get("/artikel/", token, aktiv_only=True, lieferant_id=lieferant_id,
                   offset=offset, limit=PAGE_SIZE)


def alle_artikel(token: str, ids: list[int]):
    """Alle Artikel der Lieferanten, seitenweise vom API."""
    for lieferant_id in ids:
        offset = 0
        while True:
            seite = artikel_seite(token, lieferant_id, offset)
            yield from seite
            if len(seite) < PAGE_SIZE:
                break
            offset += PAGE_SIZE


# --- Bild-URL je Webshop ---------------------------------------------------

def _exakter_treffer(items: list[dict], sku: str) -> dict | None:
    """Item mit passender SKU, sonst das einzige Ergebnis."""
    for item in items:
        if (item.get("sku") or "").strip().casefold() == sku.strip().casefold():
            return item
    return items[0] if len(items) == 1 else None


def ep_bild(art_nr: str) -> str | None:
    """Magento-Suggest liefert eine Thumbnail-URL; ohne /cache/<hash>/ ist es das Original."""
    url = "https://www.el-puente.de/search/ajax/suggest/?q=" + urllib.parse.quote(art_nr)
    treffer = _exakter_treffer(json.loads(fetch(url)), art_nr)
    if not treffer or not treffer.get("image"):
        return None
    return re.sub(r"/cache/[0-9a-f]+/", "/", treffer["image"])


def gepa_bild(art_nr: str) -> str | None:
    url = "https://www.gepa-shop.de/searchautocomplete/ajax/suggest/?q=" + urllib.parse.quote(art_nr)
    data = json.loads(fetch(url))
    items = [i for index in data.get("indexes", []) for i in index.get("items", [])]
    treffer = _exakter_treffer(items, art_nr)
    if not treffer or not treffer.get("imageUrl"):
        return None
    return treffer["imageUrl"].split("?")[0]  # ohne width/height-Parameter = Original


def globo_bild(art_nr: str) -> str | None:
    """Shopware 5: exakter SKU-Treffer leitet auf die Detailseite mit og:image um."""
    sku = art_nr.strip().upper()
    url = "https://www.globo-fairtrade.com/search/index/sSearch/" + urllib.parse.quote(sku)
    try:
        html = fetch(url).decode("utf-8", "replace")
    except urllib.error.HTTPError:
        return None  # Shopware antwortet mit 404, wenn nichts gefunden wurde
    og = re.search(r'og:image"\s+content="([^"]+)"', html)
    if "is--ctl-detail" in html and og and "/media/image/" in og.group(1):
        return og.group(1)
    # Kein direkter Treffer: Produktkachel in der Ergebnisliste suchen
    for block in re.split(r'data-ordernumber="', html)[1:]:
        sku_match = re.search(r'itemprop="sku">\s*([^<]+)', block)
        if not sku_match or sku_match.group(1).strip() != sku:
            continue
        bilder = re.findall(r"https://www\.globo-fairtrade\.com/media/image/[^\" ,]+", block[:sku_match.start()])
        if bilder:
            # _200x200/_600x600/... entfernen -> Originalbild
            return re.sub(r"_\d+x\d+(@2x)?(\.\w+)$", r"\2", bilder[-1])
    return None


def wp_bild(art_nr: str) -> str | None:
    """Shopify-Shop (weltpartner.de): Suggest liefert das Produkt samt Bild.

    Bewusst nur der offene Endkundenshop: der Händler-Login-Shop
    (shop.weltpartner.de) führt keine Artikel, die hier fehlen.
    """
    query = urllib.parse.urlencode({
        "q": art_nr,
        "resources[type]": "product",
        "resources[limit]": 10,
    })
    data = json.loads(fetch("https://weltpartner.de/search/suggest.json?" + query))
    produkte = data["resources"]["results"]["products"]
    if not produkte:
        return None
    treffer = produkte[0]
    if len(produkte) > 1:  # SKU über die Varianten des Produkts verifizieren
        for produkt in produkte:
            info = json.loads(fetch(f"https://weltpartner.de/products/{produkt['handle']}.js"))
            if any((v.get("sku") or "").strip().casefold() == art_nr.strip().casefold()
                   for v in info.get("variants", [])):
                treffer = produkt
                break
    bild = treffer["featured_image"]["url"]
    trenner = "&" if "?" in bild else "?"
    return f"{bild}{trenner}width=2048"  # Shopify liefert max. die Originalgröße


def _jtl_seite(basis: str, art_nr: str) -> str | None:
    """HTML der Produktseite, auf die die JTL-Suche zur Artikelnummer umleitet."""
    try:
        html = fetch(f"{basis}/index.php?qs={urllib.parse.quote(art_nr)}").decode("utf-8", "replace")
    except urllib.error.HTTPError:
        return None
    # Trefferliste oder kein Treffer: og:image ist dann das Shop-Logo, kein Produktbild
    return html if re.search(r'og:image"\s+content="[^"]*/media/image/product/', html) else None


def frida_bild(art_nr: str) -> str | None:
    """JTL-Shop: og:image in der größten Variante (/xl/ statt /lg/)."""
    html = _jtl_seite("https://www.fridafeeling.de", art_nr)
    skus = {s.strip().casefold() for s in re.findall(r'itemprop="sku">([^<]+)', html or "")}
    if not html or art_nr.strip().casefold() not in skus:
        return None
    return re.search(r'og:image"\s+content="([^"]+)"', html).group(1).replace("/lg/", "/xl/")


def ftc_bild(art_nr: str) -> str | None:
    """JTL-Shop, ohne SKU-Prüfung: Größenvarianten haben in unserer DB eigene Nummern
    (z. B. 800-8103), im Shop steht aber nur die SKU des Elternartikels (800-8100);
    die Suche trifft trotzdem eindeutig. Hier ist lg (1000x1000) das größte Bild,
    xl nur das ungepolsterte Original.
    """
    html = _jtl_seite("https://www.fairtradecenter.info", art_nr)
    return re.search(r'og:image"\s+content="([^"]+)"', html).group(1) if html else None


def lul_bild(art_nr: str) -> str | None:
    """Gambio-Shop: die Suche listet info_images, deren Dateiname mit der Artikelnummer
    beginnt; original_images ist davon die größte Variante.
    """
    url = ("https://www.legalundlecker.de/advanced_search_result.php?keywords="
           + urllib.parse.quote(art_nr))
    html = fetch(url).decode("utf-8", "replace")
    for name in dict.fromkeys(re.findall(r'images/product_images/info_images/([^"\']+)', html, re.I)):
        # Dateiname beginnt mit der Artikelnummer, z. B. "LT574, Kapern in Meersalz.JPG"
        if re.match(re.escape(art_nr.strip()) + r"(?![0-9A-Za-z])", name, re.I):
            return ("https://www.legalundlecker.de/images/product_images/original_images/"
                    + urllib.parse.quote(urllib.parse.unquote(name)))
    return None


def bsa_bild(art_nr: str) -> str | None:
    """Bingenheimer Saatgut (Magento/GraphQL): Shop-SKU ist die reine Sortennummer.
    Unsere DB führt zusätzlich den Verpackungscode des Handels (N, U, NSO) ohne die
    Stückzahl der Verpackungseinheit, z. B. K61N statt K61N05.
    """
    basis = re.sub(r"[\s_]*(NSO|N|U|O)\d*$", "", art_nr.strip())
    kandidaten = list(dict.fromkeys([art_nr.strip(), basis]))
    query = ('{products(filter:{sku:{in:[%s]}},pageSize:5){items{sku image{url}}}}'
             % ",".join(f'"{k}"' for k in kandidaten))
    antwort = json.loads(fetch("https://www.bingenheimersaatgut.de/de/graphql", {"query": query}))
    items = antwort["data"]["products"]["items"]
    for kandidat in kandidaten:  # exakte Nummer vor der gekürzten probieren
        for item in items:
            if item["sku"].casefold() == kandidat.casefold() and item.get("image"):
                # /cache/<hash>/ entfernen -> Originaldatei
                return re.sub(r"/cache/[0-9a-f]+/", "/", item["image"]["url"])
    return None


BILD_FUNKTIONEN = {"ep": ep_bild, "gepa": gepa_bild, "globo": globo_bild, "wp": wp_bild,
                   "frida": frida_bild, "ftc": ftc_bild, "lul": lul_bild,
                   "bingenheim": bsa_bild}


# --- Speichern -------------------------------------------------------------

def bild_typ(data: bytes) -> str | None:
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def speichere(ordner: Path, artikel_id: int, data: bytes) -> bool:
    ext = bild_typ(data)
    if ext is None:
        return False
    ziel = ordner / f"{artikel_id}.{ext}"
    tmp = ordner / f".{artikel_id}.tmp"
    tmp.write_bytes(data)
    tmp.replace(ziel)
    for andere in BILD_TYPES:
        if andere != ext:
            (ordner / f"{artikel_id}.{andere}").unlink(missing_ok=True)
    return True


def hat_bild(ordner: Path, artikel_id: int) -> bool:
    return any((ordner / f"{artikel_id}.{ext}").is_file() for ext in BILD_TYPES)


def main() -> int:
    parser = argparse.ArgumentParser(description="Produktbilder eines Lieferanten aus dem Webshop laden")
    parser.add_argument("--lieferant", required=True, choices=BILD_FUNKTIONEN)
    parser.add_argument("--user", required=True, help="API-Benutzername")
    parser.add_argument("--test", action="store_true", help="nur die ersten 10 Bilder laden, dann abbrechen")
    args = parser.parse_args()

    images_dir = env("IMAGES_DIR")
    if not images_dir:
        print("IMAGES_DIR ist in python/.env nicht gesetzt.", file=sys.stderr)
        return 1
    ordner = Path(images_dir)
    ordner.mkdir(parents=True, exist_ok=True)

    try:
        token = login(args.user, getpass.getpass(f"Passwort für {args.user}: "))
    except urllib.error.HTTPError as fehler:
        print(f"Login fehlgeschlagen ({fehler.code}).", file=sys.stderr)
        return 1
    ids = lieferant_ids(token, args.lieferant)
    if not ids:
        print(f"Kein Lieferant zu '{args.lieferant}' gefunden.", file=sys.stderr)
        return 1

    bild_funktion = BILD_FUNKTIONEN[args.lieferant]
    offen = [a for a in alle_artikel(token, ids)
             if (a["artikel_nr"] or "").strip() and not hat_bild(ordner, a["artikel_id"])]
    if args.test:
        offen = offen[:10]
    gespeichert = ohne_bild = 0
    for nummer, a in enumerate(offen, 1):
        artikel_id, art_nr = a["artikel_id"], a["artikel_nr"].strip()
        fortschritt = f"{artikel_id} {art_nr} (Artikel {nummer} von {len(offen)})"
        try:
            url = bild_funktion(art_nr)
            data = fetch(url) if url else b""
            if speichere(ordner, artikel_id, data):
                gespeichert += 1
                print(f"{fortschritt}: {url}", flush=True)
            else:
                ohne_bild += 1
                print(f"{fortschritt}: kein Bild gefunden", file=sys.stderr)
        except Exception as fehler:  # ein Artikel darf den Lauf nicht abbrechen
            ohne_bild += 1
            print(f"{fortschritt}: {fehler}", file=sys.stderr)

    print(f"Fertig: {gespeichert} Bilder gespeichert, {ohne_bild} ohne Bild.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
