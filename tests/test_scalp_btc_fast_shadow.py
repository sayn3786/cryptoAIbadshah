import json
from copy import deepcopy

import pytest
from test_scalp_rf_shadow import ACCT, SETUP, DEC, db  # noqa: F401
import scalp_btc_fast_shadow as study
import hl_account


def scan(slot=900000, decision=DEC, acct=ACCT, setup=SETUP, env="production", prices=(100,99,98,97,98)):
    rec = dict(symbol="SUI", kind="engine", direction="SHORT", state="open", slot_ms=slot,
               protection="STOP_CONFIRMED", opened_ms=slot, placed_ms=slot)
    args = (env, acct, [dict(setup, slot_ms=slot)], [decision], {"SUI": rec}, slot)
    args += ([dict(timestamp=slot-(5-i)*study.BAR, close=p) for i,p in enumerate(prices)],)
    before = deepcopy(args)
    study.observe(*args)
    assert args == before


def test_guards(db, monkeypatch):
    monkeypatch.delenv("SCALP_BTC_FAST_SHADOW", raising=False)
    scan()
    assert study.report("production") == {"status": "inactive"}
    monkeypatch.setenv("SCALP_BTC_FAST_SHADOW", "1")
    scan(env="preview")
    scan(acct=dict(ACCT, address="other"))
    scan(acct=dict(ACCT, env="mainnet"))
    scan(decision=dict(DEC, protection=None))
    scan(decision=dict(DEC, decision="rejected"))
    scan(decision=dict(DEC, direction="LONG"))
    scan(setup=dict(SETUP, strength=float("nan")))
    monkeypatch.setattr(hl_account, "_env", lambda: "mainnet")
    scan()
    assert not db


def test_independent_retry_and_cap(db, monkeypatch):
    monkeypatch.setenv("SCALP_BTC_FAST_SHADOW", "1")
    monkeypatch.delenv("SCALP_RF_SHADOW")
    for i in range(1, 52):
        scan(i*900000)
        scan(i*900000)
    assert list(db) == [study._key("production")]
    events = json.loads(next(iter(db.values())))
    assert len(events) == len({e["slot"] for e in events}) == 50
    assert study.summarize(events, [])["status"] == "awaiting_outcomes"


@pytest.mark.parametrize("score,prices,skip", [
    (.40, [100,99,98,97,98], True),
    (.40, [100,99,98,97,97], False),
    (.39, [100,99,98,97,96], True),
    (.90, [100,99,98,100,101], False),
])
def test_gate(db, monkeypatch, score, prices, skip):
    monkeypatch.setenv("SCALP_BTC_FAST_SHADOW", "1")
    monkeypatch.setattr(study.rf, "probability", lambda x: score)
    scan(prices=prices)
    event, = json.loads(next(iter(db.values())))
    assert event["would_skip"] is skip and event["btc_closes"] == prices


def test_invalid_btc(db, monkeypatch):
    monkeypatch.setenv("SCALP_BTC_FAST_SHADOW", "1")
    for bad in [[], [1,2,3,4,float("nan")], [1,2,3,4,0]]:
        with pytest.raises(ValueError):
            scan(prices=bad)
    assert not db
    bars = [dict(timestamp=i*study.BAR, close=100) for i in range(5)]
    for slot in [4,6]:
        assert study.evidence(bars, slot*study.BAR) is None
    bars[2]["timestamp"] = 0
    assert study.evidence(bars, 5*study.BAR) is None


def test_pair_outcomes():
    dates = [f"1970-01-01T00:00:00.00{i}+00:00" for i in range(3)]
    events = [dict(symbol="ETH", slot=i, placed=i, would_skip=i==0, reversal=i==0, ml_skip=False) for i in range(3)]
    rows = [dict(status="CLOSED", symbol="ETH", direction="SHORT", setup_close_time=d,
                 placed_at=d, closed_at=d, exit_price=20, pnl_usd=p, fees_usd=1)
            for d, p in zip(dates, [-10, 5, 8])]
    rows[-1]["placed_at"] = dates[0]
    view = study.summarize(events, rows)
    assert view["resolved"] == 2 and view["btc_only_skips"] == 1
    assert view["actual"]["net"] == -5 and view["actual"]["win_rate"] == .5
    assert view["retained_only"]["net"] == 5 and view["net_change"] == 10
    assert view["avoided_usd"] == 10


def test_fifty_resolved(db, monkeypatch):
    from datetime import datetime, timezone
    import scalp_store

    monkeypatch.setenv("SCALP_BTC_FAST_SHADOW", "1")
    monkeypatch.setattr(study.rf, "probability", lambda x: .40)
    rows = []
    for i in range(50):
        slot = (i + 10) * study.BAR
        scan(slot, prices=[100, 99, 98, 97, 98 if i % 2 else 96])
        stamp = datetime.fromtimestamp(slot / 1000, timezone.utc).isoformat()
        closed = datetime.fromtimestamp(slot / 1000 + 600, timezone.utc).isoformat()
        rows.append(dict(status="CLOSED", symbol="SUI", direction="SHORT",
                         setup_close_time=stamp, placed_at=stamp, closed_at=closed,
                         exit_price=101 if i % 2 else 99, pnl_usd=-2 if i % 2 else 1,
                         fees_usd=.5))
    monkeypatch.setattr(scalp_store, "recent", lambda *args, **kwargs: rows)
    result = study.report("production")
    assert result["status"] == "complete" and result["resolved"] == 50
    assert result["actual"]["net"] == -25 and result["actual"]["max_drawdown"] == 26
    assert result["retained_only"]["net"] == 25 and result["retained_only"]["fees"] == 12.5
    assert result["avoided_losses"] == 25 and result["net_change"] == 50
    assert result["retained_only"]["win_rate"] == 1
