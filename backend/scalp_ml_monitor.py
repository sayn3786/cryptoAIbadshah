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
    # Keep the three existing reports usable if the new journal cannot be read.
    try:
        import scalp_btc_fast_shadow
        btc_fast = scalp_btc_fast_shadow.report("production")
    except Exception:
        btc_fast = {"status": "unavailable"}
    return dict(network="testnet", short_entries=entries, btc_fast=btc_fast,
                paired=scalp_paired_shadow.report("production"),
                rf=scalp_rf_shadow.report("production"),
                signal=scalp_signal_shadow.report("production"))


def chop_snapshot():
    """Return only scalar setup evidence, settings and entry/exit identifiers."""
    import kv
    import scalp_live as sl

    def history(name, limit):
        value = json.loads(kv.get_strict(f"scalp:{name}:production") or "null")
        if not isinstance(value, list):
            raise ValueError("unavailable history")
        return value[-limit:]

    if not kv.kv_enabled():
        raise RuntimeError("missing KV")
    runs = []
    for row in history("runs", 96):
        details = []
        for item in row.get("score_details") or []:
            regime = item.get("regime") or {}
            details.append(dict(symbol=item["symbol"], direction=item["direction"],
                                slot=item["close_ms"], threshold=item["threshold"],
                                score=item["final"], chop=regime.get("chop"),
                                applied=regime.get("applied")))
        runs.append(dict(at=row["at"], details=details, setups=len(row.get("setups") or [])))
    audit = []
    for row in history("audit", 200):
        if row.get("event") not in ("entry", "exit") or not row.get("signal_slot_ms"):
            continue
        audit.append(dict(event=row["event"], symbol=row["symbol"], coin=row["coin"],
                          direction=row["direction"], slot=row["signal_slot_ms"],
                          score=row.get("strength"),
                          net=row.get("pnl_usd") if row["event"] == "exit" else None))
    return dict(network="testnet", floor=sl.min_strength(), margin=sl.margin_usd(),
                expiry_hours=sl.max_hold_ms()/3600000, applied=sl.regime_at_close([])["applied"],
                runs=runs, audit=audit)
