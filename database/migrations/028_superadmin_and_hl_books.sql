-- ============================================================================
-- 028_superadmin_and_hl_books.sql
-- The 'superadmin' profile, each user's DATA OWNER, and each data owner's own
-- 1D mainnet book.
--
-- Target: Neon Postgres (PostgreSQL 16).
-- Run ONCE: the account manager's "Set up mainnet books" button (Users panel),
-- Neon Console -> SQL Editor, or `python database/migrate.py up`. Every
-- statement is IF NOT EXISTS / IF EXISTS, so running it again is harmless.
--
-- WHY
-- ---
-- * superadmin is a PROFILE (role): only it may open the 1D MAINNET
--   (real-money) page.
-- * Each user has a DATA OWNER ID (app_users.data_owner, set by the account
--   manager when adding the user). It is UNIQUE - one user per data owner -
--   and REQUIRED for a superadmin. A superadmin sees and controls only the
--   book of their own data owner; nobody ever sees another's.
-- * app_settings: small settings chosen in the UI (the owner of the Vercel book).
-- * hl_books holds one book per data owner: the Hyperliquid wallet address,
--   an API (agent) key that can trade but cannot withdraw, and the book's own
--   settings. The key is stored ENCRYPTED (AES-256-GCM, key derived from the
--   app's APP_SECRET_KEY, or HL_BOOK_KEY_SECRET if set - never in the
--   database) and is never returned by any endpoint.
--
-- SAFETY
-- ------
-- Additive: it RELAXES the role CHECK (every previously valid role stays
-- valid), adds a NULLable column and creates a new table. No existing row is
-- read or rewritten. One transaction.
-- ============================================================================
BEGIN;

ALTER TABLE app_users DROP CONSTRAINT IF EXISTS app_users_role_check;
ALTER TABLE app_users
    ADD CONSTRAINT app_users_role_check CHECK (role IN ('user', 'user_admin', 'admin', 'superadmin'));

ALTER TABLE app_users ADD COLUMN IF NOT EXISTS data_owner text
    CHECK (data_owner IS NULL OR data_owner ~ '^[a-z0-9][a-z0-9_-]{0,31}$');
-- unique: one user per data owner
CREATE UNIQUE INDEX IF NOT EXISTS app_users_data_owner_unique ON app_users (data_owner)
    WHERE data_owner IS NOT NULL;

CREATE TABLE IF NOT EXISTS hl_books (
    data_owner       text PRIMARY KEY CHECK (data_owner ~ '^[a-z0-9][a-z0-9_-]{0,31}$'),
    network          text NOT NULL DEFAULT 'mainnet' CHECK (network = 'mainnet'),
    account_address  text CHECK (account_address ~ '^0x[0-9a-f]{40}$'),
    agent_address    text CHECK (agent_address ~ '^0x[0-9a-f]{40}$'),
    agent_key_enc    text,
    settings         jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now()
);
-- one book per Hyperliquid account: two books must never trade the same account
CREATE UNIQUE INDEX IF NOT EXISTS hl_books_account_unique ON hl_books (account_address)
    WHERE account_address IS NOT NULL;

-- small app-level settings set from the UI (e.g. which data owner owns the
-- book whose keys live in Vercel: key 'mainnet_owner')
CREATE TABLE IF NOT EXISTS app_settings (
    key         text PRIMARY KEY CHECK (key ~ '^[a-z0-9_]{1,64}$'),
    value       text NOT NULL,
    updated_at  timestamptz NOT NULL DEFAULT now()
);

INSERT INTO schema_migrations (version, description)
VALUES ('028', 'superadmin profile + app_users.data_owner + hl_books (one mainnet book per data owner, key encrypted) + app_settings')
ON CONFLICT (version) DO NOTHING;

COMMIT;
