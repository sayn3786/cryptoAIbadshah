"""Prospective testnet study. Only the admin report consumes these deadlines."""
import hashlib
import json
import math

import hl_account as ha
import hl_execution as hx
import hl_meta
import kv
import scalp_live as sl

H = 3600000
DAY = 24 * H
GOAL = 30
CAS = """
if (redis.call('GET', KEYS[1]) or '') ~= ARGV[1] then return 0 end
redis.call('SET', KEYS[1], ARGV[2])
return 1
"""


def _key(env):
    addr = ha.account_address().lower()
    if (env == "production" and ha._env() == "testnet" and addr
            and sl.max_hold_ms() == 8 * H and sl.auto_enabled()):
        return "scalp:expiry:v1:production:testnet:" + hashlib.sha256(addr.encode()).hexdigest()


def _read(key):
    if not kv.kv_enabled():
        raise RuntimeError("KV unavailable")
    raw = kv.get_strict(key)
    return raw, json.loads(raw) if raw is not None else {"events": [], "last_scan_ms": 0}


def report(env):
    key = _key(env)
    if not key:
        return {"status": "inactive"}
    _, state = _read(key)
    events = state["events"]
    return dict(state, count=len(events), goal=GOAL, distinct_trades=len({e["trade"] for e in events}),
                status="complete" if len(events) == GOAL else
                "tracking" if state["last_scan_ms"] else "awaiting_scan")


def extend(events, rec, at, reason, cause, size, stop):
    opened = rec["opened_ms"]
    base = opened + 8 * H
    end = (opened // DAY + 1) * DAY
    trade = f"{rec['coin']}:{rec['direction']}:{opened}"
    prior = [e for e in events if e["trade"] == trade]
    if len(events) >= GOAL or not opened < at < base or any(e["cause"] == cause for e in prior):
        return
    before = prior[-1]["deadline_ms"] if prior else min(base, end)
    after = min(at + {"signal": 2, "tp1_be": 4}[reason] * H, opened + 12 * H, end)
    if after > before:
        events.append(dict(trade=trade, at_ms=at, reason=reason, cause=cause,
                           baseline_ms=base, previous_ms=before, deadline_ms=after,
                           remaining=size, stop=stop))


def _evidence(rec, pos, orders, fills, table, now, signals):
    coin, direction = rec["coin"], rec["direction"]
    opened = rec["opened_ms"]
    long = direction == "LONG"
    size = float(pos["size"])
    if not (pos["side"] == direction.lower() and 0 < size <= float(rec["size"])
            and math.isfinite(size) and rec.get("protection") == "STOP_CONFIRMED"):
        return []
    exits = [o for o in orders if o["coin"] == coin and o.get("reduceOnly") is True
             and o.get("side") == ("A" if long else "B")]
    stops = [o for o in exits if o.get("orderType") == "Stop Market"
             and float(o["sz"]) >= size and opened <= o["timestamp"]]
    if len(stops) != 1:
        return []
    stop = float(stops[0]["triggerPx"])
    at = stops[0]["timestamp"]
    if not 0 < stop < math.inf:
        return []
    candidates = []
    for s in signals:
        if (s["symbol"] == rec["symbol"] and s["direction"] == direction
                and opened < s["slot_ms"] <= now < s["slot_ms"] + sl.M15_MS):
            candidates.append((now, "signal", str(s["slot_ms"]), size, stop))
    if not fills or size >= float(rec["size"]) or at > now:
        return candidates
    be = hl_meta.round_price(float(pos["entry_px"]), int(table[coin]["sz_decimals"]))
    if not be or not (stop >= be if long else stop <= be):
        return candidates
    sid = sl.signal_id(rec["symbol"])
    ids = {hx.client_order_id(sid, intent, slot)
           for slot in range(opened // sl.M15_MS * sl.M15_MS, at + 1, sl.M15_MS)
           for intent in ("tp1-upd", "tp1-add", "tp1")}
    taken = [f for f in fills if f["coin"] == coin and f.get("cloid") in ids
             and f["dir"] == "Close " + direction.title() and opened <= f["time"] < at]
    if (taken and len({f["oid"] for f in taken}) == 1
            and not any(o.get("oid") == taken[0]["oid"] for o in exits)
            and math.isclose(sum(float(f["sz"]) for f in taken), float(rec["size"]) - size,
                             rel_tol=0, abs_tol=1e-8)):
        candidates.append((at, "tp1_be", "tp1", size, stop))
    return candidates


def observe(env, acct, recs, timed, orders, fills, table, now, setups, results, decisions):
    key = _key(env)
    addr = ha.account_address()
    if not key or acct.get("env") != "testnet" or acct.get("address", "").lower() != addr.lower():
        return
    raw, state = _read(key)
    if len(state["events"]) >= GOAL or now <= state["last_scan_ms"]:
        return
    signals = [s for s, r, d in zip(setups, results, decisions)
               if d["decision"] == "managed" and r.get("ok") and (r.get("updated") or r.get("added"))
               and s.get("kind") == "engine" and s["strength"] >= sl.min_strength()]
    signals = [s for s in signals if any(
        r.get("symbol") == s["symbol"] and 6 * H < now - r.get("opened_ms", now) < 8 * H
        for r in recs.values() if r.get("state") == "open")]
    latest = ha._post_info({"type": "frontendOpenOrders", "user": addr},
                           env="testnet") if signals else orders
    positions = {p["coin"]: p for p in acct["open_positions"]}
    # The pre-scan position predates successful adds. Confirm the new quantity
    # against the replacement stop before considering an extension.
    added = {r["symbol"] for r in results if r.get("ok") and r.get("added")}
    if any(s["symbol"] in added for s in signals):
        refreshed = ha.account_state(addr, env="testnet")
        if refreshed.get("positions_incomplete"):
            return
        current = {p["coin"]: p for p in refreshed["open_positions"]}
        for coin, rec in recs.items():
            if rec["symbol"] in added:
                positions[coin] = current.get(coin)
    pending = []
    for rec in list(recs.values()) + timed:
        pos = positions.get(rec["coin"])
        if not pos or rec.get("kind") != "engine" or rec.get("state") != "open":
            continue
        opened = rec["opened_ms"]
        if not 0 < now - opened < 9 * H or opened < state.get("start_ms", now):
            continue
        if rec["symbol"] in added and float(pos["size"]) != float(rec["size"]):
            continue
        if fills is None and float(pos["size"]) < float(rec["size"]):
            fills = ha._post_info({"type": "userFills", "user": addr}, env="testnet")
        book = orders if rec in timed else latest
        for candidate in _evidence(rec, pos, book or [], fills, table, now, signals):
            pending.append((candidate, rec))
    for _ in range(3):
        state.setdefault("start_ms", now)
        state["last_scan_ms"] = max(now, state["last_scan_ms"])
        # An early BE move consumes the trigger even if it grants no extra time.
        seen = state["first_be"] = {k: t for k, t in state.get("first_be", {}).items()
                                    if now < t + 9 * H}
        for candidate, rec in sorted(pending, key=lambda item: item[0][0]):
            if candidate[1] == "tp1_be":
                identity = f"{rec['coin']}:{rec['opened_ms']}"
                if identity in seen:
                    continue
                seen[identity] = rec["opened_ms"]
            extend(state["events"], rec, *candidate)
        if kv._kv_cmd("EVAL", CAS, 1, key, raw or "", json.dumps(state, allow_nan=False),
                      require_result=True) == 1:
            return
        raw, state = _read(key)
    raise RuntimeError("shadow write conflict")
