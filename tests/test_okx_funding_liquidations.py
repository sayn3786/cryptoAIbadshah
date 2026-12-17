"""Funding and liquidations from OKX: rate-limit retries, a per-coin funding
cache, and OKX's public liquidation feed as the live fallback (Binance
futures is geo-blocked from the app's US servers)."""
import os
import sys
import time

import pytest
import requests

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import binance as bn                                                   # noqa: E402


@pytest.fixture
def client(monkeypatch):
    c = bn.BinanceClient()
    monkeypatch.setattr(bn.BinanceClient, "_funding_cache", {})
    monkeypatch.setattr(bn.BinanceClient, "_okx_ctval", {})
    monkeypatch.setattr(bn.BinanceClient, "_okx_ctval_at", 0.0)
    monkeypatch.setattr(bn.time, "sleep", lambda s: None)
    return c


def test_okx_get_retries_a_rate_limit_reply(client, monkeypatch):
    replies = [{"code": "50011", "msg": "Too Many Requests"}, {"code": "0", "data": [1]}]
    monkeypatch.setattr(client, "_get", lambda url, params=None: replies.pop(0))
    assert client._okx_get("u")["data"] == [1]


def test_okx_get_retries_http_429_then_gives_up(client, monkeypatch):
    def boom(url, params=None):
        resp = requests.Response()
        resp.status_code = 429
        raise requests.HTTPError(response=resp)
    monkeypatch.setattr(client, "_get", boom)
    with pytest.raises(requests.HTTPError):
        client._okx_get("u", tries=2)


def _okx_only(client, monkeypatch, routes):
    def get(url, params=None):
        if "fapi" in url:
            raise requests.ConnectionError("geo-blocked")
        for key, val in routes.items():
            if key in url:
                return val(params) if callable(val) else val
        raise AssertionError(url)
    monkeypatch.setattr(client, "_get", get)


def test_funding_falls_back_to_okx_and_is_cached(client, monkeypatch):
    calls = []
    now = int(time.time() * 1000)
    rows = [{"fundingTime": str(now - k * 8 * 3600_000), "fundingRate": "0.0001", "realizedRate": "0.0001"}
            for k in range(3)]
    _okx_only(client, monkeypatch, {"funding-rate-history": lambda p: calls.append(p) or {"code": "0", "data": rows}})
    a = client.get_funding_rate("TAOUSDT")
    b = client.get_funding_rate("TAOUSDT")
    assert a["source"] == "okx" and b == a and len(calls) == 1          # second read from cache
    assert calls[0]["instId"] == "TAO-USDT-SWAP"


def test_mock_funding_is_not_cached(client, monkeypatch):
    _okx_only(client, monkeypatch, {"funding-rate-history": {"code": "0", "data": []}})
    assert client.get_funding_rate("TAOUSDT")["source"] == "mock"
    assert ("TAOUSDT", 10) not in client._funding_cache


def test_liquidations_from_okx_in_usd_over_24h(client, monkeypatch):
    now = int(time.time() * 1000)
    liq = {"code": "0", "data": [{"instId": "BTC-USDT-SWAP", "details": [
        {"posSide": "long", "side": "sell", "bkPx": "60000", "sz": "10", "ts": str(now - 3600_000)},
        {"posSide": "short", "side": "buy", "bkPx": "61000", "sz": "5", "ts": str(now - 7200_000)},
        {"posSide": "long", "side": "sell", "bkPx": "70000", "sz": "99", "ts": str(now - 30 * 3600_000)},
    ]}]}
    _okx_only(client, monkeypatch, {
        "instruments": {"code": "0", "data": [{"instId": "BTC-USDT-SWAP", "ctVal": "0.01"}]},
        "liquidation-orders": liq})
    got = client.get_liquidations("BTCUSDT")
    assert got["source"] == "okx"
    assert got["longs_liquidated"] == 6000.0            # 10 contracts x 0.01 BTC x 60,000
    assert got["shorts_liquidated"] == 3050.0           # older than 24h is left out
    assert got["recent"][0]["side"] == "LONG"


def test_no_okx_swap_falls_back_to_mock(client, monkeypatch):
    _okx_only(client, monkeypatch, {"instruments": {"code": "0", "data": []},
                                    "liquidation-orders": {"code": "0", "data": []}})
    assert client.get_liquidations("ZZZUSDT")["source"] == "mock"


