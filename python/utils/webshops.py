"""Supplier webshops: which shop belongs to which supplier and where to search.

The image downloader (`scripts/download_images.py`) uses the aliases to pick its
lookup, the FHZ import links the article number to the supplier's search page.
"""
from urllib.parse import quote

# Shop keys are the `--lieferant` values of the image downloader; the aliases are
# the supplier names and short names used in the shop database.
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


def _ep(art_nr: str) -> str:
    return "https://www.el-puente.de/catalogsearch/result/?q=" + quote(art_nr)


def _gepa(art_nr: str) -> str:
    return "https://www.gepa-shop.de/catalogsearch/result/?q=" + quote(art_nr)


def _globo(art_nr: str) -> str:
    return "https://www.globo-fairtrade.com/search/index/sSearch/" + quote(art_nr)


def _wp(art_nr: str) -> str:
    return "https://weltpartner.de/search?q=" + quote(art_nr)


def _frida(art_nr: str) -> str:
    return "https://www.fridafeeling.de/index.php?qs=" + quote(art_nr)


def _ftc(art_nr: str) -> str:
    return "https://www.fairtradecenter.info/index.php?qs=" + quote(art_nr)


def _lul(art_nr: str) -> str:
    return "https://www.legalundlecker.de/advanced_search_result.php?keywords=" + quote(art_nr)


def _bingenheim(art_nr: str) -> str:
    """The shop SKU is the seed number without the packaging code (K61 not K61N05)."""
    import re

    sku = re.sub(r"[\s_]*(NSO|N|U|O)\d*$", "", art_nr.strip())
    return "https://www.bingenheimersaatgut.de/catalogsearch/result/?q=" + quote(sku or art_nr)


SUCHE = {
    "ep": _ep,
    "gepa": _gepa,
    "globo": _globo,
    "wp": _wp,
    "frida": _frida,
    "ftc": _ftc,
    "lul": _lul,
    "bingenheim": _bingenheim,
}


def webshop_url(lieferant_name: str | None, lieferant_kurzname: str | None,
                artikel_nr: str | None) -> str | None:
    """Search page of the supplier's webshop for an article number, if known.

    Falls back to nothing instead of guessing: suppliers without a shop in
    `ALIASES` (Café Chavalo, Riegel, Sonnenglas, ...) simply have no link.
    """
    nummer = (artikel_nr or "").strip()
    if not nummer:
        return None
    name = (lieferant_name or "").strip().casefold()
    kurzname = (lieferant_kurzname or "").strip().casefold()
    for key, aliases in ALIASES.items():
        if name in aliases or (kurzname and kurzname in aliases):
            return SUCHE[key](nummer)
    return None
