import stall_check as s

D = s.DAY_MS
NOW = 1_800_000_000_000


def _iso(ms):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat()


def test_stalled_version_and_other_versions_listed():
    v = [{"generated_at": _iso(NOW - 8 * D), "status": "SL_HIT", "strategy_version": "v53_4h_avg"}]
    allr = v + [{"generated_at": _iso(NOW - D), "status": "OPEN", "strategy_version": "v60_close_top5",
                 "strategy_name": "close", "timeframe": "1D"}]
    out = s.summarize(allr, v, NOW)
    assert out["v_idle_days"] == 8.0 and out["v_windows"] == {1: 0, 3: 0, 7: 0, 14: 1}
    t = s.render_telegram(out, "v53_4h_avg")
    assert "🔴 v53_4h_avg: no new signal for 8.0 days" in t and "v60_close_top5 · 1D: 1" in t


def test_recording_and_empty():
    v = [{"generated_at": _iso(NOW - D // 4), "status": "OPEN"}]
    assert "✅" in s.render_telegram(s.summarize(v, v, NOW), "x")
    assert "no rows found" in s.render_telegram(s.summarize([], [], NOW), "x")
