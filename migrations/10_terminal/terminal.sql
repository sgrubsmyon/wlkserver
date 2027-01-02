-- ============================================================
-- Migration: terminals (per-device client data)
-- ============================================================
-- A terminal is one client device (laptop, tablet). It identifies itself with a
-- random token that the client keeps in a browser cookie; only the token's
-- SHA-256 hash is stored. `token_hash` is NULL while no device is bound, so a
-- replaced device can take over the row instead of creating a duplicate.
--
-- `verkauf.terminal_id` / `tse_transaction.terminal_id` record which device
-- booked a receipt. Nullable: scripted sales have no device.
--
-- Run as kassenadmin (full privileges). Back up first.

CREATE TABLE IF NOT EXISTS `terminal` (
    `terminal_id` INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    `name` VARCHAR(50) NOT NULL,
    `dsfinvk_terminal_id` VARCHAR(50) NULL DEFAULT NULL,
    `brand` VARCHAR(50) NULL DEFAULT NULL,
    `modell` VARCHAR(50) NULL DEFAULT NULL,
    `seriennr` VARCHAR(50) NULL DEFAULT NULL,
    `token_hash` VARCHAR(64) NULL DEFAULT NULL,
    UNIQUE KEY `uq_terminal_token` (`token_hash`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

ALTER TABLE `verkauf` ADD COLUMN IF NOT EXISTS `terminal_id` INT NULL;
ALTER TABLE `verkauf` ADD CONSTRAINT `fk_verkauf_terminal`
    FOREIGN KEY IF NOT EXISTS (`terminal_id`) REFERENCES `terminal`(`terminal_id`);

ALTER TABLE `tse_transaction` ADD COLUMN IF NOT EXISTS `terminal_id` INT NULL;
ALTER TABLE `tse_transaction` ADD CONSTRAINT `fk_tse_transaction_terminal`
    FOREIGN KEY IF NOT EXISTS (`terminal_id`) REFERENCES `terminal`(`terminal_id`);
