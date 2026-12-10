import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import scalp_rr_test as t                                             # noqa: E402

M = t.M15


def _b(o, lo, hi, c):
    return {"open": o, "low": lo, "high": hi, "close": c}


def test_walk_target_breakeven_and_time():
    flat = [_b(100, 99.5, 100.5, 100)] * 100
    r = t.walk("LONG", 100, 98, 104, [_b(100, 99.5, 104.5, 104)] + flat)
    assert r["how"] == "target" and 1.9 < r["r"] < 2.0
    r = t.walk("LONG", 100, 98, 104, [_b(100, 99.5, 102.5, 102)] + [_b(102, 98, 102, 98)] + flat)
    assert r["how"] == "breakeven" and -0.2 < r["r"] < 0
    r = t.walk("LONG", 100, 98, 104, flat)
    assert r["how"] == "time" and abs(r["r"]) < 0.1
    assert t.walk("LONG", 100, 98, 104, flat[:10]) is None


def test_book_filters_and_one_per_coin():
    s = lambda sym, k, sc, rr, bars=4: {"symbol": sym, "ms": k * M, "score": sc, "rr": rr,      # noqa: E731
                                        "res": {"r": 1.0, "bars": bars}, "flip": {"r": -1.0, "bars": bars}}
    setups = [s("A", 0, 101, 1.5), s("A", 2, 101, 2.5), s("A", 5, 95, 2.5), s("B", 0, 92, 1.6)]
    assert [x["ms"] // M for x in t.book(setups, 100, 0)] == [0]          # A@2 skipped: A still open
    assert {(x["symbol"], x["ms"] // M) for x in t.book(setups, 90, 2)} == {("A", 2)}  # A@5 skipped: busy until 6
    assert len(t.book(setups, 90, 0)) == 3


def test_hourly_needs_four_candles():
    bars = [{"timestamp": k * M, "open": 1, "high": 2, "low": 0.5, "close": 1.5, "volume": 1} for k in range(10)]
    h = t.hourly(bars)
    assert len(h) == 2 and h[0]["volume"] == 4


def test_small_run_renders():
    import shock_15m_test as s15
    setups = []
    for sym, m15 in s15.simulate15(2, coins=2, days=30).items():
        setups += t.scan(m15, sym, t.random_read(2))
    res = t.judge(setups)
    assert res["n"] > 0 and "Verdict" in t.render_telegram(res)
