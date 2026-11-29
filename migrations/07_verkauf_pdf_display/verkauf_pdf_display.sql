-- ============================================================
-- Migration: receipt display/print state
-- ============================================================
-- displayed_at orders the phone QR page; a newer sale or an explicit
-- "show this old receipt" action moves a row to the front.
-- print_requested_at/print_printed_at drive the print button on that page.
--
-- Run as kassenadmin (full privileges). Back up first.

ALTER TABLE `verkauf_pdf`
    ADD COLUMN `displayed_at` TIMESTAMP NULL DEFAULT NULL,
    ADD COLUMN `print_requested_at` TIMESTAMP NULL DEFAULT NULL,
    ADD COLUMN `print_printed_at` TIMESTAMP NULL DEFAULT NULL;

UPDATE `verkauf_pdf`
SET `displayed_at` = `created_at`
WHERE `displayed_at` IS NULL;
