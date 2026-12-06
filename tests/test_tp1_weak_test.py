import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import tp1_weak_test as t                                             # noqa: E402
import tp_ladder_test as tl                                           # noqa: E402

D = t.DAY_MS


def test_ema_and_btc_weak():
    em = t.ema_series([1.0] * 49 + [1.0, 2.0])
    assert em[48] is None and em[49] == 1.0 and abs(em[50] - (1 + 2 / 51)) < 1e-12
    daily = [{"timestamp": i * D, "close": 100.0} for i in range(50)] + [{"timestamp": 50 * D, "close": 90.0}]
    w = t.btc_weak(daily)
    assert w[0] is None and w[49 * D] is False and w[50 * D] is True


def _ev(ts, a_r, o_r, hours=24):
    return {"symbol": "X", "ts": ts, "A": {"r": a_r, "hours": hours, "result": "stop"},
            "O": {"r": o_r, "hours": hours, "result": "target"}}


def test_switches_pick_o_only_when_weak():
    evs = [_ev(i * D, -0.5, 0.3) for i in range(31)] + [_ev(100 * D, 1.0, 0.5)]
    out = t.apply_switches(evs, {100 * D: True})
    last = out[-1]
    assert last["B"] is last["O"] and last["K"] is last["O"]          # weak BTC; last 30 average -0.5R
    assert out[0]["B"] is out[0]["A"] and out[0]["K"] is out[0]["A"]  # nothing closed yet
    out = t.apply_switches([_ev(i * D, 0.5, 0.3) for i in range(32)], {})
    assert all(e["K"] is e["A"] for e in out)


def test_book_switch_uses_only_trades_closed_before_the_open():
    evs = [_ev(i * D, -0.5, 0.3, hours=24 * 40) for i in range(31)] + [_ev(32 * D, 1.0, 0.5)]
    out = t.apply_switches(evs, {})
    assert out[-1]["K"] is out[-1]["A"]                                 # none had closed yet


def test_small_run_renders():
    res = t.run(tl.simulate(4, coins=4, days=500), {}, log=lambda m: None, signal_fn=tl.random_signal(4))
    assert res["n"] > 0 and set(res["halves"]) == {"older", "recent"}
    txt = t.render_telegram(res)
    assert "whole period" in txt and "Verdict" in txt
