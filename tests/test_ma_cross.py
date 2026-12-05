import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import candle_analysis as ca  # noqa: E402

D = 86_400_000


def _c(closes):
    return [{"timestamp": i * D, "close": c} for i, c in enumerate(closes)]


def test_golden_then_death_cross_and_the_state_now():
    s200 = [None] * 3 + [100.0] * 7
    s50 = [None] * 3 + [99, 98, 101, 103, 102, 99, 97]        # crosses up at 5, down at 8
    r = ca.ma_cross(_c([100] * 10), s50, s200)
    assert [x["type"] for x in r["crosses"]] == ["golden", "death"]
    assert r["crosses"][0]["timestamp"] == 5 * D and r["last"]["type"] == "death"
    assert r["last"]["bars_ago"] == 1 and r["state"] == "below" and r["gap_pct"] == -3.0


def test_touching_without_crossing_is_not_a_cross():
    s200 = [100.0] * 6
    s50 = [101, 100, 101, 102, 100, 101]                        # equal bars never flip the side
    r = ca.ma_cross(_c([100] * 6), s50, s200)
    assert r["crosses"] == [] and r["last"] is None and r["state"] == "above"


def test_too_little_history():
    r = ca.ma_cross(_c([100] * 5), [None] * 5, [None] * 5)
    assert r == {"state": None, "gap_pct": None, "last": None, "crosses": []}


def test_chart_and_card_show_it():
    root = os.path.join(os.path.dirname(__file__), "..", "dashboard")
    js = open(os.path.join(root, "js", "dashboard.js")).read()
    html = open(os.path.join(root, "index.html")).read()
    assert "S.sma50Series" in js and "S.maCrossSeries.setMarkers" in js and "'Golden ✕'" in js
    assert "50 above 200" in js and 'data-layer="sma50"' in html and 'data-layer="macross"' in html
