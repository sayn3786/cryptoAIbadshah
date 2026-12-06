import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import scalp_1h_flip_test as t                                        # noqa: E402


def _c(o, c, hi=None, lo=None):
    return {"open": o, "close": c, "high": hi if hi is not None else max(o, c), "low": lo if lo is not None else min(o, c)}


def test_confirmations_on_the_hours_four_15m():
    up_end = [_c(100, 101), _c(101, 100.5), _c(100.5, 101.5), _c(101.5, 102)]
    assert t.confirm("A", "LONG", up_end, None)
    assert t.confirm("B", "LONG", up_end, None) and not t.confirm("B", "SHORT", up_end, None)
    assert t.confirm("C", "LONG", up_end, None)                       # 3 of 4 up
    assert t.confirm("D", "LONG", up_end, None)                       # closed at the top
    fade = [_c(100, 102), _c(102, 103), _c(103, 102.5), _c(102.5, 100.2)]
    assert not t.confirm("B", "LONG", fade, None) and not t.confirm("D", "LONG", fade, None)
    assert t.confirm("D", "SHORT", fade, None)                        # closed in the bottom third
    assert t.confirm("E", "SHORT", fade, "SHORT") and not t.confirm("E", "LONG", fade, "SHORT")


def test_candidates_levels_and_no_lookahead():
    m15 = t.simulate(3, coins=1, days=20)["C0"]
    end = int(m15[-1]["timestamp"]) + t.M15
    seen = []

    def read(win, tf, sym):
        seen.append((tf, int(win[-1]["timestamp"])))
        return {"direction": "LONG", "strength": 70}
    cs = t.candidates("C0", m15, start_ms=end - 2 * 86_400_000, end_ms=end, read_fn=read)
    assert cs and all(c["sl"] < c["entry"] < c["target"] for c in cs)
    c = cs[0]
    assert abs((c["target"] - c["entry"]) - 1.5 * (c["entry"] - c["sl"])) < 1e-9
    assert all(ts < c["slot_ms"] for tf, ts in seen[:2])             # reads end before the hour closes


def test_judge_rule():
    ok = {"trades": 40, "pnl_usd": 10.0, "pf_usd": 1.3, "beats_random": True}
    bad = {"trades": 40, "pnl_usd": 1.0, "pf_usd": 1.05, "beats_random": False}
    loss = {**bad, "pnl_usd": -1.0}
    mk = lambda r: {"rows": {k: r for k in t.CONFIRMS}}               # noqa: E731
    assert t.judge([mk(ok), mk(ok), mk(bad)])["adopt"] is not None
    assert t.judge([mk(ok), mk(ok), mk(loss)])["adopt"] is None      # a losing period fails it
    assert t.judge([mk(ok), mk(bad), mk(bad)])["adopt"] is None


def test_dry_run_tiny():
    assert set(t.dry_run(1, seeds=3)["works"]) == set(t.CONFIRMS)
