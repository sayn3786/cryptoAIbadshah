import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import halving_cycle_test as hc  # noqa: E402
import reversal_1d_test as rv  # noqa: E402


def _ms(y, m, d):
    return int(datetime(y, m, d, tzinfo=timezone.utc).timestamp() * 1000)


def test_phase_of_uses_live_boundaries():
    assert hc.phase_of(_ms(2026, 12, 16))["phase"] == "late"
    assert hc.phase_of(_ms(2026, 12, 16))["cycle"] == "2024"
    assert hc.phase_of(_ms(2020, 8, 1))["phase"] == "early"
    assert hc.phase_of(_ms(2021, 3, 1))["phase"] == "mid"
    assert hc.phase_of(_ms(2019, 12, 1))["phase"] == "pre"
    assert hc.phase_of(_ms(2015, 1, 1)) is None


def _e(g, c, ph, r):
    return {"group": g, "cycle": c, "phase": ph, "r": r, "win": r > 0, "ts": 0}


def test_consistent_needs_every_counted_cycle():
    evs = []
    for c in ("2020", "2024"):
        evs += [_e("LONG 62+", c, "late", -0.5) for _ in range(20)]
        evs += [_e("LONG 62+", c, "mid", 0.2) for _ in range(20)]
    s = hc.summarize(evs)
    assert s["LONG 62+"]["phases"]["late"]["answer"] == "CONSISTENT WORSE"
    assert s["LONG 62+"]["phases"]["mid"]["answer"] == "CONSISTENT BETTER"
    evs += [_e("LONG 62+", "2016", "late", 0.5) for _ in range(20)]
    evs += [_e("LONG 62+", "2016", "pre", -0.5) for _ in range(20)]
    assert hc.summarize(evs)["LONG 62+"]["phases"]["late"]["answer"] == "no consistent effect"


def test_scan_groups_and_render():
    n = rv.LOOKBACK + 60
    start = _ms(2021, 1, 1) // rv.DAY_MS
    d = [{"timestamp": (start + k) * rv.DAY_MS, "open": 100, "high": 101, "low": 99, "close": 100,
          "volume": 1} for k in range(n)]

    def fake(window, sym, fg):
        k = int(window[-1]["timestamp"]) // rv.DAY_MS - start
        if k == rv.LOOKBACK:
            return {"direction": "SHORT", "strength": 70,
                    "reversal_radar": {"mode": "bottom", "level": "high"}}
        return {"direction": "NEUTRAL", "strength": 0, "reversal_radar": {}}

    evs = hc.scan(d, "X", {}, signal_fn=fake)
    assert sorted(e["group"] for e in evs) == ["RADAR LONG", "SHORT 62+"]
    res = {"summary": hc.summarize(evs), "coins": ["X"], "from": "2021-01-01T"}
    assert "halving" in hc.render_telegram(res)
