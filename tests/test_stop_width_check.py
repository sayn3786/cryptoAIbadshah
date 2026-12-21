import stop_width_check as s


def _row(tf, ret, entry, sl, status="SL_HIT", d="SHORT", sym="X"):
    return {"timeframe": tf, "status": status, "realized_return_pct": ret,
            "entry_price": entry, "stop_loss": sl, "direction": d, "symbol": sym}


def test_wide_losers_make_pct_worse_than_r():
    closed = ([_row("1D", 2.0, 100, 104, "TP_HIT") for _ in range(6)] +   # 4% stops, +0.5R wins
              [_row("1D", -10.0, 100, 110) for _ in range(3)] +           # 10% stops, -1R losses
              [_row("1D", 1.0, 100, 101, "EXPIRED")])                      # not decided
    r = s.analyse(closed)["1D"]
    assert r["all"]["n"] == 9
    assert r["all"]["avg_pct"] < 0 and r["all"]["avg_r"] == round((6 * 0.5 - 3) / 9, 3)
    assert r["w_loss"]["median"] == 10.0 and r["w_win"]["median"] == 4.0
    assert r["past_stop"] == 0 and len(r["buckets"]) == 3
    assert r["worst"][0]["ret"] == -10.0


def test_past_stop_and_render():
    closed = [_row("BW", -20.5, 100, 110, sym="ABC"), _row("BW", 5.0, 100, 95, "TP_HIT")]
    res = s.analyse(closed)
    assert res["BW"]["past_stop"] == 1
    t = s.render_telegram(res)
    assert "ABC -20.5% (stop 10.0%, -2.05R)" in t and "no decided trades" in t


def test_tracker_view_uses_original_stop_not_moved_stop():
    # tracker view: stop_loss = current (moved to entry after TP1), original_stop = the real one
    win = {"timeframe": "1D", "status": "TP_HIT", "move_pct": 3.0, "direction": "SHORT",
           "entry": 100, "stop_loss": 100, "original_stop": 106, "symbol": "W"}
    loss = {"timeframe": "1D", "status": "SL_HIT", "move_pct": -6.0, "direction": "SHORT",
            "entry": 100, "stop_loss": 106, "original_stop": 106, "symbol": "L"}
    r = s.analyse([win, loss])["1D"]
    assert r["all"]["n"] == 2 and r["all"]["win_pct"] == 50.0
    assert r["w_win"]["median"] == 6.0 and r["all"]["avg_r"] == round((0.5 - 1) / 2, 3)
