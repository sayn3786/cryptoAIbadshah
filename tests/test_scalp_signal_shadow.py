from pathlib import Path
import sys
from copy import deepcopy

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
import scalp_signal_shadow as sh
import scalp_rf_shadow as rf

T = 6 * 3600000  # Thursday 06:00 UTC
B = sh.BAR
S = dict(symbol="ETH", kind="engine", direction="SHORT", entry=100, sl=101, target=98,
         slot_ms=T, strength=106, engine_strength=81, h1_points=5,
         quality=dict(ok=True, ext_atr=1.92),
         score_detail=dict(context=dict(points=20), base=81, h1=5, final=106, passes=True,
                           regime=dict(chop=44.6, adx=24.8, atr_vs_median=1.12)))


def bar(t=T, **changes):
    return dict(dict(timestamp=t, open=100, high=100.5, low=99, close=100), **changes)


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setenv("VERCEL_ENV", "production")
    monkeypatch.setenv("SCALP_SIGNAL_SHADOW", "1")
    monkeypatch.setenv("SCALP_RF_SHADOW", "1")
    monkeypatch.setenv("SCALP_MIN_STRENGTH", "105")
    monkeypatch.setenv("SCALP_SESSION", "on")
    monkeypatch.setattr(sh.ha, "_env", lambda: "testnet")
    monkeypatch.setattr(sh.ha, "account_address", lambda: "ABC")
    data = {rf._key("production"): "unchanged"}
    monkeypatch.setattr(sh.kv, "kv_enabled", lambda: True)
    monkeypatch.setattr(sh.kv, "get_strict", data.get)
    conflict = [1]

    def cas(op, script, n, k, old, value, **kw):
        assert (op, script, n) == ("EVAL", sh.CAS, 1)
        assert k.startswith("scalp:signals:short:") and old == data.get(k, "")
        if conflict:
            conflict.pop()
            return 0
        data[k] = value
        return 1

    monkeypatch.setattr(sh.kv, "_kv_cmd", cas)
    return data


def test_paths_and_replay(db):
    found = [dict(S, symbol=c) for c in ("ETH", "SOL", "BTC", "ADA", "FET", "XLM")]
    found[2]["quality"] = dict(ok=False, ext_atr=3)
    found[-1]["quality"] = dict(ok=False, ext_atr=None)
    book = dict(decisions=[dict(symbol=c, direction="SHORT", decision=d, reason=r)
                           for c, d, r in [("SOL", "entered", None), ("BTC", "rejected", "ENTRY_QUALITY"),
                                           ("ADA", "rejected", "PORTFOLIO_LIMIT")]])
    args = ("production", found, found[1:], found[1:4], book, {}, T)
    original = deepcopy(args)
    sh.observe(*args)
    sh.observe(*args)
    assert args == original
    view = sh.report("production")
    assert view["count"] == 6
    rows = {e["symbol"]: e for e in view["events"]}
    assert rows["ETH"]["reason"] == "LEAN_FILTER"
    assert rows["SOL"]["decision"] == "entered"
    assert rows["BTC"]["probability"] is not None and rows["BTC"]["quality_ok"] is False
    assert rows["ADA"]["reason"] == "PORTFOLIO_LIMIT"
    assert rows["FET"]["decision"] == "unclaimed"
    assert rows["XLM"]["would_skip"] is None
    assert rows["ETH"]["probability"] == rf.probability(rf.features(S))
    sh.observe("production", [], [], [], {}, {"ETH": [bar(low=97)]}, T+B)
    view = sh.report("production")
    assert view["outcomes"] == {"closed": 1, "pending": 5}
    assert db[rf._key("production")] == "unchanged"
    assert sum(g["closed"] for g in view["groups"]["rejected"].values()) == 1


def test_guard_and_retention(db, monkeypatch):
    assert sh.key("preview") is None
    monkeypatch.setenv("VERCEL_ENV", "preview")
    assert sh.key("production") is None
    monkeypatch.setenv("VERCEL_ENV", "production")
    monkeypatch.setenv("SCALP_SIGNAL_SHADOW", "0")
    assert sh.key("production") is None
    monkeypatch.setenv("SCALP_SIGNAL_SHADOW", "1")
    monkeypatch.setattr(sh.ha, "_env", lambda: "mainnet")
    assert sh.key("production") is None
    monkeypatch.setattr(sh.ha, "_env", lambda: "testnet")
    monkeypatch.setattr(sh, "LIMIT", 2)
    monkeypatch.setattr(sh, "probability", lambda x: .4)
    for i in range(3):
        t = T+i*B
        s = dict(S, slot_ms=t)
        sh.observe("production", [s, s], [], [], {}, {}, t)
    report = sh.report("production")
    assert report["evicted"] == 1
    assert [x["slot"] for x in report["events"]] == [T+B, T+2*B]
    assert report["groups"]["rejected"]["retained"]["setups"] == 2
    monkeypatch.setattr(sh.ha, "account_address", lambda: "DEF")
    assert sh.report("production")["count"] == 0


@pytest.mark.parametrize("change", [dict(direction="LONG"), dict(slot_ms=T-B), dict(kind="limit"),
                                    dict(strength=104), dict(sl=99), dict(engine_strength=75)])
def test_invalid(db, change):
    assert sh.candidate(dict(S, **change), set(), set(), {}, T) is None


def test_weekend(db):
    t = T+2*sh.DAY
    assert sh.candidate(dict(S, slot_ms=t), set(), set(), {}, t) is None


def test_bracket():
    e = dict(slot=T, stop=101, target=98, status="pending")
    sh.settle(e, {T: bar(high=102, low=97)}, T+B-1)
    assert e["status"] == "pending"
    sh.settle(e, {T: bar(high=102, low=97)}, T+B)
    assert e["reason_exit"] == "stop" and e["net_bps"] == pytest.approx(-113.065)
    sh.settle(e, {T: bar(low=97)}, T+B)
    assert e["reason_exit"] == "target" and e["net_bps"] == pytest.approx(192.03)
    sh.settle(e, {T: bar(open=102, high=102)}, T+B)
    assert e["status"] == "gap_at_entry"


def test_timeout_and_missing():
    e = dict(slot=T, stop=101, target=98, status="pending")
    bars = {t: bar(t) for t in range(T, T+32*B, B)}
    sh.settle(e, bars, T+32*B)
    assert e["reason_exit"] == "timeout" and e["net_bps"] == -13
    t = sh.DAY-B
    e = dict(slot=t, stop=101, target=98, status="pending")
    sh.settle(e, {}, t+B)
    assert e["status"] == "pending"
    missing = e.copy()
    sh.settle(missing, {}, t+B+sh.DAY)
    assert missing["status"] == "missing_bars"
    sh.settle(e, {t: bar(t)}, t+B)
    assert e["exit_ms"] == sh.DAY
