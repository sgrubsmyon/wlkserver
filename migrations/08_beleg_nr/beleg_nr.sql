-- ============================================================
-- Migration: rechnungs_nr → beleg_nr
-- ============================================================
-- A sale at the counter is a "Beleg" (receipt), not a "Rechnung" (invoice):
-- real invoices (XRechnung/ZUGFeRD) will be issued separately later. The
-- column names follow the domain language, so the API, the client and the
-- database all say `beleg_nr`.
--
-- MariaDB 10.5+ `RENAME COLUMN` is a metadata-only change and rewrites the
-- foreign keys that reference the column, so no constraint has to be dropped.
-- Index names are renamed explicitly to keep `SHOW CREATE TABLE` readable.
--
-- Run as kassenadmin. Back up first (done by migrate.sh).

ALTER TABLE `verkauf` RENAME COLUMN `rechnungs_nr` TO `beleg_nr`;

ALTER TABLE `verkauf_details` RENAME COLUMN `rechnungs_nr` TO `beleg_nr`;
ALTER TABLE `verkauf_details` RENAME INDEX `rechnungs_nr` TO `beleg_nr`;

ALTER TABLE `verkauf_mwst` RENAME COLUMN `rechnungs_nr` TO `beleg_nr`;

ALTER TABLE `verkauf_pdf` RENAME COLUMN `rechnungs_nr` TO `beleg_nr`;

ALTER TABLE `kassenstand` RENAME COLUMN `rechnungs_nr` TO `beleg_nr`;
ALTER TABLE `kassenstand` RENAME INDEX `rechnungs_nr` TO `beleg_nr`;

ALTER TABLE `tse_transaction` RENAME COLUMN `rechnungs_nr` TO `beleg_nr`;
ALTER TABLE `tse_transaction` RENAME INDEX `rechnungs_nr` TO `beleg_nr`;

ALTER TABLE `anzahlung` RENAME COLUMN `anzahlung_in_rech_nr` TO `anzahlung_in_beleg_nr`;
ALTER TABLE `anzahlung` RENAME INDEX `anzahlung_in_rech_nr` TO `anzahlung_in_beleg_nr`;
ALTER TABLE `anzahlung` RENAME COLUMN `aufloesung_in_rech_nr` TO `aufloesung_in_beleg_nr`;
ALTER TABLE `anzahlung` RENAME INDEX `aufloesung_in_rech_nr` TO `aufloesung_in_beleg_nr`;

ALTER TABLE `anzahlung_details` RENAME COLUMN `rechnungs_nr` TO `beleg_nr`;
ALTER TABLE `anzahlung_details` RENAME INDEX `rechnungs_nr` TO `beleg_nr`;

ALTER TABLE `abrechnung_tag` RENAME COLUMN `rechnungs_nr_von` TO `beleg_nr_von`;
ALTER TABLE `abrechnung_tag` RENAME INDEX `rechnungs_nr_von` TO `beleg_nr_von`;
ALTER TABLE `abrechnung_tag` RENAME COLUMN `rechnungs_nr_bis` TO `beleg_nr_bis`;
ALTER TABLE `abrechnung_tag` RENAME INDEX `rechnungs_nr_bis` TO `beleg_nr_bis`;

-- The receipt-level discount position is printed from the article name.
UPDATE `artikel` SET `artikel_name` = 'Rabatt auf Beleg'
WHERE `artikel_nr` = 'RABATT2' AND `artikel_name` = 'Rabatt auf Rechnung';
