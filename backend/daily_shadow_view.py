"""Aggregate 1D research reads. No order, tracker, scheduler or publishing calls."""
import json
import time
from concurrent.futures import ThreadPoolExecutor

# Aggregate fields only from the verified 20261230-192058 offline checkpoint.
# Do not deploy raw offline artifacts.
CHECKPOINT = {
    "as_of": "2026-12-30T11:21:44.356791+00:00",
    "prepared_rows": 122, "training_ready": False, "model_fitted": False,
    "rejected_reasons": {"MISSING_ACCEPTED_RECEIPT": 86, "LABEL_NOT_MATURE": 5},
    "coverage": {
        "train": {"publication_days": 35, "proposed_minimum_days": 60},
        "validation": {"publication_days": 0, "proposed_minimum_days": 20},
        "test": {"publication_days": 0, "proposed_minimum_days": 20},
    },
}


def paper(keys):
    import kv
    import rev_forward as rev
    import sig1d_forward as sig
    import rsi3_forward as rsi
    import size_cap
    import liq_lean_shadow as liq
    import money_lean_shadow as money

    def read(key):
        try:
            raw = kv.get_strict(key)
            rows = json.loads(raw) if raw is not None else None
            if isinstance(rows, list) and all(isinstance(r, dict) for r in rows):
                return rows
        except Exception:
            return None

    data = {name: read(key) for name, key in keys.items()}
    now = int(time.time() * 1000)
    result = {}
    for name, rows in data.items():
        if rows is None:
            continue
        try:
            base = data["signal"]
            if name == "signal":
                result[name] = dict(sig.summary(rows), enabled=sig.enabled())
                result["size"] = size_cap.paper_compare(rows)
            elif name == "reversal":
                result[name] = dict(rev.summary(rows), enabled=rev.enabled())
            elif name == "rsi":
                result[name] = dict(rsi.summary(rows), enabled=rsi.enabled())
            elif base is not None:
                result[name] = (liq.verdict(base, rows, now) if name == "liquidation"
                                else money.verdict(base, rows, name, now))
        except Exception:
            continue
    return result


def picks(store, fetch, symbols):
    """Use the weekly study's original cohort and candle windows, on demand only."""
    import close_publish
    import shadow_tp1_btc as study

    rows = store.list_closed_with_snapshots(strategy_version=close_publish.STRATEGY_VERSION,
                                            include_archived=True, offset=0, limit=1000)
    daily = store.attach_targets([r for r in rows if str(r.get("timeframe")).upper() == "1D"])
    btc, reason = fetch("BTC", "1D", limit=400)
    if reason or not btc:
        raise ValueError("BTC unavailable")

    def candles(symbol):
        try:
            bars, why = fetch(symbol, "1D", limit=150)
            return None if why else bars
        except Exception:
            return None

    others = [s for s in symbols if s != "BTC"]
    with ThreadPoolExecutor(max_workers=6) as pool:
        history = {s: bars for s, bars in zip(others, pool.map(candles, others)) if bars}
    history["BTC"] = btc
    result = study.summary(daily, btc, int(time.time() * 1000), history)
    return dict(result, available=len(history), universe=len(others)+1, at_limit=len(rows) == 1000)
