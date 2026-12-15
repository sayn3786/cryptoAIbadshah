"""15m scalp trading session (owner, Nov 22 2026): new scalps only Mon-Fri
04:00-24:00 UTC; outside it the book goes flat (open closed, entries cancelled)."""
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import scalp_live as sl                                              # noqa: E402


def _ms(y, mo, d, h, mi=0):
    return int(datetime(y, mo, d, h, mi, tzinfo=timezone.utc).timestamp() * 1000)


def test_in_session(monkeypatch):
    monkeypatch.delenv("SCALP_SESSION", raising=False)
    assert not sl.in_session(_ms(2026, 11, 23, 3, 59))  # Monday 11:59 SGT
    assert sl.in_session(_ms(2026, 11, 23, 4))          # Monday noon SGT
    assert sl.in_session(_ms(2026, 11, 23, 16))         # Tuesday midnight SGT
    assert sl.in_session(_ms(2026, 11, 27, 23, 59))     # Saturday 07:59 SGT
    assert not sl.in_session(_ms(2026, 11, 28, 0))      # Saturday 08:00 SGT
    assert not sl.in_session(_ms(2026, 11, 28, 4))
    assert not sl.in_session(_ms(2026, 11, 29, 23, 59))
    monkeypatch.setenv("SCALP_SESSION", "off")
    assert sl.in_session(_ms(2026, 11, 28, 3, 0))


def test_sweep_goes_flat_outside_the_session(monkeypatch):
    monkeypatch.delenv("SCALP_SESSION", raising=False)
    now = _ms(2026, 11, 24, 0, 0)  # Tuesday 08:00 SGT
    recs = {"BTC": {"state": "open", "direction": "LONG", "sl": 1, "opened_ms": now - 60_000,
                    "coin": "BTC", "symbol": "BTC"},
            "ETH": {"state": "pending", "direction": "LONG", "sl": 1, "placed_ms": now - 60_000,
                    "oid": 7, "coin": "ETH", "symbol": "ETH"}}
    monkeypatch.setattr(sl, "held", lambda positions, rec: rec["coin"] == "BTC")
    act = sl.sweep(recs, [], [{"oid": 7}], {"ETH": "2000"}, now_ms=now)
    assert act["close"] == ["BTC"] and act["cancel"] == ["ETH"]
    inside = _ms(2026, 11, 23, 23, 45)
    recs["BTC"]["opened_ms"] = inside - 60_000
    recs["ETH"]["placed_ms"] = inside - 60_000
    act2 = sl.sweep(recs, [], [{"oid": 7}], {"ETH": "2000"}, now_ms=inside)
    assert act2["close"] == [] and act2["cancel"] == []


def test_run_opens_nothing_outside_the_session():
    src = open(os.path.join(os.path.dirname(__file__), "..", "backend", "app.py"), encoding="utf-8").read()
    i = src.index("if not _sl.in_session(now_ms):")
    assert 'rejected.append("OUTSIDE_SESSION")' in src[i:i + 200]


def test_midnight_utc_is_next_day_in_replays():
    import scalp_exit_5m_compare as exits
    import scalp_lean_filter_compare as lean
    start = _ms(2026, 11, 27, 4)
    assert exits.session_close_ms(start) == _ms(2026, 11, 28, 0)
    assert lean._hours_to_close(start) == 20
    assert lean._hours_to_close(start, 8) == 4
