-- ============================================================================
-- 028_rollback_superadmin_and_hl_books.sql  (REVIEW ONLY — never run from migrate.py)
-- Drops every connected book (their encrypted keys go with them), the data
-- owner mapping, and narrows the role CHECK back. FAILS if any row still has
-- role='superadmin' - reassign those accounts first
-- (UPDATE app_users SET role='admin' WHERE role='superadmin';).
-- Turn the books' trading OFF on the dashboard before running this.
-- ============================================================================
BEGIN;

DROP TABLE IF EXISTS hl_books;
DROP TABLE IF EXISTS app_settings;
DROP INDEX IF EXISTS app_users_data_owner_unique;
ALTER TABLE app_users DROP COLUMN IF EXISTS data_owner;
ALTER TABLE app_users DROP CONSTRAINT IF EXISTS app_users_role_check;
ALTER TABLE app_users
    ADD CONSTRAINT app_users_role_check CHECK (role IN ('user', 'user_admin', 'admin'));

DELETE FROM schema_migrations WHERE version = '028';

COMMIT;
