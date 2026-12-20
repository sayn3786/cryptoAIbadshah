"""Independent post-scan Short study. No execution, exchange or notification calls."""
from collections import Counter
import hashlib
import json
import math
import os

import hl_account as ha
import kv
import scalp_live as sl
from scalp_rf_shadow import probability

BAR = 900000
DAY = 96 * BAR
LIMIT = 500
CUTOFF = .40
CAS = """
if (redis.call('GET', KEYS[1]) or '') ~= ARGV[1] then return 0 end
redis.call('SET', KEYS[1], ARGV[2])
return 1
"""


def key(env):
    if (env == "production" and os.getenv("VERCEL_ENV") == "production"
            and os.getenv("SCALP_SIGNAL_SHADOW") == "1" and ha._env() == "testnet"):
        address = ha.account_address()
        if address:
            return "scalp:signals:short:v1:production:testnet:" + hashlib.sha256(address.lower().encode()).hexdigest()


def read(k):
    if not kv.kv_enabled():
        raise RuntimeError("KV unavailable")
    raw = kv.get_strict(k)
    return raw, json.loads(raw) if raw is not None else {"events": [], "evicted": 0}


def finite(values):
    return all(type(x) in (int, float) and math.isfinite(x) for x in values)


def score(s):
    # Same feature order as the frozen RF. Quality rejection is recorded
    # separately and never overridden to obtain a score.
    d = s["score_detail"]
    regime = d["regime"]
    e, stop, target = s["entry"], s["sl"], s["target"]
    x = [s["strength"], d["context"]["points"], d["h1"], regime["chop"],
         regime["adx"], regime["atr_vs_median"], s["quality"]["ext_atr"],
         100 * (stop - e) / e, (e - target) / (stop - e)]
    return probability(x) if finite(x) else None


def candidate(s, kept, claimed, decisions, now):
    t = s["slot_ms"]
    if (s.get("kind") != "engine" or s.get("direction") != "SHORT"
            or type(t) is not int or t != now // BAR * BAR or not sl.in_session(t)
            or not sl.valid_engine_score(s) or s["strength"] < 105):
        return None
    e, stop, target = s["entry"], s["sl"], s["target"]
    if not finite([e, stop, target]) or not 0 < target < e < stop:
        return None
    sym = s["symbol"]
    if sym not in kept:
        decision, reason = "rejected", "LEAN_FILTER"
    elif sym not in claimed:
        decision, reason = "unclaimed", "DUPLICATE_OR_CLAIM_FAILURE"
    else:
        d = decisions.get((sym, "SHORT"), {})
        decision, reason = d.get("decision", "unconfirmed"), d.get("reason")
    try:
        p = score(s)
    except (TypeError, ValueError, KeyError, OverflowError):
        p = None
    return dict(symbol=sym, direction="SHORT", slot=t, strength=s["strength"],
                decision=decision, reason=reason, quality_ok=s.get("quality", {}).get("ok"),
                probability=p, would_skip=None if p is None else p < CUTOFF,
                stop=stop, target=target, status="pending")


def settle(event, bars, now):
    """Next bar open, fixed levels, stop first, bounded by 8h and UTC session end."""
    start = event["slot"]
    end = min(start + 32 * BAR, (start // DAY + 1) * DAY)
    stop, target = event["stop"], event["target"]
    for t in range(start, end, BAR):
        if t + BAR > now:
            return
        b = bars.get(t)
        if not b:
            if now >= end + DAY:
                event["status"] = "missing_bars"
            return
        o, h, low, close = [b.get(k) for k in ("open", "high", "low", "close")]
        if not finite([o, h, low, close]) or not 0 < low <= min(o, close) <= max(o, close) <= h:
            event["status"] = "invalid_bar"
            return
        if t == start:
            entry = o
            if not target < entry < stop:
                event["status"] = "gap_at_entry"
                return
        if h >= stop:
            px, why = max(o, stop), "stop"
        elif low <= target:
            px, why = target, "target"
        elif t + BAR == end:
            px, why = close, "timeout"
        else:
            continue
        exit_fee = .00015 if why == "target" else .00065
        net = 1 - px / entry - .00065 - exit_fee * px / entry
        event.update(status="closed", entry=entry, exit_price=px, exit_ms=t + BAR,
                     reason_exit=why, net_bps=round(net * 10000, 6))
        return


def observe(env, found, kept, claimed, book, candles, now):
    k = key(env)
    if not k:
        return
    decisions = {(d["symbol"], d["direction"]): d for d in book.get("decisions", [])}
    allowed = {s["symbol"] for s in kept}
    sent = {s["symbol"] for s in claimed}
    new = []
    for s in found:
        try:
            event = candidate(s, allowed, sent, decisions, now)
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if event:
            new.append(event)
    for _ in range(3):
        raw, state = read(k)
        events = state["events"]
        seen = {(x["symbol"], x["slot"]) for x in events}
        for event in new:
            identity = event["symbol"], event["slot"]
            if identity not in seen:
                events.append(event.copy())
                seen.add(identity)
        by_symbol = {}
        for event in events:
            if event["status"] != "pending":
                continue
            sym = event["symbol"]
            if sym not in by_symbol:
                index = {}
                for bar in candles.get(sym) or []:
                    t = bar.get("timestamp")
                    index[t] = bar if t not in index else None
                by_symbol[sym] = index
            settle(event, by_symbol[sym], now)
        events.sort(key=lambda e: (e["slot"], e["symbol"]))
        if len(events) > LIMIT:
            state["evicted"] += len(events) - LIMIT
            state["events"] = events[-LIMIT:]
        if raw == json.dumps(state, allow_nan=False, separators=(",", ":")):
            return
        state["last_update_ms"] = max(now, state.get("last_update_ms", 0))
        payload = json.dumps(state, allow_nan=False, separators=(",", ":"))
        if kv._kv_cmd("EVAL", CAS, 1, k, raw or "", payload, require_result=True) == 1:
            return
    raise RuntimeError("signal shadow conflict")


def metrics(group):
    returns = [x["net_bps"] for x in group if x["status"] == "closed"]
    n = len(returns)
    return dict(setups=len(group), closed=n,
                win_rate_pct=round(100 * sum(x > 0 for x in returns) / n, 2) if n else None,
                mean_net_bps=round(sum(returns) / n, 3) if n else None)


def report(env):
    k = key(env)
    if not k:
        return {"status": "inactive"}
    _, state = read(k)
    events = state["events"]
    groups = {}
    for decision in sorted({x["decision"] for x in events}):
        group = [x for x in events if x["decision"] == decision]
        groups[decision] = {name: metrics([x for x in group if x["would_skip"] is flag])
                            for name, flag in (("below", True), ("retained", False), ("unscored", None))}
    return dict(status="tracking" if state.get("last_update_ms") else "awaiting_scan",
                hypothetical_only=True, threshold=CUTOFF, limit=LIMIT, count=len(events),
                outcomes=Counter(x["status"] for x in events), groups=groups,
                reasons=Counter(x["reason"] for x in events if x["reason"]), **state)
