import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import premium_filter_test as pf  # noqa: E402
import regime_switch_test as rgs  # noqa: E402
import reversal_1d_test as rv  # noqa: E402

DAY = rv.DAY_MS


def test_premium_uses_three_days_ending_the_day_before():
    off = {k * DAY: 100.0 for k in range(10)}
    cb = {k * DAY: 100.0 for k in range(10)}
    cb[9 * DAY] = 101.0                                  # the trade's own day: not used
    assert pf.premium_trend(cb, off, 9 * DAY) == "NEUTRAL"
    for k in (6, 7, 8):
        cb[k * DAY] = 100.2
    assert pf.premium_trend(cb, off, 9 * DAY) == "POSITIVE"
    for k in (6, 7, 8):
        cb[k * DAY] = 99.8
    assert pf.premium_trend(cb, off, 9 * DAY) == "NEGATIVE"
    del cb[7 * DAY]
    assert pf.premium_trend(cb, off, 9 * DAY) is None   # a gap: no read


def _e(d, p, r, ts):
    return {"direction": d, "premium": p, "r": r, "win": r > 0, "ts": ts}


def test_filter_needs_both_eras_and_render():
    early, late = rgs.ERA_SPLIT - DAY, rgs.ERA_SPLIT + DAY
    evs = []
    for ts in (early, late):
        evs += [_e("LONG", "NEGATIVE", -0.3, ts) for _ in range(30)]
        evs += [_e("LONG", "NEUTRAL", 0.1, ts) for _ in range(30)]
        evs += [_e("SHORT", "POSITIVE", 0.1, ts) for _ in range(30)]
        evs += [_e("SHORT", "NEUTRAL", 0.1, ts) for _ in range(30)]
    s = pf.summarize(evs)
    assert s["holds"] == {"LONG NEGATIVE": True, "SHORT POSITIVE": False}
    assert "Coinbase" in pf.render_telegram({"summary": s, "coins": ["X"], "coinbase_days": 5})
