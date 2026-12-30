-- ============================================================
-- Migration: tables for the FHZ price-list import
-- ============================================================
-- `fhz_vorlage_zeile` keeps the article rows of the last applied FHZ issue, so
-- an article that silently disappears from the list (without being struck
-- through first) can still be delisted.
-- `fhz_produktgruppe` remembers which product group belongs to an FHZ block
-- path, so new articles only have to be classified once.
--
-- Run as kassenadmin (full privileges). Back up first.

CREATE TABLE `fhz_vorlage_zeile` (
    id INTEGER(10) UNSIGNED NOT NULL AUTO_INCREMENT,
    artikel_id INTEGER(10) UNSIGNED DEFAULT NULL,
    lieferant VARCHAR(100) DEFAULT NULL,
    artikel_nr VARCHAR(30) NOT NULL,
    name VARCHAR(180) DEFAULT NULL,
    gesehen_am TIMESTAMP NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY (artikel_id) REFERENCES artikel(artikel_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8;

CREATE TABLE `fhz_produktgruppe` (
    fhz_gruppe VARCHAR(255) NOT NULL,
    produktgruppen_id INTEGER(10) UNSIGNED NOT NULL,
    PRIMARY KEY (fhz_gruppe),
    FOREIGN KEY (produktgruppen_id) REFERENCES produktgruppe(produktgruppen_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8;
