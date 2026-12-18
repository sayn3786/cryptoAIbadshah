"""Volatility-targeting backtest: BTC weights, same trades / sized books, rule."""
import math
import os
import random
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import vol_target_1d_test as vt                                        # noqa: E402

DAY = vt.DAY_MS


def _btc(moves):
    c, out = 100.0, []
    for k, m in enumerate(moves):
        c *= math.exp(m)
        out.append({"timestamp": k * DAY, "open": c, "high": c * 1.01, "low": c * 0.99, "close": c})
    return out


def test_weights_cut_in_wild_and_raise_in_calm_markets():
    rnd = random.Random(5)
    calm, wild = [rnd.gauss(0, 0.02) for _ in range(500)], [rnd.gauss(0, 0.08) for _ in range(40)]
    w = vt.btc_weights(_btc(calm + wild + [rnd.gauss(0, 0.005) for _ in range(60)]))
    assert w[539 * DAY] == 0.5                                  # 4x the usual vol -> floor
    assert w[599 * DAY] == 1.5                                  # far calmer than usual -> cap
    assert all(0.5 <= v <= 1.5 for v in w.values())
    assert min(w) >= (vt.MED_DAYS // 2) * DAY                   # needs half a year of history


def _ev(r, ts, w):
    return {"r": r, "ts": ts, "direction": "LONG", "symbol": "X",
            "w": {"flat": 1.0, "target": w, "cut_only": min(1.0, w), "coin_own": 1.0}}


def test_rule_smoother_but_not_just_smaller():
    a = vt.rgs.ERA_SPLIT - 400 * DAY
    # losses cluster in wild (w 0.5) spells, wins in calm ones (w 1.2)
    evs = []
    for k in range(200):
        wild = (k // 20) % 3 == 0
        evs.append(_ev(-1.0 if wild and k % 2 else (1.0 if not wild else 0.2), a + k, 0.5 if wild else 1.2))
    e = vt.era(evs)
    assert e["books"]["target"]["ratio"] > e["books"]["flat"]["ratio"] and e["pass"]
    tiny = [dict(x, w={**x["w"], "target": 0.5}) for x in evs]              # everything halved
    assert not vt.era(tiny)["pass"]                                         # same shape, < 90% of total R
    assert not vt.era([])["pass"]
    txt = vt.render_telegram({"eras": {"A": e, "B": e}, "holds": True, "coins": ["X"], "n": 1, "weight_days": 9})
    assert "HOLDS in both eras ✅" in txt and "vol targeted" in txt


def test_scan_same_trades_every_book_and_real_engine():
    d = [{"timestamp": k * DAY, "open": 100 + 5 * math.sin(k / 7), "high": 103 + 5 * math.sin(k / 7),
          "low": 97 + 5 * math.sin(k / 7), "close": 100 + 5 * math.sin((k + 1) / 7), "volume": 1.0} for k in range(500)]
    w = {k * DAY: 0.8 for k in range(500)}
    sig = lambda win, s, f: {"direction": "LONG", "strength": 70}             # noqa: E731
    got = vt.scan(d, "ETH", {}, w, signal_fn=sig)
    assert got and all(set(e["w"]) == set(vt.BOOKS) and e["w"]["target"] == 0.8 and e["w"]["cut_only"] == 0.8
                       for e in got)
    assert vt.scan(d, "ETH", {}, {}, signal_fn=sig) == []                   # no weight -> no trade
    assert isinstance(vt.scan(d[:330], "ETH", {}, w), list)
