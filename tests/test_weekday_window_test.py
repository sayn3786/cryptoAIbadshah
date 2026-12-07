import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import weekday_window_test as t                                       # noqa: E402


def _open(y, m, d):
    return int(datetime(y, m, d, tzinfo=timezone.utc).timestamp() * 1000)


def test_posting_day_and_windows():
    mon_candle = _open(2026, 12, 7)                      # Monday candle -> posts Tuesday 00:00 UTC
    assert t.posted(mon_candle) == "Tue"
    sat_candle = _open(2026, 12, 5)                      # Saturday candle -> posts Sunday
    assert t.posted(sat_candle) == "Sun"
    e = lambda ts: {"ts": ts}                            # noqa: E731
    assert t.keep(e(mon_candle), "W") and not t.keep(e(sat_candle), "W")
    assert not t.keep(e(_open(2026, 12, 6)), "W")        # Sunday candle posts Monday: skipped
    assert t.keep(e(_open(2026, 12, 10)), "W")           # Thursday candle posts Friday: kept
    assert not t.keep(e(_open(2026, 12, 11)), "W")       # Friday candle posts Saturday
    assert not t.keep(e(sat_candle), "S") and t.keep(e(_open(2026, 12, 6)), "S")


def test_small_run_renders():
    import tp_ladder_test as tl
    res = t.run(tl.simulate(4, coins=6, days=400), {}, log=lambda m: None, signal_fn=tl.random_signal(4))
    assert res["n"] > 0 and "by posting day" in t.render_telegram(res)
