import exit_4h_test as x

H = x.HOUR_MS


def _m(avg, total, dd):
    return {"trades": 100, "avg_pct": avg, "total_pct": total, "max_dd_pct": dd,
            "ret_dd": x.ret_dd({"trades": 1, "total_pct": total, "max_dd_pct": dd})}


def test_verdict_needs_both_periods():
    p1 = {"A": _m(-0.4, -40, 50), "O": _m(0.1, 10, 8), "C": _m(-0.2, -20, 30)}
    p2 = {"A": _m(-0.3, -30, 40), "O": _m(0.0, 0, 10), "C": _m(-0.5, -50, 60)}
    v = x.verdict([p1, p2])
    assert v["passed"] == ["O"] and v["winner"] == "O"
    assert v["why"]["C"]


def test_verdict_small_gap_fails():
    p = {"A": _m(0.10, 10, 5), "O": _m(0.12, 12, 5), "C": _m(0.10, 10, 5)}
    v = x.verdict([p, p])
    assert v["winner"] is None and v["passed"] == []


def _c(ts, lo, hi):
    return {"timestamp": ts, "open": (lo + hi) / 2, "high": hi, "low": lo, "close": (lo + hi) / 2}


def test_plans_on_tp1_then_back_to_stop():
    # long 100, stop 98, TP1 102, TP2 104: price fills, hits TP1, then falls through the stop
    rec = {"symbol": "X", "direction": "LONG", "entry": 100, "sl": 98,
           "tp_targets": [102, 104, 106], "slot_ms": 0, "strength": 70}
    candles = [_c(0, 99.5, 100.5), _c(H, 100.5, 102.5), _c(2 * H, 97, 100.2)]
    res = x.run_period([rec], {"X": {"1H": candles}})
    a, o, c = res["A"]["avg_pct"], res["O"]["avg_pct"], res["C"]["avg_pct"]
    assert o > a > c          # all-at-TP1 banks +2%, A banks +1% then entry, C +1% then -1%
    assert c < 0.1
