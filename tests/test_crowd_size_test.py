import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import crowd_size_test as t                                           # noqa: E402

D = t.DAY_MS


def _ev(sym, day, d, s, bars, r=0.1):
    return {"symbol": sym, "ts": day * D, "direction": d, "strength": s, "H15": {"bars": bars, "r": r}}


def test_sizes_shrink_with_the_crowd_strongest_first():
    evs = [_ev("A", 0, "LONG", 70, 500), _ev("B", 0, "LONG", 90, 500), _ev("C", 0, "LONG", 80, 500),
           _ev("D", 0, "SHORT", 65, 500), _ev("E", 10, "LONG", 62, 500)]
    assert t.sizes(evs, 2) == [2 / 3, 1.0, 1.0, 1.0, 1.0]


def test_curve_weights_r():
    evs = [_ev("A", 0, "LONG", 70, 10, r=-1.0), _ev("B", 1, "LONG", 70, 10, r=2.0)]
    c = t.curve(evs, [0.5, 1.0])
    assert c["total_r"] == 1.5 and c["max_dd"] == 0.5 and c["per_unit"] == 1.0 and c["worst_loss"] == -0.5


def test_small_run_renders():
    import tp_ladder_test as tl
    evs = []
    for sym, m15 in t.s15.simulate15(1, coins=4, days=420).items():
        evs += t.cm.scan(m15, sym, {}, signal_fn=tl.random_signal(1))
    res = t.judge(evs)
    assert res["n"] > 0 and "Verdict" in t.render_telegram(res)
