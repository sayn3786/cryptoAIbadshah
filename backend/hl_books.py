"""
One 1D mainnet book per DATA OWNER (owner, Dec 5 2026) - the store.

superadmin is a profile; each user is mapped to a data owner
(app_users.data_owner, set by the account manager). A superadmin sees and
controls only their data owner's book; users mapped to the same data owner
share it. On the 1D live book page they connect the data owner's Hyperliquid
account: the wallet address, an API (agent) key that can trade but cannot
withdraw, and the book's settings (risk, leverage, max exposure, daily loss
stop, test / on). One row per data owner in hl_books (migration 028).

The agent key is stored ENCRYPTED (AES-256-GCM); the encryption key comes from
HL_BOOK_KEY_SECRET if set, else from the app's APP_SECRET_KEY - never the
database. Without either, no key can be saved or used. The key is never returned by any function here except
`active_books` (the every-minute pass, server-side only), and never logged.

The book the owner runs from Vercel env vars (hl_1d's mainnet book) belongs to
the data owner chosen in the Users panel (or HL_1D_MAINNET_OWNER); every
other data owner's book is here. The account manager sets all of this up from
the Users panel: "Set up mainnet books" runs migration 028.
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


_OWNER_CACHE = {"v": None, "t": 0.0}

# Database wake-ups (Dec 17 2026): the every-minute pass read the owner and the
# active books from Postgres each minute, so Neon never scaled to zero and the
# free 100 CU-hours ran out on Dec 17. Both are now kept in KV for one
# half-hour slot. A slot starts 8 minutes after :00 / :30, just after the
# outcome monitor (:05 / :35) has woken the database anyway, so the refresh
# rides that wake-up. A change made here is written through at once; a
# superadmin's role change elsewhere applies from the next slot (<= 30 min).
DB_SLOT_S, DB_SLOT_OFFSET_S = 1800, 480


def db_slot(now_s: Optional[float] = None) -> int:
    import time as _t
    return int(((now_s if now_s is not None else _t.time()) - DB_SLOT_OFFSET_S) // DB_SLOT_S)


def _kv_get(key: str) -> Optional[str]:
    try:
        import kv as _kv
        return _kv.get_value(key)
    except Exception:                                    # noqa: BLE001
        return None


def _kv_set(key: str, value: str) -> None:
    try:
        import kv as _kv
        _kv.set_value(key, value, ttl_seconds=2 * DB_SLOT_S)
    except Exception:                                    # noqa: BLE001
        pass


def _owner_key() -> str:
    return f"hlbooks:owner:{db_slot()}"


def _others_key() -> str:
    return f"hlbooks:others:{db_slot()}"


def owner_id() -> str:
    """The data owner of the Vercel-configured mainnet book: the
    HL_1D_MAINNET_OWNER env var if set, else the one chosen in the Users panel
    (app_settings 'mainnet_owner'). Cached for a minute; "" when unknown."""
    env = os.getenv("HL_1D_MAINNET_OWNER", "").strip().lower()
    if env:
        return env
    import time as _t
    if _OWNER_CACHE["v"] is not None and _t.time() - _OWNER_CACHE["t"] < 60:
        return _OWNER_CACHE["v"]
    cached = _kv_get(_owner_key())
    if cached is not None:
        _OWNER_CACHE.update(v=cached, t=_t.time())
        return cached
    try:
        v = _setting("mainnet_owner") or ""
        _kv_set(_owner_key(), v)                         # only a real read is kept
    except Exception:                                    # noqa: BLE001 - DB down / not set up
        v = ""
    _OWNER_CACHE.update(v=v, t=_t.time())
    return v


def owner_source() -> Optional[str]:
    if os.getenv("HL_1D_MAINNET_OWNER", "").strip():
        return "vercel"
    return "app" if owner_id() else None


def _setting(key: str) -> Optional[str]:
    from sqlalchemy import text
    from db import session_scope
    with session_scope() as s:
        if not s.execute(text("SELECT to_regclass('app_settings') IS NOT NULL")).scalar():
            return None
        return s.execute(text("SELECT value FROM app_settings WHERE key=:k"), {"k": key}).scalar()


def set_owner(data_owner: Optional[str]) -> str:
    """Choose (or clear with "") the data owner of the Vercel-configured book."""
    import re as _re
    v = (data_owner or "").strip().lower()
    if v and not _re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", v):
        raise BookError("data owner must be 1-32 of a-z, 0-9, - or _")
    from sqlalchemy import text
    from db import session_scope
    with session_scope() as s:
        if not s.execute(text("SELECT to_regclass('app_settings') IS NOT NULL")).scalar():
            raise BooksUnavailable("press Set up mainnet books first")
        if v:
            s.execute(text("""INSERT INTO app_settings (key, value, updated_at) VALUES ('mainnet_owner', :v, now())
                              ON CONFLICT (key) DO UPDATE SET value=:v, updated_at=now()"""), {"v": v})
        else:
            s.execute(text("DELETE FROM app_settings WHERE key='mainnet_owner'"))
    _OWNER_CACHE.update(v=None, t=0.0)
    _kv_set(_owner_key(), v)
    _kv_set(_others_key(), "dirty")                      # re-read the books on the next pass
    return v


# ── one-click setup (the account manager's button) ───────────────────────────

MIGRATION = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "database", "migrations", "028_superadmin_and_hl_books.sql")


def setup_status() -> Dict[str, Any]:
    from sqlalchemy import text
    from db import session_scope
    with session_scope() as s:
        ok = all(s.execute(text(f"SELECT to_regclass('{t}') IS NOT NULL")).scalar()
                 for t in ("hl_books", "app_settings"))
        col = bool(s.execute(text(
            "SELECT 1 FROM information_schema.columns WHERE table_name='app_users' AND column_name='data_owner'"
        )).first())
    return {"ready": ok and col, "owner": owner_id() or None, "owner_source": owner_source(),
            "can_store_keys": can_store_keys()}


def apply_setup() -> Dict[str, Any]:
    """Run migration 028 (idempotent) exactly as database/migrate.py does: the
    file is one script with its own BEGIN / COMMIT, sent to the driver as is."""
    from db import get_engine
    sql = open(MIGRATION, "r", encoding="utf-8").read()
    with get_engine().connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        cur = conn.connection.dbapi_connection.cursor()
        try:
            cur.execute(sql)
        finally:
            cur.close()
    return setup_status()


# ── encryption ───────────────────────────────────────────────────────────────

def _aes_key() -> Optional[bytes]:
    """HL_BOOK_KEY_SECRET if set, else derived from the app's own APP_SECRET_KEY
    (already set for logins) - so nothing extra is needed in Vercel. Rotating
    that secret means each data owner re-enters their agent key."""
    secret = os.getenv("HL_BOOK_KEY_SECRET", "")
    if len(secret) >= 16:
        return hashlib.sha256(secret.encode()).digest()
    app_secret = (os.getenv("APP_SECRET_KEY") or "").strip()
    if len(app_secret) >= 16:
        return hashlib.sha256(b"hl-books-v1:" + app_secret.encode()).digest()
    return None


def can_store_keys() -> bool:
    return _aes_key() is not None


def encrypt(key: str) -> str:
    """AES-256-GCM (pycryptodome - already installed with eth-account): a random
    nonce per key, authenticated, so a tampered or mis-keyed token never decrypts."""
    k = _aes_key()
    if k is None:
        raise BookError("the server cannot store keys: APP_SECRET_KEY is not set")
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
    _kv_set(_others_key(), "dirty")                      # re-read the books on the next pass
    return get(owner)


def remove_key(owner: str) -> Dict[str, Any]:
    _q("UPDATE hl_books SET agent_key_enc=NULL, agent_address=NULL, updated_at=now() WHERE data_owner=:u",
       {"u": str(owner)}, write=True)
    _kv_set(_others_key(), "dirty")                      # re-read the books on the next pass
    return get(owner)


def active_books() -> List[Dict[str, Any]]:
    """Every connected book that at least one ENABLED superadmin is mapped to,
    key decrypted - for the every-minute pass only (server-side; never returned
    to a client). A book nobody is mapped to any more stops trading."""
    if _kv_get(_others_key()) == "0":
        return []                                        # no other book this half hour: no database read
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
    owner = owner_id()
    _kv_set(_others_key(), str(sum(1 for b in out if b["data_owner"] != owner)))
    return out


def key_for(owner: str) -> Optional[str]:
    """One data owner's decrypted key (server-side, for their own book's calls)."""
    r = _q("SELECT agent_key_enc FROM hl_books WHERE data_owner=:u", {"u": str(owner)}, one=True)
    return decrypt((r or {}).get("agent_key_enc"))
