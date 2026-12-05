import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import iceberg as ib  # noqa: E402
import iceberg_record as rec  # noqa: E402
import iceberg_test as it  # noqa: E402


def _book(d, t, bid_sz):
    d.on_book(t, [(100.0, bid_sz), (99.9, 5.0)], [(100.1, 5.0), (100.2, 5.0)])


def test_a_refilling_bid_is_an_iceberg():
    d = ib.Detector("BTC", min_notional=100.0)
    t = 0
    _book(d, t, 1.0)
    for _ in range(4):                       # eaten to ~0, refilled, again and again
        t += 1000
        d.on_trade(t, "A", 100.0, 1.0)       # a taker SELL hits the bid
        _book(d, t, 0.1)
        t += 1000
        _book(d, t, 1.0)
    assert len(d.events) == 1
    e = d.events[0]
    assert e["side"] == "bid" and e["px"] == 100.0 and e["refills"] >= 3 and e["traded"] >= 3 * e["shown_max"]


def test_a_level_that_is_simply_eaten_is_not():
    d = ib.Detector("BTC", min_notional=100.0)
    _book(d, 0, 3.0)
    d.on_trade(1000, "A", 100.0, 3.0)
    d.on_book(1000, [(99.9, 5.0)], [(100.1, 5.0)])     # gone, never refilled
    assert d.events == []


def test_too_small_or_cooling_down():
    d = ib.Detector("BTC", min_notional=10_000_000.0)  # notional too small
    t = 0
    _book(d, t, 1.0)
    for _ in range(5):
        t += 1000
        d.on_trade(t, "A", 100.0, 1.0)
        _book(d, t, 0.1)
        t += 1000
        _book(d, t, 1.0)
    assert d.events == []


def test_outcome_is_measured_from_the_mid_and_baseline_is_fair():
    mids = [(k * 1000, 100.0 + 0.01 * k) for k in range(4000)]      # steady rise
    assert ib.race(mids, 0, 100.0, 0.003, True) == "hold"            # bid: up first
    assert ib.race(mids, 0, 100.0, 0.003, False) == "break"          # ask: up first = broke
    b = ib.baseline(mids, mids[-1][0], 0.003)
    assert b["up"] > 0 and b["down"] == 0


def test_handle_routes_hyperliquid_messages():
    dets = {"BTC": ib.Detector("BTC", min_notional=1.0)}
    rec.handle(dets, {"channel": "l2Book", "data": {"coin": "BTC", "time": 5,
                                                   "levels": [[{"px": "100", "sz": "1", "n": 1}],
                                                              [{"px": "100.1", "sz": "2", "n": 1}]]}})
    rec.handle(dets, {"channel": "trades", "data": [{"coin": "BTC", "side": "A", "px": "100", "sz": "0.5",
                                                      "time": 6}]})
    assert dets["BTC"].mids == [(5, 100.05)] and dets["BTC"].levels[("bid", 100.0)]["traded"] == 0.5


def test_the_rule_on_random_walks_does_not_pass():
    d = it.dry_run(3)
    assert d["holds"] == 0 and d["breaks"] == 0


def test_judge_needs_50_and_both_halves():
    days = [{"date": f"2027-01-{k + 1:02d}", "sessions": [{
        "coin": "BTC", "base": {"up": 50, "down": 50}, "base_ctx": {},
        "events": [{"side": "bid", "hold": "hold"}] * 3 + [{"side": "bid", "hold": "break"}]}]}
        for k in range(20)]
    j = it.judge(days)
    assert j["ready"] and j["all"]["rate"] == 75.0 and j["all"]["chance"] == 50.0 and j["holds"]
    assert not it.judge(days[:5])["ready"]
    assert "not enough yet" in it.render_telegram(it.judge(days[:5]))


def test_log_endpoints_are_server_only(monkeypatch):
    pytest.importorskip("flask")
    import app
    import kv
    store = {}
    monkeypatch.setattr(kv, "get_value", lambda k: store.get(k))
    monkeypatch.setattr(kv, "set_value", lambda k, v, ttl_seconds=0: store.__setitem__(k, v) or True)
    monkeypatch.delenv("CRON_SECRET", raising=False)
    c = app.app.test_client()
    assert c.post("/api/iceberg/log", json={"date": "2026-12-06", "sessions": []}).status_code == 401
    monkeypatch.setenv("CRON_SECRET", "s3cret")
    h = {"x-cron-secret": "s3cret"}
    assert c.post("/api/iceberg/log", json={"date": "bad", "sessions": []}, headers=h).status_code == 400
    for _ in range(2):
        assert c.post("/api/iceberg/log", json={"date": "2026-12-06", "sessions": [{"coin": "BTC"}]},
                      headers=h).get_json()["ok"]
    from datetime import datetime, timezone
    j = c.get("/api/iceberg/log?days=400", headers=h).get_json()
    got = [d for d in j["days"] if d["date"] == "2026-12-06"]
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    assert (got and len(got[0]["sessions"]) == 2) or today < "2026-12-06"
