"""1D ADX filter backtest: bands, DI direction, the both-eras rule."""
import math
import os
import random
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import adx_1d_test as ad                                               # noqa: E402

DAY = ad.DAY_MS


def test_bands():
    assert ad.band(None) is None and ad.band(19.9) == "sideways"
    assert ad.band(20) == "middle" and ad.band(25) == "trending"


def _trend(n=300, step=1.0):
    return [{"timestamp": k * DAY, "open": 100 + k * step, "high": 101 + k * step, "low": 99 + k * step,
             "close": 100.5 + k * step, "volume": 1.0} for k in range(n)]


def test_di_and_adx_on_an_uptrend():
    up = _trend()
    pdi, mdi = ad.di(up)
    assert pdi > mdi
    assert ad.tr.adx(up)[-1] >= 25
    down = _trend(step=-0.2)
    assert ad.di(down)[1] > ad.di(down)[0]


def _chop(n=600):
    return [{"timestamp": k * DAY, "open": 100 + 3 * math.sin(k / 3), "high": 103 + 3 * math.sin(k / 3),
             "low": 97 + 3 * math.sin(k / 3), "close": 100 + 3 * math.sin((k + 1) / 3), "volume": 1.0}
            for k in range(n)]


def test_scan_tags_band_and_trend_side():
    sig = lambda w, s, f: {"direction": "LONG", "strength": 70}             # noqa: E731
    up = ad.scan(_trend(600, 0.5), "ETH", {}, signal_fn=sig)
    assert up and all(e["band"] == "trending" for e in up)
    assert all(e.get("with_trend") is True for e in up if e["adx"] >= ad.STRONG)
    chop = ad.scan(_chop(), "ETH", {}, signal_fn=sig)
    idx = [e["ts"] // DAY for e in chop]
    assert all(b - a >= 20 for a, b in zip(idx, idx[1:]))


def test_scan_runs_the_real_engine():
    assert isinstance(ad.scan(_chop(300), "ETH", {}), list)


def _ev(r, ts, b):
    return {"r": r, "ts": ts, "band": b, "direction": "LONG", "symbol": "X", "adx": 10}


def test_rule_needs_both_eras():
    rnd = random.Random(1)
    a, z = ad.rgs.ERA_SPLIT - DAY, ad.rgs.ERA_SPLIT + DAY
    def era_evs(ts, bad):
        return ([_ev(rnd.gauss(-0.4 if bad else 0.1, 0.5), ts, "sideways") for _ in range(60)] +
                [_ev(rnd.gauss(0.1, 0.5), ts, "trending") for _ in range(120)])
    res = {"A": ad.era(era_evs(a, True)), "B": ad.era(era_evs(z, True))}
    assert res["A"]["worse"] and res["B"]["worse"]
    assert not ad.era(era_evs(z, False))["worse"]
    few = [_ev(-1.0, a, "sideways") for _ in range(29)] + [_ev(0.5, a, "trending") for _ in range(50)]
    assert not ad.era(few)["worse"]
    txt = ad.render_telegram({"eras": res, "filter": True, "coins": ["X"], "n": 1})
    assert "YES ✅" in txt and "sideways" in txt
