-- ============================================================
-- Migration: per-user display preferences
-- ============================================================
-- The client stores the font scale and the sidebar state on the user account
-- (`PATCH /auth/me`). Newer databases already have them; ADD COLUMN IF NOT
-- EXISTS keeps the script harmless there.

ALTER TABLE `user` ADD COLUMN IF NOT EXISTS `fontscale` FLOAT NOT NULL DEFAULT 1;
ALTER TABLE `user` ADD COLUMN IF NOT EXISTS `sidebar_collapsed` BOOLEAN NOT NULL DEFAULT FALSE;
