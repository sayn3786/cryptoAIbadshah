"""1D Telegram notes carry their SGT times (owner, Dec 12 2026)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
import hl_1d  # noqa: E402

DAY = 86_400_000
FILL = 1765069200000                      # 07 Dec 2025 01:00 UTC = 9:00 AM SGT
R = {"symbol": "HYPE", "direction": "SHORT", "entry": 58.994, "sl": 67.825, "tps": [54.6, 39.5, 35.1],
     "notional_usd": 66.66, "leverage": 5, "risk_usd": 10, "placed_ms": FILL - 3_600_000, "filled_ms": FILL}


def test_placed_and_filled_show_their_time():
    assert hl_1d.note("placed", R, "mainnet").endswith("🕒 placed 07 Dec 8:00 AM SGT")
    assert hl_1d.note("filled", R, "mainnet").endswith("🕒 filled 07 Dec 9:00 AM SGT")


def test_a_close_shows_open_close_and_held_above_the_record():
    r = {**R, "closed_ms": FILL + 5 * DAY + 9 * 3_600_000 + 22 * 60_000, "pnl_usd": -5.76, "r_mult": -0.58,
         "reason": "early exit", "_record": {"closed": 5, "win_pct": 20.0, "pnl_usd": -6.22, "avg_r": -0.13,
                                             "open": 11, "not_filled": 1}}
    lines = hl_1d.note("closed", r, "mainnet").split("\n")
    assert lines[1] == "🕒 opened 07 Dec 9:00 AM → closed 12 Dec 6:22 PM SGT (held 5d 9h)"
    assert lines[2].startswith("1D traded record")


def test_an_unfilled_pick_shows_when_it_ended():
    r = {**R, "filled_ms": None, "state": "cancelled", "reason": "not filled", "closed_ms": FILL + DAY}
    assert hl_1d.note("closed", r, "mainnet").endswith("🕒 ended 08 Dec 9:00 AM SGT (placed 07 Dec 8:00 AM)")


def test_no_times_no_line():
    r = {k: v for k, v in R.items() if not k.endswith("_ms")}
    assert "🕒" not in hl_1d.note("placed", r, "mainnet")


def test_fast_drop_note_shows_price_and_time():
    n = {"what": "TNSR half15 (-0.68R in 4h)", "symbol": "TNSR", "direction": "SHORT", "entry": 0.01469,
         "px": 0.0162, "at": FILL + 5 * DAY + 11 * 3_600_000, "filled_ms": FILL}
    lines = hl_1d.shock_note(n, "mainnet").split("\n")
    assert lines[0].endswith("closed HALF at market; the rest keeps its stop and targets")
    assert lines[1] == "TNSR SHORT · closed ~0.0162 · entry 0.01469"
    assert lines[2] == "🕒 12 Dec 8:00 PM SGT (opened 07 Dec 9:00 AM, held 5d 11h)"
    assert hl_1d.shock_note({"what": "SOL full (-0.60R in 4h)"}, "testnet").endswith("closed at market")
