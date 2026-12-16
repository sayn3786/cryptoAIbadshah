import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import bottom_wait_test as bw  # noqa: E402
import reversal_1d_test as rv  # noqa: E402

DAY = rv.DAY_MS


def _c(i, o, h, l, c):
    return {"timestamp": i * DAY, "open": o, "high": h, "low": l, "close": c, "volume": 1}


def _flat(n, px=100.0):
    return [_c(i, px, px + 1, px - 1, px) for i in range(n)]


def test_entries_now_div_and_confirm():
    daily = _flat(60)
    states = {i: {} for i in range(60)}
    states[13] = {"div": True}
    daily[15] = _c(15, 100, 103, 99, 102.5)          # close above previous 5 highs (101)
    e = bw.entries(daily, states, 10)
    assert e["NOW"] == 10
    assert e["DIVERGENCE"] == 13
    assert e["DIV+CONFIRM"] == 15
    assert e["CONFIRM"] == 15


def test_entries_wait_never_triggers():
    daily = _flat(60)
    states = {i: {} for i in range(60)}
    e = bw.entries(daily, states, 10)
    assert e["DIVERGENCE"] is None and e["DIV+CONFIRM"] is None and e["CONFIRM"] is None


def test_scan_fires_once_per_cooldown_and_counts_missed_as_zero():
    n = rv.LOOKBACK + 80
    daily = _flat(n)
    hi = set(range(rv.LOOKBACK, rv.LOOKBACK + 3)) | {rv.LOOKBACK + 10}

    def fake(window, sym, fg):
        i = int(window[-1]["timestamp"]) // DAY
        return {"mode": "bottom", "level": "high" if i in hi else "low", "div": False}

    evs = bw.scan(daily, "X", state_fn=fake)
    assert len(evs) == 1                                 # the second fresh HIGH is inside the cooldown
    ev = evs[0]
    assert ev["plans"]["NOW"]["result"] == "open"
    assert ev["plans"]["DIVERGENCE"] is None
    st = bw.plan_stats(evs, "DIVERGENCE")
    assert st["n"] == 0 and st["per_event_r"] == 0.0 and st["fill_pct"] == 0.0


def _ev(ts, now_r, wait_r):
    t = lambda r: None if r is None else {"result": "target" if r > 0 else "stop", "r": r,  # noqa: E731
                                          "wait_days": 0}
    return {"ts": ts, "plans": {"NOW": t(now_r), "DIVERGENCE": t(wait_r),
                                "DIV+CONFIRM": t(wait_r), "CONFIRM": t(wait_r)}}


def test_judge_needs_both_halves():
    evs = [_ev(1, -1.0, 1.0) for _ in range(40)] + [_ev(10 ** 12, -1.0, 1.0) for _ in range(40)]
    s = bw.summarize(evs, 10 ** 6)
    assert s["answers"]["DIVERGENCE"]["answer"] == "WAIT BETTER"
    evs2 = [_ev(1, -1.0, 1.0) for _ in range(40)] + [_ev(10 ** 12, 1.0, -1.0) for _ in range(40)]
    s2 = bw.summarize(evs2, 10 ** 6)
    assert s2["answers"]["DIVERGENCE"]["answer"] == "no consistent answer"


def test_judge_no_long_pays_and_too_few():
    now = {"n": 40, "avg_r": -0.1, "per_event_r": -0.1}
    wait = {"n": 40, "avg_r": -0.05, "per_event_r": -0.02}
    assert bw.judge(now, wait) == "NO LONG PAYS"
    assert bw.judge(now, {**wait, "n": 5}) == "too few"


def test_render_has_no_crash():
    evs = [_ev(1, -1.0, 1.0) for _ in range(5)]
    res = {"summary": bw.summarize(evs, 10 ** 6), "coins": ["BTC"], "days": 2000,
           "cutoff": "2025-12-16T00:00:00", "fg_days": 0}
    assert "ANSWERS" in bw.render_telegram(res)
