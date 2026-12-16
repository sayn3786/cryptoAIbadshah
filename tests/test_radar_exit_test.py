import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import radar_exit_test as rx  # noqa: E402
import reversal_1d_test as rv  # noqa: E402

DAY = rv.DAY_MS


def _c(k, close, lo=None, hi=None):
    return {"timestamp": k * DAY, "open": close, "high": hi or close + 0.5, "low": lo or close - 0.5,
            "close": close, "volume": 1}


def _sig(level="low", mode="bottom", d="SHORT", s=70):
    return {"direction": d, "strength": s, "reversal_radar": {"mode": mode, "level": level}}


def test_high_exits_on_hit_profit_only_in_profit():
    after = [_c(1, 99), _c(2, 98), _c(3, 101), _c(4, 97)] + [_c(5 + k, 97) for k in range(20)]
    later = [_sig(), _sig("high"), _sig("low"), _sig("high")] + [_sig() for _ in range(20)]
    # entry 100, atr 4 -> risk 6: no stop/target hit in these closes
    h = rx.manage("SHORT", 100.0, 4.0, after, _sig(), later, "high")
    assert h["result"] == "radar" and h["days"] == 2 and h["r"] > 0
    p = rx.manage("SHORT", 100.0, 4.0, after, _sig(), later, "profit")
    assert p["result"] == "radar" and p["days"] == 2
    b = rx.manage("SHORT", 100.0, 4.0, after, _sig(), later, "base")
    assert b["result"] == "time"


def test_profit_variant_holds_when_losing_and_already_high_needs_reset():
    after = [_c(1, 102)] + [_c(2 + k, 101) for k in range(25)]
    later = [_sig("high")] + [_sig("high") for _ in range(25)]
    p = rx.manage("SHORT", 100.0, 4.0, after, _sig(), later, "profit")
    assert p["result"] == "time"                 # hit on day 1 while losing; stays HIGH, no new hit
    h = rx.manage("SHORT", 100.0, 4.0, after, _sig("high"), later, "high")
    assert h["result"] == "time"                 # HIGH at entry: no fresh hit


def test_opposite_signal_still_exits():
    after = [_c(1, 99)] + [_c(2 + k, 99) for k in range(25)]
    later = [_sig(d="LONG", s=65)] + [_sig() for _ in range(25)]
    assert rx.manage("SHORT", 100.0, 4.0, after, _sig(), later, "high")["result"] == "early"


def test_era_pass_rule_and_render():
    evs = []
    for _ in range(40):
        evs.append({"direction": "SHORT", "ts": 0, "symbol": "X",
                    "base": {"result": "time", "r": -0.5}, "high": {"result": "radar", "r": 0.2},
                    "profit": {"result": "radar", "r": 0.25 + 0.01 * (_ % 3)}})
    e = rx.era(evs)
    assert e["passes"]["profit"] and e["saved"]["profit"]["n"] == 40
    res = {"eras": {"A": e, "B": e}, "recent": e, "mirror": e, "adopt": "profit", "coins": ["X"]}
    assert "ADOPT" in rx.render_telegram(res)
