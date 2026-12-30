"""Base units: kg/l input is converted to g/ml before it reaches the database."""
import pytest
from pydantic import ValidationError

from python.schemas import ArtikelCreate, ArtikelUpdate, ProduktgruppeCreate
from python.utils.csv_import import import_artikel_from_csv
from python.utils.einheiten import anzeige, normalisiere, normalisiere_einheit


def test_normalisiere():
    assert normalisiere(1, "kg") == (1000, "g")
    assert normalisiere(0.75, "l") == (750.0, "ml")
    assert normalisiere(250, "g") == (250, "g")
    assert normalisiere(250, "ml") == (250, "ml")
    assert normalisiere(1, "St.") == (1, "St.")
    assert normalisiere(None, "kg") == (None, "g")
    assert normalisiere(None, "") == (None, None)
    assert normalisiere_einheit("Kg") == "g"
    assert normalisiere_einheit("l") == "ml"


def test_anzeige_uses_kilo_units_for_big_amounts():
    """Receipts and price tags print 1,8 kg and 750 ml, the DB keeps 1800 g."""
    assert anzeige(1800, "g") == (1.8, "kg")
    assert anzeige(1000, "ml") == (1.0, "l")
    assert anzeige(999, "g") == (999, "g")
    assert anzeige(250, "ml") == (250, "ml")
    assert anzeige(3, "St.") == (3, "St.")
    assert anzeige(None, "g") == (None, "g")


def test_receipt_menge_shows_kilo_units():
    from python.business.receipt import _format_menge

    assert _format_menge(1800, "g") == "1,8 kg"
    assert _format_menge(250, "g") == "250 g"
    assert _format_menge(1000, "ml") == "1 l"


def test_artikel_create_converts_kilo_units():
    artikel = ArtikelCreate(artikel_nr="A1", artikel_name="Kaffee", menge=0.25,
                            einheit="kg", produktgruppen_id=1, lieferant_id=1)

    assert (artikel.menge, artikel.einheit) == (250.0, "g")


def test_artikel_create_rejects_kilo_unit_without_amount():
    with pytest.raises(ValidationError):
        ArtikelCreate(artikel_nr="A1", artikel_name="Kaffee", einheit="kg",
                      produktgruppen_id=1, lieferant_id=1)


def test_artikel_update_converts_kilo_units():
    update = ArtikelUpdate(menge=1.5, einheit="l")
    assert (update.menge, update.einheit) == (1500.0, "ml")

    with pytest.raises(ValidationError):
        ArtikelUpdate(einheit="kg")


def test_produktgruppe_normalizes_standard_unit():
    gruppe = ProduktgruppeCreate(produktgruppen_name="Kaffee", mwst_id=1, std_einheit="kg")
    assert gruppe.std_einheit == "g"


def test_csv_import_converts_kilo_units(session, master_data):
    csv = ("artikel_nr,artikel_name,menge,einheit,vk_preis\n"
           "A1,Kaffee,0.25,kg,8.49\n")

    (artikel,) = import_artikel_from_csv(csv, session)

    assert float(artikel.menge) == 250.0
    assert artikel.einheit == "g"
