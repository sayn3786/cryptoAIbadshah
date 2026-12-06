import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import rs_1d_test as t                                                # noqa: E402
import tp_ladder_test as tl                                           # noqa: E402

D = t.DAY_MS


def _series(n_coins=12, days=40):
    out = {}
    for k in range(n_coins):
        sym = "BTC" if k == 0 else f"C{k}"
        out[sym] = {"1D": [{"timestamp": d * D, "close": 100.0 * (1 + 0.01 * k) ** d} for d in range(days)]}
    return out


def test_ranks_vs_btc():
    rk = t.ranks(_series())
    day = rk[35 * D]
    assert day["C11"] == 1.0 and day["BTC"] == 0.0              # BTC flat: the weakest here
    assert 34 * D in rk and 29 * D not in rk                       # needs 30 days of history


def test_too_few_coins_no_read():
    assert t.ranks(_series(n_coins=9)) == {}


def test_keep_rules():
    rk = {0: {"X": 0.9, "Y": 0.4, "Z": 0.1}}
    long_x, long_y, short_z, short_x = ({"ts": 0, "symbol": s, "direction": d} for s, d in
                                        (("X", "LONG"), ("Y", "LONG"), ("Z", "SHORT"), ("X", "SHORT")))
    assert t.keep(long_x, rk, "H") and not t.keep(long_y, rk, "H")
    assert t.keep(short_z, rk, "T") and not t.keep(short_x, rk, "T")
    assert t.keep({"ts": 5, "symbol": "X", "direction": "LONG"}, rk, "T")   # no read: kept


def test_small_run_renders():
    res = t.run(tl.simulate(5, coins=12, days=500), {}, log=lambda m: None, signal_fn=tl.random_signal(5))
    assert res["n"] > 0 and set(res["halves"]) == {"older", "recent"}
    txt = t.render_telegram(res)
    assert "Verdict" in txt and "random same-size" in txt