def test_forward_log_counts_okx_as_real():
    import flowlog
    s = flowlog.snapshot({"liquidations": {"longs_liquidated": 5.0, "source": "okx"},
                          "funding_rate": {"current_8h": 0.01, "source": "okx"}})
    assert s["liq_longs_usd"] == 5.0 and s["funding_8h"] == 0.01


# ── Binance first when reachable ────────────────────────────────────────────

def _binance_rows(rate="0.0002"):
    now = int(time.time() * 1000)
    return [{"fundingTime": now - k * 8 * 3600_000, "fundingRate": rate} for k in range(3)]


def test_binance_funding_when_reachable(client, monkeypatch):
    monkeypatch.setattr(client, "_get", lambda url, params=None: _binance_rows()
                        if "fundingRate" in url else (_ for _ in ()).throw(AssertionError(url)))
    f = client.get_binance_funding("BTCUSDT")
    assert f["source"] == "binance" and f["current_8h"] == 0.02


def test_binance_funding_is_none_when_blocked_and_reads_no_okx(client, monkeypatch):
    _okx_only(client, monkeypatch, {})                    # any OKX call would AssertionError
    assert client.get_binance_funding("BTCUSDT") is None
    assert ("BTCUSDT", 10) not in client._funding_cache


def test_cached_okx_funding_is_not_returned_as_binance(client, monkeypatch):
    client._funding_cache[("BTCUSDT", 10)] = ({"source": "okx", "current_8h": 0.01}, time.time())
    monkeypatch.setattr(client, "_get", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no call")))
    assert client.get_binance_funding("BTCUSDT") is None


def test_okx_path_can_skip_binance(client, monkeypatch):
    now = int(time.time() * 1000)
    rows = [{"fundingTime": str(now - k * 8 * 3600_000), "fundingRate": "0.0001"} for k in range(3)]
    def get(url, params=None):
        assert "fapi" not in url                          # Binance already tried by the caller
        return {"code": "0", "data": rows}
    monkeypatch.setattr(client, "_get", get)
    assert client.get_funding_rate("BTCUSDT", try_binance=False)["source"] == "okx"


class _CG:
    def __init__(self, enabled, out):
        self.enabled, self.out, self.calls = enabled, out, 0

    def get_funding_rate(self, bs):
        self.calls += 1
        return self.out


class _Client:
    def __init__(self, binance):
        self.binance, self.fallback = binance, []

    def get_binance_funding(self, bs):
        return self.binance

    def get_funding_rate(self, bs, try_binance=True):
        self.fallback.append(try_binance)
        return {"source": "okx"}


def _app_with(monkeypatch, binance, cg_on, cg_out):
    import app as _app
    cl, cg = _Client(binance), _CG(cg_on, cg_out)
    monkeypatch.setattr(_app, "client", cl)
    monkeypatch.setattr(_app, "cg_client", cg)
    return _app, cl, cg


def test_funding_for_prefers_binance_over_coinglass(monkeypatch):
    _app, cl, cg = _app_with(monkeypatch, {"source": "binance"}, True, {"source": "coinglass"})
    assert _app.funding_for("BTCUSDT")["source"] == "binance" and cg.calls == 0


def test_funding_for_uses_coinglass_when_binance_blocked(monkeypatch):
    _app, cl, cg = _app_with(monkeypatch, None, True, {"source": "coinglass"})
    assert _app.funding_for("BTCUSDT")["source"] == "coinglass" and cl.fallback == []


def test_funding_for_falls_to_okx_without_retrying_binance(monkeypatch):
    _app, cl, cg = _app_with(monkeypatch, None, False, None)
    assert _app.funding_for("BTCUSDT")["source"] == "okx" and cl.fallback == [False] and cg.calls == 0


# ── Open interest: Binance first when reachable ─────────────────────────────

def _binance_oi_routes(hist_n=10):
    now = int(time.time() * 1000)
    hist = [{"timestamp": now - k * 3600_000, "sumOpenInterestValue": str(100 + (hist_n - k))}
            for k in range(hist_n)]
    seen = []

    def get(url, params=None):
        seen.append((url, dict(params or {})))
        if "fapi/v1/openInterest" in url:
            return {"openInterest": "10"}
        if "premiumIndex" in url:
            return {"markPrice": "50"}
        if "openInterestHist" in url:
            return hist
        raise AssertionError(url)
    return get, seen


def test_binance_oi_matches_the_timeframe_bars(client, monkeypatch):
    get, seen = _binance_oi_routes()
    monkeypatch.setattr(client, "_get", get)
    o = client.get_open_interest("BTCUSDT", "4H")
    assert o["source"] == "binance" and o["value"] == 500.0
    assert o["period"] == "1H" and o["window_bars"] == 20
    hp = next(p for u, p in seen if "openInterestHist" in u)
    assert hp["period"] == "1h" and hp["limit"] == 96
    assert o["history"] == sorted(o["history"], key=lambda r: r["timestamp"])


def test_binance_oi_change_over_window(client, monkeypatch):
    get, _ = _binance_oi_routes(hist_n=10)                   # oi 101..110, oldest first
    monkeypatch.setattr(client, "_get", get)
    o = client.get_open_interest("BTCUSDT", "1H")            # window 5 bars
    assert o["change_pct"] == round((110 - 105) / 105 * 100, 2)


def test_binance_oi_none_when_blocked(client, monkeypatch):
    _okx_only(client, monkeypatch, {})
    assert client.get_binance_open_interest("BTCUSDT") is None


def test_oi_falls_back_to_okx_when_binance_blocked(client, monkeypatch):
    _okx_only(client, monkeypatch, {
        "public/open-interest": {"code": "0", "data": [{"oiUsd": "1234"}]},
        "open-interest-volume": {"code": "0", "data": []}})
    assert client.get_open_interest("BTCUSDT")["source"] == "okx"


def test_oi_skip_binance_reads_okx_only(client, monkeypatch):
    def get(url, params=None):
        assert "fapi" not in url and "futures/data" not in url
        return {"code": "0", "data": [{"oiUsd": "99"}]} if "public/open-interest" in url else {"code": "0", "data": []}
    monkeypatch.setattr(client, "_get", get)
    assert client.get_open_interest("BTCUSDT", try_binance=False)["source"] == "okx"


class _CGOI:
    def __init__(self, enabled, out):
        self.enabled, self.out, self.calls = enabled, out, 0

    def get_open_interest(self, bs):
        self.calls += 1
        return self.out


class _ClientOI:
    def __init__(self, binance):
        self.binance, self.fallback = binance, []

    def get_binance_open_interest(self, bs, tf="1D"):
        return self.binance

    def get_open_interest(self, bs, tf="1D", try_binance=True):
        self.fallback.append((tf, try_binance))
        return {"source": "okx"}


def _app_oi(monkeypatch, binance, cg_on, cg_out):
    import app as _app
    cl, cg = _ClientOI(binance), _CGOI(cg_on, cg_out)
    monkeypatch.setattr(_app, "client", cl)
    monkeypatch.setattr(_app, "cg_client", cg)
    return _app, cl, cg


def test_oi_for_prefers_binance_over_coinglass(monkeypatch):
    _app, cl, cg = _app_oi(monkeypatch, {"source": "binance"}, True, {"source": "coinglass"})
    assert _app.open_interest_for("BTCUSDT", "4H")["source"] == "binance" and cg.calls == 0


def test_oi_for_uses_coinglass_when_binance_blocked(monkeypatch):
    _app, cl, cg = _app_oi(monkeypatch, None, True, {"source": "coinglass"})
    assert _app.open_interest_for("BTCUSDT")["source"] == "coinglass" and cl.fallback == []


def test_oi_for_falls_to_okx_without_retrying_binance(monkeypatch):
    _app, cl, cg = _app_oi(monkeypatch, None, False, None)
    assert _app.open_interest_for("BTCUSDT", "4H")["source"] == "okx" and cl.fallback == [("4H", False)]


# ── CVD: Binance futures flow kept over CoinGlass when it answered ──────────

def test_aggregate_cvd_lists_its_sources():
    import cvd_sources as cs
    a = {"label": "binance_fut_usd", "unit": "usd", "series": [{"timestamp": 1, "delta": 5}]}
    b = {"label": "futures", "unit": "usd", "series": [{"timestamp": 1, "delta": 2}]}
    agg = cs._finish_aggregate([a, b], 30, "futures_aggregated", None)
    assert agg["sources"] == ["binance_fut_usd", "futures"] and cs.has_binance(agg)
    okx_only = cs._finish_aggregate([b], 30, "futures_aggregated", None)
    assert not cs.has_binance(okx_only) and not cs.has_binance(None)
    base_only = cs._finish_aggregate([{"label": "spot", "unit": "base",
                                       "series": [{"timestamp": 1, "delta": 1}]}], 30, "x", None)
    assert base_only["sources"] == ["spot"]
