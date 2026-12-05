-- ============================================================================
-- 028_superadmin_and_hl_books.sql
-- The 'superadmin' role and each superadmin's own 1D mainnet book.
--
-- Target: Neon Postgres (PostgreSQL 16).
-- Run ONCE, via Neon Console -> SQL Editor, or `python database/migrate.py up`.
--
-- WHY
-- ---
-- Only a superadmin may open the 1D MAINNET (real-money) page, and each
-- superadmin sees and controls only THEIR OWN Hyperliquid account. A user
-- connects their account on the page: their wallet address and an API (agent)
-- key that can trade but cannot withdraw. The key is stored ENCRYPTED
-- (AES-256-GCM, key from the HL_BOOK_KEY_SECRET env var - never in the database)
-- and is never returned by any endpoint.
--
-- SAFETY
-- ------
-- Additive: it RELAXES the role CHECK (every previously valid role stays valid)
-- and creates a new table. No existing row is read or rewritten. One
-- transaction.
-- ============================================================================
BEGIN;

ALTER TABLE app_users DROP CONSTRAINT IF EXISTS app_users_role_check;
ALTER TABLE app_users
    ADD CONSTRAINT app_users_role_check CHECK (role IN ('user', 'user_admin', 'admin', 'superadmin'));

CREATE TABLE IF NOT EXISTS hl_books (
    user_id          uuid PRIMARY KEY REFERENCES app_users(id) ON DELETE CASCADE,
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

INSERT INTO schema_migrations (version, description)
VALUES ('028', 'superadmin role + hl_books (each superadmin''s own 1D mainnet book, key encrypted)')
ON CONFLICT (version) DO NOTHING;

COMMIT;
