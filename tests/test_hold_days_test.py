import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import exit8h_recheck_test as er                                       # noqa: E402
import hold_days_test as t                                             # noqa: E402

M = er.M15


def _bars(closes):
    return [{"timestamp": k * M, "open": c, "high": c + 0.1, "low": c - 0.1, "close": c} for k, c in enumerate(closes)]


def test_a_slow_trade_is_cut_at_7_days_but_reaches_tp1_with_10():
    # short from 59 (stop 68): drifts sideways 8 days, then falls through TP1 54.7 on day 8
    closes = [59.0] * (8 * 96) + [54.0] * 96 + [58.9] * (7 * 96)
    bars = _bars(closes)
    no = lambda ms: False                                              # noqa: E731
    d7 = er.walk("SHORT", 59, 68, [54.7, 50, 45], bars, "FULL", no, hold_b=t.HOLDS["D7"])
    d10 = er.walk("SHORT", 59, 68, [54.7, 50, 45], bars, "FULL", no, hold_b=t.HOLDS["D10"])
    assert d7["result"] == "expired" and abs(d7["r"]) < 0.05 and not d7["tp_bars"]
    assert d10["tp_bars"] and d10["r"] > d7["r"]
    assert (d10["tp_bars"][0] - d10["fill_bars"]) / t.PER_DAY == 8 + 1 / 96


def test_default_hold_is_unchanged():
    bars = _bars([59.0] * (8 * 96))
    w = er.walk("SHORT", 59, 68, [54.7, 50, 45], bars, "FULL", lambda ms: False)
    assert w["result"] == "expired" and w["bars"] == er.HOLD_B


def test_small_run_renders():
    import tp_ladder_test as tl
    evs = []
    for sym, m15 in er.s15.simulate15(1, coins=3, days=420).items():
        evs += t.scan(m15, sym, {}, signal_fn=tl.random_signal(1), h8_fn=er.random_h8(1))
    res = t.judge(evs)
    assert res["n"] > 0 and "Verdict" in t.render_telegram(res) and "TP1" in t.render_telegram(res)
