import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import golden_cross_test as g  # noqa: E402


def test_crosses_are_found_and_signed():
    # one coin that rises after it turns up, plus a flat one for the market
    up = [200.0 - 0.3 * k for k in range(260)] + [122.0 + 1.0 * k for k in range(1, 160)]
    down = list(reversed(up))
    flat = [100.0] * len(up)
    series = {s: [{"timestamp": i * 86_400_000, "close": c} for i, c in enumerate(v)]
              for s, v in (("UP", up), ("DOWN", down), ("FLAT", flat))}
    ev = g.events(series)
    kinds = {(e["sym"], e["sign"]) for e in ev["cross"]}
    assert ("UP", 1) in kinds
    up_cross = next(e for e in ev["cross"] if e["sym"] == "UP")
    assert up_cross[20] is not None and up_cross[20] > 0          # rose more than the market after


def test_random_walks_do_not_pass():
    d = g.dry_run(3)
    assert d == {"runs": 3, "golden": 0, "death": 0}


def test_morning_update_lists_the_cross():
    import pytest
    pytest.importorskip("flask")
    import app
    import math
    closed = [{"timestamp": i * 86_400_000, "open": 0, "high": 0, "low": 0,
               "close": 100 + 30 * math.sin(i / 40)} for i in range(600)]
    # find a candle index where a cross happens, cut the series right after it
    import candle_analysis as ca
    px = [c["close"] for c in closed]
    mc = ca.ma_cross(closed, ca.sma_series(px, 50), ca.sma_series(px, 200))
    assert mc["last"]
    cut = len(closed) - mc["last"]["bars_ago"]
    flips = app._indicator_flips_for(closed[:cut], "1D", fresh_bars=4)
    mine = [f for f in flips if f["type"] == "ma_cross"]
    assert mine and mine[0]["label"].startswith(("Golden cross", "Death cross")) and mine[0]["bars_ago"] == 0


def test_next_weekly_close_is_the_sunday_candle():
    from datetime import datetime, timezone
    base = int(datetime(2026, 11, 30, tzinfo=timezone.utc).timestamp() * 1000)    # a Monday
    days = [base + k * g.DAY_MS for k in range(15)]
    assert g.end_index(days, 0, "wk") == 6            # Mon -> its Sunday candle (closes Mon 00:00)
    assert g.end_index(days, 6, "wk") == 13           # a cross ON the Sunday -> the next week's
    assert g.end_index(days, 0, "1d") == 1 and g.end_index(days, 14, "1d") is None


def test_short_run_renders():
    r = g.run(g.simulate(1, coins=8, days=1200), g.SHORT, g.SHORT)
    t = g.render_short(r)
    assert "next day" in t and "next weekly close" in t and "Verdict:" in t


def test_the_morning_note_on_a_golden_cross_is_honest():
    import telegram_digest as td
    note = td.evidence({"timeframe": "1D", "kind": "indicator_flip", "type": "ma_cross", "direction": "bullish",
                        "status": "active"})
    assert note and "no edge" in note and "lagged the market" in note
    assert td.evidence({"timeframe": "1D", "kind": "indicator_flip", "type": "ma_cross",
                        "direction": "bearish", "status": "active"}) is None
