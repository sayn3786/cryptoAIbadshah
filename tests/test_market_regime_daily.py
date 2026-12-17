"""Crypto market regime fixed at the daily close (MARKET_REGIME_DAILY): the
readings come from completed daily candles / days and hold all day; the live
regime is unchanged and stays the default."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import market_regime as mr                                             # noqa: E402

DAY = mr.DAY_MS
T0 = 1_765_929_600_000                     # 2025-12-17 00:00 UTC
NOW = T0 + 10 * 3_600_000                  # 10:00 the same day


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    mr._cache.clear()
    store = {}

    class KV:
        @staticmethod
        def get_value(k):
            return store.get(k, (None,))[0]

        @staticmethod
        def set_value(k, v, ttl_seconds=0):
            store[k] = (v, ttl_seconds)
            return True
    monkeypatch.setattr(mr, "_kv", lambda: KV)
    monkeypatch.delenv("MARKET_REGIME_DAILY", raising=False)
    return store


def _closes(alt_gain=10.0, btc_gain=2.0, days=20, forming=True):
    """BTC and the basket on a straight line: each 7-day return equals the gain."""
    last = T0 - DAY
    out = {}
    for sym, g in [("BTCUSDT", btc_gain)] + [(s, alt_gain) for s in mr.BASKET]:
        rows = {}
        for k in range(days):
            d = last - k * DAY
            rows[d] = 100.0 * (1 + g / 100) ** (-(k // 7))      # 7-day steps
        if forming:
            rows[T0] = 999.0                                   # today's forming candle
        out[sym] = rows
    return out


def test_rotation_uses_completed_candles_only():
    s = mr.rotation_series(_closes(), NOW, days=1)
    assert s == [{"day": "2025-12-16", "v": 8.0}]               # today's 999 ignored


def test_rotation_needs_three_alts_and_btc():
    c = {"BTCUSDT": _closes()["BTCUSDT"], "ETHUSDT": _closes()["ETHUSDT"]}
    assert mr.rotation_series(c, NOW, days=1) == []


def _chart(pct=-2.0):
    rows = []
    for k in range(40):
        d = T0 - k * DAY
        v = 100e9 if k >= 31 else 100e9 * (1 + pct / 100)
        rows.append({"date": str(d // 1000), "totalCirculatingUSD": {"peggedUSD": v}})
    rows.append({"date": str(T0 // 1000), "totalCirculatingUSD": {"peggedUSD": 1.0}})  # partial today
    return rows


def test_stables_30_completed_days():
    s = mr.stable_series(_chart(-2.0), NOW, days=1)
    assert s == [{"day": "2025-12-16", "v": -2.0}]


def test_build_keeps_the_live_thresholds():
    r = mr._build(53.3, 5.0, 3e12, 1.0, -2.13, 3.44, {"zone": "alt-froth", "oi_tilt_pts": -6,
                                                      "alt_btc_ratio": 1.09})
    assert r["regime"] == "altseason" and r["alt_tilt_pts"] == 6
    # summary = only what signals score: the OI tilt (rotation / stables are context)
    assert r["liq_tilt_pts"] == -4 and r["summary"]["bias"] == "alt-hostile"
    assert r["summary"]["alt_pts"] == -6 and r["summary"]["liq_pts"] == 0
    b = mr._build(None, None, None, None, 0.5, -3.0, None)
    assert b["regime"] == "btc-led" and b["alt_tilt_pts"] == -6 and b["liq_tilt_pts"] == 0


def _wire(monkeypatch, calls, spread_closes=None, chart=None, g=None, oi=None):
    monkeypatch.setattr(mr, "_cg_global", lambda: calls.append("cg") or (g if g is not None else
                        {"market_cap_percentage": {"btc": 53.31, "usdt": 5.0}}))
    monkeypatch.setattr(mr, "_daily_closes", lambda limit=0: spread_closes if spread_closes is not None else _closes())
    monkeypatch.setattr(mr, "_stable_chart", lambda: chart if chart is not None else _chart())
    monkeypatch.setattr(mr, "_oi_split", lambda: oi if oi is not None else
                        {"zone": "balanced", "oi_tilt_pts": 0, "alt_btc_ratio": 0.7})


def test_daily_regime_fixed_and_shared_for_the_day(monkeypatch, clean):
    calls = []
    _wire(monkeypatch, calls)
    a = mr.get_daily_regime(NOW)
    assert a["anchored"] == "daily_close" and a["as_of"] == "2025-12-16"
    assert a["alt_spread_7d"] == 8.0 and a["stable_30d_pct"] == -2.0 and a["btc_dominance"] == 53.31
    assert "Total stablecoin supply" in a["liq_note"]
    mr._cache.clear()                                         # another instance: reads KV
    b = mr.get_daily_regime(NOW + 6 * 3_600_000)
    assert b == a and calls == ["cg"]
    assert clean["regime:daily:2025-12-16"][1] == 3 * 86_400
    snaps = json.loads(clean[mr._SNAP_KEY][0])
    assert snaps == [{"day": "2025-12-16", "btc_d": 53.31, "oi_ratio": 0.7}]


def test_next_close_recomputes(monkeypatch):
    calls = []
    _wire(monkeypatch, calls)
    mr.get_daily_regime(NOW)
    mr.get_daily_regime(NOW + DAY)
    assert calls == ["cg", "cg"]


def test_incomplete_reading_is_retried_soon(monkeypatch, clean):
    calls = []
    _wire(monkeypatch, calls, spread_closes={})               # no candles answered
    r = mr.get_daily_regime(NOW)
    assert r["alt_spread_7d"] is None and r["regime"] == "balanced"
    assert clean["regime:daily:2025-12-16"][1] == 900


def test_signals_use_live_regime_by_default(monkeypatch):
    monkeypatch.setattr(mr, "_live_regime", lambda: {"anchored": "live"})
    monkeypatch.setattr(mr, "get_daily_regime", lambda now_ms=None: pytest.fail("daily read while off"))
    assert mr.get_market_regime() == {"anchored": "live"}


def test_flag_on_uses_daily_without_history(monkeypatch):
    monkeypatch.setenv("MARKET_REGIME_DAILY", "1")
    monkeypatch.setattr(mr, "get_daily_regime",
                        lambda now_ms=None: {"anchored": "daily_close", "history": {"rotation": []}})
    assert mr.get_market_regime() == {"anchored": "daily_close"}


def test_flag_on_falls_back_to_live_when_daily_fails(monkeypatch):
    monkeypatch.setenv("MARKET_REGIME_DAILY", "on")
    monkeypatch.setattr(mr, "get_daily_regime", lambda now_ms=None: None)
    monkeypatch.setattr(mr, "_live_regime", lambda: {"anchored": "live"})
    assert mr.get_market_regime() == {"anchored": "live"}


def test_history_payload(monkeypatch):
    calls = []
    _wire(monkeypatch, calls)
    h = mr.regime_history(NOW)
    assert h["anchored"] is False and h["as_of"] == "2025-12-16"
    assert h["rotation"][-1] == {"day": "2025-12-16", "v": 8.0}
    assert h["stables"][-1]["v"] == -2.0
    assert h["btc_d"] == [{"day": "2025-12-16", "v": 53.31}]
    assert h["oi_ratio"] == [{"day": "2025-12-16", "v": 0.7}]
    assert h["limits"]["rotation"] == [-3, 3]


def test_history_endpoint(monkeypatch):
    import app as _app
    monkeypatch.setattr(mr, "regime_history", lambda now_ms=None: {"rotation": [], "anchored": False})
    r = _app.app.test_client().get("/api/market-regime/history")
    assert r.status_code == 200 and r.get_json()["anchored"] is False
