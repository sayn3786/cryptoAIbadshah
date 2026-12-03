import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import subnet_inflow_test as sit  # noqa: E402


def _hist(edge: bool, periods: int = 8):
    """24 subnets; with edge, the high-inflow ones rise the next month."""
    out = {}
    days = 30 * (periods + 2)
    for n in range(1, 25):
        h, px, ti = {}, 1.0, 5_000.0
        for d in range(days):
            phase = (d // 30) % 2
            flow = 0.01 if (n <= 10) == bool(phase) else -0.005      # alternate who gets the inflow
            ti *= 1 + flow
            h[d] = {"price": px, "tao_in": ti}
            # next month's price follows LAST month's inflow when edge
            prev_flow_high = (n <= 10) == bool(((d - 30) // 30) % 2) if d >= 30 else False
            px *= 1 + ((0.004 if prev_flow_high else -0.002) if edge else (0.002 if n % 2 else -0.002))
        out[n] = h
    return out


def test_screen_picks_the_inflow_and_judges():
    ps = sit.periods(_hist(edge=True))
    assert ps and all(len(p["picks"]) == 10 for p in ps)
    j = sit.judge(ps)
    assert j["excess"] > 0 and j["older"] > 0 and j["recent"] > 0


def test_no_edge_does_not_pass():
    j = sit.judge(sit.periods(_hist(edge=False)))
    assert not j["works"]


def test_small_pools_and_missing_days_are_left_out():
    h = _hist(edge=True)
    for d in h[1]:
        h[1][d]["tao_in"] = 10.0
    del h[2][60]
    ps = sit.periods(h)
    p60 = next(p for p in ps if p["day"] == 60)
    assert 1 not in p60["picks"] and 2 not in p60["picks"]


def test_fetch_parses_rao_and_pages():
    calls = []

    def get(path, params):
        calls.append((path, dict(params)))
        if path == "/v1/subnets/pools":
            return {"data": [{"netuid": 0}, {"netuid": 3}, {"netuid": 5}]}
        if params["page"] == 1:
            return {"data": [{"netuid": 3, "timestamp": "2026-01-01T00:00:00Z", "price": "0.02",
                              "tao_in_pool": "5000000000000"}], "pagination": {"next_page": 2}}
        return {"data": [{"netuid": 5, "timestamp": "2026-01-02T00:00:00Z", "price": "0.5",
                          "tao_in_pool": "1200"}], "pagination": {"next_page": None}}
    h = sit.fetch(get, 10, log=lambda m: None)
    assert calls[1][1]["netuid"] == "3,5"                     # root (0) has no alpha pool
    (d3, v3), = h[3].items()
    assert v3 == {"price": 0.02, "tao_in": 5000.0}
    assert list(h[5].values())[0]["tao_in"] == 1200.0


def test_render_and_dry_run_shape():
    ps = sit.periods(_hist(edge=True))
    txt = sit.render_telegram(sit.judge(ps), ps, 24)
    assert "TOP 10" in txt and "Verdict" in txt
    assert sit.render_telegram(sit.judge([]), [], 0).endswith("not enough history")
    d = sit.dry_run(3)
    assert d["runs"] == 3


def test_main_needs_a_way_in(monkeypatch):
    for k in ("TAOSTATS_API_KEY", "APP_URL", "CRON_SECRET"):
        monkeypatch.delenv(k, raising=False)
    assert sit.main([]) == 2


def test_relay_is_locked_and_limited(monkeypatch):
    import pytest
    pytest.importorskip("flask")
    import app
    c = app.app.test_client()
    monkeypatch.delenv("CRON_SECRET", raising=False)
    assert c.get("/api/tao/relay?ep=/v1/subnets/pools").status_code == 401     # no secret set = closed
    monkeypatch.setenv("CRON_SECRET", "s3cret")
    assert c.get("/api/tao/relay?ep=/v1/subnets/pools").status_code == 401
    h = {"x-cron-secret": "s3cret"}
    assert c.get("/api/tao/relay?ep=/v1/accounts", headers=h).status_code == 400

    import bittensor_eco as be

    class R:
        status_code = 200

        def json(self):
            return {"data": [1]}
    seen = {}
    monkeypatch.setattr(be, "TAOSTATS_KEY", "k")
    monkeypatch.setattr(be._s, "get", lambda url, params, timeout: seen.update(url=url, params=params) or R())
    r = c.get("/api/tao/relay?ep=/v1/subnets/pools/history&netuid=3,5&page=2&evil=1", headers=h)
    assert r.status_code == 200 and r.get_json() == {"data": [1]}
    assert seen["url"].endswith("/v1/subnets/pools/history") and seen["params"] == {"netuid": "3,5", "page": "2"}


def test_relay_ignores_a_vercel_path_param(monkeypatch):
    import pytest
    pytest.importorskip("flask")
    import app
    import bittensor_eco as be

    class R:
        status_code = 200

        def json(self):
            return {"data": []}
    monkeypatch.setenv("CRON_SECRET", "s3cret")
    monkeypatch.setattr(be, "TAOSTATS_KEY", "k")
    monkeypatch.setattr(be._s, "get", lambda url, params, timeout: R())
    r = app.app.test_client().get("/api/tao/relay?ep=/v1/subnets/pools&path=tao/relay",
                                  headers={"x-cron-secret": "s3cret"})
    assert r.status_code == 200


def test_make_get_names_the_refusal():
    import pytest

    class R:
        status_code = 400

        def json(self):
            return {"error": "path not allowed"}

    class S:
        headers = {}

        def get(self, *a, **k):
            return R()
    import requests
    orig = requests.Session
    requests.Session = S
    try:
        g = sit.make_get(app_url="https://x", secret="s", sleep=lambda s: None)
        with pytest.raises(RuntimeError, match="HTTP 400 path not allowed"):
            g("/v1/subnets/pools", {})
    finally:
        requests.Session = orig
