"""
One 1D mainnet book per DATA OWNER (owner, Dec 5 2026) - the store.

superadmin is a profile; each user is mapped to a data owner
(app_users.data_owner, set by the account manager). A superadmin sees and
controls only their data owner's book; users mapped to the same data owner
share it. On the 1D live book page they connect the data owner's Hyperliquid
account: the wallet address, an API (agent) key that can trade but cannot
withdraw, and the book's settings (risk, leverage, max exposure, daily loss
stop, test / on). One row per data owner in hl_books (migration 028).

The agent key is stored ENCRYPTED (AES-256-GCM); the encryption secret is the
HL_BOOK_KEY_SECRET env var (Vercel), never the database. Without it, no key
can be saved or used. The key is never returned by any function here except
`active_books` (the every-minute pass, server-side only), and never logged.

The book the owner runs from Vercel env vars (hl_1d's mainnet book) belongs to
the data owner named by HL_1D_MAINNET_OWNER; every other data owner's book is
here.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from typing import Any, Dict, List, Optional

ADDR = re.compile(r"^0x[0-9a-fA-F]{40}$")
LIMITS = {"risk_usd": (1.0, 1000.0), "leverage": (1, 20), "max_exposure_usd": (10.0, 100_000.0),
          "daily_loss_usd": (1.0, 10_000.0)}
DEFAULTS = {"risk_usd": 10.0, "leverage": 3, "max_exposure_usd": 1000.0, "mode": "test"}
MODES = ("test", "on")


class BookError(ValueError):
    """A value that cannot be saved (shown to the user as is)."""


class BooksUnavailable(RuntimeError):
    """The hl_books table is missing (migration 028 not run) or the DB is down."""


def owner_id() -> str:
    """The data owner of the Vercel-configured mainnet book."""
    return os.getenv("HL_1D_MAINNET_OWNER", "").strip().lower()


# ── encryption ───────────────────────────────────────────────────────────────

def _aes_key() -> Optional[bytes]:
    secret = os.getenv("HL_BOOK_KEY_SECRET", "")
    if len(secret) < 16:
        return None
    return hashlib.sha256(secret.encode()).digest()


def can_store_keys() -> bool:
    return _aes_key() is not None


def encrypt(key: str) -> str:
    """AES-256-GCM (pycryptodome - already installed with eth-account): a random
    nonce per key, authenticated, so a tampered or mis-keyed token never decrypts."""
    k = _aes_key()
    if k is None:
        raise BookError("the server cannot store keys yet: HL_BOOK_KEY_SECRET is not set in Vercel")
    from Crypto.Cipher import AES
    from Crypto.Random import get_random_bytes
    nonce = get_random_bytes(12)
    ct, tag = AES.new(k, AES.MODE_GCM, nonce=nonce).encrypt_and_digest(key.encode())
    return "v1:" + base64.urlsafe_b64encode(nonce + tag + ct).decode()


def decrypt(token: str) -> Optional[str]:
    k = _aes_key()
    if k is None or not token or not str(token).startswith("v1:"):
        return None
    try:
        from Crypto.Cipher import AES
        raw = base64.urlsafe_b64decode(str(token)[3:].encode())
        nonce, tag, ct = raw[:12], raw[12:28], raw[28:]
        return AES.new(k, AES.MODE_GCM, nonce=nonce).decrypt_and_verify(ct, tag).decode()
    except Exception:                                    # noqa: BLE001 - wrong secret / tampered
        return None


# ── validation (pure) ────────────────────────────────────────────────────────

def agent_address_of(key: str) -> str:
    """The address of an agent private key, or BookError."""
    k = (key or "").strip()
    if not re.fullmatch(r"(0x)?[0-9a-fA-F]{64}", k):
        raise BookError("the agent key must be a 64-hex-character private key (0x...)")
    try:
        from eth_account import Account
        return Account.from_key(k).address.lower()
    except Exception:                                    # noqa: BLE001
        raise BookError("the agent key is not a valid private key")


def clean_settings(raw: Dict[str, Any], current: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Merge and validate settings. Missing values keep the current ones."""
    out = dict(DEFAULTS)
    out.update({k: v for k, v in (current or {}).items() if k in LIMITS or k == "mode"})
    for k, (lo, hi) in LIMITS.items():
        if k not in (raw or {}) or raw[k] in (None, ""):
            continue
        try:
            v = float(raw[k])
        except (TypeError, ValueError):
            raise BookError(f"{k} must be a number")
        if not lo <= v <= hi:
            raise BookError(f"{k} must be between {lo:g} and {hi:g}")
        out[k] = int(v) if k == "leverage" else round(v, 2)
    if (raw or {}).get("mode") not in (None, ""):
        if raw["mode"] not in MODES:
            raise BookError("mode must be test or on")
        out["mode"] = raw["mode"]
    return out


def effective(st: Dict[str, Any]) -> Dict[str, Any]:
    """The settings the book runs on: the daily loss stop defaults to 3x the
    risk (follows the risk until set explicitly)."""
    out = clean_settings({}, st)
    out.setdefault("daily_loss_usd", round(3 * out["risk_usd"], 2))
    return out


