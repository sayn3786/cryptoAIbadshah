import time
"""The 1D MAINNET book (Dec 5 2026): off unless both switches, its own
account / settings / KV keys, the daily loss stop, the pause, the stats and
the dashboard endpoints."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import hl_1d as h  # noqa: E402

H = 3_600_000
MAIN_VARS = ("HL_1D_MAINNET_EXECUTE", "HYPERLIQUID_1D_MAINNET_ACCOUNT_ADDRESS", "HYPERLIQUID_1D_MAINNET_AGENT_KEY",
             "HL_ALLOW_MAINNET", "HL_1D_MAINNET_RISK_USD", "HL_1D_MAINNET_LEVERAGE", "HL_1D_MAINNET_MAX_EXPOSURE_USD",
             "HL_1D_MAINNET_DAILY_LOSS_USD", "HL_KILL_SWITCH", "HYPERLIQUID_ENV")


@pytest.fixture
def env(monkeypatch):
    for k in MAIN_VARS:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "1")
    monkeypatch.setenv("HL_1D_EXECUTE", "1")
    monkeypatch.setenv("HYPERLIQUID_1D_ACCOUNT_ADDRESS", "0xtest")
    monkeypatch.setenv("HYPERLIQUID_1D_AGENT_KEY", "testkey")
    monkeypatch.setenv("HYPERLIQUID_ACCOUNT_ADDRESS", "0xscalp")
    return monkeypatch


def _main_on(m):
    m.setenv("HL_ALLOW_MAINNET", "1")
    m.setenv("HL_1D_MAINNET_EXECUTE", "1")
    m.setenv("HYPERLIQUID_1D_MAINNET_ACCOUNT_ADDRESS", "0xmain")
    m.setenv("HYPERLIQUID_1D_MAINNET_AGENT_KEY", "mainkey")


def test_mainnet_is_off_by_default_and_needs_both_switches(env):
    assert h.gate()["ok"]                                    # the testnet book is unchanged
    g = h.gate("mainnet")
    assert not g["ok"] and g["env"] == "mainnet"
    assert "HL_1D_MAINNET_EXECUTE is off" in g["reasons"] and "HL_ALLOW_MAINNET is off" in g["reasons"]
    _main_on(env)
    assert h.gate("mainnet")["ok"]
    env.delenv("HL_ALLOW_MAINNET")                           # the app-wide lock alone keeps it off
    assert "HL_ALLOW_MAINNET is off" in h.gate("mainnet")["reasons"]
    env.setenv("HL_ALLOW_MAINNET", "1")
    env.setenv("HL_1D_MAINNET_EXECUTE", "0")                 # and so does its own switch
    assert not h.gate("mainnet")["ok"]
    env.setenv("HL_1D_MAINNET_EXECUTE", "test")
    assert h.gate("mainnet")["mode"] == "test" and h.gate("mainnet")["ok"]


def test_mainnet_has_its_own_account_and_settings(env):
    _main_on(env)
    assert h.address("mainnet") == "0xmain" and h.key("mainnet") == "mainkey"
    assert h.address() == "0xtest" and h.tag() == "1d" and h.tag("mainnet") == "1d-main"
    c = h.cfg("mainnet")
    assert c == {"risk_usd": 30.0, "leverage": 5, "max_exposure_usd": 5000.0, "daily_loss_usd": 90.0}
    env.setenv("HL_1D_MAINNET_RISK_USD", "10")
    env.setenv("HL_1D_MAINNET_DAILY_LOSS_USD", "25")
    assert h.cfg("mainnet")["risk_usd"] == 10.0 and h.cfg("mainnet")["daily_loss_usd"] == 25.0
    assert "daily_loss_usd" not in h.cfg() and h.cfg()["risk_usd"] == 30.0
    # the same address as the scalp is fine on mainnet: testnet and mainnet are separate ledgers
    env.setenv("HYPERLIQUID_1D_MAINNET_ACCOUNT_ADDRESS", "0xSCALP")
    assert h.gate("mainnet")["ok"]
    env.setenv("HYPERLIQUID_ENV", "mainnet")                # ...unless the main book itself runs on mainnet
    assert "the 1D account must not be the scalp's account" in h.gate("mainnet")["reasons"]
    env.delenv("HYPERLIQUID_ENV")


def test_anything_but_mainnet_is_testnet():
    assert h._net("MAINNET") == "mainnet" and h._net(None) == "testnet" and h._net("main") == "testnet"


def test_daily_loss_stop_and_pause():
    now = 100 * 24 * H
    book = {"a": {"pnl_usd": -50.0, "closed_ms": now - 2 * H, "filled_ms": 1},
            "b": {"pnl_usd": -45.0, "closed_ms": now - 5 * H, "filled_ms": 1},
            "c": {"pnl_usd": -500.0, "closed_ms": now - 30 * H, "filled_ms": 1}}    # older than 24h
    assert h.loss_24h(book, now) == 95.0
    conf = {"risk_usd": 30.0, "daily_loss_usd": 90.0}
    assert h.new_trades_block(book, now, conf=conf) == "DAILY_LOSS_STOP"
    book["d"] = {"pnl_usd": 20.0, "closed_ms": now - H, "filled_ms": 1}                # a win nets it under
    assert h.new_trades_block(book, now, conf=conf) is None
    assert h.new_trades_block(book, now, conf=conf, paused=True) == "PAUSED"
    assert h.new_trades_block(book, now, conf={"risk_usd": 30.0}) is None             # testnet: no loss stop


def test_stats_curve_drawdown_and_coins():
    book = {"1": {"coin": "ICP", "filled_ms": 1, "closed_ms": 10, "pnl_usd": 14.0},
            "2": {"coin": "HBAR", "filled_ms": 2, "closed_ms": 20, "pnl_usd": -30.0},
            "3": {"coin": "ICP", "filled_ms": 3, "closed_ms": 30, "pnl_usd": 22.0},
            "4": {"coin": "SOL", "state": "cancelled"}}
    s = h.stats(book)
    assert s["closed"] == 3 and s["profit_factor"] == 1.2
    assert s["avg_win_usd"] == 18.0 and s["avg_loss_usd"] == -30.0 and s["best_usd"] == 22.0
    assert [c["pnl"] for c in s["curve"]] == [14.0, -16.0, 6.0] and s["max_drawdown_usd"] == 30.0
    icp = next(c for c in s["by_coin"] if c["coin"] == "ICP")
    assert icp == {"coin": "ICP", "trades": 2, "wins": 2, "pnl_usd": 36.0}
    assert h.stats({})["profit_factor"] is None


def test_notes_say_real_money_on_mainnet():
    r = {"symbol": "SOL", "direction": "LONG", "state": "cancelled", "reason": "not filled in 24h"}
    assert h.note("closed", r).startswith("📘 1D on HL testnet")
    assert "MAINNET (real money)" in h.note("closed", r, "mainnet")


# ── the app ──────────────────────────────────────────────────────────────────

@pytest.fixture
def client(env):
    pytest.importorskip("flask")
    import app
    import kv
    store = {}
    env.setattr(kv, "get_value", lambda k: store.get(k))
    env.setattr(kv, "set_value", lambda k, v, ttl_seconds=0: store.__setitem__(k, v) or True)
    env.setenv("CRON_SECRET", "s3cret")
    env.setattr(app, "_scalp_private", lambda *a, **k: None)
    return app, app.app.test_client(), store


HDR = {"x-cron-secret": "s3cret"}


def test_endpoints_are_admin_only(client):
    app, c, _ = client
    assert c.get("/api/hl/1d?net=mainnet").status_code == 401
    assert c.get("/api/hl/1d/live?net=mainnet").status_code == 401
    assert c.post("/api/hl/1d/pause", json={"net": "mainnet", "paused": True}).status_code == 401
    assert c.post("/api/hl/1d/close", json={"net": "mainnet", "coin": "SOL"}).status_code == 401


def test_mainnet_book_is_separate_and_reports_its_state(client):
    app, c, store = client
    store[app._hl_1d_key()] = json.dumps({"t1": {"coin": "ICP", "state": "closed", "filled_ms": 1, "pnl_usd": 5.0}})
    assert app._hl_1d_key("mainnet") != app._hl_1d_key()
    j = c.get("/api/hl/1d?net=mainnet", headers=HDR).get_json()
    assert j["network"] == "mainnet" and j["trades"] == [] and not j["gate"]["ok"]
    assert j["config"]["daily_loss_usd"] == 90.0 and j["paused"] is True and j["blocked"] == "PAUSED"  # starts OFF
    t = c.get("/api/hl/1d", headers=HDR).get_json()
    assert t["network"] == "testnet" and t["record"]["closed"] == 1 and t["stats"]["closed"] == 1
    assert c.get("/api/hl/1d/live?net=mainnet", headers=HDR).get_json() == {"configured": False, "network": "mainnet"}


def test_mainnet_trading_starts_off_and_the_button_turns_it_on(client):
    app, c, store = client
    assert app._hl_1d_paused("mainnet") and not app._hl_1d_paused()          # mainnet OFF, testnet on
    assert c.post("/api/hl/1d/pause", json={"net": "mainnet", "paused": False}, headers=HDR).get_json()["paused"] is False
    assert not app._hl_1d_paused("mainnet")
    assert c.get("/api/hl/1d?net=mainnet", headers=HDR).get_json()["blocked"] is None
    c.post("/api/hl/1d/pause", json={"net": "mainnet", "paused": True}, headers=HDR)
    assert app._hl_1d_paused("mainnet") and not app._hl_1d_paused()          # only that book


def test_mainnet_stays_off_when_the_kv_cannot_be_read(client, env):
    app, c, _ = client
    import kv

    def boom(k):
        raise RuntimeError("kv down")
    env.setattr(kv, "get_value", boom)
    assert app._hl_1d_paused("mainnet") is True and app._hl_1d_paused() is False


def test_close_needs_the_mainnet_lock_and_a_real_coin(client, env):
    app, c, _ = client
    assert c.post("/api/hl/1d/close", json={"net": "mainnet", "coin": "SOL"}, headers=HDR).status_code == 403
    assert c.post("/api/hl/1d/close", json={"net": "mainnet", "coin": "<x>"}, headers=HDR).status_code == 400
    env.setenv("HL_ALLOW_MAINNET", "1")                   # lock open, but no mainnet account set
    assert c.post("/api/hl/1d/close", json={"net": "mainnet", "coin": "SOL"}, headers=HDR).status_code == 409


def test_mainnet_pass_does_nothing_while_off(client):
    app, c, _ = client
    out = app._hl_1d_pass(net="mainnet")
    assert out["ran"] is False and "HL_ALLOW_MAINNET is off" in out["reasons"]


def test_mainnet_pass_uses_its_own_account_network_and_blocks(client, env):
    app, c, store = client
    _main_on(env)
    import hl_1d
    import hl_manage
    seen = {}

    def fake_step(book, picks, *, io, now_ms, conf, max_new):
        seen.update(max_new=max_new, conf=conf)
        return {"placed": [], "filled": [], "closed": [], "skipped": {}, "errors": []}

    def fake_io(*, status_fn, net=None):
        import hl_account
        seen.update(io_net=net, addr=hl_account.account_address(), key=hl_account.override_key())
        return object()
    env.setattr(hl_1d, "step", fake_step)
    env.setattr(hl_1d, "real_io", fake_io)
    env.setattr(hl_manage, "run", lambda env=None, evidence=True: seen.update(mng_env=env) or {})
    env.setattr(app, "_close_load", lambda *a, **k: {"recs": []})
    out = app._hl_1d_pass(net="mainnet")                    # never turned ON -> opens nothing
    assert out["ran"] and out["net"] == "mainnet" and out["blocked"] == "PAUSED"
    assert seen["max_new"] == 0 and seen["io_net"] == "mainnet" and seen["mng_env"] == "mainnet"
    assert seen["addr"] == "0xmain" and seen["key"] == "mainkey" and seen["conf"]["daily_loss_usd"] == 90.0
    assert json.loads(store[app._hl_1d_key("mainnet") + ":last"])["blocked"] == "PAUSED"


def test_dashboard_page_exists_and_is_linked():
    root = os.path.join(os.path.dirname(__file__), "..", "dashboard")
    html = open(os.path.join(root, "mainnet.html")).read()
    js = open(os.path.join(root, "js", "mainnet.js")).read()
    assert 'src="/dashboard/js/mainnet.js' in html and 'id="loginForm"' in html
    assert "/api/hl/1d/live?net=" in js and "/api/hl/1d/pause" in js and "/api/hl/1d/close" in js
    assert ".innerHTML" not in js                                         # API values go in as text only
    assert "/dashboard/mainnet.html" in open(os.path.join(root, "index.html")).read()


def test_nothing_signs_for_mainnet_without_the_lock(monkeypatch):
    import hl_exchange as he
    monkeypatch.delenv("HL_ALLOW_MAINNET", raising=False)
    monkeypatch.setenv("HYPERLIQUID_AGENT_KEY", "0x" + "1" * 64)
    with pytest.raises(RuntimeError, match="MAINNET_NOT_ALLOWED"):
        he._exchange("mainnet")
    with pytest.raises(RuntimeError, match="MAINNET_NOT_ALLOWED"):
        he.send_market_close("SOL", "0x" + "0" * 32, "mainnet")


def test_live_includes_spot_usdc(client, env):
    app, c, _ = client
    import hl_account
    env.setenv("HYPERLIQUID_1D_MAINNET_ACCOUNT_ADDRESS", "0xmain")
    env.setattr(hl_account, "positions_detail", lambda env=None, days=None: {"configured": True, "account_value_usd": 0.0})
    env.setattr(hl_account, "spot_usdc_detail", lambda env=None: {"total": 250.5, "hold": 0.0})
    j = c.get("/api/hl/1d/live?net=mainnet", headers=HDR).get_json()
    assert j["spot_usdc"] == 250.5 and j["network"] == "mainnet" and j["balance"]["total_usd"] == 250.5


def test_balance_is_never_counted_twice():
    import hl_account as ha
    # unified (the owner's account, Dec 5): one USDC balance 287.78, $26.97 tied up by the KAS order
    v = ha.balance_view(26.97, 0.27, 287.78, 26.97)
    assert v == {"unified": True, "total_usd": 287.78, "in_use_usd": 26.97, "free_usd": 260.81}
    # separate balances: perps and spot are different money
    v = ha.balance_view(100.0, 60.0, 50.0, 0.0)
    assert v == {"unified": False, "total_usd": 150.0, "in_use_usd": 40.0, "free_usd": 110.0}
    # nothing in perps: the spot balance is all of it
    assert ha.balance_view(0.0, 0.0, 11.74, 0.0)["total_usd"] == 11.74
    assert ha._spot_usdc_detail({"balances": [{"coin": "USDC", "total": "287.78", "hold": "26.97"}]}) == \
        {"total": 287.78, "hold": 26.97}


def _preflight_env(env, app, agents):
    import hl_account
    import hl_meta
    from eth_account import Account
    acct = Account.create()
    _main_on(env)
    env.setenv("HL_1D_MAINNET_EXECUTE", "test")
    env.setenv("HYPERLIQUID_1D_MAINNET_AGENT_KEY", acct.key.hex())
    env.setenv("HYPERLIQUID_1D_MAINNET_ACCOUNT_ADDRESS", "0x" + "ab" * 20)
    env.setattr(hl_account, "_post_info",
                lambda body, env=None, session=None: [{"address": acct.address if agents else "0x" + "cd" * 20,
                                                       "name": "bot", "validUntil": None}]
                if body.get("type") == "extraAgents" else [])
    env.setattr(hl_account, "account_state", lambda address=None, env=None, session=None:
                {"account_value_usd": 0.0, "open_positions": []})
    env.setattr(hl_account, "spot_usdc", lambda address=None, env=None, session=None: 11.74)
    env.setattr(hl_account, "spot_usdc_detail", lambda address=None, env=None, session=None:
                {"total": 11.74, "hold": 0.0})
    env.setattr(hl_account, "all_mids", lambda env=None, session=None: {"SOL": "101", "ETH": "2010"})
    env.setattr(hl_meta, "asset_table", lambda env=None: {"SOL": {"sz_decimals": 2, "max_leverage": 20},
                                                          "ETH": {"sz_decimals": 4, "max_leverage": 25}})
    env.setattr(app, "_hl_1d_status_fn", lambda: (lambda sid: None))
    picks = [{"signal_id": "s1", "symbol": "SOL", "direction": "LONG", "entry": 100, "sl": 92,
              "tp_targets": [105, 110, 115], "strength": 70},
             {"signal_id": "s2", "symbol": "ETH", "direction": "LONG", "entry": 2000, "sl": 1900,
              "tp_targets": [2100, 2200, 2300], "strength": 90}]
    env.setattr(app, "_close_load", lambda *a, **k: {"recs": picks})


def test_preflight_dry_run_sends_nothing_and_flags_margin(client, env):
    app, c, store = client
    import hl_exchange
    _preflight_env(env, app, agents=True)
    import hl_account
    import kv
    env.setattr(hl_account, "order_status", lambda *a, **kw: {"known": False})
    env.setattr(kv, "claim_durable", lambda *a, **kw: pytest.fail("dry run claimed a live entry"))
    env.setattr(hl_exchange, "_exchange", lambda *a, **k: (_ for _ in ()).throw(AssertionError("signed!")))
    j = c.get("/api/hl/1d/check?net=mainnet", headers=HDR).get_json()
    by = {x["name"]: x for x in j["checks"]}
    assert by["Switches and settings"]["ok"] and by["Agent key is approved for this account"]["ok"]
    assert by["Account has USDC"]["ok"] and "total $11.74" in by["Account has USDC"]["detail"]
    assert j["balance"]["free_usd"] == 11.74 and j["paused"] is True
    dr = j["dry_run"]
    assert dr["test_mode_cap"] == 1 and dr["picks"] == ["SOL LONG", "ETH LONG"]
    # the strongest (ETH): $30 risk / 5% stop = $600 at 5x = $120 margin > $11.74 -> skipped; SOL too
    assert dr["would_place"] == [] and dr["skipped"]["ETH"] == "INSUFFICIENT_MARGIN"
    assert store.get(app._hl_1d_key("mainnet")) is None          # the real book is never written
    env.setenv("HL_1D_MAINNET_RISK_USD", "0.5")                  # small enough to fit
    j = c.get("/api/hl/1d/check?net=mainnet", headers=HDR).get_json()
    w = j["dry_run"]["would_place"]
    assert len(w) == 1 and w[0]["coin"] == "ETH" and w[0]["margin_usd"] == 2.0 and j["ready"]


def test_preflight_catches_an_unapproved_or_own_key(client, env):
    app, c, _ = client
    _preflight_env(env, app, agents=False)
    j = c.get("/api/hl/1d/check?net=mainnet", headers=HDR).get_json()
    assert not j["ready"]
    bad = next(x for x in j["checks"] if x["name"] == "Agent key is approved for this account")
    assert bad["ok"] is False and "not an approved API wallet" in bad["detail"]
    from eth_account import Account
    k = Account.create()
    env.setenv("HYPERLIQUID_1D_MAINNET_AGENT_KEY", k.key.hex())
    env.setenv("HYPERLIQUID_1D_MAINNET_ACCOUNT_ADDRESS", k.address)
    j = c.get("/api/hl/1d/check?net=mainnet", headers=HDR).get_json()
    own = next(x for x in j["checks"] if x["name"].startswith("Agent key is an API wallet"))
    assert own["ok"] is False and "can withdraw" in own["detail"]


def test_preflight_report_renders():
    import hl_1d_report as rep
    t = rep.render_check({"network": "mainnet", "ready": False,
                          "checks": [{"name": "A", "ok": True, "detail": "x"}, {"name": "B", "ok": False}],
                          "dry_run": {"picks": ["ETHUSDT LONG"], "would_place": [], "test_mode_cap": 1,
                                      "skipped": {"ETHUSDT": "INSUFFICIENT_MARGIN"}, "errors": []}})
    assert "NOT READY" in t and "✅ A - x" in t and "❌ B" in t and "skip ETHUSDT: INSUFFICIENT_MARGIN" in t


# ── test mode: a pick cancelled before it filled does not use up the one test trade ──
def test_test_cap_unfilled_cancel_does_not_use_the_test_trade():
    import hl_1d as h
    assert h.test_cap({}) == {"cap": 1, "used_by": None}
    kas = {"coin": "KAS", "state": "cancelled", "placed_ms": 1, "reason": "tracker sl_hit"}
    assert h.test_cap({"a": kas}) == {"cap": 1, "used_by": None}


def test_test_cap_waiting_open_or_filled_uses_it():
    import hl_1d as h
    for rec in ({"coin": "ENJ", "state": "pending", "placed_ms": 2},
                {"coin": "ENJ", "state": "open", "placed_ms": 2, "filled_ms": 3},
                {"coin": "ENJ", "state": "closed", "placed_ms": 2, "filled_ms": 3}):
        book = {"a": {"coin": "KAS", "state": "cancelled", "placed_ms": 1}, "b": rec}
        assert h.test_cap(book) == {"cap": 0, "used_by": "ENJ"}


def test_report_says_when_the_test_trade_is_used():
    import hl_1d_report as r
    txt = r.render_check({"network": "mainnet", "ready": True, "checks": [],
                          "dry_run": {"picks": ["ENJ SHORT"], "would_place": [], "test_mode_cap": 0,
                                      "skipped": {}, "errors": [], "blocked": None}})
    assert "test trade is used" in txt and "switch to 1" in txt


def test_turning_trading_on_restarts_the_drift_count(monkeypatch):
    import app as appmod
    import kv
    store = {}
    monkeypatch.setattr(kv, "get_value", lambda k: store.get(k))
    monkeypatch.setattr(kv, "set_value", lambda k, v, ttl_seconds=0: store.__setitem__(k, v) or True)
    b = {"net": "mainnet", "kv": "bk", "alerts": False}
    monkeypatch.setattr(appmod, "_hl_1d_body", lambda: ({"paused": False}, b, None))
    assert appmod._book_resumed_ms(b) == 0
    c = appmod.app.test_client()
    assert c.post("/api/hl/1d/pause", json={}).json["ok"]
    assert appmod._book_resumed_ms(b) > 0 and store["bk:paused"] == "0"
    first = store["bk:resumed_ms"]
    monkeypatch.setattr(appmod, "_hl_1d_body", lambda: ({"paused": True}, b, None))
    c.post("/api/hl/1d/pause", json={})
    assert store["bk:resumed_ms"] == first                              # turning OFF keeps it


def _fake_pass(env, app, res):
    import hl_1d
    import hl_manage
    calls = []
    env.setattr(hl_1d, "step", lambda book, picks, **k: calls.append(1) or {k2: list(v) if isinstance(v, list) else v
                                                                             for k2, v in res.items()})
    env.setattr(hl_1d, "real_io", lambda **k: object())
    env.setattr(hl_manage, "run", lambda env=None, evidence=True: {})
    env.setattr(app, "_close_load", lambda *a, **k: {"recs": []})
    return calls


def _kv_claims(env, claimed):
    import kv
    env.setattr(kv, "kv_enabled", lambda: True)
    env.setattr(kv, "claim_durable", lambda k, ttl_seconds=0: (k not in claimed) and (claimed.add(k) or True))
    env.setattr(kv, "claim_once", lambda k, ttl_seconds=0: (k not in claimed) and (claimed.add(k) or True))
    env.setattr(kv, "release", lambda k: claimed.discard(k))
    env.setattr(kv, "get_strict", lambda k: None)


def test_a_second_pass_waits_while_one_is_running(client, env):
    app, c, store = client
    calls = _fake_pass(env, app, {"placed": [], "filled": [], "closed": [], "skipped": {}, "errors": []})
    claimed = set()
    _kv_claims(env, claimed)
    b = app._env_book(None)
    claimed.add(f"{b['kv']}:pass_lock")                     # another instance holds the book
    out = app._hl_1d_pass()
    assert out == {"ran": False, "reason": "BUSY", "net": b["net"]} and calls == []
    claimed.discard(f"{b['kv']}:pass_lock")
    assert app._hl_1d_pass()["ran"] and calls == [1]
    assert f"{b['kv']}:pass_lock" not in claimed               # released after the pass


def test_placed_and_filled_are_announced_once(client, env):
    app, c, store = client
    r = {"signal_id": "s9", "symbol": "KAS", "coin": "KAS", "direction": "SHORT", "entry": 0.0245, "sl": 0.027,
         "tps": [0.0225, 0.0197, 0.0173], "state": "open", "size": 1.0}
    _fake_pass(env, app, {"placed": [r], "filled": [r], "closed": [], "skipped": {}, "errors": []})
    _kv_claims(env, set())
    said = []
    env.setattr(app, "_scalp_private", lambda text, *a, **k: said.append(text))
    import hl_1d
    env.setattr(hl_1d, "note", lambda kind, rr, net=None: f"{kind} {rr['symbol']}")
    app._hl_1d_pass()
    app._hl_1d_pass()                                        # a re-adopted entry / the same fill again
    assert said.count("placed KAS") == 1 and said.count("filled KAS") == 1


def test_a_closed_note_is_not_resent_when_kv_fails(client, env):
    """A KV error used to fall back to a local file that is empty on each new
    serverless instance, so every old close was announced again."""
    app, c, store = client
    r = {"signal_id": "s7", "symbol": "HYPE", "coin": "HYPE", "direction": "SHORT", "entry": 58.994, "sl": 67.825,
         "tps": [54.686, 39.513, 35.149], "state": "closed", "pnl_usd": -5.76, "filled_ms": 1,
         "closed_ms": int(time.time() * 1000) - 3_600_000}
    _fake_pass(env, app, {"placed": [], "filled": [], "closed": [], "skipped": {}, "errors": []})
    import kv
    env.setattr(kv, "kv_enabled", lambda: True)
    env.setattr(kv, "claim_durable", lambda k, ttl_seconds=0: True)
    env.setattr(kv, "release", lambda k: None)
    env.setattr(kv, "_kv_cmd", lambda *a: (_ for _ in ()).throw(RuntimeError("KV down")))
    env.setattr(kv, "get_strict", lambda key: json.dumps({"s7": r}))
    said = []
    env.setattr(app, "_scalp_private", lambda text, *a, **k: said.append(text))
    import hl_1d
    env.setattr(hl_1d, "note", lambda kind, rr, net=None: f"{kind} {rr['symbol']}")
    app._hl_1d_pass()
    assert said == []


def test_claim_once_never_falls_back_to_the_file(env, tmp_path):
    import kv
    env.setattr(kv, "_FILE", str(tmp_path / "d.json"))
    env.setattr(kv, "kv_enabled", lambda: True)
    env.setattr(kv, "_kv_cmd", lambda *a: (_ for _ in ()).throw(RuntimeError("KV down")))
    assert kv.claim_once("x") is False and kv.claim_once("x") is False
    assert kv.claim("y") is True                          # the plain claim still degrades to the file
    env.setattr(kv, "kv_enabled", lambda: False)
    assert kv.claim_once("z") is True and kv.claim_once("z") is False


def _closed_rec(sid, sym, closed_ms, **extra):
    return {"signal_id": sid, "symbol": sym, "coin": sym, "direction": "SHORT", "entry": 1.0, "sl": 1.1,
            "tps": [0.9, 0.8, 0.7], "state": "closed", "pnl_usd": 1.0, "filled_ms": 1, "closed_ms": closed_ms,
            **extra}


def test_a_close_is_announced_once_then_skipped_without_kv(client, env):
    """After the note, the record carries "noted": later passes make no KV call
    for it, and closes past the P&L window are never looked at."""
    app, c, store = client
    now = int(time.time() * 1000)
    book = {"a": _closed_rec("a", "LINK", now - 3_600_000),
            "b": _closed_rec("b", "TAO", now - 3_600_000, noted=True),
            "c": _closed_rec("c", "XLM", now - 10 * 86_400_000)}
    _fake_pass(env, app, {"placed": [], "filled": [], "closed": [], "skipped": {}, "errors": []})
    import json as _json
    import kv
    saved = {}
    env.setattr(kv, "kv_enabled", lambda: True)
    env.setattr(kv, "claim_durable", lambda k, ttl_seconds=0: True)
    env.setattr(kv, "release", lambda k: None)
    asked = []
    claimed = set()
    env.setattr(kv, "claim_once", lambda k, ttl_seconds=0: asked.append(k) or ((k not in claimed) and (claimed.add(k) or True)))
    env.setattr(kv, "exists", lambda k: asked.append(k) or k in claimed)
    env.setattr(kv, "set_value", lambda k, v, ttl_seconds=0: saved.__setitem__(k, v) or True)
    env.setattr(kv, "get_strict", lambda key: saved.get(key, _json.dumps(book)))
    said = []
    env.setattr(app, "_scalp_private", lambda text, *a, **k: said.append(text))
    import hl_1d
    env.setattr(hl_1d, "note", lambda kind, rr, net=None: f"{kind} {rr['symbol']}")
    app._hl_1d_pass()
    assert said == ["closed LINK"] and len(asked) == 1           # TAO already noted, XLM too old
    b = app._env_book(None)
    assert _json.loads(saved[b["kv"]])["a"]["noted"] is True
    asked.clear()
    app._hl_1d_pass()
    assert said == ["closed LINK"] and asked == []               # no KV call for any close now


def test_an_already_claimed_close_gets_marked_without_a_resend(client, env):
    app, c, store = client
    now = int(time.time() * 1000)
    _fake_pass(env, app, {"placed": [], "filled": [], "closed": [], "skipped": {}, "errors": []})
    import json as _json
    import kv
    saved = {}
    env.setattr(kv, "kv_enabled", lambda: True)
    env.setattr(kv, "claim_durable", lambda k, ttl_seconds=0: True)
    env.setattr(kv, "release", lambda k: None)
    env.setattr(kv, "claim_once", lambda k, ttl_seconds=0: False)    # said before this change
    env.setattr(kv, "exists", lambda k: True)
    env.setattr(kv, "set_value", lambda k, v, ttl_seconds=0: saved.__setitem__(k, v) or True)
    env.setattr(kv, "get_strict", lambda key: _json.dumps({"a": _closed_rec("a", "LINK", now - 3_600_000)}))
    said = []
    env.setattr(app, "_scalp_private", lambda text, *a, **k: said.append(text))
    app._hl_1d_pass()
    b = app._env_book(None)
    assert said == [] and _json.loads(saved[b["kv"]])["a"]["noted"] is True


@pytest.mark.parametrize("raw", [RuntimeError("read failed"), "", "{", "null", "[]", '{"s1":null}'])
def test_a_failed_authoritative_read_never_processes_or_saves(client, env, raw):
    import kv
    app, _, store = client
    calls = _fake_pass(env, app, {"placed": [], "filled": [], "closed": [], "skipped": {}, "errors": []})
    claimed = set()
    _kv_claims(env, claimed)
    b = app._env_book(None)
    store[b["kv"]] = '{"existing":{}}'
    reads = []

    def read(key):
        assert key == b["kv"] and claimed == {f"{key}:pass_lock"}
        reads.append(key)
        if isinstance(raw, Exception):
            raise raw
        return raw

    env.setattr(kv, "get_strict", read)
    env.setattr(kv, "set_value", lambda *a, **k: pytest.fail("save after failed book read"))
    assert app._hl_1d_pass() == {"ran": False, "reason": "KV_ERROR", "net": b["net"]}
    assert reads == [b["kv"]] and calls == [] and not claimed
    assert store == {b["kv"]: '{"existing":{}}'}


@pytest.mark.parametrize("raw,expected", [(None, {}), ('{"s1":{"state":"waiting"}}', {"s1": {"state": "waiting"}})])
def test_a_pass_uses_its_single_locked_read(client, env, raw, expected):
    import hl_1d
    import kv
    app, _, store = client
    _fake_pass(env, app, {"placed": [], "filled": [], "closed": [], "skipped": {}, "errors": []})
    claimed = set()
    _kv_claims(env, claimed)
    b = app._env_book(None)
    reads, books = [], []

    def read(key):
        assert key == b["kv"] and claimed == {f"{key}:pass_lock"}
        reads.append(key)
        return raw

    env.setattr(kv, "get_strict", read)
    env.setattr(app, "_kv_book", lambda key: pytest.fail("pass tried a permissive second read"))
    env.setattr(hl_1d, "step", lambda book, *a, **k: books.append(book) or
                {"placed": [], "filled": [], "closed": [], "skipped": {}, "errors": []})
    assert app._hl_1d_pass()["ran"] is True
    assert reads == [b["kv"]] and books == [expected] and not claimed
    assert json.loads(store[b["kv"]]) == expected


def test_a_pass_does_not_read_when_the_lock_fails(client, env):
    import kv
    app, _, store = client
    env.setattr(kv, "kv_enabled", lambda: True)

    def lock_fails(*a, **k):
        raise kv.KVError("lock unavailable")

    env.setattr(kv, "claim_durable", lock_fails)
    env.setattr(kv, "get_strict", lambda key: pytest.fail("read without a lock"))
    assert app._hl_1d_pass()["reason"] == "KV_ERROR" and store == {}


@pytest.mark.parametrize("body", [[], {}, {"unexpected": None}])
def test_strict_kv_read_rejects_an_invalid_response_envelope(env, body):
    import kv
    from types import SimpleNamespace
    env.setattr(kv, "kv_enabled", lambda: True)
    env.setattr(kv.requests, "post", lambda *a, **k: SimpleNamespace(ok=True, json=lambda: body))
    with pytest.raises(kv.KVError, match="Malformed KV response"):
        kv.get_strict("book")


def test_kv_probe_reports_the_stores_error_and_a_missing_book(env):
    import kv
    env.setattr(kv, "kv_enabled", lambda: True)
    env.setattr(kv, "_kv_cmd", lambda *a: (_ for _ in ()).throw(kv.KVError("KV error: max requests limit exceeded")))
    pr = kv.probe("hl1d:book:x")
    assert pr == {"configured": True, "ok": False, "error": "KV error: max requests limit exceeded"}
    vals = {}

    def cmd(*a):
        if a[0] == "SET":
            vals[a[1]] = a[2]
            return "OK"
        if a[0] == "GET":
            return vals.get(a[1])
        return 0                                                  # EXISTS: the book is not there
    env.setattr(kv, "_kv_cmd", cmd)
    pr = kv.probe("hl1d:book:x")
    assert pr["ok"] and pr["key_found"] is False
    env.setattr(kv, "kv_enabled", lambda: False)
    assert kv.probe()["configured"] is False


def test_kv_cmd_raises_on_an_error_body_without_the_url(env):
    import kv

    class R:
        ok, status_code = True, 200

        def json(self):
            return {"error": "ERR max requests limit exceeded"}
    env.setattr(kv, "_KV_URL", "https://secret-host.example")
    env.setattr(kv, "_KV_TOKEN", "tok")
    env.setattr(kv.requests, "post", lambda *a, **k: R())
    try:
        kv._kv_cmd("GET", "x")
        raise AssertionError("no error")
    except kv.KVError as exc:
        assert "max requests" in str(exc) and "secret-host" not in str(exc) and "tok" not in str(exc)


def test_reconcile_endpoint_is_admin_only_and_read_only(client, monkeypatch):
    app, c, store = client
    assert c.get("/api/hl/1d/reconcile?net=mainnet").status_code == 401
    import hl_account as ha
    import hl_exchange as he
    _main_on(monkeypatch)
    full = "0x" + "ab12" * 10
    monkeypatch.setenv("HYPERLIQUID_1D_MAINNET_ACCOUNT_ADDRESS", full)
    book = {"s1": {"signal_id": "s1", "coin": "ADA", "direction": "SHORT", "state": "open", "size": 188,
                   "sz_decimals": 0, "tps": [0.6, 0.55, 0.5], "cloid": "0xabc", "oid": 1, "placed_ms": 1000,
                   "filled_ms": 2000}}
    store[app._hl_1d_key("mainnet")] = json.dumps(book)
    import kv
    monkeypatch.setattr(kv, "get_strict", lambda k: store.get(k))
    answers = {
        "clearinghouseState": {"marginSummary": {"accountValue": "50", "totalMarginUsed": "10"},
                               "assetPositions": [{"position": {"coin": "ADA", "szi": "-376", "entryPx": "0.7"}}]},
        "frontendOpenOrders": [{"coin": "ADA", "side": "B", "sz": "188", "oid": 11, "isTrigger": True,
                                "reduceOnly": True, "triggerPx": "0.75", "orderType": "Stop Market"}],
        "historicalOrders": [{"order": {"oid": 1, "cloid": "0xabc"}}, {"order": {"oid": 2, "cloid": "0xabc"}}],
    }
    monkeypatch.setattr(ha, "_post_info", lambda body, env=None, session=None: answers[body["type"]])
    monkeypatch.setattr(ha, "fills_paged", lambda addr, start, env=None: [
        {"coin": "ADA", "sz": "188", "oid": 1, "time": 1500, "dir": "Open Short"},
        {"coin": "ADA", "sz": "188", "oid": 2, "time": 1600, "dir": "Open Short"}])
    monkeypatch.setattr(ha, "all_mids", lambda env=None: {"ADA": "0.66"})
    sent = []
    for name in ("send_limit_open_with_tpsl", "send_market_close", "send_market_reduce", "send_stop", "cancel_order"):
        monkeypatch.setattr(he, name, lambda *a, _n=name, **k: sent.append(_n), raising=False)
    before = dict(store)
    j = c.get("/api/hl/1d/reconcile?net=mainnet", headers=HDR).get_json()
    assert j["read_only"] is True and j["network"] == "mainnet"
    ada = next(r for r in j["rows"] if r["coin"] == "ADA")
    assert ada["recorded_size"] == 188 and ada["actual_size"] == 376 and ada["severity"] == "CRITICAL"  # 188 of 376 stopped
    assert ada["duplicate_entry"]["same_cloid"] == ["0xabc"]
    assert not sent and store == before                                    # nothing placed, nothing written
    assert full not in json.dumps(j) and j["account_masked"] == ha._mask(full)  # address masked


@pytest.fixture
def cut(client, monkeypatch):
    app, c, store = client
    import hl_account as ha
    import hl_exchange as he
    import kv
    book = {"s1": {"signal_id": "s1", "coin": "GRAM", "direction": "SHORT", "state": "open", "size": 174,
                   "sz_decimals": 0, "tps": [0.62465, 0.54631, 0.5], "tps_ok": True, "tp_tries": {"1": 3, "2": 3},
                   "tp_retry_ms": 5, "placed_ms": 1, "filled_ms": 2}}
    store[app._hl_1d_key()] = json.dumps(book)
    pos = {"size": "-834"}
    orders = ([{"coin": "GRAM", "side": "B", "sz": "1217", "oid": 1, "isTrigger": True, "reduceOnly": True,
                "triggerPx": "0.78296", "orderType": "Stop Market"}]
              + [{"coin": "GRAM", "side": "B", "sz": "280", "oid": 100 + k, "isTrigger": False, "reduceOnly": True,
                  "limitPx": "0.62465", "orderType": "Limit"} for k in range(20)])

    def info(body, env=None, session=None):
        if body["type"] == "clearinghouseState":
            return {"marginSummary": {"accountValue": "1000"},
                    "assetPositions": [{"position": {"coin": "GRAM", "szi": pos["size"], "entryPx": "0.7"}}]}
        return orders
    monkeypatch.setattr(ha, "_post_info", info)
    monkeypatch.setattr(kv, "get_strict", lambda k: store.get(k))
    locks = set()
    monkeypatch.setattr(kv, "claim_durable", lambda k, ttl_seconds=0: (k not in locks) and not locks.add(k))
    monkeypatch.setattr(kv, "release", lambda k: locks.discard(k))
    calls = {"reduce": [], "cancel": [], "resp": {"status": "ok", "response": {"type": "order", "data": {
        "statuses": [{"filled": {"totalSz": "660", "avgPx": "0.7", "oid": 9}}]}}}}

    def reduce(coin, size, cloid, env=None):
        calls["reduce"].append((coin, size, env))
        return calls["resp"]
    monkeypatch.setattr(he, "send_market_reduce", reduce)
    monkeypatch.setattr(he, "cancel_order", lambda coin, oid, env=None: calls["cancel"].append(oid) or {"status": "ok"})
    return app, c, store, calls, locks


def test_cut_to_record_is_testnet_only_and_dry_run_by_default(cut):
    app, c, store, calls, _ = cut
    r = c.post("/api/hl/1d/reduce-to-record", json={"net": "mainnet", "coin": "ADA"}, headers=HDR)
    assert r.status_code == 403
    assert c.post("/api/hl/1d/reduce-to-record", json={"net": "testnet", "coin": "GRAM"}).status_code == 401
    j = c.post("/api/hl/1d/reduce-to-record", json={"net": "testnet", "coin": "GRAM"}, headers=HDR).get_json()
    assert j["dry_run"] and j["ok"] and j["excess"] == 660 and len(j["cancel_oids"]) == 20
    assert not calls["reduce"] and not calls["cancel"]


def test_cut_to_record_needs_confirm_and_the_same_excess(cut):
    app, c, store, calls, locks = cut
    base = {"net": "testnet", "coin": "GRAM", "dry_run": False}
    assert c.post("/api/hl/1d/reduce-to-record", json=base, headers=HDR).status_code == 400
    r = c.post("/api/hl/1d/reduce-to-record", json={**base, "confirm": "GRAM", "expect_excess": 500}, headers=HDR)
    assert r.status_code == 409 and not calls["reduce"]
    locks.add(app._hl_1d_key() + ":pass_lock")                               # the bot is mid-pass
    r = c.post("/api/hl/1d/reduce-to-record", json={**base, "confirm": "GRAM", "expect_excess": 660}, headers=HDR)
    assert r.status_code == 409 and not calls["reduce"]


def test_cut_to_record_executes_once_and_keeps_the_stop(cut):
    app, c, store, calls, locks = cut
    body = {"net": "testnet", "coin": "GRAM", "dry_run": False, "confirm": "GRAM", "expect_excess": 660}
    j = c.post("/api/hl/1d/reduce-to-record", json=body, headers=HDR).get_json()
    assert j["done"] and calls["reduce"] == [("GRAM", 660, "testnet")]
    assert sorted(calls["cancel"]) == list(range(100, 120)) and 1 not in calls["cancel"]
    r = json.loads(store[app._hl_1d_key()])["s1"]
    assert r["tp_tries"] == {} and r["tps_ok"] is False and "tp_retry_ms" not in r and r["reduced_to_record"]["excess"] == 660
    assert not locks                                                          # lock released


def test_cut_to_record_unconfirmed_reduce_cancels_nothing(cut):
    app, c, store, calls, _ = cut
    calls["resp"] = {"status": "err", "response": "timeout"}
    body = {"net": "testnet", "coin": "GRAM", "dry_run": False, "confirm": "GRAM", "expect_excess": 660}
    r = c.post("/api/hl/1d/reduce-to-record", json=body, headers=HDR)
    assert r.status_code == 502 and calls["reduce"] and not calls["cancel"]
    assert json.loads(store[app._hl_1d_key()])["s1"]["tp_tries"] == {"1": 3, "2": 3}   # book untouched


def test_unified_balance_counts_perps_margin_not_the_hold():
    import hl_account as ha
    # testnet, Dec 16: perps value 964.33, margin used 187.72, spot 1154.88 of which 961.23 "on hold"
    v = ha.balance_view(964.33, 10.76, 1154.88, 961.23, perps_used=187.72)
    assert v == {"unified": True, "total_usd": 1157.98, "in_use_usd": 187.72, "free_usd": 970.26}
    # a resting entry order reserves margin too
    assert ha.balance_view(964.33, 10.76, 1154.88, 961.23, perps_used=187.72, reserved=70.0)["free_usd"] == 900.26
    # without the perps margin, the old (stricter) reading stays
    assert ha.balance_view(964.33, 10.76, 1154.88, 961.23)["free_usd"] == 193.65


def test_dollar_trend_today_fetches_once_a_day_and_never_raises(monkeypatch):
    import app
    import kv
    import macro
    store, calls = {}, []
    monkeypatch.setattr(kv, "get_value", lambda k: store.get(k))
    monkeypatch.setattr(kv, "set_value", lambda k, v, ttl_seconds=0: store.__setitem__(k, v) or True)
    pts = [(f"2026-01-{d:02d}", 100.0 if d < 20 else 102.0) for d in range(1, 32)]
    monkeypatch.setattr(macro, "_fetch_series", lambda sid: calls.append(sid) or pts)
    now = int(time.mktime((2026, 2, 15, 12, 0, 0, 0, 0, 0)) * 1000)
    assert app._dollar_trend_today(now) == "RISING"
    assert app._dollar_trend_today(now) == "RISING" and calls == ["DTWEXBGS"]      # cached for the day

    def boom(sid):
        raise RuntimeError("fred down")
    monkeypatch.setattr(macro, "_fetch_series", boom)
    store.clear()
    assert app._dollar_trend_today(now) is None                 # a failure never breaks the pass


def test_stable_trend_today_fetches_once_a_day_and_never_raises(monkeypatch):
    import app
    import kv
    import requests
    store, calls = {}, []
    monkeypatch.setattr(kv, "get_value", lambda k: store.get(k))
    monkeypatch.setattr(kv, "set_value", lambda k, v, ttl_seconds=0: store.__setitem__(k, v) or True)
    base = int(time.mktime((2026, 1, 1, 0, 0, 0, 0, 0, 0)))
    base -= base % 86400
    chart = [{"date": str(base + k * 86400), "totalCirculatingUSD": {"peggedUSD": 100.0 if k < 30 else 105.0}}
             for k in range(45)]

    class R:
        def json(self):
            return chart
    monkeypatch.setattr(requests, "get", lambda *a, **k: calls.append(a) or R())
    now = (base + 44 * 86400) * 1000 + 3_600_000
    assert app._stable_trend_today(now) == "GROWING"
    assert app._stable_trend_today(now) == "GROWING" and len(calls) == 1
    monkeypatch.setattr(requests, "get", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
    store.clear()
    assert app._stable_trend_today(now) is None


def test_vol_bands_today_once_a_day_skips_demo_and_never_raises(monkeypatch):
    import app
    import kv
    store, calls = {}, []
    monkeypatch.setattr(kv, "get_value", lambda k: store.get(k))
    monkeypatch.setattr(kv, "set_value", lambda k, v, ttl_seconds=0: store.__setitem__(k, v) or True)
    day = 86_400_000
    bars = [{"timestamp": k * day, "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0} for k in range(139)] + \
           [{"timestamp": 139 * day, "open": 100.0, "high": 130.0, "low": 70.0, "close": 100.0}]

    class C:
        data_source = "binance"

        def get_spot_klines(self, sym, tf, limit):
            calls.append(sym)
            return bars
    monkeypatch.setattr(app, "BinanceClient", C)
    now = 140 * day + 3_600_000
    picks = [{"symbol": "ETH"}, {"symbol": "ETH"}, {"symbol": "SOLUSDT"}]
    assert app._vol_bands_today(picks, now) == {"ETH": "EXPANSION", "SOLUSDT": "EXPANSION"}
    assert calls == ["ETHUSDT", "SOLUSDT"]
    assert app._vol_bands_today(picks, now) == {"ETH": "EXPANSION", "SOLUSDT": "EXPANSION"} and len(calls) == 2
    C.data_source = "demo"
    store.clear()
    assert app._vol_bands_today(picks, now) == {}                          # never tags from demo candles
    monkeypatch.setattr(kv, "get_value", lambda k: (_ for _ in ()).throw(RuntimeError("down")))
    assert app._vol_bands_today(picks, now) == {}


def test_dashboard_flat_close_does_not_retire_on_unconfirmed_entry(client, env):
    import hl_account as ha
    import hl_exchange as he
    from test_hl_1d import RejectedCancelIO, entry_order
    app, c, store = client
    _main_on(env)
    book_key = app._hl_1d_key("mainnet")
    store[book_key] = json.dumps({"g": {"signal_id": "g", "coin": "GRAM", "state": "open",
                                          "direction": "SHORT", "cloid": "g:open", "oid": 7}})
    io = RejectedCancelIO(positions=[{"coin": "GRAM", "size": 28}],
                          orders={"g:open": entry_order("GRAM", 7, "open")})
    env.setattr(ha, "account_state", lambda **kw: {"open_positions": [{"coin": "GRAM"}]})
    env.setattr(h, "real_io", lambda **kw: io)
    calls = []
    def fake_close(*args):
        calls.append(args)
        return {"status": "ok", "response": {"data": {"statuses": ["success"]}}}
    env.setattr(he, "send_market_close", fake_close)
    resp = c.post("/api/hl/1d/close", json={"net": "mainnet", "coin": "GRAM"}, headers=HDR)
    assert resp.status_code == 409 and "cancellation not confirmed" in resp.get_json()["error"]
    saved = json.loads(store[book_key])["g"]
    assert saved["state"] == "open" and saved["entry_cleanup_pending"]
    assert len(calls) == 1 and ("cancel_exits", "GRAM") not in io.calls
