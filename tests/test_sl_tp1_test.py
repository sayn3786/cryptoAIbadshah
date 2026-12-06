import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import sl_tp1_test as t                                               # noqa: E402
import tp_ladder_test as tl                                           # noqa: E402


def test_stop_variants_move_only_the_stop():
    tps = [93.0, 70.0, 50.0]                       # short, entry 100, stop 112 (R = 12)
    assert t.levels("SHORT", 100, 112, tps, "A") == (112, tps)
    assert t.levels("SHORT", 100, 112, tps, "S") == (109.0, tps)
    assert t.levels("SHORT", 100, 112, tps, "W") == (115.0, tps)


def test_tp1_variants():
    tps = [105.0, 120.0, 130.0]                    # long, R = 10, TP1 0.5R
    st, n = t.levels("LONG", 100, 90, tps, "N")
    assert st == 90 and abs(n[0] - 103.5) < 1e-9 and n[1:] == tps[1:]
    st, f = t.levels("LONG", 100, 90, tps, "F")
    assert st == 90 and f[0] == 110 and f[1:] == tps[1:]


def test_tp1_far_stays_below_tp2_and_never_closer():
    st, f = t.levels("LONG", 100, 90, [105.0, 108.0, 130.0], "F")
    assert 105 <= f[0] < 108
    _, f = t.levels("LONG", 100, 90, [115.0, 125.0, 130.0], "F")   # already 1.5R
    assert f[0] == 115


def test_r_uses_each_variants_own_risk():
    bars = [{"low": 99, "high": 101, "close": 100}] + [{"low": 92, "high": 100, "close": 95}] * 200
    st, lv = t.levels("LONG", 100, 90, [110, 120, 130], "S")
    r = t.bt.walk("LONG", 100, st, lv, bars, "A")
    assert r["result"] == "stop" and abs(r["r"] + 1 + t.bt.COST * 100 / 7.5) < 1e-9


def test_small_run_renders():
    res = t.run(tl.simulate(2, coins=4, days=500), {}, log=lambda m: None, signal_fn=tl.random_signal(2))
    assert res["n"] > 0 and set(res["halves"]) == {"older", "recent"}
    txt = t.render_telegram(res)
    assert "Verdict" in txt and "TP1 at least 1R" in txt
