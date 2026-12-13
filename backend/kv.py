"""
Tiny KV helper for EXACT-ONCE dedup.

Uses an Upstash / Vercel-KV Redis instance over its REST API when configured
(atomic ``SET key 1 NX`` → the first caller to claim a key wins, so a pattern
alerts exactly once even across concurrent or cold-started serverless
invocations). When no KV is configured it degrades to a best-effort local JSON
file, so local dev and un-provisioned deploys keep working unchanged.

Configure by setting EITHER pair (Vercel KV sets the first automatically):
    KV_REST_API_URL      / KV_REST_API_TOKEN
    UPSTASH_REDIS_REST_URL / UPSTASH_REDIS_REST_TOKEN
"""
import os
import json
import threading

import requests

_KV_URL   = os.getenv("KV_REST_API_URL")   or os.getenv("UPSTASH_REDIS_REST_URL")   or ""
_KV_TOKEN = os.getenv("KV_REST_API_TOKEN") or os.getenv("UPSTASH_REDIS_REST_TOKEN") or ""

DEFAULT_TTL = 45 * 24 * 3600          # 45 days — outlives any "fresh" window, then self-cleans

_FILE = os.path.join(os.path.dirname(__file__), ".kv_dedup.json")
_lock = threading.Lock()


def kv_enabled() -> bool:
    return bool(_KV_URL and _KV_TOKEN)


def _kv_cmd(*args, require_result=False):
    """Run one Redis command via the Upstash REST API (JSON-array body form).
    Returns the ``result`` field. Raises on transport/HTTP error."""
    resp = requests.post(
        _KV_URL,
        json=[str(a) for a in args],
        headers={"Authorization": f"Bearer {_KV_TOKEN}"},
        timeout=8,
    )
    if not resp.ok:
        raise KVError(f"HTTP {resp.status_code}{_kv_err_text(resp)}")
    body = resp.json()
    if isinstance(body, dict) and body.get("error"):
        raise KVError(f"KV error: {str(body['error'])[:160]}")
    if require_result and (not isinstance(body, dict) or "result" not in body):
        raise KVError("Malformed KV response")
    return body.get("result") if isinstance(body, dict) else None


class KVError(RuntimeError):
    """A KV call that failed: the message carries the status and the store's
    own error text, never the URL or the token."""


def _kv_err_text(resp) -> str:
    try:
        err = (resp.json() or {}).get("error")
        return f" - {str(err)[:160]}" if err else ""
    except Exception:
        return ""


# ── local-file fallback ──────────────────────────────────────────────────────
def _file_load() -> set:
    try:
        with open(_FILE) as f:
            return set(json.load(f).get("ids", []))
    except Exception:
        return set()


def _file_claim(key: str) -> bool:
    with _lock:
        ids = _file_load()
        if key in ids:
            return False
        ids.add(key)
        try:
            with open(_FILE, "w") as f:
                json.dump({"ids": list(ids)[-5000:]}, f)
        except Exception:
            pass
        return True


# ── public API ───────────────────────────────────────────────────────────────
def claim_durable(key: str, ttl_seconds: int = DEFAULT_TTL) -> bool:
    """Fail closed for evidence-bearing sends; never fall back to local files."""
    if not kv_enabled():
        raise RuntimeError("DURABLE_CLAIM_UNAVAILABLE")
    return _kv_cmd("SET", key, "1", "NX", "EX", ttl_seconds) == "OK"


def claim(key: str, ttl_seconds: int = DEFAULT_TTL) -> bool:
    """Atomically claim ``key``. Returns True if it was NEWLY claimed (caller
    should act on it), False if it was already claimed (skip). Exact-once when
    KV is configured; best-effort via the local file otherwise."""
    if kv_enabled():
        try:
            return _kv_cmd("SET", key, "1", "NX", "EX", ttl_seconds) == "OK"
        except Exception:
            return _file_claim(key)     # degrade rather than drop the alert path
    return _file_claim(key)


def claim_once(key: str, ttl_seconds: int = DEFAULT_TTL) -> bool:
    """Like ``claim`` for sends where a repeat is worse than a miss (trade
    notes). With KV configured, a failed KV call counts as ALREADY claimed:
    never fall back to the local file, which is empty on every new serverless
    instance and so re-sends everything. Without KV, the local file."""
    if kv_enabled():
        try:
            return _kv_cmd("SET", key, "1", "NX", "EX", ttl_seconds) == "OK"
        except Exception:
            return False
    return _file_claim(key)


