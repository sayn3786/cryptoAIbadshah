import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import tp_ladder_test as t                                            # noqa: E402


def test_ladders_only_move_targets_closer():
    # short, entry 100, stop 115 (R = 15), engine TPs 7 / 30 / 50 % away
    tps = [93.0, 70.0, 50.0]
    assert t.ladder("SHORT", 100, 115, tps, "A") == tps
    h = t.ladder("SHORT", 100, 115, tps, "H")
    assert h[0] == 93 and abs(h[1] - 81.5) < 1e-9 and h[2] == 70
    r = t.ladder("SHORT", 100, 115, tps, "R")
    assert abs(r[1] - 77.5) < 1e-9 and abs(r[2] - 62.5) < 1e-9
    k = t.ladder("SHORT", 100, 115, tps, "K")
    assert abs(k[1] - 88.8) < 1e-9 and abs(k[2] - 83.2) < 1e-9


def test_engine_targets_already_close_stay():
    tps = [105.0, 108.0, 110.0]                       # long, R = 10: TP2 0.8R
    assert t.ladder("LONG", 100, 90, tps, "R") == tps
    assert t.ladder("LONG", 100, 90, tps, "K") == tps


def test_rungs_stay_ordered():
    lv = t.ladder("LONG", 100, 90, [125.0, 130.0, 140.0], "R")   # TP1 already 2.5R
    assert lv[0] < lv[1] < lv[2] <= 140


def _b(lo, hi):
    return {"low": lo, "high": hi, "close": (lo + hi) / 2}


def test_reached_counts_targets():
    bars = [_b(99, 101), _b(100, 111), _b(105, 121)] + [_b(110, 115)] * 200
    assert t.reached("LONG", 100, 90, [110, 120, 130], bars) == 2


def test_dry_run_small_passes_nothing():
    res = t.run(t.simulate(1, coins=4, days=500), {}, log=lambda m: None, signal_fn=t.random_signal(1))
    assert res["n"] > 0 and set(res["halves"]) == {"older", "recent"}
    assert "Verdict" in t.render_telegram(res)
