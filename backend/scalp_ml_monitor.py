"""One production GET for testnet ML observations. No admin or execution privileges."""
import hashlib
import hmac
import json
import os
import re


def authorized(req, env):
    digest = os.getenv("SCALP_ML_READ_SHA256", "")
    match = re.fullmatch(r"Bearer (mlread_[0-9a-f]{64})", req.headers.get("Authorization", ""))
    if (req.method != "GET" or env != "production" or os.getenv("VERCEL_ENV") != "production"
            or not match or not re.fullmatch("[0-9a-f]{64}", digest)
            or not hmac.compare_digest(hashlib.sha256(match[1].encode()).hexdigest(), digest)):
        return False
    import hl_account
    return hl_account._env() == "testnet"


def snapshot():
    import kv
    import scalp_paired_shadow
    import scalp_rf_shadow
    import scalp_signal_shadow

    if not kv.kv_enabled():
        raise RuntimeError("missing KV")
    audit = json.loads(kv.get_strict("scalp:audit:production") or "[]")
    if not isinstance(audit, list):
        raise ValueError("invalid audit")
    fields = ("symbol", "coin", "signal_slot_ms", "at_ms", "protection")
    entries = [{k: row.get(k) for k in fields} for row in audit
               if row.get("direction") == "SHORT" and row.get("event") == "entry"
               and row.get("protection") == "STOP_CONFIRMED"]
    return dict(network="testnet", short_entries=entries,
                paired=scalp_paired_shadow.report("production"),
                rf=scalp_rf_shadow.report("production"),
                signal=scalp_signal_shadow.report("production"))
