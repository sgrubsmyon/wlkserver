-- ============================================================
-- Migration: free-text notes ("Kommentare") for articles
-- ============================================================
-- Shown read-only on the client's Bestellen page next to the popularity.
--
-- Run as kassenadmin (full privileges). Back up first.

ALTER TABLE `artikel` ADD COLUMN `kommentare` TEXT DEFAULT NULL;
