import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import shock_15m_test as t                                            # noqa: E402

M = t.M15
TPS = [105.0, 110.0, 120.0]          # long from 100, stop 90 (R = 10)


def _b(lo, hi, close):
    return {"low": lo, "high": hi, "close": close}


def _life(rest):
    return [_b(99, 101, 100)] + rest + [_b(95, 99, 97)] * 800


def test_15m_sees_a_quick_drop_the_hourly_check_misses():
    # a 15m plunge to 94 between hourly checks that recovers to 99 by the next hourly close
    path = [_b(99, 101, 100)] * 16 + [_b(93.5, 100, 94)] + [_b(94, 99, 99)] * 3
    life = _life(path)
    assert t.walk("LONG", 100, 90, TPS, life, "M15_1H")["cut"]
    assert not t.walk("LONG", 100, 90, TPS, life, "H1")["cut"]
    assert not t.walk("LONG", 100, 90, TPS, life, "NONE")["cut"]


def test_half_close_keeps_the_rest():
    path = [_b(99, 101, 100)] * 18 + [_b(93.5, 100, 94)] + [_b(94, 121, 120)]
    r = t.walk("LONG", 100, 90, TPS, _life(path), "M15_1H")
    assert r["cut"] and r["result"] == "target" and r["r"] > 0


def test_daily_from_15m_needs_full_days():
    bars = [{"timestamp": k * M, "open": 1, "close": 2, "high": 3, "low": 0.5, "volume": 1} for k in range(96 + 50)]
    d = t.daily_from_15m(bars)
    assert len(d) == 1 and d[0]["timestamp"] == 0 and d[0]["volume"] == 96


def test_small_run_renders():
    import tp_ladder_test as tl
    evs = []
    for sym, m15 in t.simulate15(1, coins=3, days=420).items():
        evs += t.scan(m15, sym, {}, signal_fn=tl.random_signal(1))
    res = t.judge(evs)
    assert res["n"] > 0 and "Verdict" in t.render_telegram(res)