def public(row: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """What the page may see: never the key."""
    row = row or {}
    st = row.get("settings") or {}
    if isinstance(st, str):
        st = json.loads(st or "{}")
    return {"account_address": row.get("account_address"), "agent_address": row.get("agent_address"),
            "has_key": bool(row.get("agent_key_enc")), "settings": effective(st),
            "updated_at": str(row.get("updated_at")) if row.get("updated_at") else None}


# ── the store ────────────────────────────────────────────────────────────────

def _q(sql: str, params: Dict[str, Any], *, one=False, many=False, write=False):
    from sqlalchemy import text
    from db import session_scope
    with session_scope() as s:
        if not s.execute(text("SELECT to_regclass('hl_books') IS NOT NULL")).scalar():
            raise BooksUnavailable("the hl_books table is missing (run migration 028)")
        r = s.execute(text(sql), params)
        if one:
            m = r.mappings().first()
            return dict(m) if m else None
        if many:
            return [dict(m) for m in r.mappings().all()]
        return None


def get(owner: str) -> Dict[str, Any]:
    return public(_q("SELECT * FROM hl_books WHERE data_owner=:u", {"u": str(owner)}, one=True))


def save(owner: str, *, account_address: Optional[str] = None, agent_key: Optional[str] = None,
         settings: Optional[Dict[str, Any]] = None, taken: Optional[List[str]] = None) -> Dict[str, Any]:
    """Create / update the data owner's book. `taken`: other addresses that must
    not be reused (e.g. the Vercel book's account)."""
    row = _q("SELECT * FROM hl_books WHERE data_owner=:u", {"u": str(owner)}, one=True) or {}
    acct = row.get("account_address")
    if account_address not in (None, ""):
        if not ADDR.match(account_address.strip()):
            raise BookError("the account address must be 0x followed by 40 hex characters")
        acct = account_address.strip().lower()
        if acct in {a.lower() for a in (taken or []) if a}:
            raise BookError("that Hyperliquid account is already connected to another book")
        other = _q("SELECT data_owner FROM hl_books WHERE account_address=:a AND data_owner<>:u",
                   {"a": acct, "u": str(owner)}, one=True)
        if other:
            raise BookError("that Hyperliquid account is already connected to another book")
    agent, enc = row.get("agent_address"), row.get("agent_key_enc")
    if agent_key not in (None, ""):
        agent = agent_address_of(agent_key)
        if acct and agent == acct:
            raise BookError("that is the wallet's OWN key (it can withdraw) - create an API wallet in "
                            "Hyperliquid -> More -> API and use its key")
        enc = encrypt(agent_key.strip())
    if agent and acct and agent == acct:
        raise BookError("the agent key must not be the account's own key")
    cur = row.get("settings") or {}
    if isinstance(cur, str):
        cur = json.loads(cur or "{}")
    st = clean_settings(settings or {}, cur)
    _q("""INSERT INTO hl_books (data_owner, account_address, agent_address, agent_key_enc, settings, updated_at)
          VALUES (:u, :a, :g, :k, CAST(:s AS jsonb), now())
          ON CONFLICT (data_owner) DO UPDATE SET account_address=:a, agent_address=:g, agent_key_enc=:k,
              settings=CAST(:s AS jsonb), updated_at=now()""",
       {"u": str(owner), "a": acct, "g": agent, "k": enc, "s": json.dumps(st)}, write=True)
    return get(owner)


def remove_key(owner: str) -> Dict[str, Any]:
    _q("UPDATE hl_books SET agent_key_enc=NULL, agent_address=NULL, updated_at=now() WHERE data_owner=:u",
       {"u": str(owner)}, write=True)
    return get(owner)


def active_books() -> List[Dict[str, Any]]:
    """Every connected book that at least one ENABLED superadmin is mapped to,
    key decrypted - for the every-minute pass only (server-side; never returned
    to a client). A book nobody is mapped to any more stops trading."""
    rows = _q("""SELECT b.data_owner, b.account_address, b.agent_key_enc, b.settings
                 FROM hl_books b
                 WHERE b.account_address IS NOT NULL AND b.agent_key_enc IS NOT NULL
                   AND EXISTS (SELECT 1 FROM app_users u WHERE u.role = 'superadmin'
                               AND u.disabled = FALSE AND u.data_owner = b.data_owner)""", {}, many=True)
    out = []
    for r in rows:
        key = decrypt(r.get("agent_key_enc"))
        st = r.get("settings") or {}
        if isinstance(st, str):
            st = json.loads(st or "{}")
        out.append({"data_owner": r["data_owner"], "account_address": r["account_address"],
                    "agent_key": key, "settings": effective(st)})
    return out


def key_for(owner: str) -> Optional[str]:
    """One data owner's decrypted key (server-side, for their own book's calls)."""
    r = _q("SELECT agent_key_enc FROM hl_books WHERE data_owner=:u", {"u": str(owner)}, one=True)
    return decrypt((r or {}).get("agent_key_enc"))
