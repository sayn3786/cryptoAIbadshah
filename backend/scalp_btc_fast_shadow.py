"""Independent, opt-in RF40 and BTC fast reversal study for newly protected testnet Shorts."""
import hashlib
import json
import math
import os

import scalp_rf_shadow as rf


def _key(env):
    if (env != "production" or os.getenv("VERCEL_ENV") != "production"
            or os.getenv("SCALP_BTC_FAST_SHADOW") != "1"):
        return None
    import hl_account as ha
    if ha._env() != "testnet":
        return None
    address = ha.account_address()
    if address:
        from scalp_rf_v1 import SOURCE as baseline
        namespace = f"{address.lower()}:{baseline}:{rf.CUTOFF}"
        return "scalp:btc-fast:v1:testnet:" + hashlib.sha256(namespace.encode()).hexdigest()


BAR = 900_000


def evidence(bars, slot):
    """Five closes ending at the setup slot, never the forming candle."""
    window = (bars or [])[-5:]
    if len(window) != 5:
        return None
    closes = []
    for i, bar in enumerate(window):
        price = bar.get("close")
        if (type(bar.get("timestamp")) is not int or bar["timestamp"] != slot - (5-i)*BAR
                or type(price) not in (int, float) or not math.isfinite(price) or price <= 0):
            return None
        closes.append(price)
    return closes


def observe(env, acct, setups, decisions, records, now, btc_bars):
    if os.getenv("SCALP_BTC_FAST_SHADOW") != "1":
        return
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
    raw, events = rf._read(key)
    if len(events) >= rf.GOAL:
        return
    closes = evidence(btc_bars, now // BAR * BAR)
    if closes is None:
        raise ValueError("Missing closed BTC window")
    reversal = closes[-2] < closes[0] and closes[-1] > closes[-2]
    pairs = {}
    for rec in records.values():
        symbol = rec.get("symbol")
        if (symbol not in entered or rec.get("opened_ms") != now or rec.get("placed_ms") != now
                or rec.get("direction") != "SHORT" or rec.get("kind") != "engine"
                or rec.get("state") != "open" or rec.get("protection") != "STOP_CONFIRMED"):
            continue
        slot = rec.get("slot_ms")
        if type(slot) is not int or slot != now // BAR * BAR:
            continue
        matches = [s for s in setups if s.get("symbol") == symbol and s.get("slot_ms") == slot
                   and s.get("direction") == "SHORT" and s.get("kind") == "engine"]
        if len(matches) != 1:
            continue
        try:
            values = rf.features(matches[0])
            score = rf.probability(values)
        except (KeyError, ValueError, TypeError, OverflowError):
            continue
        pairs[symbol, slot] = dict(
            symbol=symbol, slot=slot, placed=now, features=values, probability=score,
            btc_closes=closes, reversal=reversal, ml_skip=score < rf.CUTOFF,
            would_skip=score < rf.CUTOFF or reversal)
    for _ in range(3):
        seen = {(e["symbol"], e["slot"]) for e in events}
        additions = [v for k, v in pairs.items() if k not in seen]
        if not additions or len(events) >= rf.GOAL:
            return
        payload = json.dumps((events + additions)[:rf.GOAL], allow_nan=False)
        if kv._kv_cmd("EVAL", rf.CAS, 1, key, raw or "", payload, require_result=True) == 1:
            return
        raw, events = rf._read(key)
    raise RuntimeError("BTC fast study write conflict")


def summarize(events, rows):
    view = rf.summarize(events, rows)
    for name, skipped in (("actual", False), ("retained_only", True)):
        group = view[name]
        wins = sum(o["net"] > 0 for o in view["outcomes"] if not skipped or not o["would_skip"])
        group.update(wins=wins, win_rate=wins / group["trades"] if group["trades"] else None)
    view["net_change"] = round(view["retained_only"]["net"] - view["actual"]["net"], 4)
    view["btc_only_skips"] = sum(e["reversal"] and not e["ml_skip"] for e in events)
    return view


def report(env):
    key = _key(env)
    if not key:
        return {"status": "inactive"}
    import scalp_store
    _, events = rf._read(key)
    return summarize(events, scalp_store.recent(env, days=365, limit=5000) if events else [])
