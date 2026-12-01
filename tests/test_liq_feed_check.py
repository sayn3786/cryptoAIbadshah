import liq_feed_check as lc


def test_flowlog_real_counts_and_render():
    days = [{"coins": {"BTC": {"liq_longs_usd": 1.0, "sources": {"liq": "okx"}},
                       "ZEN": {"liq_longs_usd": None, "sources": {"liq": "mock"}}}},
            {"coins": {"BTC": {"liq_longs_usd": None, "sources": {"liq": "mock"}}}}]
    fl = lc.flowlog_real(days)
    assert fl["BTC"] == {"days": 2, "real": 1, "sources": {"okx": 1, "mock": 1}}
    ok = {"http": 200, "code": "0", "ok": True, "msg": None}
    bad = {"http": 429, "code": "50011", "ok": False, "msg": "Too Many Requests"}
    res = {"days": 2, "swaps_listed": 300, "rows": {
        "BTC": {"swap": True, "one": ok, "burst": bad, "log": fl["BTC"]},
        "ZEN": {"swap": False, "one": bad, "burst": bad, "log": fl["ZEN"]}}}
    text = lc.render_telegram(res)
    assert "No OKX USDT swap" in text and "ZEN" in text and "BTC: http 429 code 50011" in text
