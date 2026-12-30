import trade_trace as t


def test_pick_finds_coin_rows_at_any_depth_and_keyed_values():
    body = {"trades": [{"coin": "GRAM", "filled_ms": 1798617840000}, {"coin": "ETH"}],
            "live": {"closed": [{"coin": "gram", "pnl": -0.05}]},
            "reconcile": {"by_coin": {"GRAM": {"fills": 2}}, "symbol": "x"},
            "picks": [{"symbol": "GRAMUSDT", "side": "SHORT"}]}
    got = t.pick(body, "GRAM")
    assert {"coin": "GRAM", "filled_ms": 1798617840000} in got
    assert {"coin": "gram", "pnl": -0.05} in got
    assert {"_key": "GRAM", "value": {"fills": 2}} in got
    assert {"symbol": "GRAMUSDT", "side": "SHORT"} in got
    assert all(r.get("coin") != "ETH" for r in got if isinstance(r, dict))


def test_render_makes_times_readable():
    text = t.render("GRAM", "mainnet", {"book records": (200, [{"coin": "GRAM", "filled_ms": 1798617840000}])})
    assert "2026-12-30 08:04:00 UTC" in text and "HTTP 200" in text and "1 item" in text


def test_main_needs_env(monkeypatch):
    monkeypatch.delenv("APP_URL", raising=False)
    assert t.main(["--coin", "GRAM"]) == 2
