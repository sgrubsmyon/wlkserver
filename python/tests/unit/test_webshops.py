"""Supplier webshop search links (`utils/webshops.py`)."""
from python.utils.webshops import webshop_url


def test_webshop_url_uses_the_supplier_shop():
    assert webshop_url("El Puente", "EP", "AT1-13-120") == (
        "https://www.el-puente.de/catalogsearch/result/?q=AT1-13-120")
    assert webshop_url("GEPA", "GEPA", "3050901") == (
        "https://www.gepa-shop.de/catalogsearch/result/?q=3050901")
    assert webshop_url("WeltPartner", "wp", "NI2-13-101") == (
        "https://weltpartner.de/search?q=NI2-13-101")
    assert webshop_url("legal&lecker", "l&l", "LT574") == (
        "https://www.legalundlecker.de/advanced_search_result.php?keywords=LT574")
    assert webshop_url("Fairtrade Center Breisgau", "FTC", "800-8103") == (
        "https://www.fairtradecenter.info/index.php?qs=800-8103")
    assert webshop_url("Frida Feeling", "Frida", "1054") == (
        "https://www.fridafeeling.de/index.php?qs=1054")
    assert webshop_url("Globo", "Globo", "1054") == (
        "https://www.globo-fairtrade.com/search/index/sSearch/1054")


def test_webshop_url_matches_the_fhz_template_labels():
    """The template writes its own supplier spellings, e.g. "EP" or "WeltPartner"."""
    assert webshop_url("EP", None, "TA1-13-120").startswith("https://www.el-puente.de/")
    assert webshop_url("WeltPartner", None, "NI2-13-101").startswith("https://weltpartner.de/")
    assert webshop_url("CTM", None, "172").startswith("https://www.legalundlecker.de/")


def test_webshop_url_drops_the_packaging_suffix_at_bingenheim():
    """The DB number carries the packaging code (K61N); the shop's SKU is K61."""
    assert webshop_url("Bingenheimer Saatgut AG", "Bingenheim", "K61N") == (
        "https://www.bingenheimersaatgut.de/catalogsearch/result/?q=K61")


def test_webshop_url_is_none_without_a_shop():
    assert webshop_url("Café Chavalo", "CC", "CC130") is None
    assert webshop_url("EP", "EP", "") is None
    assert webshop_url(None, None, "A1") is None
