import exposure_4h_check as x


def test_assess_states():
    assert x.assess(None, {"env": "mainnet"})["state"] == "UNKNOWN"
    off = x.assess({"ready": False, "armed": True, "auto_enabled": False,
                    "reasons": ["HL_AUTO_EXECUTE is off"]}, {"env": "mainnet"})
    assert off["state"] == "OFF" and off["reasons"]
    assert x.assess({"ready": True}, {"env": "testnet"})["state"] == "LIVE_TESTNET"
    assert x.assess({"ready": True}, {"env": "mainnet"})["state"] == "LIVE_MAINNET"


def test_render_has_no_secrets_and_names_state():
    a = x.assess({"ready": False, "auto_enabled": False, "min_strength": 69,
                  "confirmed_pending": [{"symbol": "BTC"}]}, {"env": "testnet", "notional_usd": 20, "leverage": 3})
    t = x.render_telegram(a, (200, 200))
    assert "OFF" in t and "testnet" in t and "latest slot: 1" in t
    assert "UNKNOWN" not in t
    u = x.render_telegram(x.assess(None, None), (401, 0))
    assert "HTTP 401" in u


def test_main_needs_env(monkeypatch):
    monkeypatch.delenv("APP_URL", raising=False)
    assert x.main([]) == 2
