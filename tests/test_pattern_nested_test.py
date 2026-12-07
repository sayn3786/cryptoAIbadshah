import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import pattern_nested_test as t                                       # noqa: E402

D, H4 = t.DAY_MS, t.H4_MS


def _b(lo, hi, close=None):
    return {"low": lo, "high": hi, "close": (lo + hi) / 2 if close is None else close}


def test_walk_runner_and_break_even():
    bars = [_b(95, 101), _b(89, 96), _b(88, 92)] + [_b(85, 99)] * 10 + [_b(69, 75)]
    # short from 100, stop 102, 4H target 90, 1D target 70
    n = t.walk(False, 100, 102, [90, 70], bars + [_b(80, 85)] * 200)
    assert n["result"] == "target" and n["hits"] == 2
    assert abs(n["r"] - ((0.5 * 10 + 0.5 * 30) / 2 - t.COST * 100 / 2)) < 1e-9
    back = [_b(95, 101), _b(89, 96), _b(95, 100.5)] + [_b(90, 100)] * 200
    n = t.walk(False, 100, 102, [90, 70], back)      # after TP1 the stop is at entry
    assert n["result"] == "stop" and abs(n["r"] - (2.5 - t.COST * 50)) < 1e-9
    a = t.walk(False, 100, 102, [90], back)
    assert a["result"] == "target" and abs(a["r"] - (5 - t.COST * 50)) < 1e-9


def test_walk_pending_and_expiry():
    assert t.walk(True, 100, 98, [110], [_b(99, 101)] * 5)["result"] == "pending"
    r = t.walk(True, 100, 98, [110], [_b(99, 101, 101)] * t.MAX_HOLD)
    assert r["result"] == "expired" and abs(r["r"] - (0.5 - t.COST * 50)) < 1e-9


def test_agreeing_needs_a_closed_confirmed_same_way_1d():
    rev = [{"known_ms": 11 * D, "direction": "bearish", "target": 50.0}]
    known = [11 * D]
    ev = lambda ts, d: {"ts": ts, "direction": d}            # noqa: E731
    assert t.agreeing(ev(11 * D - H4, "bearish"), rev, known)["target"] == 50.0
    assert t.agreeing(ev(11 * D - 2 * H4, "bearish"), rev, known) is None
    assert t.agreeing(ev(12 * D, "bullish"), rev, known) is None
    assert t.agreeing(ev(40 * D, "bearish"), rev, known) is None


def test_judge_and_render():
    def ev(ts, ar, nr):
        return {"symbol": "X", "ts": ts, "far": True, "d1_r": 5.0,
                "A": {"result": "target", "r": ar, "bars": 2, "hits": 1},
                "N": {"result": "target", "r": nr, "bars": 2, "hits": 2}}
    evs = [ev(k, 0.1 if k % 2 else -0.2, 0.5 if k % 2 else -0.2) for k in range(40)]
    res = t.judge(evs)
    assert res["adopt"] and "WORKS" in t.render_telegram(res)
    evs = [ev(k, 0.1 if k % 2 else -0.2, 0.15 if k % 2 else -0.2) for k in range(40)]
    assert not t.judge(evs)["adopt"]
