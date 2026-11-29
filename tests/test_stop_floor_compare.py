import scalp_live as sl
import stop_floor_compare as sf


def test_floor_is_restored_after_each_book():
    before = sl.STOP_MIN_PCT
    sf.book_with_floor([], {}, 0.008)
    assert sl.STOP_MIN_PCT == before


def test_wider_floor_widens_a_close_swing_stop():
    bars = []
    p = 100.0
    for i in range(60):
        o = p
        p += 0.05 if i % 2 else -0.05
        bars.append({"timestamp": i, "open": o, "high": max(o, p) + 0.02, "low": min(o, p) - 0.02, "close": p})
    import sweep_fvg
    piv = sweep_fvg.pivots(bars)
    old = sl.STOP_MIN_PCT
    try:
        sl.STOP_MIN_PCT = 0.002
        a = sl.exits(bars, 59, "LONG", piv)
        sl.STOP_MIN_PCT = 0.008
        b = sl.exits(bars, 59, "LONG", piv)
    finally:
        sl.STOP_MIN_PCT = old
    close = bars[59]["close"]
    assert (close - b["sl"]) / close >= 0.008 - 1e-9
    assert (close - b["sl"]) >= (close - a["sl"])


def test_render():
    rows = {f: {"trades": 40, "per_day": 0.7, "win_rate_pct": 45, "pf_usd": 1.0, "pnl_usd": 1, "max_dd_usd": 5,
                "avg_stop_pct": 0.5} for f in sf.FLOORS}
    text = sf.render_telegram({"window": {"start": "2026-09-01T", "end": "2026-10-31T", "days": 60.0},
                               "rows": rows, "ok": {f: False for f in sf.FLOORS[1:]}})
    assert "floor 0.2% (as now)" in text and "none" in text
