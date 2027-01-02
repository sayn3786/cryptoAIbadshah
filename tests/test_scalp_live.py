"""
The live 15m scalp book (HL testnet only), sweep -> FVG: setups on the latest
close with the 1H read agreeing, resting limit entries with the stop and target
attached, the cancel / promote / time-out sweep, and the gates that keep it off
mainnet and out of the 4h book.
"""
import json
import os
import sys

import pytest

STOP_OK = {"status": "ok", "response": {"data": {"statuses": [{"resting": {"oid": 123}}]}}}


sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import scalp_live as sl                                                # noqa: E402
from _worker_schedule import worker_schedule                           # noqa: E402

M = sl.M15_MS
H = 3_600_000


def b(i, o, h, lo, c):
    return {"timestamp": i * M, "open": o, "high": h, "low": lo, "close": c, "volume": 1.0}


def setup_bars():
    """Swing high 110 at 5, swing low 100 at 12, sweep at 16, gap completed at 18."""
    bars = [b(i, 102, 102.2, 101.8, 102) for i in range(19)]
    bars[5] = b(5, 107, 110, 106, 108)
    bars[12] = b(12, 102, 102.1, 100, 101)
    bars[16] = b(16, 101, 101.5, 99.5, 101)
    bars[17] = b(17, 101, 105, 101, 104.5)
    bars[18] = b(18, 104.5, 106, 103, 105.5)
    return bars


