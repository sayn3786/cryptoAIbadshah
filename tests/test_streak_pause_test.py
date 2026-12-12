import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import streak_pause_test as t                                         # noqa: E402

DAY = t.DAY_MS


def _ms(*a):
    return int(datetime(*a, tzinfo=timezone.utc).timestamp() * 1000)


def test_weekly_and_monthly_close():
    assert t.next_weekly(_ms(2026, 12, 9, 5)) == _ms(2026, 12, 14)          # Wed -> Mon
    assert t.next_weekly(_ms(2026, 12, 14)) == _ms(2026, 12, 21)            # strictly after
    assert t.until(_ms(2026, 12, 9)) == _ms(2026, 12, 14)                   # month end far: weekly
    assert t.until(_ms(2026, 12, 29, 12)) == _ms(2027, 1, 1)                # month end in 2.5 days
    assert t.until(_ms(2026, 12, 25)) == _ms(2026, 12, 28)                  # 7 days to month end: weekly


def test_three_hits_within_three_days_pause_until_the_weekly_close():
    h = [_ms(2026, 12, 8), _ms(2026, 12, 9), _ms(2026, 12, 10)]
    assert t.paused(h, _ms(2026, 12, 11))
    assert not t.paused(h, _ms(2026, 12, 14))                                # the weekly close passed
    assert not t.paused(h[:2], _ms(2026, 12, 11))                            # only two
    assert not t.paused([_ms(2026, 12, 1), _ms(2026, 12, 4, 1), _ms(2026, 12, 8)], _ms(2026, 12, 9))  # spread out


def _ev(sym, day, d="SHORT", tp1_bars=8, r=1.0):
    return {"symbol": sym, "ts": _ms(2026, 12, day), "direction": d, "strength": 70,
            "FULL": {"result": "target", "r": r, "bars": 50, "tp1_bars": tp1_bars}}


def test_apply_pause_skips_only_the_same_direction_and_skipped_do_not_count():
    evs = [_ev("A", 7), _ev("B", 7), _ev("C", 8),                            # TP1s on Dec 8, 8, 9
           _ev("D", 9), _ev("E", 10, "LONG"), _ev("F", 14)]
    taken = t.apply_pause(evs)
    assert taken == [True, True, True, False, True, True]                  # D paused; LONG free; F after Monday


def test_walk_reports_the_tp1_bar():
    import exit8h_recheck_test as er
    M = er.M15
    closes = [59] * 4 + [54] * 4 + [44] * 700
    bars = [{"timestamp": k * M, "open": c, "high": c + 0.1, "low": c - 0.1, "close": c} for k, c in enumerate(closes)]
    w = er.walk("SHORT", 59, 68, [54.7, 50, 45], bars, "FULL", lambda ms: False)
    assert w["tp1_bars"] == 5


def test_small_run_renders():
    import tp_ladder_test as tl
    import exit8h_recheck_test as er
    evs = []
    for sym, m15 in er.s15.simulate15(1, coins=3, days=420).items():
        evs += er.scan(m15, sym, {}, signal_fn=tl.random_signal(1), h8_fn=er.random_h8(1))
    res = t.judge(evs)
    assert res["n"] > 0 and "Verdict" in t.render_telegram(res)
