"""
Hyperliquid order placement gate (Phase 4a). No SDK, no network: open_position
is pure with an injected send_fn. Verifies every guard — disarmed, mainnet
block, per-run + exposure caps, sizing reject, reconcile, exact-once, and
claim-release on send failure — plus the fail-closed execute endpoint.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import hl_exchange as hx                                              # noqa: E402
import hl_meta as hm                                                 # noqa: E402
import hl_execution as hex_                                          # noqa: E402


TABLE = hm._parse_universe({"universe": [
    {"name": "BTC", "szDecimals": 5, "maxLeverage": 40},
    {"name": "ETH", "szDecimals": 4, "maxLeverage": 25},
]})

FUNDED = {"account_value_usd": 100.0, "open_positions": []}
SIG = {"symbol": "BTC", "entry": 60000, "direction": "LONG",
       "id": "sig1", "candle_ts": 1000}


def _arm(monkeypatch, *, env="testnet"):
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "on")
    monkeypatch.delenv("HL_KILL_SWITCH", raising=False)
    monkeypatch.setenv("HYPERLIQUID_ACCOUNT_ADDRESS", "0xABC")
    monkeypatch.setenv("HYPERLIQUID_AGENT_KEY", "0xKEY")
    monkeypatch.setenv("HYPERLIQUID_ENV", env)
    for n in ("HL_TRADE_NOTIONAL_USD", "HL_LEVERAGE", "HL_MAX_ORDERS_PER_RUN",
              "HL_MAX_EXPOSURE_USD", "HL_ALLOW_MAINNET"):
        monkeypatch.delenv(n, raising=False)


class _Sender:
    def __init__(self, raises=False, resp=None):
        self.calls, self.raises = [], raises
        self.resp = resp if resp is not None else {"status": "ok", "oid": 123}
    def __call__(self, coin, is_buy, size, cloid, env, leverage=None):
        self.calls.append((coin, is_buy, size, cloid, env, leverage))
        if self.raises:
            raise RuntimeError("exchange down")
        return self.resp


def _open(monkeypatch, sig=SIG, account=FUNDED, **kw):
    kw.setdefault("table", TABLE)
    kw.setdefault("mark_px", 60000)                # live price for sizing
    kw.setdefault("claim_fn", lambda *a: True)     # claim wins by default
    kw.setdefault("known_fn", lambda *a, **k: False)  # exchange hasn't seen the cloid
    kw.setdefault("send_fn", _Sender())
    kw.setdefault("release_fn", lambda key: None)
    return hx.open_position(sig, account_state=account, **kw)


# ── the gate ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize('direction,side', [('LONG', True), ('SHORT', False)])
def test_open_capture_matches_actual_send_side(monkeypatch, direction, side):
    _arm(monkeypatch)
    signal = {**SIG, 'id': '00000000-0000-0000-0000-000000000001',
              'direction': direction}
    sender, events = _Sender(), []
    result = _open(monkeypatch, sig=signal, send_fn=sender,
                   evidence_observer=events.append)
    assert result['ok'] is True
    assert len(sender.calls) == 1
    assert sender.calls[0][1] is side
    assert [event['phase'] for event in events] == ['INTENT', 'RESPONSE']
    assert all(event['intended_is_buy'] is side for event in events)


def test_disarmed_refuses(monkeypatch):
    for n in ("LIVE_TRADING_ENABLED", "HYPERLIQUID_AGENT_KEY"):
        monkeypatch.delenv(n, raising=False)
    r = _open(monkeypatch)
    assert r["ok"] is False and r["reason"] == "DISARMED"


def test_mainnet_blocked_unless_allowed(monkeypatch):
    _arm(monkeypatch, env="mainnet")               # armed, but mainnet
    r = _open(monkeypatch)
    assert r["ok"] is False and r["reason"] == "MAINNET_NOT_ALLOWED"
    monkeypatch.setenv("HL_ALLOW_MAINNET", "on")   # explicit real-money opt-in
    r2 = _open(monkeypatch)
    assert r2["ok"] is True


def test_per_run_order_cap(monkeypatch):
    _arm(monkeypatch)
    r = _open(monkeypatch, run_order_count=3)       # default cap is 3
    assert r["ok"] is False and r["reason"] == "MAX_ORDERS_PER_RUN"


def test_sizing_reject_propagates(monkeypatch):
    _arm(monkeypatch)
    r = _open(monkeypatch, sig={**SIG, "symbol": "DOGE"})   # not in the table
    assert r["ok"] is False and r["reason"] == "SYMBOL_NOT_ON_HYPERLIQUID"


def test_reconcile_skips_existing_position(monkeypatch):
    _arm(monkeypatch)
    held = {"account_value_usd": 100.0,
            "open_positions": [{"coin": "BTC", "position_value_usd": 30.0}]}
    r = _open(monkeypatch, account=held)
    assert r["ok"] is False and r["reason"] == "POSITION_EXISTS"


def test_exposure_cap(monkeypatch):
    _arm(monkeypatch)
    # $95 already open + $12 new > $100 cap
    hot = {"account_value_usd": 500.0,
           "open_positions": [{"coin": "ETH", "position_value_usd": 95.0}]}
    r = _open(monkeypatch, account=hot)
    assert r["ok"] is False and r["reason"] == "MAX_EXPOSURE"


def test_exact_once_already_placed(monkeypatch):
    _arm(monkeypatch)
    r = _open(monkeypatch, claim_fn=lambda *a: False)   # claim lost → already placed
    assert r["ok"] is False and r["reason"] == "ALREADY_PLACED"


def test_happy_path_sends_signed_open(monkeypatch):
    _arm(monkeypatch)
    sender = _Sender()
    r = _open(monkeypatch, send_fn=sender)
    assert r["ok"] is True and r["coin"] == "BTC" and r["side"] == "buy"
    # $25 default at a 60000 mark: 25/60000 = 0.000416… → floored to BTC's 5 dp.
    assert r["size"] == 0.00041 and r["leverage"] == 3.0
    assert r["notional_usd"] == 24.6
    assert r["mark_px"] == 60000
    assert r["cloid"] == hex_.client_order_id("sig1", "open", 1000)
    coin, is_buy, size, cloid, env, leverage = sender.calls[0]
    assert coin == "BTC" and is_buy is True and size == 0.00041
    assert cloid == r["cloid"] and leverage == 3.0     # planned leverage passed to the sender


def test_short_sends_a_sell(monkeypatch):
    _arm(monkeypatch)
    sender = _Sender()
    _open(monkeypatch, sig={**SIG, "direction": "SHORT"}, send_fn=sender)
    assert sender.calls[0][1] is False              # is_buy False for SHORT


def test_stale_entry_rejected(monkeypatch):
    _arm(monkeypatch)
    # entry $600 while the live mark is $60000 → ~99% off → refuse (mistyped/stale)
    r = _open(monkeypatch, sig={**SIG, "entry": 600}, mark_px=60000)
    assert r["ok"] is False and r["reason"] == "STALE_ENTRY"


def test_no_mark_price_rejected(monkeypatch):
    _arm(monkeypatch)
    r = _open(monkeypatch, mark_px=None, mark_fn=lambda coin, **k: None)
    assert r["ok"] is False and r["reason"] == "NO_MARK_PRICE"


def test_sizes_from_live_mark_not_entry(monkeypatch):
    _arm(monkeypatch)
    sender = _Sender()
    # entry 59,400 (1% off, inside the stale-entry limit) but the live mark is
    # 60,000 → size must come from 60,000
    _open(monkeypatch, sig={**SIG, "entry": 59400}, mark_px=60000, send_fn=sender)
    assert sender.calls[0][2] == 0.00041            # 25 / 60000, not 25 / 59400 (0.00042)


def test_send_failure_releases_the_claim(monkeypatch):
    _arm(monkeypatch)
    released = []
    r = _open(monkeypatch, send_fn=_Sender(raises=True),
              release_fn=lambda key: released.append(key))
    assert r["ok"] is False and r["reason"] == "SEND_FAILED"
    assert released == [hex_.order_ledger_key("sig1", "open", 1000)]   # retry can re-attempt


def test_exchange_rejection_in_200_releases_claim(monkeypatch):
    _arm(monkeypatch)
    released = []
    rejected = {"status": "ok", "response": {"type": "order", "data":
                {"statuses": [{"error": "Insufficient margin to place order"}]}}}
    r = _open(monkeypatch, send_fn=_Sender(resp=rejected),
              release_fn=lambda key: released.append(key))
    assert r["ok"] is False and r["reason"] == "SEND_REJECTED"
    assert "Insufficient margin" in r["detail"]
    assert released == [hex_.order_ledger_key("sig1", "open", 1000)]


# ── order_accepted parsing ───────────────────────────────────────────────────

def test_order_accepted_parsing():
    assert hx.order_accepted({"status": "ok"})[0] is True
    ok_fill = {"status": "ok", "response": {"type": "order", "data":
               {"statuses": [{"filled": {"oid": 1, "totalSz": "0.0002"}}]}}}
    assert hx.order_accepted(ok_fill)[0] is True
    err = {"status": "ok", "response": {"type": "order", "data":
           {"statuses": [{"error": "Order could not immediately match"}]}}}
    assert hx.order_accepted(err)[0] is False
    assert hx.order_accepted({"status": "err", "response": "bad"})[0] is False
    assert hx.order_accepted("nope")[0] is False


# ── leverage: integer only, and a rejected update aborts the order ───────────

def test_caps_leverage_is_integer(monkeypatch):
    monkeypatch.setenv("HL_LEVERAGE", "3.9")            # fractional config
    assert hx.caps()["leverage"] == 3                   # floored to int, so plan == sent
    monkeypatch.setenv("HL_LEVERAGE", "0")
    assert hx.caps()["leverage"] == 1                   # never below 1


def test_action_ok_parsing():
    assert hx.action_ok({"status": "ok"})[0] is True
    ok, detail = hx.action_ok({"status": "err", "response": "onlyIsolated"})
    assert ok is False and "onlyIsolated" in detail
    assert hx.action_ok("nope")[0] is False


class _FakeEx:
    def __init__(self, lev_ok=True):
        self.lev_ok, self.opened = lev_ok, False
    def update_leverage(self, lev, coin, cross):
        return {"status": "ok"} if self.lev_ok else {"status": "err",
                                                     "response": "onlyIsolated"}
    def market_open(self, *a, **k):
        self.opened = True
        return {"status": "ok"}


def test_send_market_open_aborts_on_leverage_rejection(monkeypatch):
    fake = _FakeEx(lev_ok=False)
    monkeypatch.setattr(hx, "_exchange", lambda env=None: fake)
    with pytest.raises(RuntimeError):
        hx.send_market_open("BTC", True, 0.001, "0x" + "0" * 32, None, leverage=3)
    assert fake.opened is False                         # never placed at the wrong leverage


def test_send_market_open_places_when_leverage_ok(monkeypatch):
    fake = _FakeEx(lev_ok=True)
    monkeypatch.setattr(hx, "_exchange", lambda env=None: fake)
    hx.send_market_open("BTC", True, 0.001, "0x" + "0" * 32, None, leverage=3)
    assert fake.opened is True


# ── the execute endpoint: unique default ref, explicit ref stable ───────────

def test_execute_endpoint_default_ref_is_unique(monkeypatch):
    app = _app()
    monkeypatch.setenv("CRON_SECRET", "s3cret")
    import hl_account, hl_exchange
    monkeypatch.setattr(hl_account, "account_state",
                        lambda *a, **k: {"account_value_usd": 100, "open_positions": []})
    seen = []
    monkeypatch.setattr(hl_exchange, "open_position",
                        lambda sig, **k: (seen.append(sig["id"]),
                                          {"ok": False, "reason": "DISARMED"})[1])
    c = app.app.test_client()
    hdr = {"x-cron-secret": "s3cret"}
    c.post("/api/hl/execute?symbol=BTC&entry=60000", headers=hdr)
    c.post("/api/hl/execute?symbol=BTC&entry=60000", headers=hdr)
    assert seen[0] != seen[1] and seen[0].startswith("manual:BTC:")   # unique default
    # an explicit ref stays stable → idempotent retry
    c.post("/api/hl/execute?symbol=BTC&entry=60000&ref=fixed", headers=hdr)
    c.post("/api/hl/execute?symbol=BTC&entry=60000&ref=fixed", headers=hdr)
    assert seen[2] == seen[3] == "fixed"


# ── the execute endpoint ─────────────────────────────────────────────────────

def _app():
    pytest.importorskip("flask")
    import app
    return app


def test_execute_endpoint_requires_internal_auth(monkeypatch):
    app = _app()
    monkeypatch.delenv("CRON_SECRET", raising=False)
    resp = app.app.test_client().post("/api/hl/execute?symbol=BTC&entry=60000")
    assert resp.status_code == 401


def test_execute_endpoint_bad_params(monkeypatch):
    app = _app()
    monkeypatch.setenv("CRON_SECRET", "s3cret")
    resp = app.app.test_client().post("/api/hl/execute?symbol=BTC&entry=0",
                                      headers={"x-cron-secret": "s3cret"})
    assert resp.status_code == 400 and resp.get_json()["error_code"] == "BAD_PARAMS"


def test_execute_endpoint_reports_disarmed(monkeypatch):
    app = _app()
    monkeypatch.setenv("CRON_SECRET", "s3cret")
    for n in ("LIVE_TRADING_ENABLED", "HYPERLIQUID_AGENT_KEY"):
        monkeypatch.delenv(n, raising=False)
    import hl_account
    monkeypatch.setattr(hl_account, "account_state",
                        lambda *a, **k: {"account_value_usd": 0, "open_positions": []})
    resp = app.app.test_client().post("/api/hl/execute?symbol=BTC&entry=60000&direction=LONG",
                                      headers={"x-cron-secret": "s3cret"})
    assert resp.status_code == 200
    assert resp.get_json()["reason"] == "DISARMED"


# ── unified/portfolio-margin: spot USDC backs the perp ───────────────────────

def test_unified_account_spot_counts_as_collateral(monkeypatch):
    # Perps accountValue is 0 but spot USDC backs the perp (unified account) —
    # the order must NOT be rejected for margin; spot is counted as collateral.
    _arm(monkeypatch)
    unified = {"account_value_usd": 0.0, "spot_usdc_usd": 999.0, "open_positions": []}
    sender = _Sender()
    r = _open(monkeypatch, account=unified, send_fn=sender)
    assert r["ok"] is True and r["coin"] == "BTC"
    assert len(sender.calls) == 1


def test_neither_perps_nor_spot_funded_still_rejects(monkeypatch):
    _arm(monkeypatch)
    empty = {"account_value_usd": 0.0, "spot_usdc_usd": 0.0, "open_positions": []}
    r = _open(monkeypatch, account=empty)
    assert r["ok"] is False and r["reason"] == "INSUFFICIENT_MARGIN"



# ── exchange-side exact-once (durable even without a KV store) ───────────────

def test_exchange_already_knows_the_cloid_so_nothing_is_sent(monkeypatch):
    _arm(monkeypatch)
    sender = _Sender()
    claimed = []
    r = _open(monkeypatch, send_fn=sender, known_fn=lambda *a, **k: True,
              claim_fn=lambda *a: claimed.append(a) or True)
    assert r["ok"] is False and r["reason"] == "ALREADY_PLACED" and r["source"] == "exchange"
    assert sender.calls == [] and claimed == []


def test_order_status_lookup_failure_fails_closed(monkeypatch):
    _arm(monkeypatch)
    sender = _Sender()
    r = _open(monkeypatch, send_fn=sender, known_fn=lambda *a, **k: None)
    assert r["reason"] == "ORDER_STATUS_UNAVAILABLE" and sender.calls == []


class _Info:
    def __init__(self, payload=None, fail=False):
        self.payload, self.fail, self.sent = payload, fail, None
    def post(self, url, json=None, timeout=None):
        self.sent = json
        if self.fail:
            raise RuntimeError("down")
        payload = self.payload
        class R:
            def raise_for_status(self): pass
            def json(self): return payload
        return R()


def test_order_known_parses_the_exchange_answer(monkeypatch):
    import hl_account
    monkeypatch.setenv("HYPERLIQUID_ACCOUNT_ADDRESS", "0xABC")
    s = _Info({"status": "order", "order": {"status": "filled"}})
    assert hl_account.order_known("0x" + "a" * 32, session=s) is True
    assert s.sent == {"type": "orderStatus", "user": "0xABC", "oid": "0x" + "a" * 32}
    assert hl_account.order_known("0x1", session=_Info({"status": "unknownOid"})) is False
    assert hl_account.order_known("0x1", session=_Info({"weird": 1})) is None
    assert hl_account.order_known("0x1", session=_Info(fail=True)) is None



# ── stale-entry rule tied to the stop ────────────────────────────────────────

CFG = {"max_entry_deviation": 0.02, "entry_drift_stop_fraction": 0.5}


def test_allowed_drift_is_half_the_stop_distance_capped_at_2pct():
    assert hx.allowed_entry_drift(100, 98, CFG) == pytest.approx(0.01)     # 2% stop → 1%
    assert hx.allowed_entry_drift(100, 90, CFG) == pytest.approx(0.02)     # 10% stop → capped 2%
    assert hx.allowed_entry_drift(100, 103, CFG) == pytest.approx(0.015)   # short: 3% stop → 1.5%
    assert hx.allowed_entry_drift(100, None, CFG) == 0.02                  # no stop → cap
    assert hx.allowed_entry_drift(100, 100, CFG) == 0.02                   # degenerate → cap


def test_entry_inside_the_limit_opens(monkeypatch):
    _arm(monkeypatch)
    # stop 2% away → 1% allowed; live 0.8% off → opens
    r = _open(monkeypatch, sig={**SIG, "entry": 60000, "sl": 58800}, mark_px=60480)
    assert r["ok"] is True


def test_entry_past_half_the_stop_distance_is_refused(monkeypatch):
    _arm(monkeypatch)
    # stop 2% away → 1% allowed; live 1.5% off → STALE_ENTRY with the numbers
    r = _open(monkeypatch, sig={**SIG, "entry": 60000, "sl": 58800}, mark_px=60900)
    assert r["reason"] == "STALE_ENTRY"
    assert r["drift_pct"] == pytest.approx(1.5) and r["allowed_pct"] == pytest.approx(1.0)


def test_wide_stop_is_still_capped_at_2pct(monkeypatch):
    _arm(monkeypatch)
    r = _open(monkeypatch, sig={**SIG, "entry": 60000, "sl": 54000}, mark_px=61500)  # 2.5% off
    assert r["reason"] == "STALE_ENTRY" and r["allowed_pct"] == pytest.approx(2.0)


def test_env_overrides(monkeypatch):
    monkeypatch.setenv("HL_MAX_ENTRY_DEVIATION", "0.03")
    monkeypatch.setenv("HL_ENTRY_DRIFT_STOP_FRACTION", "0.25")
    cfg = hx.caps()
    assert cfg["max_entry_deviation"] == 0.03 and cfg["entry_drift_stop_fraction"] == 0.25


# ── a live/closed trade is never reported as a stale "not opened" ────────────

def test_open_position_wins_over_a_stale_price(monkeypatch):
    # The SUI case: the position is open and price has moved 1.7% since entry.
    # A re-check must say POSITION_EXISTS (silent), not STALE_ENTRY.
    _arm(monkeypatch)
    acct = {**FUNDED, "open_positions": [{"coin": "BTC", "position_value_usd": 25}]}
    r = _open(monkeypatch, sig={**SIG, "sl": 58800}, account=acct, mark_px=61000)
    assert r["reason"] == "POSITION_EXISTS"


def test_already_placed_wins_over_a_stale_price(monkeypatch):
    # The TAO case: TP1 closed half and the trade later closed; a re-check with
    # price far from entry must say ALREADY_PLACED, not STALE_ENTRY.
    _arm(monkeypatch)
    r = _open(monkeypatch, sig={**SIG, "sl": 58800}, mark_px=61500,
              known_fn=lambda *a, **k: True)
    assert r["reason"] == "ALREADY_PLACED" and r["source"] == "exchange"


def test_already_handled_signals_need_no_price_lookup(monkeypatch):
    _arm(monkeypatch)
    r = _open(monkeypatch, mark_px=None, known_fn=lambda *a, **k: True,
              mark_fn=lambda *a, **k: pytest.fail("no price lookup for a placed signal"))
    assert r["reason"] == "ALREADY_PLACED"


@pytest.mark.parametrize("budget,reason", [(None, "MARGIN_UNKNOWN"), (float("nan"), "MARGIN_UNKNOWN"),
                                            (0.01, "INSUFFICIENT_MARGIN"), (541.52792682, None)])
def test_scalp_live_mark_uses_remaining_budget(monkeypatch, budget, reason):
    _arm(monkeypatch)
    sender = _Sender()
    account = dict(account_value_usd=0 if not reason else 1000, open_positions=[])
    result = _open(monkeypatch, account=account, send_fn=sender,
                   cfg={**hx.caps(), "scalp_free_usd": budget})
    assert result.get("reason") == reason
    assert len(sender.calls) == int(reason is None)
