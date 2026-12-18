"""Post-lock, retrospective observation only. Never called by an admission gate."""
from datetime import datetime
import hashlib
import json
import math
import os
import struct

GOAL = 50
CUTOFF = 0.40
CAS = """
if (redis.call('GET', KEYS[1]) or '') ~= ARGV[1] then return 0 end
redis.call('SET', KEYS[1], ARGV[2])
return 1
"""


def probability(values):
    from scalp_rf_v1 import TREES
    # sklearn converts inputs to float32 before comparing to double thresholds.
    x = struct.unpack("9f", struct.pack("9f", *values))
    if not all(map(math.isfinite, x)):
        raise ValueError("invalid features")
    total = 0.0
    for tree in TREES:
        i = 0
        while isinstance(tree[i], tuple):
            j, threshold, right = tree[i]
            i = i + 1 if x[j] <= threshold else right
        total += tree[i]
    return total / len(TREES)


def features(s):
    d = s["score_detail"]
    r = d["regime"]
    e, stop, target = s["entry"], s["sl"], s["target"]
    score, ctx, h1 = s["strength"], d["context"]["points"], d["h1"]
    values = [score, ctx, h1, r["chop"], r["adx"], r["atr_vs_median"],
              s["quality"]["ext_atr"], e, stop, target, d["base"]]
    if not (all(type(v) in (int, float) and math.isfinite(v) for v in values)
            and 0 < target < e < stop and s["quality"]["ok"] is True
            and 105 <= score <= 130 and 0 <= ctx <= 25 and h1 in (-5, 0, 5)
            and 0 <= d["base"] <= 100 and d["passes"] is True
            and score == d["final"] == round(d["base"] + ctx + h1, 1)):
        raise ValueError("invalid setup")
    return values[:7] + [100 * (stop-e)/e, (e-target)/(stop-e)]


def _key(env):
    if (env != "production" or os.getenv("VERCEL_ENV") != "production"
            or os.getenv("SCALP_RF_SHADOW") != "1"):
        return None
    import hl_account as ha
    if ha._env() != "testnet":
        return None
    address = ha.account_address()
    if address:
        return "scalp:rf40:v1:production:testnet:" + hashlib.sha256(address.lower().encode()).hexdigest()


def _read(key):
    import kv
    if not kv.kv_enabled():
        raise RuntimeError("KV unavailable")
    raw = kv.get_strict(key)
    return raw, json.loads(raw) if raw is not None else []


def observe(env, acct, setups, decisions, records, now):
    entered = {d["symbol"] for d in decisions if d.get("decision") == "entered"
               and d.get("direction") == "SHORT" and d.get("protection") == "STOP_CONFIRMED"}
    if not entered:
        return
    key = _key(env)
    import hl_account as ha
    if (not key or acct.get("env") != "testnet"
            or acct.get("address", "").lower() != ha.account_address().lower()):
        return
    import kv
    from scalp_rf_v1 import FIELDS
    raw, events = _read(key)
    for _ in range(3):
        if len(events) >= GOAL:
            return
        seen = {(e["symbol"], e["slot"]) for e in events}
        additions = []
        for rec in records.values():
            if (rec.get("symbol") not in entered or rec.get("opened_ms") != now
                    or rec.get("direction") != "SHORT" or rec.get("kind") != "engine"
                    or rec.get("state") != "open" or rec.get("protection") != "STOP_CONFIRMED"):
                continue
            identity = rec["symbol"], rec["slot_ms"]
            if identity in seen:
                continue
            matches = [s for s in setups if (s.get("symbol"), s.get("slot_ms")) == identity
                       and s.get("direction") == "SHORT" and s.get("kind") == "engine"]
            if len(matches) != 1:
                continue
            try:
                x = features(matches[0])
                p = probability(x)
            except (KeyError, ValueError, TypeError, OverflowError):
                continue
            additions.append(dict(symbol=identity[0], slot=identity[1], placed=rec["placed_ms"],
                                  features=dict(zip(FIELDS, x)), probability=p, would_skip=p < CUTOFF))
            seen.add(identity)
        if not additions:
            return
        payload = json.dumps((events + additions)[:GOAL], allow_nan=False)
        if kv._kv_cmd("EVAL", CAS, 1, key, raw or "", payload, require_result=True) == 1:
            return
        raw, events = _read(key)
    raise RuntimeError("RF study write conflict")


def _ms(value):
    return round(datetime.fromisoformat(value).timestamp() * 1000)


def summarize(events, rows):
    closed = {(r["symbol"], _ms(r["setup_close_time"]), _ms(r["placed_at"])): r
              for r in rows if r["status"] == "CLOSED" and r["direction"] == "SHORT"
              and r["exit_price"] is not None and r["pnl_usd"] is not None}
    results = []
    for event in events:
        row = closed.get((event["symbol"], event["slot"], event["placed"]))
        if row:
            results.append(dict(event, net=row["pnl_usd"], fees=row["fees_usd"],
                                exit_ms=_ms(row["closed_at"])))
    results.sort(key=lambda r: r["exit_ms"])
    skipped = [r["net"] for r in results if r["would_skip"]]

    def totals(group):
        net = peak = drawdown = 0
        for r in group:
            net += r["net"]
            peak = max(peak, net)
            drawdown = max(drawdown, peak - net)
        return dict(trades=len(group), net=round(net, 4), max_drawdown=round(drawdown, 4),
                    fees=round(sum(r["fees"] for r in group), 4)
                    if all(r["fees"] is not None for r in group) else None)

    return dict(status="complete" if len(results) == GOAL else
                "awaiting_outcomes" if len(events) == GOAL else "tracking",
                goal=GOAL, count=len(events), resolved=len(results), threshold=CUTOFF,
                events=events, outcomes=results, would_skip=sum(e["would_skip"] for e in events),
                actual=totals(results), retained_only=totals([r for r in results if not r["would_skip"]]),
                missed_winners=sum(v > 0 for v in skipped), avoided_losses=sum(v < 0 for v in skipped),
                missed_usd=round(sum(max(0, v) for v in skipped), 4),
                avoided_usd=round(-sum(min(0, v) for v in skipped), 4))


def report(env):
    key = _key(env)
    if not key:
        return {"status": "inactive"}
    import scalp_store
    _, events = _read(key)
    return summarize(events, scalp_store.recent(env, days=365, limit=5000) if events else [])
