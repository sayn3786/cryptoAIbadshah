import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import dip_buyer_test as t                                            # noqa: E402


def _days(closes):
    return [{"timestamp": k * t.DAY_MS, "open": c, "close": c, "high": c * 1.01, "low": c * 0.99}
            for k, c in enumerate(closes)]


def test_setup_and_levels():
    up = [100 + k for k in range(150)]
    s = t.setup(_days(up[:-1] + [up[-2] - 30]))
    assert s["direction"] == "LONG" and s["dip"]
    assert not t.setup(_days(up))["dip"]
    lv = t.levels(s)
    r = s["entry"] - lv["sl"]
    assert abs(r - 1.5 * s["atr"]) < 1e-9 and abs(lv["tps"][2] - (s["entry"] + 3 * r)) < 1e-9


def test_corr():
    a = {k: float(k % 3) for k in range(20)}
    assert t.corr(a, a) == 1.0 and t.corr(a, {}) is None


def test_small_run_renders():
    dip, ctrl = [], []
    for sym, m15 in t.s15.simulate15(1, coins=4, days=420).items():
        g = t.scan(m15, sym)
        dip += g["DIP"]
        ctrl += g["CONTROL"]
    res = t.judge(dip, ctrl, [])
    assert len(ctrl) > 0 and "Verdict" in t.render_telegram(res)
