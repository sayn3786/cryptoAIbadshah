import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
import daily_shadow_view as view


@pytest.mark.parametrize("query", ["", "?study=picks"])
def test_session_required(monkeypatch, query):
    import app
    import auth
    monkeypatch.setattr(auth, "is_admin", lambda: False)
    with app.app.test_request_context("/api/hl/1d/shadows" + query):
        _, status, headers = app.api_daily_shadows()
        assert status == 403 and "no-store" in headers["Cache-Control"]


def test_aggregate_only(monkeypatch):
    import app
    import auth
    import kv
    monkeypatch.setattr(auth, "is_admin", lambda: True)
    row = dict(state="closed", pnl_usd=3, exit_reason="target", direction="LONG",
               size_cap=.5, ret=.01, day_ms=0, secret="hidden")
    monkeypatch.setattr(kv, "get_strict", lambda key: json.dumps([row]))
    monkeypatch.setattr(app, "_signal_store", lambda: pytest.fail("unexpected picks"))
    with app.app.test_request_context("/api/hl/1d/shadows"):
        response, status, headers = app.api_daily_shadows()
    assert status == 200 and "no-store" in headers["Cache-Control"]
    assert "hidden" not in response.get_data(as_text=True)
    report = response.get_json()
    assert set(report["paper"]) == {"rsi","signal","reversal","size","premium","stable","liquidation"}
    assert report["paper"]["size"]["pnl_capped_usd"] == 1.5
    assert report["paper"]["signal"]["closed"] == 1
    assert report["paper"]["rsi"]["avg_ret_pct"] == 1
    assert "source_sha256" not in report["checkpoint"]


def test_missing_is_not_zero(monkeypatch):
    import kv
    monkeypatch.setattr(kv, "get_strict", lambda key: None if key == "A" else "[]")
    data = view.paper(dict(signal="A", reversal="B"))
    assert "signal" not in data and data["reversal"]["closed"] == 0


def test_candles_and_cohort():
    def select(**kw):
        assert kw["include_archived"] and kw["strategy_version"] and kw["limit"] == 1000
        return [{"timeframe":"4H"}]

    def targets(rows):
        assert not rows
        return []

    store = SimpleNamespace(list_closed_with_snapshots=select, attach_targets=targets)

    def fetch(sym, tf, limit):
        assert tf == "1D"
        if sym == "ETH":
            return [], "stale"
        return [{"timestamp": i * 86400000, "close": 100} for i in range(limit)], None

    data = view.picks(store, fetch, ["BTC","ETH","SOL"])
    assert data["available"] == 2 and data["universe"] == 3
    assert data["n"] == data["o"]["n"] == 0
    with pytest.raises(ValueError):
        view.picks(store, lambda *a, **kw: ([], "demo"), ["BTC"])
