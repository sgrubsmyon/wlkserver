"""Base units: grams and millilitres.

The shop counts in g/ml like the FHZ price list does. Older exports, hand-typed
spreadsheet rows and CSV files may still carry kg/l, so everything that writes
an article quantity passes through here first - the database never stores kg/l.
"""
FAKTOREN = {"kg": ("g", 1000), "l": ("ml", 1000)}


def normalisiere(menge, einheit):
    """Return `(menge, einheit)` in g/ml; unknown units pass through unchanged."""
    einheit = (einheit or "").strip()
    faktor = FAKTOREN.get(einheit.casefold())
    if faktor is None:
        return menge, einheit or None
    ziel, multiplikator = faktor
    return (None if menge is None else menge * multiplikator), ziel


def normalisiere_einheit(einheit):
    """Same for a unit without a quantity (e.g. `produktgruppe.std_einheit`)."""
    return normalisiere(None, einheit)[1]


def ist_kilo(einheit) -> bool:
    """True for kg/l, i.e. a unit that has to be converted (with its amount)."""
    return (einheit or "").strip().casefold() in FAKTOREN


def anzeige(menge, einheit):
    """Amount and unit as printed: kg/l from 1000 g/ml, otherwise g/ml.

    Used by receipts and by the price tags, so both write "1,8 kg" and "750 ml"
    the same way. The database itself always keeps g/ml.
    """
    if einheit in ("g", "ml") and menge is not None and menge >= 1000:
        return menge / 1000, ("kg" if einheit == "g" else "l")
    return menge, einheit
