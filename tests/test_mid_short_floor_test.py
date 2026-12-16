import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import mid_short_floor_test as mf  # noqa: E402
import reversal_1d_test as rv  # noqa: E402


def _e(f, c, ph, r):
    return {"floor": f, "cycle": c, "phase": ph, "r": r, "win": r > 0}


def test_lowest_passing_floor_wins():
    evs = []
    for c in ("2020", "2024"):
        evs += [_e(62.0, c, "mid", -0.2) for _ in range(30)]
        evs += [_e(69.0, c, "mid", -0.1) for _ in range(25)]
        evs += [_e(75.0, c, "mid", 0.1) for _ in range(20)]
        evs += [_e(80.0, c, "mid", 0.3) for _ in range(20)]
    s = mf.summarize(evs)
    assert s["passes"] == {69.0: False, 75.0: True, 80.0: True} and s["best"] == 75.0


def test_needs_both_cycles_and_min_trades():
    evs = [_e(62.0, c, "mid", -0.2) for c in ("2020", "2024") for _ in range(30)]
    evs += [_e(75.0, "2020", "mid", 0.3) for _ in range(20)]
    evs += [_e(75.0, "2024", "mid", 0.3) for _ in range(19)]
    assert mf.summarize(evs)["best"] is None


def test_scan_shares_trade_across_floors_and_render():
    start = int(datetime(2021, 1, 1, tzinfo=timezone.utc).timestamp() * 1000) // rv.DAY_MS
    d = [{"timestamp": (start + k) * rv.DAY_MS, "open": 100, "high": 101, "low": 99, "close": 100,
          "volume": 1} for k in range(rv.LOOKBACK + 40)]

    def fake(window, sym, fg):
        k = int(window[-1]["timestamp"]) // rv.DAY_MS - start
        return {"direction": "SHORT", "strength": 76} if k == rv.LOOKBACK else {"direction": "NEUTRAL"}

    evs = mf.scan(d, "X", {}, signal_fn=fake)
    assert sorted(e["floor"] for e in evs) == [62.0, 69.0, 75.0]
    assert all(e["phase"] == "mid" for e in evs)
    res = {"summary": mf.summarize(evs), "coins": ["X"]}
    assert "MID PHASE" in mf.render_telegram(res)


def test_late_needs_every_counted_cycle():
    evs = []
    for c, r62, r75 in (("2016", -0.1, 0.2), ("2020", 0.1, 0.3), ("2024", 0.0, 0.2)):
        evs += [_e(62.0, c, "late", r62) for _ in range(30)]
        evs += [_e(75.0, c, "late", r75) for _ in range(20)]
    s = mf.summarize_late(evs)
    assert s["passes"][75.0] and s["best"] == 75.0 and s["counted"][75.0] == 3
    evs += [_e(80.0, "2020", "late", 0.5) for _ in range(20)]
    assert not mf.summarize_late(evs)["passes"][80.0]          # one cycle only
    bad = [e for e in evs if not (e["floor"] == 75.0 and e["cycle"] == "2024")]
    bad += [_e(75.0, "2024", "late", 0.05) for _ in range(20)]  # only +0.05 better there
    assert not mf.summarize_late(bad)["passes"][75.0]
    res = {"summary": mf.summarize_late(evs), "coins": ["X"]}
    assert "LATE PHASE" in mf.render_late(res)
