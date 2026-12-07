import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import regime_combo_test as t                                         # noqa: E402

D, H = t.DAY_MS, t.HOUR_MS


def _series(n=12, days=60, up=6):
    """n coins; the first `up` rise, the rest fall."""
    out = {}
    for k in range(n):
        g = 1.01 if k < up else 0.99
        out[f"C{k}"] = {"1D": [{"timestamp": d * D, "close": 100 * g ** d} for d in range(days)]}
    return out


def test_breadth_and_week_ranks():
    br = t.breadth(_series(up=9))
    assert abs(br[55 * D] - 0.75) < 1e-9 and 48 * D not in br
    wr = t.week_ranks(_series())
    day = wr[20 * D]
    assert day["C0"] >= 0.5 and day["C11"] <= 0.5 and 5 * D not in wr
    assert t.breadth(_series(n=9)) == {}


def _ev(ts, r, d="LONG", sym="C0", hours=24):
    return {"ts": ts, "symbol": sym, "direction": d, "A": {"r": r, "hours": hours, "result": "stop"}}


def test_equity_switch_uses_only_closed_picks():
    evs = [_ev(k * D, -0.5) for k in range(30)] + [_ev(40 * D, 1.0), _ev(29 * D + H, 1.0, hours=1)]
    ok = t.equity_ok(evs)
    assert ok[id(evs[30])] is False                        # the last 30 closed averaged -0.5R
    assert ok[id(evs[0])] is True                          # fewer than 30 closed: trade
    late = [_ev(k * D, -0.5, hours=24 * 60) for k in range(31)]
    assert t.equity_ok(late)[id(late[-1])] is True         # none had closed yet


def test_tag_rules():
    evs = [_ev(55 * D, 0.1, "LONG", "C0"), _ev(55 * D, 0.1, "SHORT", "C0"),
           _ev(55 * D, 0.1, "SHORT", "C11"), _ev(55 * D, 0.1, "LONG", "C11")]
    br = {55 * D: 0.75}
    wr = {55 * D: {"C0": 0.95, "C11": 0.05}}
    out = t.tag(evs, br, wr)
    assert [e["keep"]["B"] for e in out] == [True, False, False, True]
    assert [e["keep"]["R"] for e in out] == [False, True, False, True]


def test_small_run_renders():
    import tp_ladder_test as tl
    res = t.run(tl.simulate(3, coins=12, days=400), {}, log=lambda m: None, signal_fn=tl.random_signal(3))
    assert res["n"] > 0 and set(res["halves"]) == {"older", "recent"}
    assert "stricter" in t.render_telegram(res)
