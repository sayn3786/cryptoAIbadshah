import picks_4h_vs_random as p

H = p.HOUR_MS


def _c(ts, lo, hi):
    return {"timestamp": ts, "open": (lo + hi) / 2, "high": hi, "low": lo, "close": (lo + hi) / 2}


def test_mirror_keeps_distances():
    r = {"symbol": "X", "direction": "LONG", "entry": 100, "sl": 97, "tp_targets": [103, 106]}
    m = p.mirror(r)
    assert m["direction"] == "SHORT" and m["sl"] == 103 and m["tp_targets"] == [97, 94]
    assert p.mirror(m)["sl"] == 97 and r["sl"] == 97


def test_rank_ties_half():
    assert p.rank(1.0, [0.0, 1.0, 2.0, 3.0]) == 37.5
    assert p.rank(5.0, [0.0, 1.0]) == 100.0


def test_verdict():
    good = {"rank": 99.0, "rank_reversed": 2.0, "real": {"avg_pct": 0.2}}
    loss = {"rank": 99.0, "rank_reversed": 2.0, "real": {"avg_pct": -0.1}}
    flip = {"rank": 60.0, "rank_reversed": 40.0, "real": {"avg_pct": 0.2}}
    assert p.verdict([good, good]) == {"skill": True, "keep": True}
    assert p.verdict([good, loss]) == {"skill": True, "keep": False}
    assert p.verdict([good, flip]) == {"skill": False, "keep": False}


def test_run_period_perfect_picks_rank_high():
    # every pick is a long that runs straight up through all targets
    recs, market = [], {}
    for i in range(12):
        s = f"C{i}"
        recs.append({"symbol": s, "direction": "LONG", "entry": 100, "sl": 98,
                     "tp_targets": [102, 104, 106], "slot_ms": 0})
        market[s] = {"1H": [_c(0, 99.5, 100.5), _c(H, 100, 107)]}
    res = p.run_period(recs, market, runs=30)
    assert res["real"]["win_pct"] == 100.0
    assert res["rank"] > 95 and res["rank_reversed"] < 5
