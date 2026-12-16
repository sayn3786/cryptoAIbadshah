import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import reversal_1d_test as rv  # noqa: E402
import trend_turn_test as tt  # noqa: E402

DAY = rv.DAY_MS


def _series(lows_highs_closes, start=0):
    return [{"timestamp": (start + k) * DAY, "open": c, "high": h, "low": l, "close": c, "volume": 1}
            for k, (l, h, c) in enumerate(lows_highs_closes)]


def test_higher_low_then_break():
    # down to a low (day 5), bounce to 106 (day 8), pull back to a higher low 98 (day 11), break 106
    lows = [100, 99, 98, 96, 94, 90, 95, 99, 103, 101, 99, 98, 100, 101, 103, 104, 105]
    highs = [102, 101, 100, 98, 96, 93, 99, 103, 106, 104, 101, 100, 102, 103, 105, 105, 108]
    closes = [101, 100, 99, 97, 95, 92, 98, 102, 105, 102, 100, 99, 101, 102, 104, 104, 107]
    d = _series(list(zip(lows, highs, closes)))
    j = tt.higher_low_entry(d, 0, len(d) - 1)
    assert j == 16 and closes[j] > 106


def test_new_low_resets_higher_low():
    lows = [100, 95, 90, 95, 99, 103, 101, 99, 98, 80, 85, 86, 87, 88, 89, 90]
    highs = [102, 97, 93, 99, 103, 106, 104, 101, 100, 107, 88, 89, 90, 91, 92, 93]
    closes = [101, 96, 92, 98, 102, 105, 102, 100, 99, 107, 86, 87, 88, 89, 90, 91]
    d = _series(list(zip(lows, highs, closes)))
    # day 9 closes above 106 but a new low (80) came the same day: no higher low after it
    assert tt.higher_low_entry(d, 0, len(d) - 1) is None


def test_swing_break_uses_latest_pivot_high():
    highs = [100, 101, 102, 110, 102, 101, 100, 99, 98, 105, 97, 96, 95, 94, 93, 94, 106]
    d = _series([(h - 3, h, h - 1) for h in highs])
    d[15]["close"] = 104          # below the latest pivot high (105, day 9)? 104 < 105: no
    d[16]["close"] = 105.5
    assert tt.swing_break_entry(d, 12, len(d) - 1) == 16


def test_weekly_reclaim_on_sunday_only():
    # find a Sunday index
    base = 0
    while datetime.fromtimestamp((base + 20) * DAY / 1000, tz=timezone.utc).weekday() != 6:
        base += 1
    d = _series([(99, 100, 99.5)] * 40, start=base)
    d[19]["close"] = 120          # Saturday close above: not a weekly close
    d[20]["close"] = 101          # Sunday close above last week's high (100)
    assert tt.weekly_entry(d, 14, 30) == 20


def test_scan_and_render():
    n = rv.LOOKBACK + 80
    d = _series([(99, 101, 100)] * n)

    def fake(window, sym, fg):
        i = int(window[-1]["timestamp"]) // DAY
        return {"mode": "bottom", "level": "high" if i == rv.LOOKBACK else "low",
                "long62": i == rv.LOOKBACK + 5}

    evs = tt.scan(d, "X", state_fn=fake)
    assert len(evs) == 1
    assert evs[0]["plans"]["ENGINE FLIP"]["wait_days"] == 5
    res = {"summary": tt.summarize(evs, 10 ** 15), "coins": ["X"], "days": 2000,
           "cutoff": "2025-12-16T00:00:00", "fg_days": 0}
    assert "ANSWERS" in tt.render_telegram(res)
