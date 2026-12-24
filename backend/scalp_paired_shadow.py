"""Independent, opt-in paired predictions for newly protected testnet Shorts."""
import hashlib
import json
import os
import struct

import scalp_rf_shadow as rf


def _key(env):
    if (env != "production" or os.getenv("VERCEL_ENV") != "production"
            or os.getenv("SCALP_PAIRED_SHADOW") != "1"):
        return None
    import hl_account as ha
    if ha._env() != "testnet":
        return None
    address = ha.account_address()
    if address:
        from scalp_paired_model import SOURCE
        from scalp_rf_v1 import SOURCE as baseline
        namespace = f"{address.lower()}:{baseline}:{SOURCE}:{rf.CUTOFF}"
        return "scalp:paired:v1:testnet:" + hashlib.sha256(namespace.encode()).hexdigest()


def _forest(trees, values):
    fmt = f"{len(values)}f"
    x = struct.unpack(fmt, struct.pack(fmt, *values))
    total = 0.0
    for tree in trees:
        i = 0
        while isinstance(tree[i], tuple):
            j, threshold, right = tree[i]
            i = i + 1 if x[j] <= threshold else right
        total += tree[i]
    return total / len(trees)


def predict(x):
    from scalp_paired_model import STAGE1, STAGE2
    p = rf.probability(x)
    first = _forest(STAGE1, x)
    return dict(v1=p, setup=first, two_stage=_forest(STAGE2, [*x, first]))


def observe(env, acct, setups, decisions, records, now):
    if os.getenv("SCALP_PAIRED_SHADOW") != "1":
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
    pairs = {}
    for rec in records.values():
        symbol = rec.get("symbol")
        if (symbol not in entered or rec.get("opened_ms") != now or rec.get("placed_ms") != now
                or rec.get("direction") != "SHORT" or rec.get("kind") != "engine"
                or rec.get("state") != "open" or rec.get("protection") != "STOP_CONFIRMED"):
            continue
        slot = rec.get("slot_ms")
        if type(slot) is not int or slot != now // 900000 * 900000:
            continue
        matches = [s for s in setups if s.get("symbol") == symbol and s.get("slot_ms") == slot
                   and s.get("direction") == "SHORT" and s.get("kind") == "engine"]
        if len(matches) != 1:
            continue
        try:
            scores = predict(rf.features(matches[0]))
        except (KeyError, ValueError, TypeError, OverflowError):
            continue
        pairs[symbol, slot] = dict(symbol=symbol, slot=slot, placed=now, **scores)
    for _ in range(3):
        seen = {(e["symbol"], e["slot"]) for e in events}
        additions = [v for k, v in pairs.items() if k not in seen]
        if not additions or len(events) >= rf.GOAL:
            return
        payload = json.dumps((events + additions)[:rf.GOAL], allow_nan=False)
        if kv._kv_cmd("EVAL", rf.CAS, 1, key, raw or "", payload, require_result=True) == 1:
            return
        raw, events = rf._read(key)
    raise RuntimeError("Paired study write conflict")


def summarize(events, rows):
    comparison = {}
    for model in ("v1", "two_stage"):
        view = rf.summarize([dict(e, would_skip=e[model] < rf.CUTOFF) for e in events], rows)
        outcomes = view.pop("outcomes")
        view.pop("events")
        if not comparison:
            comparison = {k: view[k] for k in
                          ("status", "count", "resolved", "goal", "threshold", "actual")}
            comparison["events"] = events
            comparison["outcomes"] = [{k: v for k, v in o.items() if k != "would_skip"}
                                      for o in outcomes]
            comparison["disagreements"] = sum((e["v1"] < rf.CUTOFF) !=
                                               (e["two_stage"] < rf.CUTOFF) for e in events)
        metrics = {k: v for k, v in view.items() if k not in comparison}
        metrics["brier"] = (sum((o[model] - int(o["net"] > 0)) ** 2 for o in outcomes)
                            / len(outcomes) if outcomes else None)
        comparison[model] = metrics
    return comparison


def report(env):
    key = _key(env)
    if not key:
        return {"status": "inactive"}
    import scalp_store
    _, events = rf._read(key)
    return summarize(events, scalp_store.recent(env, days=365, limit=5000) if events else [])
