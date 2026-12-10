import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import shock_exit_test as t                                           # noqa: E402

TPS = [105.0, 110.0, 120.0]          # long from 100, stop 90 (R = 10)


def _b(lo, hi, close):
    return {"low": lo, "high": hi, "close": close}


def _life(rest):
    return [_b(99, 101, 100)] + rest + [_b(95, 99, 97)] * 300


def test_adverse_shock_closes_fast_drops_only():
    bars = _life([_b(99, 101, 100)] * 5 + [_b(96, 100, 97)] * 2 + [_b(93, 97, 94)])   # -0.6R over 4h
    adv = t.walk("LONG", 100, 90, TPS, bars, "ADV")
    assert adv["result"] == "shock" and adv["shock"] == "against" and abs(adv["r"] - (-0.6 - t.bt.COST * 10)) < 1e-9
    assert t.walk("LONG", 100, 90, TPS, bars, "FAV")["result"] != "shock"
    slow = _life([_b(99 - k * 0.1, 101, 100 - k * 0.1) for k in range(60)])         # -0.6R over 60h: no shock
    assert t.walk("LONG", 100, 90, TPS, slow, "ADV")["result"] != "shock"


def test_favourable_spike_banks_before_tp1():
    bars = _life([_b(99, 101, 100)] * 5 + [_b(100, 104.5, 104)])                     # +0.4R... no
    assert t.walk("LONG", 100, 90, TPS, bars, "FAV")["result"] != "shock"
    bars = _life([_b(99, 101, 99.5)] * 5 + [_b(99, 104.9, 104.8)])                  # +0.53R in 4h, below TP1
    fav = t.walk("LONG", 100, 90, TPS, bars, "FAV")
    assert fav["result"] == "shock" and fav["shock"] == "favour" and fav["r"] > 0.4


def test_no_shock_after_tp1():
    bars = _life([_b(99, 106, 105)] + [_b(99, 101, 100)] * 5 + [_b(96, 100, 97)] * 6)
    assert t.walk("LONG", 100, 90, TPS, bars, "BOTH").get("shock") is None


def test_small_run_renders():
    import tp_ladder_test as tl
    res = t.run(tl.simulate(1, coins=4, days=400), {}, log=lambda m: None, signal_fn=tl.random_signal(1))
    assert res["n"] > 0 and "closed by shock" in t.render_telegram(res)


def test_half_close_keeps_the_rest_running():
    # fast drop to 94 (-0.6R in 4h): half out at 94, the rest later hits TP1/TP2/TP3 at 105/110/120
    bars = _life([_b(99, 101, 100)] * 5 + [_b(96, 100, 97)] * 2 + [_b(93, 97, 94)] + [_b(94, 121, 120)])
    half = t.walk("LONG", 100, 90, TPS, bars, "ADV50")
    full = t.walk("LONG", 100, 90, TPS, bars, "ADV")
    assert full["result"] == "shock" and half["result"] == "target" and half["shock"] == "against"
    # 0.5 x -6 + 0.5 x (5 + 10 + 20) / 3 = -3 + 5.83 = +2.83 price units = +0.283R before costs
    assert abs(half["r"] - (0.2833333 - t.bt.COST * 10)) < 1e-5 and half["r"] > full["r"]
