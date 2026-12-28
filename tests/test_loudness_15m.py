import loudness_15m_test as L

M = L.M15


def _c(ts, o, h, lo, c):
    return {"timestamp": ts, "open": o, "high": h, "low": lo, "close": c}


def test_trade_stop_and_cost():
    c = _c(0, 100, 101, 99, 100.5)
    x = L.trade(c, 1, 10, 0.0)
    assert round(x["move_1x"], 6) == 0.005 and round(x["r"], 6) == 0.05
    # at 40x the stop is 0.625% away: a 1% dip stops it at -25% before costs
    s = L.trade(_c(0, 100, 100.2, 99, 100.1), 1, 40, 0.0)
    assert round(s["r"], 4) == -0.25
    # short, gap past the stop fills at the open (no gap here) and costs scale with leverage
    k = L.trade(_c(0, 100, 100, 99.5, 99.5), -1, 20, L.COST_RT)
    assert round(k["r"], 4) == round(20 * (0.005 - L.COST_RT), 4)


def test_rounds_pick_loudest_by_leverage_and_follow_vs_fade():
    m15, lev = {}, {}
    for i in range(25):
        s = f"C{i}"
        lev[s] = 10
        # candle 0 -> 1 moves up by (i+1) bps, candle 2 continues up 0.5%
        m15[s] = [_c(0, 100, 100, 100, 100), _c(M, 100, 101, 100, 100 + (i + 1) / 100),
                  _c(2 * M, 101, 101.6, 100.9, 101.5)]
    r = L.rounds(m15, lev, start_ms=M, end_ms=3 * M)
    assert len(r) == 1 and len(r[0]["picks"]) == 20
    assert {s for s, _, _ in r[0]["picks"]} == {f"C{i}" for i in range(5, 25)}
    res = L.run_period(r, lev, runs=5)
    assert res["follow"]["avg_bps"] > 0 > res["fade"]["avg_bps"]
    assert res["follow"]["final"] > 100 > res["fade"]["final"]


def test_verdict_needs_both_periods_and_random():
    good = {"follow": {"avg_bps": 5.0, "final": 150}, "fade": {"avg_bps": -5.0, "final": 50},
            "random": {"p95_bps": 1.0}}
    weak = {"follow": {"avg_bps": 0.5, "final": 101}, "fade": {"avg_bps": -1.0, "final": 90},
            "random": {"p95_bps": 1.0}}
    assert L.verdict([good, good])["pass"] == ["follow"]
    v = L.verdict([good, weak])
    assert v["pass"] == [] and "best 5%" in v["follow"][0]


def test_ruin_stays_ruined():
    m15 = {f"C{i}": [_c(0, 100, 100, 100, 100), _c(M, 100, 101, 100, 101),
                     _c(2 * M, 101, 101, 90, 90)] for i in range(20)}
    lev = {s: 40 for s in m15}
    b = L.book(L.rounds(m15, lev, start_ms=M, end_ms=3 * M), lev, lambda i, j, sg: sg)
    assert b["final"] < 100 and b["worst_round_pct"] < -25
