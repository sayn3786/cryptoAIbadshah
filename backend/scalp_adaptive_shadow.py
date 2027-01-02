"""Paired BTC threshold study. Only observes already protected testnet Shorts."""
from decimal import Decimal
import hashlib
import json
import math
import os

import scalp_rf_shadow as journal

BAR = 900_000
GOAL = 50
THRESHOLDS = ("1", "1.5", "2")


def _key(env, acct=None):
    if (os.getenv("SCALP_ADAPTIVE_BTC_SHADOW") != "1" or env != "production"
            or os.getenv("VERCEL_ENV") != "production"):
        return None
    import hl_account as ha
    if ha._env() != "testnet":
        return None
    address = (ha.account_address() or "").lower()
    if not address or (acct is not None and (
            acct.get("env") != "testnet" or acct.get("address", "").lower() != address)):
        return None
    return "scalp:adaptive-btc:v1:testnet:" + hashlib.sha256(address.encode()).hexdigest()


def evidence(bars, slot):
    window = (bars or [])[-97:]
    if len(window) != 97:
        raise ValueError("Missing BTC history")
    prices = []
    for i, bar in enumerate(window):
        price = bar.get("close")
        if (bar.get("timestamp") != slot - (97-i)*BAR or type(price) not in (int, float)
                or not math.isfinite(price) or price <= 0):
            raise ValueError("Invalid BTC history")
        prices.append(price)
    # Compare unrounded prices so both exact boundaries stay sideways.
    old, last = Decimal(str(prices[0])), Decimal(str(prices[-1]))
    move = (last - old) * 100
    reversal = prices[-2] < prices[-5] and prices[-1] > prices[-2]
    decisions = {}
    for h in THRESHOLDS:
        bound = old * Decimal(h)
        regime = "bullish" if move > bound else "bearish" if move < -bound else "sideways"
        decisions[h] = dict(regime=regime, would_skip=(
            regime == "bullish" or (regime == "sideways" and reversal)))
    return dict(close_24h_ago=prices[0], btc_closes=prices[-5:], btc_change_pct=float(move / old),
                reversal=reversal, decisions=decisions)


def observe(env, acct, setups, decisions, records, now, btc_bars):
    entered = {d["symbol"] for d in decisions if d.get("decision") == "entered"
               and d.get("direction") == "SHORT" and d.get("protection") == "STOP_CONFIRMED"}
    if not entered or not acct:
        return
    key = _key(env, acct)
    if not key:
        return
    slot = now // BAR * BAR
    symbols = []
    for rec in records.values():
        symbol = rec.get("symbol")
        if (symbol in entered and rec.get("slot_ms") == slot and rec.get("placed_ms") == now
                and rec.get("opened_ms") == now and rec.get("state") == "open"
                and rec.get("kind") == "engine" and rec.get("direction") == "SHORT"
                and rec.get("protection") == "STOP_CONFIRMED"
                and sum(s.get("symbol") == symbol and s.get("slot_ms") == slot
                        and s.get("direction") == "SHORT" and s.get("kind") == "engine"
                        for s in setups) == 1):
            symbols.append(symbol)
    if not symbols:
        return
    import kv
    for _ in range(3):
        raw, events = journal._read(key)
        if len(events) >= GOAL:
            return
        seen = {e["symbol"] for e in events if e["slot"] == slot}
        fresh = [s for s in dict.fromkeys(symbols) if s not in seen]
        if not fresh:
            return
        signal = evidence(btc_bars, slot)
        events.extend(dict(symbol=s, slot=slot, placed=now, **signal) for s in fresh)
        payload = json.dumps(events[:GOAL], allow_nan=False)
        if kv._kv_cmd("EVAL", journal.CAS, 1, key, raw or "", payload, require_result=True) == 1:
            return
    raise RuntimeError("Adaptive BTC journal conflict")


def summarize(events, rows):
    # Reuse the settlement join and fee/drawdown accounting, not the RF scoring rule.
    result = {}
    for h in THRESHOLDS:
        tagged = [dict(e, would_skip=e["decisions"][h]["would_skip"]) for e in events]
        view = journal.summarize(tagged, rows)
        if not result:
            outcomes = [{k: v for k, v in o.items() if k != "would_skip"} for o in view["outcomes"]]
            result = dict(status=view["status"], goal=GOAL, count=len(events), resolved=len(outcomes),
                          events=events, outcomes=outcomes, actual=view["actual"], thresholds={})
        metrics = {k: view[k] for k in ("retained_only", "would_skip", "avoided_losses",
                                        "missed_winners", "avoided_usd", "missed_usd")}
        metrics["net_change"] = round(view["retained_only"]["net"] - view["actual"]["net"], 4)
        result["thresholds"][h] = metrics
    return result


def report(env):
    key = _key(env)
    if not key:
        return {"status": "inactive"}
    import scalp_store
    _, events = journal._read(key)
    return summarize(events, scalp_store.recent(env, days=365, limit=5000) if events else [])
