-- ============================================================
-- Migration: public receipt PDF tokens
-- ============================================================
-- One random token per sale. The PDF is rendered on demand; a later upload
-- worker fills `uploaded_at` and `public_url` after copying it to the public
-- webserver. Tokens are capabilities: treat them like passwords.
--
-- Run as kassenadmin (full privileges). Back up first.

CREATE TABLE IF NOT EXISTS `verkauf_pdf` (
    `rechnungs_nr` INTEGER(10) UNSIGNED NOT NULL,
    `token` VARCHAR(64) NOT NULL,
    `created_at` TIMESTAMP NOT NULL,
    `uploaded_at` TIMESTAMP NULL DEFAULT NULL,
    `public_url` VARCHAR(512) DEFAULT NULL,
    `error` TEXT DEFAULT NULL,
    PRIMARY KEY (`rechnungs_nr`),
    UNIQUE KEY `uq_verkauf_pdf_token` (`token`),
    FOREIGN KEY (`rechnungs_nr`) REFERENCES `verkauf` (`rechnungs_nr`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8;
