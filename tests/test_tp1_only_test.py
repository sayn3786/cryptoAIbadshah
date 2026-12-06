import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import tp1_only_test as t                                             # noqa: E402
import tp_ladder_test as tl                                           # noqa: E402


def test_targets():
    tps = [110.0, 120.0, 130.0]
    assert t.targets(tps, "A") == tps
    assert t.targets(tps, "O") == [110.0]
    assert t.targets(tps, "H") == [110.0, 120.0]


def _b(lo, hi):
    return {"low": lo, "high": hi, "close": (lo + hi) / 2}


def test_tp1_only_banks_everything_at_tp1():
    bars = [_b(99, 101), _b(100, 111)] + [_b(95, 105)] * 200     # TP1 hit, then back to entry
    o = t.bt.walk("LONG", 100, 90, t.targets([110, 120, 130], "O"), bars, "A")
    a = t.bt.walk("LONG", 100, 90, [110, 120, 130], bars, "A")
    assert o["result"] == "target" and abs(o["r"] - (1 - t.bt.COST * 10)) < 1e-9
    assert a["result"] == "stop" and a["r"] < o["r"]


def test_small_run_renders():
    res = t.run(tl.simulate(3, coins=4, days=500), {}, log=lambda m: None, signal_fn=tl.random_signal(3))
    assert res["n"] > 0 and set(res["halves"]) == {"older", "recent"}
    assert "everything at TP1" in t.render_telegram(res)
