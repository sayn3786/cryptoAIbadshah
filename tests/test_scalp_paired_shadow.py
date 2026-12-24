import json
from copy import deepcopy

import pytest
from test_scalp_rf_shadow import ACCT, SETUP, DEC, db  # noqa: F401
import scalp_paired_shadow as paired
import hl_account


def scan(slot=900000, decision=DEC, acct=ACCT, setup=SETUP, env="production"):
    rec = dict(symbol="SUI", kind="engine", direction="SHORT", state="open", slot_ms=slot,
               protection="STOP_CONFIRMED", opened_ms=slot, placed_ms=slot)
    args = (env, acct, [dict(setup, slot_ms=slot)], [decision], {"SUI": rec}, slot)
    before = deepcopy(args)
    paired.observe(*args)
    assert args == before


def test_frozen():
    assert paired.predict(paired.rf.features(SETUP)) == pytest.approx(
        dict(v1=0.4841641496663258, setup=0.4372701062378079, two_stage=0.4673393519865664),
        abs=1e-12)


def test_guards(db, monkeypatch):
    monkeypatch.delenv("SCALP_PAIRED_SHADOW", raising=False)
    scan()
    assert paired.report("production") == {"status": "inactive"}
    monkeypatch.setenv("SCALP_PAIRED_SHADOW", "1")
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
    monkeypatch.setenv("SCALP_PAIRED_SHADOW", "1")
    monkeypatch.delenv("SCALP_RF_SHADOW")
    for i in range(1, 52):
        scan(i*900000)
        scan(i*900000)
    assert list(db) == [paired._key("production")]
    events = json.loads(next(iter(db.values())))
    assert len(events) == len({e["slot"] for e in events}) == 50
    assert paired.summarize(events, [])["status"] == "awaiting_outcomes"


def test_pair_outcomes():
    dates = [f"1970-01-01T00:00:00.00{i}+00:00" for i in range(3)]
    events = [dict(symbol="ETH", slot=i, placed=i, v1=.40, two_stage=.39) for i in range(3)]
    rows = [dict(status="CLOSED", symbol="ETH", direction="SHORT", setup_close_time=d,
                 placed_at=d, closed_at=d, exit_price=20, pnl_usd=p, fees_usd=1)
            for d, p in zip(dates, [-10, 5, 8])]
    rows[-1]["placed_at"] = dates[0]
    view = paired.summarize(events, rows)
    assert view["resolved"] == 2 and view["disagreements"] == 3
    assert view["v1"]["retained_only"]["net"] == -5
    assert view["two_stage"]["missed_usd"] == 5
    assert view["two_stage"]["avoided_usd"] == 10
    assert view["v1"]["brier"] == pytest.approx(.26)
