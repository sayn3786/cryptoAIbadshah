import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import scalp_1h_flip_test as ft                                       # noqa: E402
import scalp_1h_live_test as t                                        # noqa: E402
import scalp_live as sl                                               # noqa: E402


def _reader(main_dir, other_dir, strength=98):
    calls = []

    def fn(win, tf, sym):
        calls.append((tf, int(win[-1]["timestamp"])))
        d = main_dir if tf == "1H" else other_dir
        return {"direction": d, "strength": strength if tf == "1H" else 50, "rev": {"LONG": {}, "SHORT": {}}}
    return fn, calls


def _m15():
    m = ft.simulate(4, coins=1, days=16)["C0"]
    return m, int(m[-1]["timestamp"]) + t.M15


def test_the_15m_check_adds_or_takes_five():
    m, end = _m15()
    agree, _ = _reader("LONG", "LONG", 98)
    against, _ = _reader("LONG", "SHORT", 98)
    a = t.candidates("X", m, tf="1H", start_ms=end - 86_400_000, end_ms=end, read_fn=agree)
    b = t.candidates("X", m, tf="1H", start_ms=end - 86_400_000, end_ms=end, read_fn=against)
    assert a and all(c["strength"] >= 100 for c in a)               # 98 + 5 reaches the floor
    assert not [c for c in b if c["strength"] < 100]
    assert len(b) <= len(a)


def test_no_check_and_no_lookahead():
    m, end = _m15()
    fn, calls = _reader("SHORT", "LONG", 100)
    cs = t.candidates("X", m, tf="1H", start_ms=end - 86_400_000, end_ms=end, read_fn=fn, check=False)
    assert cs and all(c["direction"] == "SHORT" and c["sl"] > c["entry"] > c["target"] for c in cs)
    assert all(tf == "1H" for tf, _ in calls)                       # no 15m read without the check
    c = cs[0]
    assert all(ts + t.HOUR_MS <= c["slot_ms"] for tf, ts in calls[:1])


def test_reversal_reads_count_hours_on_1h():
    seen = []
    orig = sl.reversal_reads
    try:
        sl.reversal_reads = lambda a, w, **k: seen.append(sl.M15_MS) or {"LONG": {}, "SHORT": {}}
        m, _ = _m15()
        t.real_read(ft.sc.hourly(m)[-240:], "1H", "BTC")
    finally:
        sl.reversal_reads = orig
    assert seen == [t.HOUR_MS] and sl.M15_MS == t.M15


def test_judge():
    ok = {"trades": 40, "pnl_usd": 10.0, "pf_usd": 1.3, "beats_random": True}
    weak = {"trades": 40, "pnl_usd": 1.0, "pf_usd": 1.05, "beats_random": False}
    p = lambda h, live=None: {"rows": {"H": h, "H0": h, **({"L": live} if live else {})}}   # noqa: E731
    j = t.judge([p(ok, {"pnl_usd": 5.0}), p(ok), p(weak)])
    assert j["works"] and j["beats_live"] and j["move"]
    assert not t.judge([p(ok, {"pnl_usd": 50.0}), p(ok), p(weak)])["move"]
    assert not t.judge([p(ok), p(weak), p(weak)])["works"]
