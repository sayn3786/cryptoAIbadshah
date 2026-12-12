import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import exit8h_recheck_test as t                                       # noqa: E402

M, H8 = t.M15, t.H8
TPS = [54.7, 50.0, 45.0]           # short from 59, stop 68 (R = 9)


def _bars(closes, t0=0):
    return [{"timestamp": t0 + k * M, "open": c, "high": c + 0.1, "low": c - 0.1, "close": c} for k, c in enumerate(closes)]


def test_full_half_none_on_an_8h_flip_near_the_top():
    # fills at 59, grinds up to 64 by the first 8H close (a flip there), then falls to 54 (TP1) and 49 (TP2)
    up = [59 + 5 * k / 31 for k in range(32)]
    down = [64 - 10 * k / 63 for k in range(64)] + [49] * 700
    bars = _bars(up + down)
    flip = lambda ms: ms == H8                                         # noqa: E731
    full = t.walk("SHORT", 59, 68, TPS, bars, "FULL", flip)
    half = t.walk("SHORT", 59, 68, TPS, bars, "HALF", flip)
    none = t.walk("SHORT", 59, 68, TPS, bars, "NONE", flip)
    assert full["result"] == "flip" and full["flipped"] and -0.6 < full["r"] < -0.5
    assert half["flipped"] and none["r"] > half["r"] > full["r"]
    assert not none["flipped"]


def test_h8_bars_need_32_candles():
    bars = [{"timestamp": k * M, "open": 1, "high": 2, "low": 0.5, "close": 1.5, "volume": 1} for k in range(70)]
    h = t.h8_bars(bars)
    assert len(h) == 2 and h[1]["timestamp"] == H8 and h[0]["volume"] == 32


def test_small_run_renders():
    import tp_ladder_test as tl
    evs = []
    for sym, m15 in t.s15.simulate15(1, coins=3, days=420).items():
        evs += t.scan(m15, sym, {}, signal_fn=tl.random_signal(1), h8_fn=t.random_h8(1))
    res = t.judge(evs)
    assert res["n"] > 0 and "Verdict" in t.render_telegram(res)
