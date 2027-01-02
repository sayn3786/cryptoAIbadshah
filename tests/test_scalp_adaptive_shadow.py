from copy import deepcopy
from datetime import datetime, timezone
import json

import pytest
from test_scalp_rf_shadow import ACCT, DEC, SETUP, db  # noqa: F401
import scalp_adaptive_shadow as study
import hl_account

FLAG = "SCALP_ADAPTIVE_BTC_SHADOW"
B = study.BAR


def bars(t, last=101.25, turn=False):
    prices = [100]*95 + [95 if turn else 105, last]
    return [dict(timestamp=t-(97-i)*B, close=p) for i, p in enumerate(prices)]


def scan(t=100*B, dec=DEC, acct=ACCT, env="production", **changes):
    rec = dict(symbol="SUI", kind="engine", direction="SHORT", state="open", slot_ms=t,
               protection="STOP_CONFIRMED", opened_ms=t+1, placed_ms=t+1)
    rec.update(changes)
    args = (env, acct, [dict(SETUP, slot_ms=t)], [dec], {"SUI": rec}, t+1, bars(t))
    before = deepcopy(args)
    study.observe(*args)
    assert args == before


@pytest.mark.parametrize("h", study.THRESHOLDS)
def test_boundaries(h):
    for sign in (1, -1):
        for turn in (True, False):
            v = 100 + sign*float(h)
            d = study.evidence(bars(0, v, turn), 0)["decisions"][h]
            assert d == dict(regime="sideways", would_skip=turn)
            d = study.evidence(bars(0, v+sign*.001, turn), 0)["decisions"][h]
            assert d["would_skip"] == (sign == 1)


def test_history():
    for a in (bars(0)[1:], bars(B), bars(-B)):
        with pytest.raises(ValueError):
            study.evidence(a, 0)
    for k, value in (("close", float("nan")), ("close", 0), ("timestamp", 123)):
        a = bars(0)
        a[43][k] = value
        with pytest.raises(ValueError):
            study.evidence(a, 0)


def test_guards(db, monkeypatch):
    monkeypatch.delenv(FLAG, raising=False)
    scan()
    assert study.report("production") == {"status": "inactive"}
    monkeypatch.setenv(FLAG, "1")
    scan(env="preview")
    scan(acct=dict(ACCT, env="mainnet"))
    scan(acct=dict(ACCT, address="other"))
    scan(dec=dict(DEC, protection=None))
    scan(dec=dict(DEC, decision="rejected"))
    scan(direction="LONG")
    scan(protection=None)
    scan(placed_ms=0)
    scan(kind="manual")
    monkeypatch.setattr(hl_account, "_env", lambda: "mainnet")
    scan()
    assert not db


def test_cap_retry_and_outcomes(db, monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.delenv("SCALP_RF_SHADOW")
    for i in range(100, 151):
        scan(i*B)
        scan(i*B)
    assert list(db) == [study._key("production")]
    events = json.loads(next(iter(db.values())))
    assert len(events) == len({e["slot"] for e in events}) == 50
    assert study.summarize(events, [])["status"] == "awaiting_outcomes"

    def iso(t):
        return datetime.fromtimestamp(t/1000, timezone.utc).isoformat()

    rows = [dict(symbol="SUI", status="CLOSED", direction="SHORT", exit_price=1,
                 setup_close_time=iso(e["slot"]), placed_at=iso(e["placed"]),
                 closed_at=iso(e["placed"]+100), pnl_usd=2 if i%2 else -3, fees_usd=.5)
            for i, e in enumerate(events)]
    assert study.summarize(events, [dict(rows[0], placed_at=iso(0))])["resolved"] == 0
    view = study.summarize(events, rows)
    assert view["status"] == "complete" and view["resolved"] == 50
    assert view["actual"]["net"] == -25 and view["actual"]["fees"] == 25
    a = view["thresholds"]["1"]
    assert a["avoided_losses"] == a["missed_winners"] == 25
    assert a["net_change"] == 25 and a["retained_only"]["trades"] == 0
    for h in ("1.5", "2"):
        assert view["thresholds"][h]["retained_only"] == view["actual"]