def get_strict(key: str):
    """Like ``get_value``, but with KV configured a failed call RAISES instead
    of quietly reading the local file - so "cannot read" is never mistaken for
    "nothing stored". Without KV, the local file."""
    if kv_enabled():
        return _kv_cmd("GET", key, require_result=True)
    return get_value(key)


def probe(key: str = "") -> dict:
    """A real round trip for health checks: write a short-lived value, read it
    back, and (optionally) say whether ``key`` exists. Never raises."""
    import time
    import uuid
    if not kv_enabled():
        return {"configured": False, "ok": False, "error": "KV is not configured (local file only)"}
    t0 = time.time()
    try:
        tag = uuid.uuid4().hex[:12]
        k = f"probe:{tag}"
        if _kv_cmd("SET", k, tag, "EX", 60) != "OK" or _kv_cmd("GET", k) != tag:
            return {"configured": True, "ok": False, "error": "write/read did not round-trip"}
        out = {"configured": True, "ok": True, "ms": int((time.time() - t0) * 1000)}
        if key:
            out["key_found"] = _kv_cmd("EXISTS", key) == 1
        return out
    except Exception as exc:
        msg = str(exc) if isinstance(exc, KVError) else type(exc).__name__
        return {"configured": True, "ok": False, "error": msg[:200]}


def exists(key: str) -> bool:
    """True if ``key`` is already claimed. Used for dry-run previews (no claim)."""
    if kv_enabled():
        try:
            return _kv_cmd("EXISTS", key) == 1
        except Exception:
            return key in _file_load()
    return key in _file_load()


# ── value get / set (for small JSON state, not just dedup flags) ──────────────
# claim/exists only record a key's PRESENCE. Persisting a little state — the
# live chart patterns a symbol is tracking — needs an actual value. Same store,
# same graceful degradation: Upstash SET/GET when configured, a local JSON map
# otherwise. Never raises; a failure returns None / does nothing, because this
# backs a DISPLAY nicety and must never break the analysis it decorates.

def _file_vals() -> dict:
    try:
        with open(_FILE) as f:
            return json.load(f).get("vals", {})
    except Exception:
        return {}


def _file_write_vals(vals: dict) -> None:
    with _lock:
        try:
            with open(_FILE) as f:
                blob = json.load(f)
        except Exception:
            blob = {}
        blob["vals"] = vals
        try:
            with open(_FILE, "w") as f:
                json.dump(blob, f)
        except Exception:
            pass


def get_value(key: str):
    """The string stored at ``key``, or None. Never raises."""
    if kv_enabled():
        try:
            return _kv_cmd("GET", key)
        except Exception:
            pass
    import time
    entry = _file_vals().get(key)
    if not entry:
        return None
    if entry.get("exp") and entry["exp"] < time.time():
        return None
    return entry.get("v")


def set_value(key: str, value: str, ttl_seconds: int = DEFAULT_TTL) -> bool:
    """Store ``value`` at ``key`` with a TTL. Returns True on success. Never raises."""
    if kv_enabled():
        try:
            return _kv_cmd("SET", key, value, "EX", ttl_seconds) == "OK"
        except Exception:
            pass
    import time
    vals = _file_vals()
    vals[key] = {"v": value, "exp": time.time() + ttl_seconds}
    # Keep the local fallback from growing without bound.
    if len(vals) > 2000:
        vals = dict(list(vals.items())[-2000:])
    _file_write_vals(vals)
    return True


def release(key: str) -> None:
    """
    Give a claimed key back.

    Needed because dedup here is claim-BEFORE-act: we claim, then send. If the
    send fails and the claim stands, that slot's alert is suppressed forever and
    a retry silently does nothing. Releasing on failure keeps "at most one
    successful send" without turning a transient error into a permanent one.

    Best-effort by design — a release that fails leaves the key claimed, which
    loses an alert but never duplicates one. That is the safer direction.
    """
    if kv_enabled():
        try:
            _kv_cmd("DEL", key)
            return
        except Exception:
            pass
    with _lock:
        ids = _file_load()
        if key in ids:
            ids.discard(key)
            try:
                with open(_FILE, "w") as f:
                    json.dump({"ids": list(ids)}, f)
            except Exception:
                pass