NOW = 19 * M + 60_000           # one minute after candle 18 closed


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in ("SCALP_ENABLED", "HL_SCALP_AUTO_EXECUTE", "SCALP_MAX_HOLD_HOURS", "SCALP_MAX_OPEN",
              "SCALP_MAX_ADDS", "SCALP_ADD_ONLY_BETTER", "SCALP_ADD_WHEN",
              "SCALP_FLIP_MIN_STRENGTH", "SCALP_FLIP_COOLDOWN_HOURS", "SCALP_REVERSAL_POINTS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.delenv("SCALP_REQUIRE_REVERSAL", raising=False)   # off by default
    monkeypatch.setattr("scalp_live.FIXED_EXITS_RETIRED", False)
    for k, v in (("SCALP_FIXED_MARGIN_USD", "50"), ("SCALP_MIN_ROOM_R", "0.5"),
                 ("SCALP_MAX_HOLD_HOURS", "4"), ("SCALP_RISK_USD", "1"),
                 ("SCALP_MARGIN_USD", "25")):
        monkeypatch.setenv(k, v)   # the pre-Nov-17 defaults these tests check (margin: pre-Nov-22)
    # The scoring tests below were written at the old 75 floor (the default is
    # 100 now, test_the_scalp_floor_is_100).
    monkeypatch.setenv("SCALP_MIN_STRENGTH", "75")


def test_defaults_and_switches(monkeypatch):
    assert sl.enabled() and sl.auto_enabled()
    assert sl.max_hold_ms() == 4 * H and sl.max_open() == 4 and sl.ENTRY_MS == 2 * H  # pinned (old defaults)
    monkeypatch.setenv("HL_SCALP_AUTO_EXECUTE", "0")
    assert sl.enabled() and not sl.auto_enabled()
    monkeypatch.setenv("SCALP_ENABLED", "off")
    assert not sl.enabled() and not sl.auto_enabled()


def test_new_setup_only_on_the_latest_close():
    s = sl.new_setup(setup_bars(), "eth", now_ms=NOW)
    assert s == {"symbol": "ETH", "direction": "LONG", "limit": 103, "sl": s["sl"],
                 "target": 110, "rr": s["rr"], "slot_ms": 19 * M, "close": 105.5}
    assert s["sl"] < 99.5 and s["rr"] >= 1.5
    assert sl.new_setup(setup_bars(), "ETH", now_ms=NOW + M) is None          # stale
    more = setup_bars() + [b(19, 105, 105.5, 104.5, 105)]
    assert sl.new_setup(more, "ETH", now_ms=20 * M + 60_000) is None          # gap was earlier
    assert sl.new_setup([], "ETH", now_ms=NOW) is None


def test_h1_agreement():
    s = {"symbol": "ETH", "direction": "LONG", "slot_ms": NOW_B - 60000}
    h1 = hourly_window(NOW_B)
    assert sl.h1_agrees(s, h1, lambda w, tf, sym: {"direction": "LONG"})
    assert not sl.h1_agrees(s, h1, lambda w, tf, sym: {"direction": "SHORT"})
    assert not sl.h1_agrees(s, h1[:-1], lambda w, tf, sym: {"direction": "LONG"})
    seen = []
    sl.h1_agrees(s, h1, lambda w, tf, sym: seen.append((len(w), tf)) or {})
    assert seen == [(sl.H1_WINDOW, "1H")]


def rec(state="pending", **kw):
    r = {"coin": "ETH", "symbol": "ETH", "direction": "LONG", "limit": 100.0, "sl": 98.0,
         "target": 104.0, "oid": 7, "placed_ms": 0, "state": state}
    r.update(kw)
    return r


def test_sweep_pending_entries():
    orders = [{"oid": 7, "coin": "ETH"}]
    pos = [{"coin": "ETH", "side": "long", "entry_px": 100.2}]
    assert sl.sweep({"ETH": rec()}, pos, orders, {}, now_ms=H)["promote"] == ["ETH"]
    assert sl.sweep({"ETH": rec()}, [], orders, {"ETH": "99"}, now_ms=H)["cancel"] == []
    assert sl.sweep({"ETH": rec()}, [], orders, {"ETH": "99"}, now_ms=2 * H)["cancel"] == ["ETH"]
    assert sl.sweep({"ETH": rec()}, [], orders, {"ETH": "97.9"}, now_ms=H)["cancel"] == ["ETH"]
    assert sl.sweep({"ETH": rec()}, [], [], {}, now_ms=H)["drop"] == ["ETH"]       # gone
    assert sl.sweep({"ETH": rec()}, [], None, {}, now_ms=5 * H) == \
        {"promote": [], "cancel": [], "close": [], "drop": []}                    # unknown: wait


def test_sweep_open_scalps():
    pos = [{"coin": "ETH", "side": "long", "entry_px": 100.5}]
    r = rec(state="open", opened_ms=0)
    assert sl.sweep({"ETH": r}, pos, [], {}, now_ms=4 * H)["close"] == ["ETH"]    # 4h max hold
    assert sl.sweep({"ETH": r}, pos, [], {}, now_ms=3 * H)["close"] == []
    assert sl.sweep({"ETH": r}, [{"coin": "ETH", "side": "short", "entry_px": 100}], [], {},
                    now_ms=H)["drop"] == ["ETH"]                                  # a 4h trade now
    assert sl.sweep({"ETH": r}, [], [], {}, now_ms=H)["drop"] == ["ETH"]


def test_room(monkeypatch):
    assert sl.room({}) == 4 and sl.room({"A": {}, "B": {}, "C": {}}) == 1   # default 4 (Nov 2026)
    monkeypatch.setenv("SCALP_MAX_OPEN", "2")
    assert sl.room({}) == 2 and sl.room({"A": {}, "B": {}, "C": {}}) == 0
    monkeypatch.setenv("SCALP_MAX_OPEN", "4")
    assert sl.room({"A": {}}) == 3


def test_fetch_falls_back_and_keeps_closed_only():
    now = 500 * M + 30_000
    k = [[t * M, "1", "1", "1", "1", "1"] for t in range(500 - 250, 501)]

    def get(url, params):
        if "binance" in url:
            raise RuntimeError("down")
        return {"data": list(reversed(k))[:100] if params["after"] == str(now) else []}
    got = sl.fetch_closed("ETHUSDT", now, get=get)
    assert got and all(c["timestamp"] + M <= now for c in got)
    got = sl.fetch_closed("ETHUSDT", now, get=lambda u, p: k)
    assert got[-1]["timestamp"] == 499 * M and len(got) == 245


def test_message_is_honest():
    s = {"symbol": "ETH", "direction": "LONG", "limit": 100.0, "sl": 98.0, "target": 104.0,
         "rr": 2.0}
    m = sl.message([s], auto=True)
    assert "testnet" in m and "not a proven edge" in m and "ETH LONG" in m and "limit 100" in m


def test_entry_status_parsing():
    import hl_exchange as he
    ok = {"status": "ok", "response": {"data": {"statuses": [{"resting": {"oid": 5}}, "waitingForFill"]}}}
    assert he.entry_status(ok) == {"state": "resting", "oid": 5}
    filled = {"status": "ok", "response": {"data": {"statuses": [
        {"filled": {"oid": 6, "avgPx": "101.5", "totalSz": "1"}}]}}}
    assert he.entry_status(filled) == {"state": "filled", "oid": 6, "avg_px": 101.5}
    assert he.entry_status({"status": "ok", "response": {"data": {"statuses": [
        {"error": "Insufficient margin"}]}}})["state"] == "error"
    assert he.entry_status("boom")["state"] == "error"


def test_manager_keeps_exits_attached_to_a_resting_entry():
    import hl_manage
    orders = [{"coin": "ETH", "oid": 1, "reduceOnly": False, "isTrigger": False, "timestamp": 0},
              {"coin": "ETH", "oid": 2, "reduceOnly": True, "isTrigger": True, "timestamp": 0},
              {"coin": "SOL", "oid": 3, "reduceOnly": True, "isTrigger": True, "timestamp": 0}]
    acts = hl_manage.plan([], orders, {}, {}, now_ms=10 ** 9)
    assert acts == [{"coin": "SOL", "action": "cancel_orphans", "cancel_oids": [3]}]


# ── the app side ────────────────────────────────────────────────────────────

@pytest.fixture
def app_mod(monkeypatch):
    pytest.importorskip("flask")
    import app
    import kv
    mem = {}
    monkeypatch.setattr(kv, "set_value", lambda k, v, ttl_seconds=0: mem.__setitem__(k, v) or True)
    monkeypatch.setattr(kv, "get_value", lambda k: mem.get(k))
    monkeypatch.setattr(kv, "exists", lambda k: k in mem)
    monkeypatch.setattr(kv, "claim", lambda k, ttl_seconds=0: (k not in mem)
                        and (mem.__setitem__(k, "1") or True))
    monkeypatch.setattr(kv, "release", lambda k: mem.pop(k, None))
    def redis(command, *args, **kwargs):
        if command == "SET":
            key, token, nx, ex, ttl = args
            assert (nx, ex, ttl) == ("NX", "EX", app.SCALP_LOCK_TTL_S)
            if key not in mem:
                mem[key] = token
                return "OK"
            return None
        assert command == "EVAL"
        script, count, key, token = args
        if mem.get(key) == token:
            del mem[key]
            return 1
        return 0
    monkeypatch.setattr(kv, "kv_enabled", lambda: True)
    monkeypatch.setattr(kv, "_kv_cmd", redis)
    monkeypatch.setattr(kv, "get_strict", mem.get)
    sent = []
    monkeypatch.setattr(app, "_scalp_private", lambda t: sent.append(t))
    import hl_meta

    def _no_hl(env=None):                 # tests never reach a real HL network
        raise RuntimeError("no HL in tests")
    monkeypatch.setattr(hl_meta, "asset_table", _no_hl)
    app._sent = sent
    app._mem = mem
    return app


def test_run_alerts_each_setup_once_and_needs_1h(app_mod, monkeypatch):
    monkeypatch.setenv("SCALP_MODE", "sweep_fvg")
    calls = []
    monkeypatch.setattr(app_mod, "_scalp_hl", lambda s, now, **kw: calls.append(s) or {"ran": False})
    h1 = hourly_window(NOW)
    fetch = lambda sym, iv: setup_bars() if iv == "15m" else h1                  # noqa: E731
    read = lambda w, tf, s: {"direction": "LONG" if s == "ETH" else "SHORT"}      # noqa: E731
    out = app_mod._scalp_run(NOW, fetch_fn=fetch, read_fn=read)
    assert out["signals"] == ["ETH LONG R:R " + f"{calls[0][0]['rr']:g}"] and out["new"] == 1
    assert len(app_mod._sent) == 1 and "ETH LONG" in app_mod._sent[0]
    again = app_mod._scalp_run(NOW, fetch_fn=fetch, read_fn=read)
    assert again["new"] == 0 and len(app_mod._sent) == 1 and calls[1] == []


def test_disabled_does_nothing(app_mod, monkeypatch):
    monkeypatch.setenv("SCALP_ENABLED", "0")
    assert app_mod._scalp_run(0)["reason"] == "SCALP_DISABLED"


def test_hl_refuses_mainnet_and_respects_the_switch(app_mod, monkeypatch):
    import hl_account
    monkeypatch.setattr(hl_account, "_env", lambda env=None: "mainnet")
    assert app_mod._scalp_hl([], 0) == {"ran": False, "reason": "TESTNET_ONLY"}
    monkeypatch.setenv("HL_SCALP_AUTO_EXECUTE", "off")
    assert app_mod._scalp_hl([], 0)["reason"] == "HL_SCALP_AUTO_EXECUTE_OFF"


@pytest.fixture
def hl_fake(app_mod, monkeypatch):
    import hl_account
    import hl_exchange
    import hl_execution
    import hl_meta
    st = {"positions": [], "orders": [], "sent": [], "cancelled": [], "closed": [],
          "known": False}
    monkeypatch.setattr(hl_account, "_env", lambda env=None: "testnet")
    monkeypatch.setattr(hl_execution, "arm_status", lambda: {"armed": True})
    # A market close takes the coin off the book, unless the test makes it fill
    # only part ("partial_close").
    monkeypatch.setattr(hl_account, "account_state", lambda: {
        "open_positions": [p for p in st["positions"]
                           if st.get("partial_close") or p.get("coin") not in st["closed"]],
        "address": "0xabc", "env": "testnet", "withdrawable_usd": 1000.0, "account_value_usd": 1000.0})
    monkeypatch.setattr(hl_account, "spot_usdc", lambda: 0.0)
    monkeypatch.setattr(hl_account, "_post_info", lambda body, **k: "disabled" if body["type"] == "userAbstraction" else st["orders"])
    monkeypatch.setattr(hl_account, "account_address", lambda: "0xabc")
    monkeypatch.setattr(hl_account, "all_mids", lambda env=None: {"ETH": "100"})
    monkeypatch.setattr(hl_account, "order_known", lambda cloid, env=None: st["known"])
    monkeypatch.setattr(hl_account, "candle_close", lambda coin, open_ms, **kw: st.get("hl_close"))
    monkeypatch.setattr(hl_meta, "asset_table", lambda env=None: {
        s: {"sz_decimals": 2, "max_leverage": 10, "asset_id": i}
        for i, s in enumerate(("ETH", "SOL", "XRP", "ADA"))})
    import app as _app
    monkeypatch.setattr(_app.client, "get_market_cap", lambda pair: 2e12)
    monkeypatch.setattr(hl_exchange, "send_limit_open_with_tpsl",
                        lambda coin, is_buy, size, px, sl_px, tp_px, **kw:
                        st["sent"].append((coin, is_buy, px, sl_px, tp_px)) or
                        {"status": "ok", "response": {"data": {"statuses": [
                            {"resting": {"oid": 100 + len(st["sent"])}}]}}})
    monkeypatch.setattr(hl_exchange, "cancel_order",
                        lambda coin, oid, env=None: st["cancelled"].append((coin, oid)))
    monkeypatch.setattr(hl_exchange, "send_market_close",
                        lambda coin, cloid, env=None: st["closed"].append(coin) or {"status": "ok"})
    monkeypatch.setattr(hl_exchange, "order_accepted", lambda resp: (True, None))
    return st


def _setup(sym, d="LONG"):
    return {"symbol": sym, "direction": d, "limit": 10.0, "sl": 9.5, "target": 11.0, "rr": 2.0,
            "slot_ms": 1}


def test_places_limit_entries_within_room(app_mod, hl_fake, monkeypatch):
    monkeypatch.setenv("SCALP_MAX_OPEN", "2")
    out = app_mod._scalp_hl([_setup("ETH"), _setup("SOL"), _setup("XRP")], H)
    assert [x[0] for x in hl_fake["sent"]] == ["ETH", "SOL"]                 # room for 2
    assert hl_fake["sent"][0] == ("ETH", True, 10.0, 9.5, 11.0)
    recs = app_mod._scalp_records()
    assert recs["ETH"]["state"] == "pending" and recs["ETH"]["oid"] == 101
    assert app_mod._scalp_busy_symbols() == {"ETH", "SOL"}
    assert any("placed ETH LONG limit 10" in t for t in app_mod._sent)
    # $1 risk / 5% stop = $20 notional: under the $25 margin, so 1x
    assert out["results"][0] == {"symbol": "ETH", "ok": True, "state": "pending",
                                 "notional_usd": 20.0, "leverage": 1.0}


def test_already_placed_and_held_coins_are_skipped(app_mod, hl_fake):
    hl_fake["positions"] = [{"coin": "ETH", "side": "long", "entry_px": 50}]
    hl_fake["known"] = True
    out = app_mod._scalp_hl([_setup("ETH"), _setup("SOL")], H)
    assert out["results"] == [{"symbol": "ETH", "ok": False, "reason": "POSITION_EXISTS"},
                              {"symbol": "SOL", "ok": False, "reason": "ALREADY_PLACED"}]
    assert hl_fake["sent"] == []


def test_cancels_a_stale_entry_with_its_exits(app_mod, hl_fake):
    app_mod._scalp_save({"ETH": rec(placed_ms=0)})
    hl_fake["orders"] = [{"oid": 7, "coin": "ETH", "reduceOnly": False},
                         {"oid": 8, "coin": "ETH", "reduceOnly": True}]
    app_mod._scalp_hl([], 2 * H)
    assert hl_fake["cancelled"] == [("ETH", 7), ("ETH", 8)]
    assert app_mod._scalp_records() == {}


def test_promotes_a_fill_then_times_it_out(app_mod, hl_fake):
    app_mod._scalp_save({"ETH": rec(placed_ms=0)})
    hl_fake["positions"] = [{"coin": "ETH", "side": "long", "entry_px": 100.1}]
    app_mod._scalp_hl([], H)
    assert app_mod._scalp_records()["ETH"]["state"] == "open"
    app_mod._scalp_hl([], H + 12 * H)
    assert hl_fake["closed"] == ["ETH"] and app_mod._scalp_records() == {}


def test_4h_book_skips_scalp_coins():
    src = open(os.path.join(os.path.dirname(__file__), "..", "backend", "app.py")).read()
    assert "busy = _scalp_busy_symbols()" in src


def test_scalp_never_touches_the_signals_table():
    src = open(os.path.join(os.path.dirname(__file__), "..", "backend", "scalp_live.py")).read()
    assert "signal_store" not in src and "persist_recommendations" not in src


def test_route_and_scheduler(app_mod, monkeypatch):
    monkeypatch.setattr(app_mod, "_scalp_run", lambda: {"ok": True})
    c = app_mod.app.test_client()
    monkeypatch.setenv("CRON_SECRET", "s3cret-value-123")
    assert c.post("/api/cron/scalp").status_code == 401
    assert c.post("/api/cron/scalp", headers={"x-cron-secret": "s3cret-value-123"}).status_code == 200
    assert "/api/cron/scalp" in app_mod._SCHEDULER_PATHS
    _ = json


def test_worker_runs_it_every_15_minutes():
    s = worker_schedule()
    assert len(s["scalp"]) == 96 and all(m % 15 == 1 for _h, m in s["scalp"])


def test_confirm_modes(monkeypatch):
    assert sl.confirm_mode() == "1h"
    s = {"symbol": "ETH", "direction": "LONG"}
    m15 = [b(i, 1, 1, 1, 1) for i in range(sl.H1_WINDOW)]
    s["slot_ms"] = len(m15) * M
    h1 = lambda: hourly_window(s["slot_ms"])                                                       # noqa: E731
    read = lambda w, tf, sym: {"direction": "LONG" if tf == "1H" else "SHORT"}  # noqa: E731
    assert sl.confirmed(s, m15, h1, read)
    assert not sl.confirmed(s, m15, lambda: hourly_window(s["slot_ms"] - H), read)
    for mode, want in (("15m", False), ("1h+15m", False), ("none", True), ("bogus", True)):
        monkeypatch.setenv("SCALP_CONFIRM", mode)
        assert sl.confirmed(s, m15, h1, read) is want
    monkeypatch.setenv("SCALP_CONFIRM", "15m")
    calls = []
    sl.confirmed(s, m15, lambda: calls.append(1) or m15, read)
    assert calls == []                                    # 1H not fetched when unused


def _fill(t, d, px, sz, pnl=0.0, fee=0.01, coin="ETH"):
    return {"coin": coin, "time": t, "dir": d, "px": str(px), "sz": str(sz),
            "closedPnl": str(pnl), "fee": str(fee)}


def test_settle_from_fills():
    r = rec(state="open", placed_ms=100)                  # limit 100, sl 98, target 104
    fills = [_fill(50, "Open Long", 99, 1), _fill(150, "Open Long", 100, 1),
             _fill(300, "Close Long", 104, 1, pnl=4.0), _fill(310, "Open Long", 1, 1, coin="SOL")]
    got = sl.settle(fills, r)
    assert got == {"fill_price": 100.0, "filled_ms": 150, "exit_price": 104.0, "closed_ms": 300,
                   "pnl_usd": 3.98, "fees_usd": 0.02, "exit_reason": "target"}
    be = sl.settle([_fill(150, "Open Long", 100, 1), _fill(300, "Close Long", 100.1, 1, 0.1)], r)
    assert be["exit_reason"] == "breakeven"
    stop = sl.settle([_fill(150, "Open Long", 100, 1), _fill(300, "Close Long", 97.9, 1, -2.1)], r)
    assert stop["exit_reason"] == "stop" and stop["pnl_usd"] == -2.12
    assert sl.settle([_fill(150, "Open Long", 100, 1)], r, timed_out=True)["exit_reason"] == "timeout"
    assert sl.settle([], r) is None


def test_store_summary_and_quiet_without_db(monkeypatch):
    import scalp_store
    rows = [{"status": "CLOSED", "pnl_usd": 2.0, "exit_reason": "target", "filled_at": "x"},
            {"status": "CLOSED", "pnl_usd": -1.0, "exit_reason": "stop", "filled_at": "x"},
            {"status": "CANCELLED"}, {"status": "PENDING"}]
    sm = scalp_store.summary(rows)
    assert sm["placed"] == 4 and sm["closed"] == 2 and sm["win_rate_pct"] == 50.0
    assert sm["pnl_usd"] == 1.0 and sm["pf"] == 2.0 and sm["cancelled"] == 1 and sm["open"] == 1
    assert sm["by_reason"]["target"] == 1 and sm["by_reason"]["stop"] == 1
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert scalp_store.recent("test") == [] and scalp_store.placed("test", {}) is False


def test_drop_records_the_close(app_mod, hl_fake, monkeypatch):
    import hl_account
    import scalp_store
    seen = []
    monkeypatch.setattr(scalp_store, "closed", lambda env, r, **kw: seen.append(kw["result"]))
    app_mod._scalp_save({"ETH": rec(state="open", placed_ms=0, opened_ms=0, slot_ms=1)})
    fills = [_fill(10, "Open Long", 100, 1), _fill(20, "Close Long", 104, 1, pnl=4.0)]
    monkeypatch.setattr(hl_account, "_post_info", lambda body, **k:
                        fills if body.get("type") == "userFills" else [])
    app_mod._scalp_hl([], H)
    assert seen and seen[0]["exit_reason"] == "target"
    assert any("ETH closed at target" in t for t in app_mod._sent)


def test_size_plan_risk_and_market_cap_leverage(monkeypatch):
    p = sl.size_plan(100, 99.6, 2e12)                     # BTC-like: 0.4% stop
    assert p == {"notional_usd": 250.0, "leverage": 10, "stop_pct": 0.4, "cap": 20}
    assert sl.size_plan(100, 99, 2e10)["notional_usd"] == 100.0            # 1% stop
    assert sl.size_plan(100, 99.9, 2e10) == {"notional_usd": 250.0, "leverage": 10,
                                             "stop_pct": 0.2, "cap": 10}   # floor 0.2%, cap
    assert sl.size_plan(1, 0.99, 5e8, hl_max=3)["leverage"] == 3
    assert [sl.lev_cap(x) for x in (2e11, 5e10, 5e9, 5e8, 1e8, None)] == [20, 10, 7, 5, 3, 7]
    monkeypatch.setenv("SCALP_RISK_USD", "2")
    assert sl.size_plan(100, 99, 2e10)["notional_usd"] == 200.0
    assert sl.max_exposure_usd() == 100_000.0         # margin is the real limit now


def test_scalp_exposure_cap(app_mod, hl_fake, monkeypatch):
    monkeypatch.setenv("SCALP_MAX_EXPOSURE_USD", "30")
    app_mod._scalp_save({"SOL": rec(coin="SOL", symbol="SOL", notional_usd=20.0, oid=9)})
    hl_fake["orders"] = [{"oid": 9, "coin": "SOL"}]
    out = app_mod._scalp_hl([_setup("ETH")], H)
    assert out["results"][0]["reason"] == "MAX_EXPOSURE"



def padded():
    """240 flat candles, then the sweep -> FVG (gap completed at +18) and a
    candle closing at 103 (the swing structure gives R:R ~2 from there)."""
    flat = [b(i, 102, 102.2, 101.8, 102) for i in range(240)]
    tail = setup_bars() + [b(19, 104, 104.5, 102.8, 103)]
    return flat + [{**x, "timestamp": x["timestamp"] + 240 * M} for x in tail]


NOW_B = (240 + 20) * M + 60_000


def test_blend_engine_triggers_and_sweep_only_adds_strength(monkeypatch):
    bars = padded()
    read = lambda s_: (lambda w, tf, sym: {"direction": "LONG", "strength": s_})   # noqa: E731
    got = sl.blend_signal(bars, "ETH", read(68), now_ms=NOW_B)       # 68 + 10 sweep bonus
    assert got["kind"] == "engine" and got["strength"] == 78 and got["sweep_bonus"] == 10
    assert got["entry"] == 103 and got["target"] == 110 and got["rr"] >= 1.5
    assert sl.blend_signal(bars, "ETH", read(60), now_ms=NOW_B) is None          # 70 < 75
    alone = sl.blend_signal(bars[:-6] + [{**bars[-1], "timestamp": bars[-7]["timestamp"] + M}],
                            "ETH", read(80), now_ms=bars[-7]["timestamp"] + 2 * M + 60_000)
    assert alone is None or alone["sweep_bonus"] == 0                             # no setup needed
    assert sl.blend_signal(bars, "ETH", read(90), now_ms=NOW_B + M) is None      # stale
    assert sl.mode() == "blend"
    monkeypatch.setenv("SCALP_MODE", "sweep_fvg")
    assert sl.mode() == "sweep_fvg"


@pytest.mark.parametrize("injected", [False, True])
def test_blend_run_alerts_engine_scalps(app_mod, monkeypatch, injected):
    calls = []
    received = []
    def book(s, now, **kw):
        calls.append(s)
        received.append(kw)
        return {"ran": False}
    monkeypatch.setattr(app_mod, "_scalp_hl", book)
    h1 = hourly_window(NOW_B)
    fetch = lambda sym, iv: padded() if iv == "15m" else h1                          # noqa: E731
    read = lambda w, tf, s: {"direction": "LONG", "strength": 80} if s == "ETH" else {}  # noqa
    pilot = object()
    kwargs = {"observation_pilot": pilot} if injected else {}
    out = app_mod._scalp_run(NOW_B, fetch_fn=fetch, read_fn=read, **kwargs)
    assert out["new"] == 1 and calls[0][0]["kind"] == "engine"
    assert "15m 80 + sweep 10 + 1H 5 = 95" in app_mod._sent[0]
    if injected:
        assert received[0]["observation_pilot"] is pilot
    else:
        assert "observation_pilot" not in received[0]


def _h1_bars(trend: bool):
    """1H candles: a steady climb (ADX high) or a back-and-forth range (ADX low)."""
    out = []
    for k in range(sl.H1_WINDOW):
        c = 100 + 2 * k if trend else 100 + (1 if k % 2 else -1)
        out.append({"timestamp": k * H, "open": c, "high": c + 0.5, "low": c - 0.5,
                    "close": c, "volume": 1.0})
    return out


def test_no_adx_filter_in_the_live_book(app_mod, monkeypatch):
    # Removed (owner's call, Oct 30): a ranging coin's signal still trades.
    assert not hasattr(sl, "adx_block") and not hasattr(sl, "min_adx")
    monkeypatch.setenv("SCALP_MIN_ADX", "25")                       # no longer read
    calls = []
    monkeypatch.setattr(app_mod, "_scalp_hl", lambda s, now, **kw: calls.append(s) or {"ran": False})
    fetch = lambda sym, iv: padded() if iv == "15m" else _h1_bars(False)            # noqa: E731
    read = lambda w, tf, s: {"direction": "LONG", "strength": 80} if s == "ETH" else {}  # noqa
    out = app_mod._scalp_run(NOW_B, fetch_fn=fetch, read_fn=read)
    assert out["new"] == 1 and not any("ADX" in r for r in out["rejected"])


@pytest.mark.parametrize("pilot_mode", [None, "claimed", "duplicate", "claim_failed", "wrong_scope"])
def test_engine_scalp_opens_at_market_risk_sized(app_mod, hl_fake, monkeypatch, pilot_mode):
    import hl_autoexec
    seen = {}

    def execute(signals, **kw):
        seen.update(sig=signals[0], cfg=kw["cfg"], observed="open_fn" in kw)
        return {"results": [{"ok": True, "coin": "ETH", "mark_px": 103.1, "size": 2.4,
                             "notional_usd": 247.4, "exits": {"sl": STOP_OK}, "sl_ack": "accepted", "exits_ok": True}]}
    monkeypatch.setattr(hl_autoexec, "execute", execute)
    import hl_account
    monkeypatch.setattr(hl_account, "all_mids", lambda env=None: {"ETH": "103"})
    setup = {"kind": "engine", "symbol": "ETH", "direction": "LONG", "strength": 80.0,
             "engine_strength": 80.0, "sweep_bonus": 0.0, "entry": 103.0, "limit": 103.0,
             "sl": 102.6, "target": 104.0, "rr": 2.5, "slot_ms": 7, "quality": GOOD_Q}
    kwargs = {}
    reports = []
    if pilot_mode is not None:
        from datetime import datetime, timedelta, timezone
        from unittest.mock import Mock
        import hashlib
        import deploy_context
        import kv
        from scalp_observation_pilot import PilotCaller, PilotScope
        address = "0x" + "1" * 40
        monkeypatch.setattr(hl_account, "account_address", lambda: address)
        monkeypatch.setattr(hl_account, "account_state", lambda: dict(
            configured=True, env="testnet", address=address,
            open_positions=[], withdrawable_usd=1000, account_value_usd=1000))
        monkeypatch.setattr(deploy_context, "environment", lambda: "research")
        claim = Mock(return_value=pilot_mode != "duplicate")
        if pilot_mode == "claim_failed":
            claim.side_effect = TimeoutError("synthetic claim failure")
        monkeypatch.setattr(kv, "claim_durable", claim)
        now = datetime.now(timezone.utc)
        scope = PilotScope("research", hashlib.sha256(address.encode()).hexdigest(),
                           "SOL" if pilot_mode == "wrong_scope" else "ETH", 7,
                           now, now + timedelta(hours=1))
        engine = Mock()
        kwargs["observation_pilot"] = PilotCaller(
            scope=scope, engine=engine, clock=lambda: now, report=reports.append)
    out = app_mod._scalp_hl([setup], H, **kwargs)
    assert seen["sig"]["tp1"] == 104.0 and seen["sig"]["sl"] == 102.6 and seen["sig"]["entry"] == 103
    # $1 / 0.39% stop -> ~$256, capped at $25 x 10 = $250, rounded to the lot size
    assert 240 < seen["cfg"]["notional_usd"] <= 250 and seen["cfg"]["leverage"] == 10
    recs = app_mod._scalp_records()
    assert recs["ETH"]["state"] == "open" and recs["ETH"]["kind"] == "engine"
    assert any("opened ETH LONG 80 at market ($247 at 10x" in t for t in app_mod._sent)
    assert out["results"][0]["ok"]
    assert seen["observed"] is (pilot_mode == "claimed")
    if pilot_mode is not None:
        engine.begin.assert_not_called()  # Synthetic executor emitted no events.
        assert len(reports) == 1
        assert reports[0]["admission"] == {
            "claimed": "CLAIMED", "duplicate": "DUPLICATE",
            "claim_failed": "ADMISSION_FAILED", "wrong_scope": "OUT_OF_SCOPE"}[pilot_mode]
        assert claim.call_count == (0 if pilot_mode == "wrong_scope" else 1)


@pytest.mark.parametrize("path", ["blocked", "held", "limit", "disarmed", "mainnet", "managed", "flip"])
def test_book_never_offers_ineligible_or_limit_entries_to_pilot(app_mod, hl_fake, monkeypatch, path):
    from unittest.mock import Mock
    import hl_account
    import hl_execution
    pilot = Mock()
    setup = _setup("ETH") | dict(kind="engine", entry=10, strength=80)
    if path == "blocked":
        monkeypatch.setattr(app_mod, "_scalp_gate", lambda *a, **kw: ("SYNTHETIC_BLOCK", {}, None))
    if path == "held":
        hl_fake["positions"] = [dict(coin="ETH", side="long", entry_px=10)]
    if path == "limit":
        setup.pop("kind")
    if path == "disarmed":
        monkeypatch.setattr(hl_execution, "arm_status", lambda: {"armed": False})
    if path == "mainnet":
        monkeypatch.setattr(hl_account, "_env", lambda env=None: "mainnet")
    if path in ("managed", "flip"):
        app_mod._scalp_save({"ETH": rec(state="open", opened_ms=H)})
        hl_fake["positions"] = [dict(coin="ETH", side="long", entry_px=100)]
        if path == "flip":
            setup["direction"] = "SHORT"
        handler = Mock(return_value=dict(ok=False, reason="SYNTHETIC_MANAGEMENT"))
        monkeypatch.setattr(app_mod, "_scalp_flip" if path == "flip" else "_scalp_update", handler)
    result = app_mod._scalp_hl([setup], H, observation_pilot=pilot)
    pilot.run_market.assert_not_called()
    assert result.get("error") is None
    if path == "blocked":
        assert result["results"][0]["reason"] == "SYNTHETIC_BLOCK"
    if path == "held":
        assert result["results"][0]["reason"] == "POSITION_EXISTS"
    if path == "limit":
        assert len(hl_fake["sent"]) == 1
    if path in ("managed", "flip"):
        handler.assert_called_once()



@pytest.mark.parametrize("closed", [True, False])
@pytest.mark.parametrize("flush_fails", [True, False])
def test_capture_flush_follows_emergency_protection(app_mod, monkeypatch, closed, flush_fails):
    import hashlib
    from datetime import datetime, timedelta, timezone
    import hl_account
    import hl_autoexec
    import hl_exchange
    import hl_meta
    import scalp_store
    import scalp_order_observation as observation

    address = "0x" + "1" * 40
    acct = dict(configured=True, env="testnet", address=address)
    monkeypatch.setattr(hl_account, "account_address", lambda: address)
    monkeypatch.setattr(hl_account, "_env", lambda *args: "testnet")
    monkeypatch.setattr(hl_meta, "resolve_coin", lambda *args: "ETH")
    monkeypatch.setattr(app_mod, "_scalp_size", lambda *a, **kw:
                        ({"notional_usd": 20, "leverage": 2, "scalp_free_usd": 100}, None))
    monkeypatch.setattr(hl_exchange, "caps", lambda: {})
    order = []
    monkeypatch.setattr(observation, "order_wrappers", lambda **kw:
                        (lambda: kw["sink"]({"phase": "INTENT"}), lambda: None))
    def execute(*args, **kwargs):
        kwargs["open_fn"]()
        order.append("opening_and_exits")
        return {"results": [{"ok": True, "exits_ok": False, "size": 1}]}
    monkeypatch.setattr(hl_autoexec, "execute", execute)
    monkeypatch.setattr(scalp_store, "placed", lambda *a, **kw: None)
    monkeypatch.setattr(scalp_store, "closed", lambda *a, **kw: order.append("closed_record"))
    monkeypatch.setattr(hl_exchange, "send_market_close",
                        lambda *a: order.append("emergency_close") or {})
    monkeypatch.setattr(hl_exchange, "order_accepted", lambda result: (closed, None))
    monkeypatch.setattr(app_mod, "_scalp_left_open", lambda coin: 0)
    monkeypatch.setattr(app_mod, "_scalp_audit", lambda event: order.append("protection_audit"))
    now = datetime.now(timezone.utc)
    def flush(batch):
        order.append("flush")
        if flush_fails:
            raise RuntimeError("synthetic persistence failure")
    capture = observation.BufferedCapture(flush=flush,
        environment="research", account_hash=hashlib.sha256(address.encode()).hexdigest(),
        symbol="ETH", slot_ms=7, starts_at=now, ends_at=now+timedelta(hours=1))
    setup = dict(symbol="ETH", direction="LONG", strength=80, entry=100,
                 sl=99, target=102, slot_ms=7)
    result = app_mod._scalp_market(
        setup, acct=acct, table={}, recs={}, now_ms=8,
        observation_capture=capture)
    assert result["reason"] == ("UNPROTECTED_CLOSED" if closed else "UNPROTECTED_OPEN")
    assert order[-1] == "flush"
    assert order.index("emergency_close") < order.index("protection_audit") < order.index("flush")
    assert capture.flush_status == ("FAILED" if flush_fails else "FLUSHED")


def test_blend_1h_is_points_not_a_gate():
    bars = padded()
    h1 = hourly_window(NOW_B)

    def read(s15, h1dir):
        return lambda w, tf, sym: {"direction": h1dir if tf == "1H" else "LONG",
                                   "strength": s15}
    got, why = sl.blend(bars, "ETH", read(62, "LONG"), now_ms=NOW_B, h1_fn=lambda: h1)
    assert got["strength"] == 77 and got["h1_points"] == 5 and why is None   # 62 + 10 + 5
    got, _ = sl.blend(bars, "ETH", read(72, "SHORT"), now_ms=NOW_B, h1_fn=lambda: h1)
    assert got["strength"] == 77 and got["h1_points"] == -5      # 72 + 10 - 5
    got, why = sl.blend(bars, "ETH", read(68, "SHORT"), now_ms=NOW_B, h1_fn=lambda: h1)
    assert got is None and why == "ETH LONG: 15m 68 + sweep 10 - 1H 5 = 73 < 75"
    got, _ = sl.blend(bars, "ETH", read(75, "SHORT"), now_ms=NOW_B, h1_fn=lambda: h1)
    assert got and got["strength"] == 80                      # 1H against still trades
    got, why = sl.blend(bars, "ETH", read(55, "NEUTRAL"), now_ms=NOW_B, h1_fn=lambda: h1)
    assert got is None and why == "ETH LONG: 15m 55 + sweep 10 = 65 < 75"
    calls = []
    sl.blend(bars, "ETH", read(40, "LONG"), now_ms=NOW_B, h1_fn=lambda: calls.append(1) or h1)
    assert calls == []                                        # can't reach 75: 1H not fetched


def test_blend_without_structure_uses_atr_and_fixed_r(monkeypatch):
    # lows only 0.05% under the close: the swing stop is too tight, so 1.5 x ATR
    flat = [b(i, 100, 100.2, 99.95, 100) for i in range(sl.WINDOW + 5)]
    now = int(flat[-1]["timestamp"]) + M + 60_000
    read = lambda w, tf, s: {"direction": "LONG", "strength": 90}             # noqa: E731
    got, why = sl.blend(flat, "BTC", read, now_ms=now)
    assert why is None and got["exit"] == "ATR stop, 1.5R target" and got["rr"] == 1.5
    assert abs(got["entry"] - got["sl"] - 1.5 * 0.25) < 1e-9               # 1.5 x ATR 0.25
    monkeypatch.setenv("SCALP_MIN_RR", "2")                                 # opt-in filter
    got, why = sl.blend(flat, "BTC", read, now_ms=now)
    assert got is None and "R:R 1.5 < 2" in why
    monkeypatch.setenv("SCALP_TARGET_R", "2")
    got, _ = sl.blend(flat, "BTC", read, now_ms=now)
    assert got["rr"] == 2.0


def test_exits_prefer_the_swing_structure():
    bars = padded()
    ex = sl.exits(bars, len(bars) - 1, "LONG", sl.sweep_fvg.pivots(bars))
    # the sweep's swing low is 3.4% under the close (over the 3% cap): ATR stop
    assert ex["how"] == "ATR stop, swing target" and ex["target"] == 110 and ex["rr"] >= 1.5
    near = bars[:-1] + [b(259, 101, 101.5, 100.4, 101)]                    # swing low 1.5% away
    ex = sl.exits(near, len(near) - 1, "LONG", sl.sweep_fvg.pivots(near))
    assert ex["how"].startswith("swing stop")
    assert sl.min_rr() == 0.0 and sl.target_r() == 1.5


# ── a fresh signal on a running scalp moves its levels ──────────────────────

GOOD_Q = {"ok": True, "reasons": [], "ext_atr": 0.4, "room_r": None, "atr": 0.5}


def _aave(**kw):
    r = {"coin": "AAVE", "symbol": "AAVE", "direction": "SHORT", "state": "open",
         "limit": 144.17, "sl": 145.483, "target": 142.201, "slot_ms": 1}
    r.update(kw)
    return r


AAVE_POS = [{"coin": "AAVE", "side": "short", "size": "0.75", "entry_px": 144.17}]
AAVE_ORDERS = [{"coin": "AAVE", "oid": 1, "reduceOnly": True, "isTrigger": True,
                "orderType": "Stop Market", "triggerPx": "145.483"},
               {"coin": "AAVE", "oid": 2, "reduceOnly": True, "isTrigger": False,
                "orderType": "Limit", "limitPx": "142.201"}]


def test_plan_update_moves_the_target_and_never_widens_the_stop():
    new = {"direction": "SHORT", "sl": 145.483, "target": 142.076}
    p = sl.plan_update(_aave(), new, AAVE_POS, AAVE_ORDERS, 144.1)
    # one TP -> two: the old one closes 50%, the new one the rest
    assert p["tp_ladder"] == [(142.201, 0.375), (142.076, 0.375)] and p["cancel_tp"] == [2]
    assert p["new_sl"] is None and p["cancel_sl"] == []                    # same stop: kept
    wider = sl.plan_update(_aave(), {**new, "sl": 146.0}, AAVE_POS, AAVE_ORDERS, 144.1)
    assert wider["new_sl"] is None and wider["kept_sl"] == 146.0
    tighter = sl.plan_update(_aave(), {**new, "sl": 145.0}, AAVE_POS, AAVE_ORDERS, 144.1)
    assert tighter["new_sl"] == 145.0 and tighter["cancel_sl"] == [1]
    assert sl.plan_update(_aave(), {**new, "direction": "LONG"}, AAVE_POS, AAVE_ORDERS,
                          144.1) is None                                   # opposite: ignored
    assert sl.plan_update(_aave(), {**new, "target": 142.2}, AAVE_POS, AAVE_ORDERS,
                          144.1) is None                                   # same levels
    assert sl.plan_update(_aave(state="pending"), new, AAVE_POS, AAVE_ORDERS, 144.1) is None
    # a stop at entry (the 1R break-even) is never loosened back
    be = [{**AAVE_ORDERS[0], "triggerPx": "144.17"}, AAVE_ORDERS[1]]
    assert sl.plan_update(_aave(), {**new, "sl": 145.0}, AAVE_POS, be, 143.0)["new_sl"] is None


@pytest.mark.parametrize("margin_timeout", [False, True])
def test_running_scalp_gets_new_levels_on_hl(app_mod, hl_fake, monkeypatch, margin_timeout):
    import hl_account
    if margin_timeout:
        def timeout(state):
            raise TimeoutError
        monkeypatch.setattr(hl_account, "scalp_testnet_free_usd", timeout)
    import hl_exchange
    calls = []
    monkeypatch.setattr(hl_exchange, "send_stop", lambda coin, buy, size, px, cloid=None,
                        env=None: calls.append(("sl", coin, buy, size, px)) or STOP_OK)
    monkeypatch.setattr(hl_exchange, "send_take_profit", lambda coin, buy, size, px, cloid=None,
                        env=None: calls.append(("tp", coin, buy, size, px)) or {"status": "ok"})
    monkeypatch.setattr(hl_account, "all_mids", lambda env=None: {"AAVE": "144.1"})
    hl_fake["positions"] = AAVE_POS
    hl_fake["orders"] = AAVE_ORDERS
    import hl_meta
    monkeypatch.setattr(hl_meta, "asset_table", lambda env=None: {
        "AAVE": {"sz_decimals": 2, "max_leverage": 10, "asset_id": 1}})
    app_mod._scalp_save({"AAVE": _aave(opened_ms=0, placed_ms=0)})
    setup = {"kind": "engine", "symbol": "AAVE", "direction": "SHORT", "strength": 83.0,
             "entry": 144.12, "limit": 144.12, "sl": 145.0, "target": 142.076, "rr": 1.5,
             "slot_ms": 9}
    out = app_mod._scalp_hl([setup], 2 * H)
    assert calls == [("sl", "AAVE", True, 0.75, 145.0), ("tp", "AAVE", True, 0.37, 142.2),
                     ("tp", "AAVE", True, 0.38, 142.08)]
    assert sorted(hl_fake["cancelled"]) == [("AAVE", 1), ("AAVE", 2)]
    assert out["results"][0]["ok"]
    assert "TP ladder TP1 142.2 (49%), TP2 142.08 (51%)" in out["results"][0]["updated"]
    assert app_mod._scalp_records()["AAVE"]["target"] == 142.08
    assert any(t.startswith("🪤 scalp book (testnet): updated AAVE SHORT") for t in app_mod._sent)


def test_opposite_signal_flips_the_scalp(app_mod, hl_fake, monkeypatch):
    import hl_account
    import hl_autoexec
    import hl_meta
    monkeypatch.setattr(hl_meta, "asset_table", lambda env=None: {
        "AAVE": {"sz_decimals": 2, "max_leverage": 10, "asset_id": 1}})
    monkeypatch.setattr(hl_account, "all_mids", lambda env=None: {"AAVE": "144.1"})
    hl_fake["positions"] = AAVE_POS
    hl_fake["orders"] = AAVE_ORDERS
    seen = {}

    def execute(signals, **kw):
        seen.update(sig=signals[0], acct=kw["account_state"], orders=kw["open_orders"])
        return {"results": [{"ok": True, "coin": "AAVE", "mark_px": 144.1, "size": 0.8,
                             "notional_usd": 115.3, "exits": {"sl": STOP_OK}, "sl_ack": "accepted", "exits_ok": True}]}
    monkeypatch.setattr(hl_autoexec, "execute", execute)
    app_mod._scalp_save({"AAVE": _aave(opened_ms=0, placed_ms=0)})
    long_ = {"kind": "engine", "symbol": "AAVE", "direction": "LONG", "strength": 88.0,
             "entry": 144.1, "limit": 144.1, "sl": 143.2, "target": 145.5, "rr": 1.55,
             "slot_ms": 9, "quality": GOOD_Q}
    out = app_mod._scalp_hl([long_], 2 * H)
    assert hl_fake["closed"] == ["AAVE"]                                  # old SHORT closed
    assert sorted(hl_fake["cancelled"]) == [("AAVE", 1), ("AAVE", 2)]     # its exits gone
    assert seen["sig"]["direction"] == "LONG" and seen["acct"]["open_positions"] == []
    assert seen["orders"] == []
    assert app_mod._scalp_records()["AAVE"]["direction"] == "LONG"
    assert out["results"][0]["flipped"]
    assert any("closed AAVE SHORT on an opposite signal" in t and "opened AAVE LONG 88" in t
               for t in app_mod._sent)
    assert any(k.startswith("scalp:flipped:") and k.endswith(":AAVE") for k in app_mod._mem)


def _flip_setup(app_mod, hl_fake, monkeypatch, opened):
    import hl_account
    import hl_autoexec
    import hl_meta
    monkeypatch.setattr(hl_meta, "asset_table", lambda env=None: {
        "AAVE": {"sz_decimals": 2, "max_leverage": 10, "asset_id": 1}})
    monkeypatch.setattr(hl_account, "all_mids", lambda env=None: {"AAVE": "144.1"})
    monkeypatch.setattr(hl_autoexec, "execute", lambda signals, **kw: opened.append(signals) or {
        "results": [{"ok": True, "coin": "AAVE", "mark_px": 144.1, "size": 0.8,
                     "notional_usd": 115.3, "exits": {"sl": STOP_OK}, "sl_ack": "accepted", "exits_ok": True}]})
    hl_fake["positions"] = AAVE_POS
    hl_fake["orders"] = AAVE_ORDERS
    app_mod._scalp_save({"AAVE": _aave(opened_ms=0, placed_ms=0)})


def _long(strength):
    return {"kind": "engine", "symbol": "AAVE", "direction": "LONG", "strength": strength,
            "entry": 144.1, "limit": 144.1, "sl": 143.2, "target": 145.5, "rr": 1.55,
            "slot_ms": 9, "quality": GOOD_Q}


def test_a_weak_opposite_signal_closes_and_waits(app_mod, hl_fake, monkeypatch):
    opened = []
    _flip_setup(app_mod, hl_fake, monkeypatch, opened)
    out = app_mod._scalp_hl([_long(78.0)], 2 * H)
    assert hl_fake["closed"] == ["AAVE"] and opened == []                # closed, no LONG
    assert "AAVE" not in app_mod._scalp_records()
    r = out["results"][0]
    assert r["ok"] and r["flipped"] is False and "78 is below 85 to flip" in r["note"]


def test_a_partial_close_keeps_the_stop_and_the_record(app_mod, hl_fake, monkeypatch):
    opened = []
    _flip_setup(app_mod, hl_fake, monkeypatch, opened)
    hl_fake["partial_close"] = True                       # thin book: part still open
    out = app_mod._scalp_hl([_long(92.0)], 2 * H)
    r = out["results"][0]
    assert r["reason"] == "FLIP_CLOSE_PARTIAL" and "stop and target were kept" in r["note"]
    assert hl_fake["cancelled"] == [] and opened == []    # exits stay, no new trade
    assert app_mod._scalp_records()["AAVE"]["direction"] == "SHORT"


def test_no_second_flip_within_the_cooldown(app_mod, hl_fake, monkeypatch):
    opened = []
    _flip_setup(app_mod, hl_fake, monkeypatch, opened)
    app_mod._mem[f"scalp:flipped:{app_mod._deploy_env()}:AAVE"] = "1"   # flipped an hour ago
    out = app_mod._scalp_hl([_long(92.0)], 2 * H)
    assert hl_fake["closed"] == ["AAVE"] and opened == []
    assert "flipped within the last 2h" in out["results"][0]["note"]


def test_flip_rules():
    assert sl.flip_block({"strength": 85}, flipped_recently=False) is None
    assert sl.flip_block({"strength": 84.9}, flipped_recently=False)
    assert sl.flip_block({"strength": 95}, flipped_recently=True)
    assert sl.flip_cooldown_ms() == 2 * H


def test_flip_stops_if_the_close_fails(app_mod, hl_fake, monkeypatch):
    import hl_exchange
    import hl_meta
    monkeypatch.setattr(hl_meta, "asset_table", lambda env=None: {
        "AAVE": {"sz_decimals": 2, "max_leverage": 10, "asset_id": 1}})
    monkeypatch.setattr(hl_exchange, "order_accepted", lambda resp: (False, "rejected"))
    hl_fake["positions"] = AAVE_POS
    app_mod._scalp_save({"AAVE": _aave(opened_ms=0, placed_ms=0)})
    long_ = {"kind": "engine", "symbol": "AAVE", "direction": "LONG", "strength": 78.0,
             "entry": 144.1, "limit": 144.1, "sl": 143.2, "target": 145.5, "rr": 1.55,
             "slot_ms": 9}
    out = app_mod._scalp_hl([long_], 2 * H)
    assert out["results"][0]["reason"] == "FLIP_CLOSE_FAILED"
    assert app_mod._scalp_records()["AAVE"]["direction"] == "SHORT"       # kept as it was



def test_tp_ladder_grows_to_three_then_moves_the_furthest():
    # SHORT at mark 100: targets below
    two = sl.tp_ladder([98.0], 97.0, 3.0, 2, long=False, mark=100.0)
    assert two == [(98.0, 1.5), (97.0, 1.5)]
    three = sl.tp_ladder([98.0, 97.0], 96.0, 3.0, 2, long=False, mark=100.0)
    assert three == [(98.0, 1.0), (97.0, 1.0), (96.0, 1.0)]
    odd = sl.tp_ladder([98.0, 97.0], 96.0, 1.0, 2, long=False, mark=100.0)
    assert odd == [(98.0, 0.33), (97.0, 0.33), (96.0, 0.34)]
    moved = sl.tp_ladder([98.0, 97.0, 96.0], 95.0, 3.0, 2, long=False, mark=100.0)
    assert [p for p, _ in moved] == [98.0, 97.0, 95.0]
    assert sl.tp_ladder([98.0, 97.0, 96.0], 96.5, 3.0, 2, long=False, mark=100.0) is None
    closer = sl.tp_ladder([97.0], 98.0, 2.0, 2, long=False, mark=100.0)
    assert [p for p, _ in closer] == [98.0, 97.0]                       # by price, nearest first
    assert sl.tp_ladder([97.0], 97.01, 2.0, 2, long=False, mark=100.0) is None   # same target
    assert sl.tp_ladder([97.0], 101.0, 2.0, 2, long=False, mark=100.0) is None   # wrong side
    # $10 minimum: a 0.15 position at 100 can't split three ways ($5 each)
    small = sl.tp_ladder([98.0, 97.0], 96.0, 0.15, 2, long=False, mark=100.0)
    assert small == [(96.0, 0.15)]                     # one TP for all: the furthest


# ── adding to a running scalp ───────────────────────────────────────────────

def test_plan_add_rules(monkeypatch):
    monkeypatch.setenv("SCALP_MAX_ADDS", "2")            # off by default since Nov 2026
    st = sl.exit_state(_aave(), AAVE_POS, AAVE_ORDERS, 144.5)      # SHORT, avg 144.17
    assert st["cur_sl"] == 145.483 and st["cur_tps"] == [142.201] and st["size"] == 0.75
    new = {"direction": "SHORT", "sl": 145.483, "target": 142.076}
    # Default (owner, Nov 2): add only while the scalp is 0.2%+ in profit.
    assert sl.add_mode() == "favourable"
    assert sl.plan_add(_aave(), new, st, 144.5) is None              # losing 0.23%: no add
    nearly = sl.exit_state(_aave(), AAVE_POS, AAVE_ORDERS, 144.0)
    assert sl.plan_add(_aave(), new, nearly, 144.0) is None          # only 0.12% in profit
    profit = sl.exit_state(_aave(), AAVE_POS, AAVE_ORDERS, 143.0)    # SHORT 0.81% in profit
    assert sl.plan_add(_aave(), new, profit, 143.0) == {"stop": 145.483}
    assert sl.plan_add(_aave(), {**new, "sl": 145.2}, profit, 143.0) == {"stop": 145.2}  # tighter
    assert sl.plan_add(_aave(), {**new, "sl": 146.0}, profit, 143.0) == {"stop": 145.483}  # never wider
    assert sl.plan_add(_aave(adds=1), new, profit, 143.0) == {"stop": 145.483}  # second add
    assert sl.plan_add(_aave(adds=2), new, profit, 143.0) is None    # two adds already
    assert sl.plan_add(_aave(), {**new, "direction": "LONG"}, profit, 143.0) is None
    assert sl.add_price_ok(100.0, 100.25, True) and not sl.add_price_ok(100.0, 100.1, True)
    assert sl.add_price_ok(100.0, 99.75, False) and not sl.add_price_ok(100.0, 100.5, False)
    # "any": the Oct 30 rule, at any price on the right side of the stop
    monkeypatch.setenv("SCALP_ADD_WHEN", "any")
    assert sl.plan_add(_aave(), new, st, 144.5) == {"stop": 145.483}
    assert sl.plan_add(_aave(), new, st, 145.6) is None              # past the stop
    # "better": averaging down only (also SCALP_ADD_ONLY_BETTER=1)
    monkeypatch.delenv("SCALP_ADD_WHEN")
    monkeypatch.setenv("SCALP_ADD_ONLY_BETTER", "1")
    assert sl.add_mode() == "better"
    worse = sl.exit_state(_aave(), AAVE_POS, AAVE_ORDERS, 144.2)
    assert sl.plan_add(_aave(), new, worse, 144.2) is None           # only 0.02% better
    assert sl.plan_add(_aave(), new, st, 144.5) == {"stop": 145.483}
    assert sl.plan_add(_aave(), new, profit, 143.0) is None
    monkeypatch.setenv("SCALP_MAX_ADDS", "0")
    assert sl.plan_add(_aave(), new, st, 144.5) is None


def test_add_averages_in_and_relays_the_exits(app_mod, hl_fake, monkeypatch):
    monkeypatch.setenv("SCALP_ADD_WHEN", "any")        # the add mechanics, at a losing price
    import hl_account
    import hl_exchange
    import hl_meta
    calls = []
    monkeypatch.setattr(hl_meta, "asset_table", lambda env=None: {
        "AAVE": {"sz_decimals": 2, "max_leverage": 10, "asset_id": 1}})
    monkeypatch.setattr(hl_account, "all_mids", lambda env=None: {"AAVE": "144.5"})
    monkeypatch.setattr(app_mod.client, "get_market_cap", lambda pair: 4e9)
    monkeypatch.setenv("SCALP_MAX_ADDS", "2")          # adds are off by default (Nov 2026)
    pos = [dict(AAVE_POS[0])]

    def _open(coin, buy, size, cloid, env=None, leverage=None):
        calls.append(("open", coin, buy, size))
        pos[0]["size"] = str(round(float(pos[0]["size"]) + size, 8))   # the add fills
        return {"status": "ok"}
    monkeypatch.setattr(hl_exchange, "send_market_open", _open)
    monkeypatch.setattr(hl_exchange, "send_stop", lambda coin, buy, size, px, cloid=None,
                        env=None: calls.append(("sl", coin, buy, size, px)) or STOP_OK)
    monkeypatch.setattr(hl_exchange, "send_take_profit", lambda coin, buy, size, px, cloid=None,
                        env=None: calls.append(("tp", coin, buy, size, px)) or {"status": "ok"})
    hl_fake["positions"] = pos
    hl_fake["orders"] = AAVE_ORDERS
    app_mod._scalp_save({"AAVE": _aave(opened_ms=0, placed_ms=0, notional_usd=108.0, reset_since_entry=True)})
    setup = {"kind": "engine", "symbol": "AAVE", "direction": "SHORT", "strength": 83.0,
             "entry": 144.5, "limit": 144.5, "sl": 145.483, "target": 142.076, "rr": 1.5,
             "slot_ms": 9}
    out = app_mod._scalp_hl([setup], 2 * H)
    opens = [c for c in calls if c[0] == "open"]
    assert opens and opens[0][2] is False                               # SHORT add: sell
    add = opens[0][3]
    sls = [c for c in calls if c[0] == "sl"]
    assert sls == [("sl", "AAVE", True, round(0.75 + add, 2), 145.48)]   # whole size
    tps = [c for c in calls if c[0] == "tp"]
    assert [c[4] for c in tps] == [142.2, 142.08] and \
        round(sum(c[3] for c in tps), 2) == round(0.75 + add, 2)         # ladder, whole size
    assert sorted(hl_fake["cancelled"]) == [("AAVE", 1), ("AAVE", 2)]
    rec = app_mod._scalp_records()["AAVE"]
    assert rec["adds"] == 1 and 144.17 < rec["limit"] < 144.5
    assert out["results"][0]["ok"] and any("added to AAVE SHORT" in t and "avg entry 144.17 →"
                                           in t for t in app_mod._sent)



def test_untradeable_coins_are_skipped(monkeypatch):
    monkeypatch.setenv("HYPERLIQUID_ENV", "mainnet")      # 1% there; testnet allows 3% (Dec 1 2026)
    monkeypatch.delenv("SCALP_MAX_BASIS", raising=False)
    table = {"ETH": {}, "HYPE": {}}
    resolve = lambda sym, t: sym if sym in t else None                      # noqa: E731
    assert sl.untradeable("XRP", 2.4, table, {}, resolve) == "not on HL"
    assert sl.untradeable("HYPE", 76.85, table, {"HYPE": "78.78"}, resolve) == "HL price 2.5% off"
    assert sl.untradeable("ETH", 2400, table, {"ETH": "2410"}, resolve) is None    # 0.4%
    assert sl.untradeable("ETH", 2400, None, None, resolve) is None              # unknown: trade
    assert len(sl.SYMBOLS) == 18 and "TAO" in sl.SYMBOLS


def test_run_skips_and_logs_untradeable(app_mod, monkeypatch):
    import hl_account
    import hl_meta
    monkeypatch.setattr(hl_meta, "asset_table", lambda env=None: {"ETH": {}})
    monkeypatch.setattr(hl_account, "all_mids", lambda env=None: {"ETH": "103"})
    monkeypatch.setattr(app_mod, "_scalp_hl", lambda s, now, **kw: {"ran": False})
    h1 = hourly_window(NOW_B)
    fetch = lambda sym, iv: padded() if iv == "15m" else h1                          # noqa
    read = lambda w, tf, s: {"direction": "LONG", "strength": 80}                    # noqa
    out = app_mod._scalp_run(NOW_B, fetch_fn=fetch, read_fn=read)
    assert out["skipped"]["XRP"] == "not on HL" and "ETH" not in out["skipped"]
    assert out["signals"] and all(x.startswith("ETH ") for x in out["signals"])



def test_levels_move_onto_hl_prices():
    s = {"symbol": "BTC", "direction": "SHORT", "entry": 80000.0, "limit": 80000.0,
         "sl": 80250.0, "target": 79625.0}
    got = sl.on_hl_prices(s, 80200.0)                                     # HL 0.25% above
    assert got["basis_pct"] == 0.25 and got["entry"] == 80200.0
    assert abs(got["sl"] - 80250 * 1.0025) < 1e-6 and abs(got["target"] - 79625 * 1.0025) < 1e-6
    assert sl.on_hl_prices(s, None) is s                                   # no HL close


def test_engine_scalp_uses_the_hl_close(app_mod, hl_fake, monkeypatch):
    import hl_autoexec
    seen = {}

    def execute(signals, **kw):
        seen.update(sig=signals[0])
        return {"results": [{"ok": True, "coin": "ETH", "mark_px": 103.3, "size": 2.4,
                             "notional_usd": 247.9, "exits": {"sl": STOP_OK}, "sl_ack": "accepted", "exits_ok": True}]}
    monkeypatch.setattr(hl_autoexec, "execute", execute)
    hl_fake["hl_close"] = 103.25                                           # HL 0.24% above
    import hl_account
    monkeypatch.setattr(hl_account, "all_mids", lambda env=None: {"ETH": "103.3"})
    setup = {"kind": "engine", "symbol": "ETH", "direction": "LONG", "strength": 80.0,
             "engine_strength": 80.0, "sweep_bonus": 0.0, "entry": 103.0, "limit": 103.0,
             "sl": 102.6, "target": 104.0, "rr": 2.5, "slot_ms": 7 * M, "quality": GOOD_Q}
    app_mod._scalp_hl([setup], H)
    k = 103.25 / 103.0
    assert seen["sig"]["entry"] == 103.25                                  # the guard's reference
    assert abs(seen["sig"]["sl"] - 102.6 * k) < 1e-9 and abs(seen["sig"]["tp1"] - 104.0 * k) < 1e-9
    assert any("levels moved +0.24% onto HL's price" in t for t in app_mod._sent)



def test_sweep_setup_shifts_from_its_close_not_its_limit():
    s = {"symbol": "ETH", "direction": "LONG", "limit": 103.0, "sl": 99.4, "target": 110.0,
         "close": 105.5}
    got = sl.on_hl_prices(s, 105.5 * 1.01)
    assert abs(got["limit"] - 103.0 * 1.01) < 1e-9 and got["close"] == 105.5 * 1.01


# ── fixed margin, exits as % of margin (owner, Oct 30; TP2 +20% Nov 1) ──────────────────────

def test_fixed_levels_are_a_share_of_margin():
    assert sl.fixed_margin_usd() == 50
    assert [sl.fixed_leverage(x) for x in (2e12, 5e9, 1e8, None)] == [11, 11, 11, 11]   # every coin
    assert sl.fixed_leverage(2e12, hl_max=3) == 3                         # HL's cap wins
    assert sl.fixed_leverage(2e12, hl_max=50) == 11
    assert "HL's max" in sl.fix_levels({"entry": 100.0, "direction": "LONG"}, 3)["exit"]
    lv = sl.roe_levels(100.0, "LONG", 10)                                  # 10x: 1% = 10%
    assert [round(lv[k], 6) for k in ("sl", "tp1", "tp2")] == [99.0, 101.5, 102.0]
    sv = sl.roe_levels(100.0, "SHORT", 20)
    assert [round(sv[k], 6) for k in ("sl", "tp1", "tp2")] == [100.5, 99.25, 99.0]
    s = sl.fix_levels({"entry": 100.0, "direction": "LONG", "sl": 97, "target": 109}, 10)
    assert (round(s["sl"], 6), round(s["target"], 6)) == (99.0, 101.5)     # one target, +15%
    assert s["fixed"] and s["leverage"] == 10 and s["rr"] == 1.5
    assert "SL -10% / TP +15%" in s["exit"]
    text = sl.message([{**s, "kind": "engine", "symbol": "ETH", "strength": 80,
                        "score_parts": "15m 80", "engine_strength": 80}], auto=True)
    assert "TP 101.5" in text and "$50 margin a scalp" in text


def test_fixed_scalp_opens_50_margin_with_one_target(app_mod, hl_fake, monkeypatch):
    import hl_autoexec
    seen = {}

    def execute(signals, **kw):
        seen.update(sig=signals[0], cfg=kw["cfg"])
        return {"results": [{"ok": True, "coin": "ETH", "mark_px": 100.0, "size": 5.0,
                             "notional_usd": 500.0, "exits": {"sl": STOP_OK}, "sl_ack": "accepted", "exits_ok": True}]}
    monkeypatch.setattr(hl_autoexec, "execute", execute)
    setup = sl.fix_levels({"kind": "engine", "symbol": "ETH", "direction": "LONG",
                           "strength": 80.0, "entry": 100.0, "limit": 100.0, "sl": 97.0,
                           "target": 109.0, "rr": 3.0, "slot_ms": 9, "quality": GOOD_Q}, 10)
    out = app_mod._scalp_hl([setup], 2 * H)
    assert out["results"][0]["ok"]
    assert seen["cfg"]["notional_usd"] == 500.0 and seen["cfg"]["leverage"] == 10   # $50 x 10
    assert round(seen["sig"]["sl"], 6) == 99.0 and round(seen["sig"]["tp1"], 6) == 101.5
    assert seen["sig"]["tp2"] is None                                    # one target, all of it
    assert [round(x, 6) for x in app_mod._scalp_records()["ETH"]["tps"]] == [101.5]


def test_fixed_same_way_signal_adds_50_and_refixes(app_mod, hl_fake, monkeypatch):
    monkeypatch.setenv("SCALP_ADD_WHEN", "any")        # the add mechanics, at a losing price
    import hl_account
    import hl_exchange
    import hl_meta
    calls = []
    monkeypatch.setattr(hl_meta, "asset_table", lambda env=None: {
        "AAVE": {"sz_decimals": 2, "max_leverage": 10, "asset_id": 1}})
    monkeypatch.setattr(hl_account, "all_mids", lambda env=None: {"AAVE": "144.5"})
    monkeypatch.setenv("SCALP_MAX_ADDS", "2")          # adds are off by default (Nov 2026)
    pos = [dict(AAVE_POS[0])]

    def _open(coin, buy, size, cloid, env=None, leverage=None):
        calls.append(("open", size, leverage))
        pos[0]["size"] = str(round(float(pos[0]["size"]) + size, 8))   # the add fills
        return {"status": "ok"}
    monkeypatch.setattr(hl_exchange, "send_market_open", _open)
    monkeypatch.setattr(hl_exchange, "send_stop", lambda coin, buy, size, px, cloid=None,
                        env=None: calls.append(("sl", size, px)) or STOP_OK)
    monkeypatch.setattr(hl_exchange, "send_take_profit", lambda coin, buy, size, px, cloid=None,
                        env=None: calls.append(("tp", size, px)) or {"status": "ok"})
    hl_fake["positions"] = pos
    hl_fake["orders"] = AAVE_ORDERS
    app_mod._scalp_save({"AAVE": _aave(opened_ms=0, placed_ms=0, leverage=10, size=0.75,
                                       notional_usd=108.0, reset_since_entry=True)})
    setup = sl.fix_levels({"kind": "engine", "symbol": "AAVE", "direction": "SHORT",
                           "strength": 83.0, "entry": 144.5, "limit": 144.5, "sl": 146.0,
                           "target": 140.0, "rr": 1.5, "slot_ms": 9}, 10)
    out = app_mod._scalp_hl([setup], 2 * H)
    opens = [c for c in calls if c[0] == "open"]
    assert opens and opens[0][2] == 10                                    # another $50 at 10x
    rec = app_mod._scalp_records()["AAVE"]
    avg = rec["limit"]
    assert rec["adds"] == 1 and 144.17 < avg < 144.5
    # Re-fixed from the higher SHORT average, -10% of margin would be 145.89 -
    # looser than the 145.48 already in place, so the stop stays (never loosened).
    assert rec["sl"] == 145.48 and avg * 1.01 > 145.48
    tp1, tp2 = rec["tps"]                                   # on an add: +15% (half) / +20%
    assert abs(tp1 - avg * 0.985) < 0.02 and abs(tp2 - avg * 0.98) < 0.02
    assert "for the whole size" in out["results"][0]["note"]
    # max adds reached: the levels stay fixed
    app_mod._scalp_save({"AAVE": {**rec, "adds": 2}})
    calls.clear()
    out = app_mod._scalp_hl([{**setup, "slot_ms": 10}], 3 * H)
    assert out["results"][0]["reason"] == "MAX_ADDS" and calls == []


# ── fresh reversal reads: big points at the turn, fading (owner, Oct 31) ────

def test_reversal_reads_fade_as_they_play_out():
    bars = [b(i, 100, 101, 99, 100) for i in range(20)]
    last = bars[-1]["timestamp"]
    a = {"rsi_markers": [{"kind": "oversold_bottom", "bars_ago": 0, "status": "active"},
                         {"kind": "overbought_top", "bars_ago": 3, "status": "active"}],
         "rsi_divergence": {"type": "bullish", "points": {"curr": {"timestamp": last - 6 * M, "rsi": 32}}},
         "fib": {"in_entry_zone": True, "bias": "long", "status": "entry_zone"},
         "sr_zones": {"support": {"dist_pct": -0.2}, "resistance": {"dist_pct": 2.0}}}
    r = sl.reversal_reads(a, bars)
    assert r["LONG"] == {"bottom": 1.0, "divergence": 0.5, "fib": 1.0, "support": 0.75}
    assert r["SHORT"] == {"top": 0.5}                       # 3 of 6 candles: half
    assert sl.reversal_points(r["LONG"]) == 48.8            # (1 + .5 + 1 + .75) x 15
    old = {"rsi_markers": [{"kind": "oversold_bottom", "bars_ago": 6, "status": "active"}],
           "rsi_divergence": {"type": "bullish", "forming": True, "played_out": True},
           "fib": {"in_entry_zone": True, "bias": "long", "status": "void"}}
    assert sl.reversal_reads(old, bars) == {"LONG": {}, "SHORT": {}}   # all played out


def test_blend_adds_reversal_points_and_can_require_one(monkeypatch):
    bars = padded()
    rev = {"LONG": {"bottom": 1.0}, "SHORT": {}}
    read = lambda s_, r: (lambda w, tf, sym: {"direction": "LONG", "strength": s_,  # noqa: E731
                                              "_reversal": r})
    got = sl.blend_signal(bars, "ETH", read(55, rev), now_ms=NOW_B)   # 55 + sweep 10 + bottom 15
    assert got and got["strength"] == 80 and "bottom 15" in got["score_parts"]
    assert not sl.require_reversal()
    assert sl.blend_signal(bars, "ETH", read(90, {}), now_ms=NOW_B)   # all indicators alone: trades
    monkeypatch.setenv("SCALP_REQUIRE_REVERSAL", "on")                  # optional gate
    s, why = sl.blend(bars, "ETH", read(90, {"LONG": {}, "SHORT": {"top": 1.0}}), now_ms=NOW_B)
    assert s is None and "no fresh bottom / top" in why


def test_the_scalp_floor_is_100(monkeypatch):
    monkeypatch.delenv("SCALP_MIN_STRENGTH")
    assert sl.min_strength() == 100
    bars = padded()
    read = lambda s_: (lambda w, tf, sym: {"direction": "LONG", "strength": s_})   # noqa: E731
    assert sl.blend_signal(bars, "ETH", read(89), now_ms=NOW_B) is None          # 89 + 10 = 99
    assert sl.blend_signal(bars, "ETH", read(90), now_ms=NOW_B)["strength"] == 100


def test_the_full_smc_sequence_is_a_20_bonus(monkeypatch):
    import sweep_fvg
    bars = padded()
    read = lambda w, tf, sym: {"direction": "LONG", "strength": 70}               # noqa: E731
    last = len(bars) - 1
    monkeypatch.setattr(sweep_fvg, "smc_setups", lambda b, **kw: [
        {"direction": "LONG", "ready": last - 1}, {"direction": "SHORT", "ready": last}])
    got = sl.blend_signal(bars, "ETH", read, now_ms=NOW_B)
    assert got["strength"] == 90 and got["sweep_bonus"] == 20                     # not 10 + 20
    assert "smc 20" in got["score_parts"]
    monkeypatch.setattr(sweep_fvg, "smc_setups", lambda b, **kw: [
        {"direction": "LONG", "ready": last - 6}])                                # too old
    assert sl.blend_signal(bars, "ETH", read, now_ms=NOW_B)["sweep_bonus"] == 10  # plain sweep


def test_fixed_scalp_adds_only_while_in_profit(app_mod, hl_fake, monkeypatch):
    # Owner, Nov 2: a same-way signal adds $50 only when the scalp is in
    # profit; a losing scalp keeps its size and its levels.
    import hl_account
    import hl_exchange
    import hl_meta
    calls = []
    mid = {"AAVE": "144.5"}
    monkeypatch.setattr(hl_meta, "asset_table", lambda env=None: {
        "AAVE": {"sz_decimals": 2, "max_leverage": 10, "asset_id": 1}})
    monkeypatch.setattr(hl_account, "all_mids", lambda env=None: dict(mid))
    monkeypatch.setenv("SCALP_MAX_ADDS", "2")          # adds are off by default (Nov 2026)
    pos = [dict(AAVE_POS[0])]

    def _open(coin, buy, size, cloid, env=None, leverage=None):
        calls.append(("open", size, leverage))
        pos[0]["size"] = str(round(float(pos[0]["size"]) + size, 8))   # the add fills
        return {"status": "ok"}
    monkeypatch.setattr(hl_exchange, "send_market_open", _open)
    monkeypatch.setattr(hl_exchange, "send_stop", lambda coin, buy, size, px, cloid=None,
                        env=None: calls.append(("sl", size, px)) or STOP_OK)
    monkeypatch.setattr(hl_exchange, "send_take_profit", lambda coin, buy, size, px, cloid=None,
                        env=None: calls.append(("tp", size, px)) or {"status": "ok"})
    hl_fake["positions"] = pos                                       # SHORT avg 144.17
    hl_fake["orders"] = AAVE_ORDERS
    app_mod._scalp_save({"AAVE": _aave(opened_ms=0, placed_ms=0, leverage=10, size=0.75,
                                       notional_usd=108.0, reset_since_entry=True)})
    setup = sl.fix_levels({"kind": "engine", "symbol": "AAVE", "direction": "SHORT",
                           "strength": 100.0, "entry": 144.5, "limit": 144.5, "sl": 146.0,
                           "target": 140.0, "rr": 1.5, "slot_ms": 9}, 10)
    out = app_mod._scalp_hl([setup], 2 * H)                               # losing: 144.5
    assert out["results"][0]["reason"] == "FIXED_LEVELS_KEPT" and calls == []
    assert app_mod._scalp_records()["AAVE"].get("adds", 0) == 0
    mid["AAVE"] = "143.5"                                                 # 0.46% in profit
    out = app_mod._scalp_hl([{**setup, "entry": 143.5, "limit": 143.5, "slot_ms": 10}], 3 * H)
    assert out["results"][0].get("ok") and [c for c in calls if c[0] == "open"]
    assert app_mod._scalp_records()["AAVE"]["adds"] == 1



# Nov 17 2026: the live defaults changed (fixed -10% / +15% exits off, room
# check off, 24h hold, $5 risk). These tests check the mechanisms behind the
# OLD defaults, which can still be switched back on, so they pin them.
@pytest.fixture(autouse=True)
def _pre_nov17_scalp_defaults(monkeypatch):
    monkeypatch.setattr("scalp_live.FIXED_EXITS_RETIRED", False)
    for k, v in (("SCALP_FIXED_MARGIN_USD", "50"), ("SCALP_MIN_ROOM_R", "0.5"),
                 ("SCALP_MAX_HOLD_HOURS", "4"), ("SCALP_RISK_USD", "1")):
        monkeypatch.setenv(k, v)


@pytest.mark.parametrize("mode", ["inactive", "active", "broken"])
def test_pilot_diagnostic_after_book_only(app_mod, monkeypatch, capsys, mode):
    from unittest.mock import Mock
    calls = []

    def book(*args, **kwargs):
        calls.append("book")
        return {"ran": False, "reason": "private"}

    def summary(*args):
        calls.append("diagnostic")
        if mode == "broken":
            raise RuntimeError("private")
        return {"stage": "NO_MATCHING_SETUP"}

    monkeypatch.setattr(app_mod, "_scalp_hl", book)
    monkeypatch.setattr(sl, "SYMBOLS", ())
    pilot = None if mode == "inactive" else Mock(scan_status=summary)
    result = app_mod._scalp_run(NOW_B, observation_pilot=pilot)
    assert calls == (["book"] if pilot is None else ["book", "diagnostic"])
    assert result["scalp_hl"] == {"ran": False, "reason": "private"}
    assert not app_mod._sent
    logs = capsys.readouterr().out
    assert ("[scalp-observation]" in logs) == (mode == "active")
    assert "private" not in logs


def hourly_window(now):
    end = now // H * H
    return [dict(b(i, 1, 1, 1, 1), timestamp=end - (sl.H1_WINDOW - i) * H)
            for i in range(sl.H1_WINDOW)]


@pytest.mark.parametrize("raw", [None, True, "100", -0.1, 100.01, float("nan"),
                                 float("inf"), -float("inf"), [], {}])
def test_invalid_engine_input_cannot_be_promoted_by_context(raw):
    def read(*args):
        return {"direction": "LONG", "strength": raw, "_reversal": {"LONG": {"fib": 1}}}

    setup, why = sl.blend(padded(), "ETH", read, now_ms=NOW_B, floor=100,
                          h1_fn=lambda: pytest.fail("bad base reached hourly scoring"))
    assert setup is None and "INVALID_STRENGTH" in why


@pytest.mark.parametrize("fault", ["stale", "future", "gap", "duplicate", "missing", "short", "error"])
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_untrusted_hour_neither_promotes_nor_penalizes(fault, direction):
    hours = hourly_window(NOW_B)
    if fault in ("stale", "future"):
        for bar in hours:
            bar["timestamp"] += H if fault == "future" else -H
    elif fault == "gap":
        hours[-10]["timestamp"] += 1
    elif fault == "duplicate":
        hours[-3] = hours[-2]
    elif fault == "missing":
        hours[-1].pop("timestamp")
    elif fault == "short":
        hours.pop(0)

    def fetch():
        if fault == "error":
            raise TimeoutError()
        return hours

    def read(win, tf, sym):
        assert tf == "15M"
        return {"direction": "LONG", "strength": 85 if direction == "LONG" else 90}

    setup, why = sl.blend(padded(), "ETH", read, now_ms=NOW_B, floor=100, h1_fn=fetch)
    if direction == "LONG":
        assert setup is None and "95 < 100" in why
    else:
        assert setup["strength"] == 100 and setup["h1_points"] == 0


@pytest.mark.parametrize("offset", [0, M, 2 * M, 3 * M])
def test_last_completed_hour_counts_throughout_hour(offset, monkeypatch):
    monkeypatch.setenv("SCALP_MIN_STRENGTH", "100")
    bars = [dict(x, timestamp=x["timestamp"] + offset) for x in padded()]
    now = NOW_B + offset
    setup, _ = sl.blend(bars, "ETH", lambda *a: {"direction": "LONG", "strength": 85},
                        now_ms=now, h1_fn=lambda: hourly_window(now))
    assert setup["strength"] == 100 and setup["h1_points"] == 5
    assert sl.valid_engine_score(setup)
    assert not sl.valid_engine_score(dict(setup, strength=101))
    assert not sl.valid_engine_score(dict(setup, engine_strength=float("nan")))
    assert not sl.valid_engine_score(dict(setup, score_detail=dict(setup["score_detail"], passes=False)))


def test_deployed_scalp_limits_and_maximum_valid_score(monkeypatch):
    monkeypatch.setenv("SCALP_MIN_STRENGTH", "100")
    monkeypatch.setenv("SCALP_MARGIN_USD", "150")
    monkeypatch.setenv("SCALP_MAX_HOLD_HOURS", "8")
    assert (sl.min_strength(), sl.margin_usd(), sl.max_hold_ms()) == (100, 150, 8 * H)

    def read(*args):
        return {"direction": "LONG", "strength": 100, "_reversal": {"LONG": {"fib": 1}}}

    setup, _ = sl.blend(padded(), "ETH", read, now_ms=NOW_B, h1_fn=lambda: hourly_window(NOW_B))
    assert setup["strength"] == 130 and sl.valid_engine_score(setup)
    assert not sl.valid_engine_score({"strength": 99.99})


@pytest.mark.parametrize("observer", ["scalp_rf_shadow", "scalp_paired_shadow", "scalp_btc_fast_shadow", "scalp_adaptive_shadow"])
def test_rf_failure_after_unlock_does_not_change_book(app_mod, hl_fake, monkeypatch, observer):
    import scalp_rf_shadow
    import scalp_expiry_shadow
    calls = []
    monkeypatch.setattr(app_mod, "_deploy_env", lambda: "production")
    monkeypatch.setattr(app_mod, "_scalp_lock_drop", lambda *a: calls.append("unlock"))
    monkeypatch.setattr(scalp_expiry_shadow, "observe", lambda *a: None)

    def broken(*args):
        calls.append("observe")
        raise TimeoutError()

    monkeypatch.setattr(scalp_rf_shadow, "observe", lambda *a: None)
    monkeypatch.setenv("SCALP_ADAPTIVE_BTC_SHADOW", "1")
    monkeypatch.setenv("SCALP_BTC_FAST_SHADOW", "1")
    monkeypatch.setattr(observer + ".observe", broken)
    out = app_mod._scalp_hl([_setup("ETH")], H)
    assert calls == ["unlock", "observe"]
    assert out["results"][0]["ok"] and "error" not in out
    assert len(hl_fake["sent"]) == 1


def test_rf_would_skip_still_opens_protected_short(app_mod, hl_fake, monkeypatch):
    import hl_autoexec
    import kv
    import scalp_rf_shadow as rf
    import scalp_expiry_shadow
    import scalp_store
    monkeypatch.setenv("VERCEL_ENV", "production")
    monkeypatch.setenv("SCALP_RF_SHADOW", "1")
    monkeypatch.setattr(app_mod, "_deploy_env", lambda: "production")
    monkeypatch.setattr(scalp_expiry_shadow, "observe", lambda *a: None)
    monkeypatch.setattr(scalp_store, "recent", lambda *a, **kw: [])
    monkeypatch.setattr(rf, "probability", lambda x: 0.2)
    monkeypatch.setenv("SCALP_PAIRED_SHADOW", "1")
    original = kv._kv_cmd

    def redis(op, *args, **kw):
        if op == "EVAL" and args[0] == rf.CAS:
            assert "scalp:lock:production" not in app_mod._mem
            app_mod._mem[args[2]] = args[4]
            return 1
        return original(op, *args, **kw)

    monkeypatch.setattr(kv, "_kv_cmd", redis)
    monkeypatch.setattr(hl_autoexec, "execute", lambda *a, **kw: {"results": [
        dict(ok=True, coin="ETH", mark_px=100, size=2, notional_usd=200,
             exits={"sl": STOP_OK}, sl_ack="accepted", exits_ok=True)]})
    setup = dict(kind="engine", symbol="ETH", direction="SHORT", strength=106,
                 engine_strength=81, h1_points=5, entry=100, limit=100, sl=101,
                 target=98, rr=2, slot_ms=H, quality=GOOD_Q,
                 score_detail=dict(base=81, context=dict(points=20), h1=5, final=106,
                                   passes=True, regime=dict(chop=42, adx=23, atr_vs_median=1)))
    monkeypatch.setenv("SCALP_ADAPTIVE_BTC_SHADOW", "1")
    monkeypatch.setenv("SCALP_BTC_FAST_SHADOW", "1")
    bars = [dict(timestamp=H-(5-i)*900000, close=p) for i,p in enumerate([100,99,98,97,98])]
    bars = [dict(timestamp=H-i*900000, close=100) for i in range(97,5,-1)] + bars
    out = app_mod._scalp_hl([setup], H, btc_bars=bars)
    assert out["results"][0]["protection"] == "STOP_CONFIRMED"
    assert app_mod._scalp_records()["ETH"]["state"] == "open"
    assert rf.report("production")["would_skip"] == 1
    with app_mod.app.test_request_context():
        monkeypatch.setattr(app_mod, "_hl_admin_ok", lambda: False)
        assert app_mod.api_scalp_adaptive_shadow()[1] == 401
        assert app_mod.api_scalp_btc_fast_shadow()[1] == 401
        assert app_mod.api_scalp_paired_shadow()[1] == 401
        assert app_mod.api_scalp_rf_shadow()[1] == 401
        monkeypatch.setattr(app_mod, "_hl_admin_ok", lambda: True)
        response, status, headers = app_mod.api_scalp_adaptive_shadow()
        assert status == 200 and headers["Cache-Control"] == "no-store"
        assert response.get_json()["count"] == 1
        response, status, headers = app_mod.api_scalp_btc_fast_shadow()
        assert status == 200 and headers["Cache-Control"] == "no-store"
        assert response.get_json()["would_skip"] == 1
        response, status, headers = app_mod.api_scalp_paired_shadow()
        assert status == 200 and headers["Cache-Control"] == "no-store"
        assert response.get_json()["v1"]["would_skip"] == 1
        response, status, headers = app_mod.api_scalp_rf_shadow()
        assert status == 200 and headers["Cache-Control"] == "no-store"
        assert response.get_json()["count"] == 1


def test_signal_shadow_runs_after_book_and_failure_is_isolated(app_mod, monkeypatch):
    import scalp_signal_shadow
    calls = []
    monkeypatch.setenv("SCALP_MODE", "sweep_fvg")
    monkeypatch.setattr(app_mod, "_scalp_hl",
                        lambda *a, **kw: calls.append("book") or {"ran": False})

    def fail(env, found, kept, new, hl, candles, now):
        calls.append(("observer", hl["ran"], len(candles)))
        raise TimeoutError()

    monkeypatch.setattr(scalp_signal_shadow, "observe", fail)
    result = app_mod._scalp_run(NOW, fetch_fn=lambda *a: [])
    assert result["ok"] and result["scalp_hl"] == {"ran": False}
    assert calls == ["book", ("observer", False, result["coins"])]
    assert not app_mod._sent


def test_signal_shadow_requires_admin(app_mod, monkeypatch):
    import scalp_signal_shadow
    with app_mod.app.test_request_context():
        monkeypatch.setattr(app_mod, "_hl_admin_ok", lambda: False)
        assert app_mod.api_scalp_signal_shadow()[1] == 401
        monkeypatch.setattr(app_mod, "_hl_admin_ok", lambda: True)
        monkeypatch.setattr(scalp_signal_shadow, "report", lambda env: {"hypothetical_only": True})
        response, status, headers = app_mod.api_scalp_signal_shadow()
        assert status == 200 and headers["Cache-Control"] == "no-store"
        assert response.get_json()["hypothetical_only"]
