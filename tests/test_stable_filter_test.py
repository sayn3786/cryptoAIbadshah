import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import regime_switch_test as rgs  # noqa: E402
import reversal_1d_test as rv  # noqa: E402
import stable_filter_test as sf  # noqa: E402

DAY = rv.DAY_MS


def test_supply_trend_reads_the_day_before():
    sup = {k * DAY: 100.0 for k in range(40)}
    sup[39 * DAY] = 90.0                       # the trade's own day: not used
    assert sf.supply_trend(sup, 39 * DAY) == "STEADY"
    sup[38 * DAY] = 103.0
    assert sf.supply_trend(sup, 39 * DAY) == "GROWING"
    sup[38 * DAY] = 99.0
    assert sf.supply_trend(sup, 39 * DAY) == "SHRINKING"
    assert sf.supply_trend(sup, 10 * DAY) is None


def _e(d, st, r, ts):
    return {"direction": d, "stable": st, "r": r, "win": r > 0, "ts": ts}


def test_filter_needs_both_eras_and_render():
    early, late = rgs.ERA_SPLIT - DAY, rgs.ERA_SPLIT + DAY
    evs = []
    for ts in (early, late):
        evs += [_e("SHORT", "GROWING", -0.3, ts) for _ in range(30)]
        evs += [_e("SHORT", "STEADY", 0.1, ts) for _ in range(30)]
        evs += [_e("LONG", "SHRINKING", 0.1, ts) for _ in range(30)]
        evs += [_e("LONG", "GROWING", 0.1, ts) for _ in range(30)]
    s = sf.summarize(evs)
    assert s["holds"] == {"LONG SHRINKING": False, "SHORT GROWING": True}
    res = {"summary": s, "coins": ["X"], "supply_days": 10}
    assert "Stablecoin" in sf.render_telegram(res)
    evs = [e for e in evs if not (e["ts"] == late and e["stable"] == "GROWING" and e["direction"] == "SHORT")]
    assert not sf.summarize(evs)["holds"]["SHORT GROWING"]          # too few in one era
