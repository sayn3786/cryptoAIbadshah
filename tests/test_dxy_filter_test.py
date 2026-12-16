import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import dxy_filter_test as dx  # noqa: E402
import regime_switch_test as rgs  # noqa: E402
import reversal_1d_test as rv  # noqa: E402

DAY = rv.DAY_MS


def test_dollar_trend_uses_only_week_old_values():
    dollar = {k * DAY: 100.0 for k in range(40)}
    dollar[39 * DAY] = 110.0                     # a jump 1 day before the trade: not visible yet
    tag = dx.tagger(dollar, {})
    assert tag(40 * DAY)["dollar"] == "FLAT"
    dollar[30 * DAY] = 102.0                     # 10 days old: visible
    for k in range(31, 40):
        dollar[k * DAY] = 102.0
    assert dx.tagger(dollar, {})(40 * DAY)["dollar"] == "RISING"
    assert dx.tagger(dollar, {})(40 * DAY)["yield"] is None


def test_yield_points():
    y = {k * DAY: 4.0 for k in range(30)}
    y[28 * DAY] = 3.7
    assert dx.tagger({}, y)(29 * DAY)["yield"] == "FALLING"


def _e(d, dollar, r, ts):
    return {"direction": d, "dollar": dollar, "yield": "FLAT", "r": r, "win": r > 0, "ts": ts}


def test_filter_needs_both_eras():
    early, late = rgs.ERA_SPLIT - DAY, rgs.ERA_SPLIT + DAY
    evs = []
    for ts in (early, late):
        evs += [_e("LONG", "RISING", -0.3, ts) for _ in range(30)]
        evs += [_e("LONG", "FLAT", 0.1, ts) for _ in range(30)]
        evs += [_e("SHORT", "FALLING", 0.1, ts) for _ in range(30)]
        evs += [_e("SHORT", "FLAT", 0.1, ts) for _ in range(30)]
    s = dx.summarize(evs)
    assert s["holds"] == {"LONG dollar RISING": True, "SHORT dollar FALLING": False}
    evs = [e for e in evs if not (e["ts"] == late and e["dollar"] == "RISING")]
    evs += [_e("LONG", "RISING", 0.2, late) for _ in range(30)]
    assert not dx.summarize(evs)["holds"]["LONG dollar RISING"]


def test_scan_and_render():
    d = [{"timestamp": k * DAY, "open": 100, "high": 101, "low": 99, "close": 100, "volume": 1}
         for k in range(rv.LOOKBACK + 40)]

    def fake(window, sym, fg):
        k = int(window[-1]["timestamp"]) // DAY
        return {"direction": "LONG", "strength": 70} if k == rv.LOOKBACK else {}

    evs = dx.scan(d, "X", {}, lambda ts: {"dollar": "RISING", "yield": None}, signal_fn=fake)
    assert len(evs) == 1 and evs[0]["dollar"] == "RISING"
    res = {"summary": dx.summarize(evs), "coins": ["X"], "dollar_days": 1, "yield_days": 0}
    assert "dollar" in dx.render_telegram(res)
