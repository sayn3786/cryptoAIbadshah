"""Daily-close regime tilt backtest: the regime matches live, the four books
are scanned in one pass, and the verdict follows the pre-registered rule."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import regime_tilt_test as rt                                         # noqa: E402

DAY = rt.DAY_MS


def test_regime_for_uses_live_thresholds():
    assert rt.regime_for(None, None) is None
    assert rt.regime_for(1.0, 0.5) is None                    # no points either way
    r = rt.regime_for(3.44, -2.13)
    assert r["alt_tilt_pts"] == 6 and r["liq_tilt_pts"] == -4
    assert rt.regime_for(-3.0, None)["alt_tilt_pts"] == -6


def _daily(n=600):
    return [{"timestamp": k * DAY, "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
             "volume": 1.0} for k in range(n)]


def test_scan_books_differ_only_where_the_tilt_moves_a_signal(monkeypatch):
    monkeypatch.setattr(rt.rv, "walk", lambda d, px, atr, rest: {"r": 1.0 if d == "LONG" else -1.0,
                                                                 "result": "target" if d == "LONG" else "stop"})
    monkeypatch.setattr(rt.rv, "_atr", lambda w: 1.0)
    daily = _daily()
    i0 = rt.rv.LOOKBACK - 1
    hot = {daily[i0]["timestamp"], daily[i0 + 40]["timestamp"]}
    base = lambda w, s, f: {"direction": "LONG", "strength": 58}            # noqa: E731
    tilted = lambda w, s, f, reg: {"direction": "LONG",                      # noqa: E731
                                   "strength": 58 + reg["alt_tilt_pts"] + reg["liq_tilt_pts"]}
    rot = {t: 4.0 for t in hot}                                              # altseason +6
    stab = {t: -2.0 for t in hot}                                            # contracting -4
    books = rt.scan(daily, "ETH", {}, rot, stab, signal_fn=base, regime_signal=tilted)
    assert books["BASE"] == []
    assert len(books["ROTATION"]) == 2 and books["STABLES"] == [] and books["TILTED"] == []
    btc = rt.scan(daily, "BTC", {}, rot, stab, signal_fn=base, regime_signal=tilted)
    assert btc["ROTATION"] == []                                             # never tilts BTC


def _ev(ts, r, d="LONG", sym="ETH"):
    return {"symbol": sym, "ts": ts, "direction": d, "r": r, "win": r > 0}


def test_verdict_needs_both_total_and_avg_and_enough_changes():
    base = [_ev(k, -0.2) for k in range(40)] + [_ev(100 + k, 0.5) for k in range(40)]
    tilted = [_ev(100 + k, 0.5) for k in range(40)]                          # removed 40 losers
    e = rt.era({"BASE": base, "TILTED": tilted, "ROTATION": [], "STABLES": []})
    assert e["changed"] == 40 and e["removed"]["n"] == 40 and e["pass"]
    few = rt.era({"BASE": base, "TILTED": base[5:], "ROTATION": [], "STABLES": []})
    assert few["changed"] == 5 and not few["pass"]
    worse = rt.era({"BASE": tilted, "TILTED": base, "ROTATION": [], "STABLES": []})
    assert not worse["pass"]


def test_render_has_counts_and_verdict():
    books = {b: [] for b in rt.BOOKS}
    res = {"summary": rt.summarize(books), "coins": ["BTC"], "rotation_days": 10, "supply_days": 10}
    text = rt.render_telegram(res)
    assert "does not hold" in text and "2018 → 2021" in text
