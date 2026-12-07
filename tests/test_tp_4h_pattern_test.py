import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import tp_4h_pattern_test as t                                        # noqa: E402

D, H4 = t.DAY_MS, t.H4_MS


def _c(ts, lo, hi):
    return {"timestamp": ts, "low": lo, "high": hi, "close": (lo + hi) / 2, "open": (lo + hi) / 2}


def test_agreeing_rules():
    h4 = [_c(k * H4, 95, 105) for k in range(60)]
    starts = [c["timestamp"] for c in h4]
    evs = [{"close_ms": 8 * D, "bull": True, "target": 120.0},       # fresh, untouched, beyond TP1
           {"close_ms": 9 * D, "bull": False, "target": 80.0}]       # wrong way for a LONG
    closes = [e["close_ms"] for e in evs]
    assert t.agreeing("LONG", 110, 10 * D, evs, closes, h4, starts) == 120.0
    assert t.agreeing("LONG", 125, 10 * D, evs, closes, h4, starts) is None       # not beyond TP1
    assert t.agreeing("LONG", 110, 12 * D, evs, closes, h4, starts) is None       # older than 3 days
    assert t.agreeing("SHORT", 90, 10 * D, evs, closes, h4, starts) == 80.0
    hit = [dict(c, high=121) if c["timestamp"] == 9 * D else c for c in h4]
    assert t.agreeing("LONG", 110, 10 * D, evs, closes, hit, starts) is None      # already reached
    assert t.agreeing("LONG", 110, 7 * D, evs, closes, h4, starts) is None        # not closed yet


def test_small_run_renders():
    import tp_ladder_test as tl
    res = t.run(tl.simulate(301, coins=4, days=400), {}, log=lambda m: None, signal_fn=tl.random_signal(301))
    assert res["n"] > 0 and set(res["halves"]) == {"older", "recent"}
    txt = t.render_telegram(res)
    assert "agreeing 4H pattern" in txt and "Verdict" in txt


def test_paired_t():
    evs = [{"A": {"r": 0.0}, "P": {"r": 0.1 + 0.01 * (k % 3)}} for k in range(30)]
    assert t.paired_t(evs, "P") > 2
    assert t.paired_t([{"A": {"r": 0.0}, "P": {"r": 0.1}}], "P") is None
