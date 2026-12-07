import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import pattern_mtf_test as t                                          # noqa: E402

D, H4 = t.DAY_MS, t.H4_MS


def test_daily_reversals_known_after_close():
    rev = t.daily_reversals([{"type": "double top", "ts": 10 * D, "direction": "bearish"},
                             {"type": "bear flag", "ts": 11 * D, "direction": "bearish"}])
    assert rev == [{"known_ms": 11 * D, "direction": "bearish"}]


def test_group():
    rev = [{"known_ms": 11 * D, "direction": "bearish"}]
    known = [11 * D]
    ev = lambda ts, d: {"ts": ts, "direction": d}           # noqa: E731
    assert t.group(ev(11 * D - H4, "bearish"), rev, known) == "AGREES"      # closes exactly at 11D
    assert t.group(ev(11 * D - 2 * H4, "bearish"), rev, known) == "NONE"    # before the 1D close
    assert t.group(ev(15 * D, "bullish"), rev, known) == "OPPOSES"
    assert t.group(ev(32 * D, "bearish"), rev, known) == "NONE"             # older than 20 days


def _e(g, res, r, ts, chance=0.5):
    return {"group": g, "result": res, "r": r, "bars": 3, "chance": chance, "ts": ts, "symbol": "X"}


def test_judge_rule():
    good = []
    for h in (0, 1):
        for k in range(40):
            good.append(_e("AGREES", "target" if k % 10 < 7 else "stop", 1.0 if k % 10 < 7 else -1.0, h * 1000 + k))
            good.append(_e("NONE", "target" if k % 2 else "stop", 1.0 if k % 2 else -1.0, h * 1000 + 100 + k))
    res = t.judge(good)
    assert res["works"] and all(h["ok"] for h in res["halves"].values())
    assert "WORKS" in t.render_telegram(res)
    flat = [dict(e, result="stop", r=-1.0) if e["group"] == "AGREES" and e["ts"] % 3 == 0 else e for e in good]
    assert not t.judge(flat)["works"]
