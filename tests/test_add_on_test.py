import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import add_on_test as t                                               # noqa: E402

H, D = t.HOUR_MS, t.DAY_MS


def _bars(prices, t0=0):
    """1H candles; each price is (low, high, close)."""
    return [{"timestamp": t0 + k * H, "low": lo, "high": hi, "close": cl} for k, (lo, hi, cl) in enumerate(prices)]


def _sig(hour, e, sl, tps, d="SHORT"):
    """A pick placed at candle index `hour` (it posts at the close of the day before)."""
    return {"ts": hour * H - D, "dir": d, "sgn": 1 if d == "LONG" else -1, "entry": e, "sl": sl, "tps": tps}


FLAT = (96, 99, 97)


def test_add_adds_at_a_better_short_entry_and_a_takes_one_unit():
    # short at 100 (stop 110); price rises to 104; a new short pick at 104 (stop 115); then it falls
    path = [(99, 101, 100)] + [(100, 103, 102)] * 23 + [(103, 105, 104)] * 30 + [(70, 104, 75)] * 5
    h1 = _bars(path + [FLAT] * 400)
    sigs = [_sig(0, 100.0, 110.0, [95.0, 90.0, 80.0]), _sig(24, 104.0, 115.0, [99.0, 94.0, 84.0])]
    a, add = t.simulate(h1, sigs, "A"), t.simulate(h1, sigs, "ADD")
    assert len(a) == 1 and a[0]["units"] == 1
    assert len(add) == 1 and add[0]["units"] == 2 and add[0]["added"]
    assert add[0]["r"] > a[0]["r"]                                    # it worked this time


def test_add_widened_stop_makes_a_big_loss():
    path = [(99, 101, 100)] + [(100, 103, 102)] * 23 + [(103, 105, 104)] * 30 + [(110, 116, 116)]
    h1 = _bars(path + [FLAT] * 400)
    sigs = [_sig(0, 100.0, 110.0, [95.0, 90.0, 80.0]), _sig(24, 104.0, 115.0, [99.0, 94.0, 84.0])]
    a, add = t.simulate(h1, sigs, "A")[0], t.simulate(h1, sigs, "ADD")[0]
    assert a["r"] < -0.9 and add["r"] <= t.BIG_LOSS                   # 1st unit past its own stop + 2nd unit


def test_safe_opens_a_second_trade_only_after_tp1():
    path = [(99, 101, 100)] + [(94, 99, 96)] * 23 + [(96, 98, 97)] * 30 + [(70, 98, 75)] * 5
    h1 = _bars(path + [FLAT] * 400)
    sigs = [_sig(0, 100.0, 110.0, [95.0, 90.0, 80.0]), _sig(24, 97.0, 107.0, [92.0, 87.0, 77.0])]
    assert len(t.simulate(h1, sigs, "SAFE")) == 2 and len(t.simulate(h1, sigs, "A")) == 1


def test_small_run_renders():
    import tp_ladder_test as tl
    res = t.run(tl.simulate(5, coins=4, days=300), {}, log=lambda m: None, signal_fn=tl.random_signal(5))
    assert "Verdict" in t.render_telegram(res)
