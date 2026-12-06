import os
import sys
from datetime import datetime, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import gex  # noqa: E402
import gex_test as gt  # noqa: E402

NOW = int(datetime(2026, 12, 5, 12, tzinfo=timezone.utc).timestamp() * 1000)


def test_parse_and_gamma():
    p = gex.parse_instrument("BTC-27DEC26-100000-C")
    assert p == {"expiry_ms": int(datetime(2026, 12, 27, 8, tzinfo=timezone.utc).timestamp() * 1000),
                 "strike": 100000.0, "call": True}
    assert gex.parse_instrument("BTC-PERPETUAL") is None
    atm, otm = gex.bs_gamma(100.0, 100.0, 0.1, 0.6), gex.bs_gamma(100.0, 150.0, 0.1, 0.6)
    assert atm > otm > 0 and gex.bs_gamma(100.0, 100.0, 0, 0.6) == 0.0


def _row(name, oi, iv=55.0, spot=90000.0):
    return {"instrument_name": name, "open_interest": oi, "mark_iv": iv, "underlying_price": spot}


def test_walls_flip_and_regime():
    summ = [_row("BTC-27DEC26-100000-C", 3000), _row("BTC-27DEC26-95000-C", 800),
            _row("BTC-27DEC26-80000-P", 2500), _row("BTC-27DEC26-85000-P", 900),
            _row("BTC-12DEC26-90000-C", 400), _row("BTC-1DEC26-90000-C", 999)]      # the last already expired
    g = gex.analyse(summ, now_ms=NOW)
    assert g["ok"] and g["spot"] == 90000.0 and g["options"] == 5
    assert g["call_wall"] == 100000.0 and g["put_wall"] == 80000.0
    assert g["regime"] in ("positive", "negative") and g["next_expiry_ms"] < NOW + 8 * 86_400_000
    assert all(k["put_usd"] >= 0 and k["call_usd"] >= 0 for k in g["strikes"]) and g["put_wall_gex_usd"] > 0
    assert g["gamma_flip"] is None or 72000 <= g["gamma_flip"] <= 108000
    # heavy puts right at spot -> negative gamma
    assert gex.analyse([_row("BTC-27DEC26-90000-P", 5000), _row("BTC-27DEC26-120000-C", 100)],
                       now_ms=NOW)["regime"] == "negative"
    assert not gex.analyse([], now_ms=NOW)["ok"]


def test_the_tests_do_not_pass_on_random_walks():
    assert gt.dry_run(2) == {"runs": 2, "regime": 0, "walls": 0}


def test_regime_rule_needs_ratio_z_and_both_halves():
    rows = [{"date": f"d{i:03d}", "coin": "BTC", "neg": i % 2 == 0, "norm": 1.6 if i % 2 == 0 else 1.0}
            for i in range(60)]
    s = gt.regime_stats(rows)
    assert s["ratio"] == 1.6 and s["neg_n"] == 30


def test_endpoints(monkeypatch):
    pytest.importorskip("flask")
    import app
    import kv
    store = {}
    monkeypatch.setattr(kv, "get_value", lambda k: store.get(k))
    monkeypatch.setattr(kv, "set_value", lambda k, v, ttl_seconds=0: store.__setitem__(k, v) or True)
    monkeypatch.setenv("CRON_SECRET", "s3cret")
    c = app.app.test_client()
    snap = {"BTC": {"ok": True, "spot": 90000, "regime": "positive", "at_ms": NOW, "strikes": [{"strike": 1}]},
            "ETH": {"ok": False}}
    assert c.post("/api/gex/log", json={"snapshot": snap}).status_code == 401
    assert c.post("/api/gex/log", json={"snapshot": snap}, headers={"x-cron-secret": "s3cret"}).get_json()["ok"]
    j = c.get("/api/gex?coin=BTC").get_json()
    assert j["coin"] == "BTC" and j["spot"] == 90000 and j["strikes"]
    assert c.get("/api/gex?coin=ETH").status_code == 404 and c.get("/api/gex?coin=SOL").status_code == 404
    log = c.get("/api/gex/log", headers={"x-cron-secret": "s3cret"}).get_json()["days"]
    assert log and "strikes" not in log[-1]["snapshots"][0]["BTC"]
    assert c.get("/api/gex/log").status_code == 401


def test_card_is_wired():
    root = os.path.join(os.path.dirname(__file__), "..", "dashboard")
    js = open(os.path.join(root, "js", "dashboard.js")).read()
    assert "async function renderGex" in js and "renderGex(a.symbol);" in js and "'Call wall'" in js
    assert 'id="gexSection"' in open(os.path.join(root, "index.html")).read()
