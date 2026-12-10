import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import fav_be_test as t                                               # noqa: E402

TPS = [110.0, 115.0, 120.0]          # long from 100, stop 90 (R = 10)


def _b(lo, hi, close):
    return {"low": lo, "high": hi, "close": close}


def _flat(n, p=100.0):
    return [_b(p - 0.5, p + 0.5, p)] * n


def test_fast_run_then_full_reversal_is_saved_by_the_stop_move():
    # runs from 100 to 106 inside 4h (+0.6R, short of TP1 110), then collapses to the stop
    life = _flat(20) + [_b(100, 106.5, 106)] + _flat(4, 106) + [_b(85, 106, 86)] + _flat(800, 86)
    be = t.walk("LONG", 100, 90, TPS, life, "H15_BE")
    live = t.walk("LONG", 100, 90, TPS, life, "H15")
    assert be["moved"] and be["result"] == "stop" and abs(be["r"]) < 0.05
    assert not live["moved"] and live["r"] < -0.5


def test_no_stop_move_when_the_close_is_still_below_entry():
    # +0.6R in 4h but from 92 to 98: still under entry, so the stop stays where it is
    life = _flat(20, 92) + [_b(92, 98.5, 98)] + _flat(800, 98)
    assert not t.walk("LONG", 100, 90, TPS, [_b(99, 101, 100)] + life, "H15_BE")["moved"]


def test_winner_keeps_its_targets():
    life = _flat(20) + [_b(100, 106.5, 106)] + _flat(4, 106) + [_b(106, 121, 120)] + _flat(800, 120)
    be = t.walk("LONG", 100, 90, TPS, life, "H15_BE")
    assert be["moved"] and be["result"] == "target" and be["r"] > 1.4


def test_small_run_renders():
    import tp_ladder_test as tl
    evs = []
    for sym, m15 in t.s15.simulate15(1, coins=3, days=420).items():
        evs += t.scan(m15, sym, {}, signal_fn=tl.random_signal(1))
    res = t.judge(evs)
    assert res["n"] > 0 and "Verdict" in t.render_telegram(res)
