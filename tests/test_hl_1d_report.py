import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import hl_1d_report as rep  # noqa: E402


def test_report_lists_trades_and_record():
    d = {"network": "testnet", "gate": {"ok": True, "reasons": []},
         "record": {"traded": 3, "closed": 2, "win_pct": 50.0, "pnl_usd": -4.5, "avg_r": -0.15, "open": 1,
                    "not_filled": 1},
         "summary": {"open": 1, "pending": 1, "exposure_usd": 120.0},
         "trades": [
             {"coin": "ICP", "direction": "LONG", "state": "closed", "filled_ms": 1764000000000, "pnl_usd": 6.0,
              "r_mult": 0.2, "placed_ms": 1763990000000},
             {"coin": "HBAR", "direction": "SHORT", "state": "closed", "filled_ms": 1764100000000, "pnl_usd": -10.5,
              "r_mult": -0.35},
             {"coin": "SOL", "direction": "LONG", "state": "open", "filled_ms": 1764200000000, "fill_px": 140,
              "sl": 130, "notional_usd": 120.0, "risk_usd": 30},
             {"coin": "ADA", "direction": "LONG", "state": "pending"},
             {"coin": "DOT", "direction": "SHORT", "state": "cancelled", "placed_ms": 1764000000000}]}
    t = rep.render_telegram(d)
    assert "gate on" in t and "PF 0.57" in t
    assert "ICP L $+6.00 +0.20R" in t and "HBAR S $-10.50 -0.35R" in t
    assert "SOL LONG" in t and "ADA LONG" in t and "DOT" in t
    off = rep.render_telegram({**d, "gate": {"ok": False, "reasons": ["HL_1D_EXECUTE is off"]}})
    assert "OFF: HL_1D_EXECUTE is off" in off


def test_empty_book_and_no_secret(monkeypatch):
    assert "Traded record" in rep.render_telegram({})
    monkeypatch.delenv("APP_URL", raising=False)
    assert rep.main([]) == 2


def test_mainnet_status_lines():
    d = {"network": "mainnet", "account": "0xab…cd", "paused": True, "blocked": "PAUSED",
         "gate": {"ok": True, "mode": "test", "reasons": []},
         "config": {"risk_usd": 10.0, "leverage": 5, "max_exposure_usd": 5000.0, "daily_loss_usd": 30.0},
         "loss_24h_usd": 0, "record": {}, "summary": {}, "trades": []}
    t = rep.render_telegram(d)
    assert "1D book (mainnet)" in t and "gate on" in t
    assert "Switch: test · account 0xab…cd · trading OFF (dashboard) · new trades blocked: PAUSED" in t
    assert "risk $10.0 · 5x" in t and "daily loss stop $30.0" in t


def test_live_account_line():
    base = {"record": {}, "summary": {}, "trades": []}
    t = rep.render_telegram({**base, "live": {"configured": True, "account_value_usd": 512.3, "withdrawable_usd": 500,
                                              "unrealized_pnl_usd": -1.2, "positions": [{}]}})
    assert "value $512.30 · withdrawable $500.00 · open P&L $-1.20 · 1 positions" in t
    assert "not set" in rep.render_telegram({**base, "live": {"configured": False}})
    t = rep.render_telegram({**base, "live": {"configured": True, "account_value_usd": 0, "spot_usdc": 250.5}})
    assert "spot USDC $250.50" in t
