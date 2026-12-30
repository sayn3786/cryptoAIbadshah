import reconcile_report as rr


def test_render_shows_problems_and_live_positions_only():
    d = {"network": "mainnet", "verified": True, "severity": "HIGH", "unavailable": [],
         "counts": {"HIGH": 1, "OK": 2},
         "account": {"balance_usd": 100, "in_use_usd": 20, "positions": 2, "upnl_usd": -1.2},
         "rows": [
             {"coin": "GRAM", "direction": "SHORT", "severity": "HIGH", "actual_size": 14, "recorded_size": 0,
              "expected_size": None, "unexplained_diff": 14, "records": [{"state": "closed"}],
              "issues": ["position on the exchange that the 1D book does not know"],
              "stops": {"n": 1, "valid_n": 1, "cover": 1.0}},
             {"coin": "ETH", "direction": "SHORT", "severity": "OK", "actual_size": 0.1, "recorded_size": 0.1,
              "records": [{"state": "open"}], "issues": []},
             {"coin": "KAS", "severity": "OK", "actual_size": 0.0, "records": [{"state": "closed"}], "issues": []}],
         "orphan_orders": [{"coin": "XLM", "oids": [1, 2]}]}
    text = rr.render(d)
    assert "GRAM SHORT · HIGH" in text and "unexplained 14" in text and "does not know" in text
    assert "ETH SHORT · OK" in text and "KAS" not in text
    assert "stops 1/1 valid · cover 100%" in text and "orphan reduce-only orders on XLM: 2" in text


def test_main_needs_env(monkeypatch):
    monkeypatch.delenv("APP_URL", raising=False)
    assert rr.main([]) == 2
