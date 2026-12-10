import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import cap_miss_test as t                                             # noqa: E402

TPS = [110.0, 115.0, 120.0]          # long from 100, stop 90 (R = 10)
D = t.DAY_MS


def _b(lo, hi, close):
    return {"low": lo, "high": hi, "close": close}


def test_missed_move_cancels_only_when_tp1_prints_first():
    bars = [_b(103, 111, 108)] + [_b(99, 104, 101)] + [_b(85, 101, 86)] * 800    # TP1 first, then entry, then stop
    assert t.walk("LONG", 100, 90, TPS, bars)["result"] == "stop"
    m = t.walk("LONG", 100, 90, TPS, bars, miss=True)
    assert m["result"] == "cancelled" and m["r"] == 0.0
    both = [_b(99, 111, 108)] + [_b(108, 121, 120)] * 800                         # same candle: counts as filled
    assert t.walk("LONG", 100, 90, TPS, both, miss=True)["result"] == "target"


def _ev(sym, day, d, s, bars):
    return {"symbol": sym, "ts": day * D, "direction": d, "strength": s, "H15": {"bars": bars, "r": 0.1}}


def test_cap_keeps_the_strongest_and_frees_slots():
    evs = [_ev("A", 0, "LONG", 70, 500), _ev("B", 0, "LONG", 90, 500), _ev("C", 0, "LONG", 80, 500),
           _ev("D", 0, "SHORT", 65, 500), _ev("E", 10, "LONG", 62, 500)]
    assert t.apply_cap(evs, 2) == [False, True, True, True, True]                  # A weakest; E after slots free
    assert max(t.apply_cap_count(evs)) == 3


def test_small_run_renders():
    import tp_ladder_test as tl
    evs = []
    for sym, m15 in t.s15.simulate15(1, coins=4, days=420).items():
        evs += t.scan(m15, sym, {}, signal_fn=tl.random_signal(1))
    res = t.judge(evs)
    assert res["n"] > 0 and "Verdict" in t.render_telegram(res)
