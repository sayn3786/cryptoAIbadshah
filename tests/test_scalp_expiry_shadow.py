import os
import sys
from copy import deepcopy

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
import scalp_expiry_shadow as sh

H = sh.H
T = 6 * H
R = dict(coin="SOL", symbol="SOL", direction="SHORT", opened_ms=T, kind="engine",
         protection="STOP_CONFIRMED", state="open", size=13.15)
P = dict(coin="SOL", size=6.58, side="short", entry_px=54.7678)
STOP = dict(coin="SOL", side="B", reduceOnly=True, orderType="Stop Market", sz="6.58",
            timestamp=T + 7 * H + 1000, triggerPx="54.768", oid=10)
F = dict(coin="SOL", dir="Close Short", time=T+7*H, oid=9,
         cloid=sh.hx.client_order_id("scalp-SOL", "tp1-upd", T+7*H))
FILLS = [dict(F, sz=x) for x in (0.9, 1.82, 3.72, .13)]
TABLE = {"SOL": {"sz_decimals": 2}}


def test_deadline_and_cap():
    events = []
    for i in range(40):
        rec = dict(R, coin=str(i))
        for h, reason, cause in [(6, "signal", "early"), (7, "signal", "a"),
                                 (7.1, "signal", "a"), (7.5, "tp1_be", "tp1"),
                                 (8, "tp1_be", "late")]:
            sh.extend(events, rec, T+int(h*H), reason, cause, 1, 2)
    assert len(events) == 30
    assert [e["deadline_ms"] for e in events[:2]] == [T+9*H, T+11.5*H]
    events = []
    sh.extend(events, dict(R, opened_ms=15*H), 22*H, "tp1_be", "tp1", 1, 2)
    assert events[0]["deadline_ms"] == 24*H


@pytest.mark.parametrize("change", [dict(sz=6), dict(reduceOnly=False), dict(side="A"),
                                    dict(triggerPx=54.769), dict(timestamp=T+7*H)])
def test_unsafe_stop(change):
    assert not sh._evidence(R, P, [dict(STOP, **change)], FILLS, TABLE, T+8*H, [])


def test_fill_evidence():
    for fills in ([], FILLS[:-1], [dict(f, cloid="manual") for f in FILLS]):
        assert not sh._evidence(R, P, [STOP], fills, TABLE, T+8*H, [])
    assert sh._evidence(R, P, [STOP], FILLS, TABLE, T+8*H, [])[0][1] == "tp1_be"


def test_prospective(monkeypatch):
    db = {}
    monkeypatch.setattr(sh.ha, "_env", lambda: "testnet")
    monkeypatch.setattr(sh.ha, "account_address", lambda: "abc")
    monkeypatch.setattr(sh.sl, "auto_enabled", lambda: True)
    monkeypatch.setattr(sh.sl, "max_hold_ms", lambda: 8*H)
    monkeypatch.setattr(sh.kv, "kv_enabled", lambda: True)
    monkeypatch.setattr(sh.kv, "get_strict", db.get)
    conflicts = [1]

    def cas(op, script, n, key, raw, value, **kwargs):
        assert db.get(key, "") == raw
        if conflicts:
            conflicts.pop()
            return 0
        db[key] = value
        return 1

    monkeypatch.setattr(sh.kv, "_kv_cmd", cas)
    monkeypatch.setattr(sh.ha, "_post_info", lambda *a, **kw: [dict(STOP, sz=13.15)])
    acct = dict(env="testnet", address="abc", open_positions=[P])
    sig = dict(symbol="SOL", direction="SHORT", kind="engine", strength=150, slot_ms=T+7*H)
    data = deepcopy((acct, R, STOP, FILLS, sig))

    def scan(t, fresh=False):
        sh.observe("production", acct, {"SOL": R}, [], [STOP], FILLS, TABLE, t,
                   [sig] if fresh else [], [dict(ok=True, updated="TP ladder")],
                   [dict(decision="managed")])

    assert sh.report("preview")["status"] == "inactive"
    assert sh.report("production")["status"] == "awaiting_scan" and not db
    scan(T)
    scan(T+7*H, True)
    scan(T+7*H+2000)
    scan(T+8*H)
    view = sh.report("production")
    assert view["count"] == 2 and view["distinct_trades"] == 1
    assert data == (acct, R, STOP, FILLS, sig)
    monkeypatch.setattr(sh.ha, "_env", lambda: "mainnet")
    assert sh.report("production")["status"] == "inactive"
