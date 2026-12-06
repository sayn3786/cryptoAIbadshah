import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import tp_levels_test as t                                            # noqa: E402


def test_snap_moves_to_nearest_levels_in_band():
    # short, entry 100, engine TPs 7 / 30 / 50 % away
    assert t.snap("SHORT", 100, [93, 70, 50], [95, 80, 72, 60, 48, 30]) == [93, 72.84, 48]
    assert t.snap("SHORT", 100, [93, 70, 50], []) == [93, 70, 50]       # nothing: engine targets
    assert t.snap("LONG", 100, [105, 110, 120], [99, 90]) == [105, 110, 120]   # wrong side ignored


def test_pattern_levels_only_live_ones_the_trades_way():
    a = {"flags": [{"direction": "bearish", "target": 80.0, "status": "active"},
                   {"direction": "bearish", "target": 70.0, "status": "failed"},
                   {"direction": "bullish", "target": 130.0}],
         "reversal_patterns": [{"direction": "bearish", "target": 75.0, "target_reached": True},
                               {"direction": "bearish", "target": 85.0}],
         "triangle_patterns": [{"direction": "bearish", "target": None}]}
    assert sorted(t.pattern_levels(a, "SHORT")) == [80.0, 85.0]
    assert t.pattern_levels(a, "LONG") == [130.0]


def test_fib_levels_include_ends_and_extensions():
    lv = t.fib_levels({"swing_high": 120.0, "swing_low": 100.0, "levels": {"0.618": 107.64}})
    assert 107.64 in lv and 120.0 in lv and 100.0 in lv
    assert any(abs(x - (100 - 0.272 * 20)) < 1e-9 for x in lv) and any(abs(x - (120 + 0.618 * 20)) < 1e-9 for x in lv)
    assert t.fib_levels(None) == []


def test_ladder_variants():
    lv = {"F": [80.0], "P": [72.0]}
    assert t.ladder("A", "SHORT", 100, [93, 70, 50], lv) == [93, 70, 50]
    assert t.ladder("F", "SHORT", 100, [93, 70, 50], lv)[1] == 100 - 20 * 0.97
    assert t.ladder("P", "SHORT", 100, [93, 70, 50], lv)[1] == 100 - 28 * 0.97


def test_dry_run_small():
    r = t.dry_run(1)
    assert set(r["passes"]) == {"F", "P", "FP"}
