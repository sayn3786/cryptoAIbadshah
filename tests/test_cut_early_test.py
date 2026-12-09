import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import cut_early_test as t                                            # noqa: E402


def _b(lo, hi, close=None):
    return {"low": lo, "high": hi, "close": (lo + hi) / 2 if close is None else close}


TPS = [105.0, 110.0, 120.0]          # long from 100, stop 90 (R = 10)


def _life(rest):
    return [_b(99, 101, 100)] + rest + [_b(95, 99, 97)] * 300


def test_as_now_runs_to_the_stop():
    bars = _life([_b(97, 101, 98)] * 47 + [_b(89, 96, 90)])
    a = t.walk("LONG", 100, 90, TPS, bars, "A")
    assert a["result"] == "stop" and abs(a["r"] - (-1 - t.bt.COST * 10)) < 1e-9


def test_m_moves_the_stop_to_half_r_after_48h_without_progress():
    bars = _life([_b(97, 101, 98)] * 47 + [_b(93, 96, 94)])
    m = t.walk("LONG", 100, 90, TPS, bars, "M")
    assert m["result"] == "stop" and m["cut"] and abs(m["r"] - (-0.5 - t.bt.COST * 10)) < 1e-9


def test_m_closes_at_once_when_already_past_half_r():
    bars = _life([_b(97, 101, 98)] * 47 + [_b(93, 96, 94)])
    bars[47] = _b(93.5, 96, 94)                                     # 48th hour closes at 94 (< 95)
    m = t.walk("LONG", 100, 90, TPS, bars, "M")
    assert m["result"] == "cut" and abs(m["r"] - (-0.6 - t.bt.COST * 10)) < 1e-9


def test_c_closes_and_a_trade_that_worked_is_never_cut():
    bars = _life([_b(97, 101, 98)] * 60)
    c = t.walk("LONG", 100, 90, TPS, bars, "C")
    assert c["result"] == "cut" and abs(c["r"] - (-0.2 - t.bt.COST * 10)) < 1e-9
    worked = _life([_b(99, 104, 101)] + [_b(97, 101, 98)] * 60)      # touched +0.4R
    assert not t.walk("LONG", 100, 90, TPS, worked, "C").get("cut")


def test_small_run_renders():
    import tp_ladder_test as tl
    res = t.run(tl.simulate(1, coins=4, days=400), {}, log=lambda m: None, signal_fn=tl.random_signal(1))
    assert res["n"] > 0 and "full losses" in t.render_telegram(res)


def test_72h_variant_waits_longer():
    bars = _life([_b(97, 101, 98)] * 60 + [_b(97, 101, 98)] * 30)
    assert t.walk("LONG", 100, 90, TPS, bars, "C")["hours"] == 48
    assert t.walk("LONG", 100, 90, TPS, bars, "C72")["hours"] == 72
