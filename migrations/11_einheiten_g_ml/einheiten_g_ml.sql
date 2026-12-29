-- ============================================================
-- Migration: base units kg/l -> g/ml
-- ============================================================
-- The shop now uses grams and millilitres as its base units, like the FHZ
-- price list does. Every stored quantity shrinks by three decades, so the
-- `artikel.menge` column is widened first (DECIMAL(8,5) holds only 999.99999,
-- i.e. 999 g) and the values are multiplied afterwards.
--
-- The UPDATEs are idempotent: after the conversion no row carries 'kg'/'l' any
-- more, so running the script again changes nothing.
--
-- Run as kassenadmin (full privileges). Back up first.

ALTER TABLE `artikel` MODIFY `menge` DECIMAL(11,5) DEFAULT NULL;

UPDATE `artikel` SET `menge` = `menge` * 1000 WHERE `menge` IS NOT NULL AND `einheit` IN ('kg', 'l');
UPDATE `artikel` SET `einheit` = 'g' WHERE `einheit` = 'kg';
UPDATE `artikel` SET `einheit` = 'ml' WHERE `einheit` = 'l';

UPDATE `produktgruppe` SET `std_einheit` = 'g' WHERE `std_einheit` = 'kg';
UPDATE `produktgruppe` SET `std_einheit` = 'ml' WHERE `std_einheit` = 'l';
