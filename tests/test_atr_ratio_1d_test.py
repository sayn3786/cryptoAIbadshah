"""Coin ATR-ratio backtest: ratio, bands, drawdown curve, both rules."""
import math
import os
import random
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import atr_ratio_1d_test as ar                                         # noqa: E402

DAY = ar.DAY_MS


def _bars(rng_by_day):
    out, c = [], 100.0
    for k, w in enumerate(rng_by_day):
        out.append({"timestamp": k * DAY, "open": c, "high": c + w / 2, "low": c - w / 2, "close": c, "volume": 1.0})
    return out


def test_atr_matches_reversal_helper_and_ratio():
    d = _bars([2.0] * 200 + [8.0] * 14)
    atrs = ar.atr_series(d)
    assert abs(atrs[150] - ar.rv._atr(d[136:151])) < 1e-9
    want = ((13 * 2.0 + 8.0) / 14) / 2.0                               # day 200: one wide bar vs a flat 100 days
    assert abs(ar.ratio_at(atrs, 200) - want) < 1e-9
    assert ar.band(ar.ratio_at(ar.atr_series(_bars([2.0] * 200 + [40.0] * 14)), 213)) == "expansion"
    assert ar.ratio_at(atrs, 50) is None                               # not 100 days of ATR yet
    assert ar.band(0.5) == "compression" and ar.band(1.0) == "normal" and ar.band(None) is None


def test_curve_drawdown():
    c = ar.curve([1, 1, -1, -1, -1, 2])
    assert c == {"total_r": 1.0, "max_dd": 3.0, "ratio": 0.33}


def _ev(r, ts, b):
    return {"r": r, "ts": ts, "band": b, "direction": "LONG", "symbol": "X"}


def test_rules():
    rnd = random.Random(3)
    a = ar.rgs.ERA_SPLIT - 10 * DAY
    bad = [_ev(rnd.gauss(-0.5, 0.4), a + k, "expansion") for k in range(40)] + \
          [_ev(rnd.gauss(0.25, 0.4), a + 100 + k, "normal") for k in range(300)]
    e = ar.era(bad)
    assert e["filter"] and e["size_ok"]
    calm = [_ev(rnd.gauss(0.1, 0.4), a + k, "expansion" if k % 5 == 0 else "normal") for k in range(300)]
    e2 = ar.era(calm)
    assert not e2["filter"]
    few = [_ev(-1, a + k, "expansion") for k in range(29)] + [_ev(0.5, a + 100 + k, "normal") for k in range(50)]
    assert not ar.era(few)["filter"] and not ar.era(few)["size_ok"]
    txt = ar.render_telegram({"eras": {"A": e, "B": e}, "filter": True, "sizing": True, "coins": ["X"], "n": 1})
    assert "Q1 — skip 1D picks in an expansion: YES ✅" in txt and "half risk in an expansion: YES ✅" in txt


def test_scan_real_engine_and_cooldown():
    d = [{"timestamp": k * DAY, "open": 100 + 5 * math.sin(k / 7), "high": 103 + 5 * math.sin(k / 7) + (k % 40 == 0) * 9,
          "low": 97 + 5 * math.sin(k / 7), "close": 100 + 5 * math.sin((k + 1) / 7), "volume": 1.0} for k in range(500)]
    assert isinstance(ar.scan(d[:320], "ETH", {}), list)
    sig = lambda w, s, f: {"direction": "SHORT", "strength": 70}           # noqa: E731
    got = ar.scan(d, "ETH", {}, signal_fn=sig)
    idx = [e["ts"] // DAY for e in got]
    assert got and all(b - a >= 20 for a, b in zip(idx, idx[1:]))
