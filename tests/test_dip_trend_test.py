import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import dip_trend_test as t                                            # noqa: E402


def _days(closes):
    return [{"timestamp": k * t.DAY_MS, "open": c, "close": c, "high": c * 1.01, "low": c * 0.99}
            for k, c in enumerate(closes)]


def test_dip_inside_uptrend_long():
    up = [100 + k for k in range(150)]                      # steady rise: above the 100-day average
    f = t.features(_days(up[:-1] + [up[-2] - 30]), "LONG")  # a sharp one-day drop, still above the average
    assert f["TREND"] and f["DIP"] and f["TREND_DIP"]
    g = t.features(_days(up), "LONG")
    assert g["TREND"] and not g["DIP"]
    s = t.features(_days(up[:-1] + [up[-2] - 30]), "SHORT")
    assert not s["TREND"] and not s["TREND_DIP"]


def test_too_short_history():
    assert t.features(_days([100] * 50), "LONG") is None


def test_small_run_renders():
    import tp_ladder_test as tl
    evs = []
    for sym, m15 in t.s15.simulate15(1, coins=4, days=420).items():
        evs += t.scan(m15, sym, {}, signal_fn=tl.random_signal(1))
    res = t.judge(evs)
    assert res["n"] > 0 and "Verdict" in t.render_telegram(res)
