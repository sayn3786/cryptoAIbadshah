import json
from pathlib import Path
import sys
from copy import deepcopy

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
import hl_account
import kv
import scalp_rf_shadow as rf

ACCT = dict(env="testnet", address="abc")
SETUP = dict(symbol="SUI", kind="engine", direction="SHORT", entry=100, sl=101, target=98,
             strength=106, quality=dict(ok=True, ext_atr=1.92),
             score_detail=dict(context=dict(points=20), base=81, h1=5, final=106, passes=True,
                               regime=dict(chop=44.6, adx=24.8, atr_vs_median=1.12)))
DEC = dict(symbol="SUI", direction="SHORT", decision="entered", protection="STOP_CONFIRMED")


@pytest.fixture
def db(monkeypatch):
    data = {}
    monkeypatch.setenv("VERCEL_ENV", "production")
    monkeypatch.setenv("SCALP_RF_SHADOW", "1")
    monkeypatch.setattr(hl_account, "_env", lambda: "testnet")
    monkeypatch.setattr(hl_account, "account_address", lambda: "ABC")
    monkeypatch.setattr(kv, "kv_enabled", lambda: True)
    monkeypatch.setattr(kv, "get_strict", data.get)
    conflicts = [1]

    def cas(op, script, n, key, raw, value, **kwargs):
        assert data.get(key, "") == raw
        if conflicts:
            conflicts.pop()
            return 0
        data[key] = value
        return 1
    monkeypatch.setattr(kv, "_kv_cmd", cas)
    return data


def scan(t=1, dec=DEC, setup=SETUP, acct=ACCT, env="production"):
    rec = dict(symbol="SUI", kind="engine", direction="SHORT", state="open", slot_ms=t,
               protection="STOP_CONFIRMED", opened_ms=t, placed_ms=t)
    args = (env, acct, [dict(setup, slot_ms=t)], [dec], {"SUI": rec}, t)
    before = deepcopy(args)
    rf.observe(*args)
    assert args == before


def test_parity():
    x = rf.features(SETUP)
    assert x == [106, 20, 5, 44.6, 24.8, 1.12, 1.92, 1, 2]
    x[-2:] = [1.4213416988416925, 1.5000000000000075]
    assert rf.probability(x) == pytest.approx(0.4776742468699984, abs=1e-12)


def test_limit_retry_and_threshold(db, monkeypatch):
    scores = iter([0.399, 0.399] + [0.40]*49)
    monkeypatch.setattr(rf, "probability", lambda _: next(scores))
    for i in range(1, 55):
        scan(i)
        scan(i)
    rows = json.loads(db[rf._key("production")])
    assert [e["slot"] for e in rows] == list(range(1, 51))
    assert rows[0]["would_skip"] and not rows[1]["would_skip"]
    assert rf.summarize(rows, [])["status"] == "awaiting_outcomes"


def test_exclusions(db, monkeypatch):
    for decision in ("flip", "failed", "rejected", "update"):
        scan(dec=dict(DEC, decision=decision))
    scan(dec=dict(DEC, protection=None))
    scan(dec=dict(DEC, direction="LONG"))
    scan(setup=dict(SETUP, strength=float("nan")))
    scan(setup=dict(SETUP, quality={}))
    scan(acct=dict(ACCT, address="other"))
    scan(acct=dict(ACCT, env="mainnet"))
    scan(env="preview")
    monkeypatch.setenv("VERCEL_ENV", "preview")
    scan()
    monkeypatch.setenv("VERCEL_ENV", "production")
    monkeypatch.delenv("SCALP_RF_SHADOW")
    scan()
    monkeypatch.setenv("SCALP_RF_SHADOW", "1")
    monkeypatch.setattr(hl_account, "_env", lambda: "mainnet")
    scan()
    assert not db


def test_outcomes():
    dates = [f"1970-01-01T00:00:00.00{i}+00:00" for i in range(5)]
    events = [dict(symbol="ETH", slot=i, placed=i, would_skip=i != 2) for i in range(5)]
    rows = [dict(status="CLOSED", symbol="ETH", direction="SHORT", setup_close_time=d,
                 placed_at=d, closed_at=d, exit_price=20, pnl_usd=p, fees_usd=1)
            for d, p in zip(dates, [-10, 5, 8, None, 12])]
    rows[-1]["placed_at"] = dates[0]
    view = rf.summarize(events, rows)
    assert view["actual"] == dict(net=3, max_drawdown=10, trades=3, fees=3)
    assert view["retained_only"]["net"] == 8
    assert view["avoided_usd"] == 10 and view["missed_usd"] == 5
    assert view["resolved"] == 3 and view["count"] == 5
