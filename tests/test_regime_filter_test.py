import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import regime_filter_test as rf  # noqa: E402
import reversal_1d_test as rv  # noqa: E402

DAY = rv.DAY_MS


def test_sma_map_sign():
    d = [{"timestamp": k * DAY, "close": float(k)} for k in range(1, 5)]
    m = rf.sma_map(d, 3)
    assert set(m) == {3 * DAY, 4 * DAY} and m[4 * DAY] == 4 - 3


def _ev(ts, r, regime):
    t = {"result": "target" if r > 0 else "stop", "r": r, "wait_days": 0}
    return {"ts": ts, "symbol": "X", "plans": {"NOW": t, "DIVERGENCE": None},
            "regime": {f: regime for f in rf.FILTERS}}


def test_period_split():
    end = 10_000 * DAY
    assert rf.period_of(end - 2500 * DAY, end) == "fresh"
    assert rf.period_of(end - 1000 * DAY, end) == "older"
    assert rf.period_of(end - 10 * DAY, end) == "recent"


def test_confirmed_needs_two_counted_periods_all_pass():
    end = 10_000 * DAY
    evs = []
    for ts in (end - 2500 * DAY, end - 1000 * DAY):
        evs += [_ev(ts, 1.0, "UP") for _ in range(30)] + [_ev(ts, -1.0, "DOWN") for _ in range(30)]
    s = rf.summarize(evs, end)
    f = s["BTC vs 200D"]
    assert f["counted"] == 2 and f["answer"].startswith("CONFIRMED")
    assert f["periods"]["recent"]["verdict"] == "too few"
    evs += [_ev(end - 10 * DAY, -1.0, "UP") for _ in range(30)] + \
           [_ev(end - 10 * DAY, 1.0, "DOWN") for _ in range(30)]
    assert rf.summarize(evs, end)["BTC vs 200D"]["answer"].startswith("NOT")


def test_tag_and_render():
    btc = [{"timestamp": k * DAY, "close": 100.0 + k, "open": 1, "high": 1, "low": 1}
           for k in range(260)]
    evs = [{"ts": 250 * DAY, "symbol": "BTC", "plans": {"NOW": None, "DIVERGENCE": None}}]
    rf.tag(evs, {"BTC": btc})
    assert evs[0]["regime"]["BTC vs 200D"] == "UP"
    res = {"summary": rf.summarize(evs, 300 * DAY), "coins": ["BTC"], "fg_days": 0,
           "from": "2018-01-01T", "fresh_end": "2021-06-01T", "cutoff": "2025-12-16T"}
    assert "BTC vs 200D" in rf.render_telegram(res)
