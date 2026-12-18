"""Stock 1D backtest (HIP-3 check): gap-aware exits, cooldown, baseline, rule."""
import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import stock_1d_test as st                                             # noqa: E402

DAY = st.DAY_MS


def _bar(o, h, lo, c, k=0):
    return {"timestamp": k * DAY, "open": o, "high": h, "low": lo, "close": c, "volume": 1.0}


def test_gap_through_stop_fills_at_open():
    # entry 100, ATR 10 -> risk 15, stop 85; opens at 70 -> -2R before costs
    t = st.walk("LONG", 100.0, 10.0, [_bar(70, 72, 68, 71)])
    assert t["how"] == "gap stop" and abs(t["r"] - (-2 - st.COST * 100 / 15)) < 1e-9


def test_normal_stop_target_and_short_side():
    assert st.walk("LONG", 100.0, 10.0, [_bar(100, 101, 84, 90)])["how"] == "stop"
    t = st.walk("LONG", 100.0, 10.0, [_bar(100, 116, 99, 110)])
    assert t["win"] and abs(t["r"] - (1 - st.COST * 100 / 15)) < 1e-9
    assert st.walk("LONG", 100.0, 10.0, [_bar(130, 131, 129, 130)])["r"] < 1   # gap past target: no windfall
    assert st.walk("SHORT", 100.0, 10.0, [_bar(120, 121, 119, 120)])["how"] == "gap stop"
    assert st.walk("SHORT", 100.0, 10.0, [_bar(100, 101, 84, 90)])["win"]


def test_running_trade_not_counted_and_time_exit():
    assert st.walk("LONG", 100.0, 10.0, [_bar(100, 101, 99, 100)] * 5) is None
    t = st.walk("LONG", 100.0, 10.0, [_bar(100, 101, 99, 103)] * st.HOLD)
    assert t["how"] == "time" and abs(t["r"] - (3 / 15 - st.COST * 100 / 15)) < 1e-9


def _daily(n=320):
    return [_bar(100 + 5 * math.sin(k / 7), 103 + 5 * math.sin(k / 7), 97 + 5 * math.sin(k / 7),
                 100 + 5 * math.sin((k + 1) / 7), k) for k in range(n)]


def test_scan_cooldown_and_baseline():
    sig = lambda w, s, f: {"direction": "LONG", "strength": 70}             # noqa: E731
    got = st.scan(_daily(), "NVDA", signal_fn=sig)
    idx = sorted(e["ts"] // DAY for e in got["signal"])
    assert idx and all(b - a >= st.COOLDOWN for a, b in zip(idx, idx[1:]))
    assert len(got["base"]) > len(got["signal"])
    assert {e["direction"] for e in got["base"]} == {"LONG", "SHORT"}


def test_scan_runs_the_real_engine():
    got = st.scan(_daily(300), "NVDA")
    assert isinstance(got["signal"], list) and got["base"]


def _ev(r, ts, d="LONG", sym="NVDA"):
    return {"r": r, "win": r > 0, "ts": ts, "direction": d, "sym": sym, "how": "target"}


def test_rule_needs_both_eras_beating_the_baseline():
    a, b = st.ERA_SPLIT - DAY, st.ERA_SPLIT + DAY
    sig = [_ev(0.3, a) for _ in range(30)] + [_ev(0.3, b) for _ in range(30)]
    base = [_ev(0.1, a) for _ in range(100)] + [_ev(0.1, b) for _ in range(100)]
    s = st.summarize(sig, base, ["NVDA"])
    assert s["LONG"]["holds"] and not s["SHORT"]["holds"]
    drift = [_ev(0.5, a) for _ in range(100)] + [_ev(0.1, b) for _ in range(100)]
    assert not st.summarize(sig, drift, ["NVDA"])["LONG"]["holds"]          # loses to drift in era A
    few = [_ev(0.3, a) for _ in range(29)] + [_ev(0.3, b) for _ in range(30)]
    assert not st.summarize(few, base, ["NVDA"])["LONG"]["holds"]


def test_render_and_clean():
    a, b = st.ERA_SPLIT - DAY, st.ERA_SPLIT + DAY
    sig = [_ev(0.3, a) for _ in range(30)] + [_ev(0.3, b) for _ in range(30)]
    res = {"summary": st.summarize(sig, sig, ["NVDA"]), "symbols": ["NVDA"],
           "data": {"NVDA": {"n": 5000, "from": "1999", "src": "yahoo"}}}
    txt = st.render_telegram(res)
    assert "NVDA 5000 days from 1999 (yahoo)" in txt and "does not hold" in txt   # equal to baseline
    rows = st.clean([_bar(1, 2, 0.5, 1.5, 2), _bar(1, 2, 0.5, 1.5, 1), _bar(0, 2, 0.5, 1.5, 3)])
    assert [r["timestamp"] // DAY for r in rows] == [1, 2]


def test_clean_rejects_monthly_bars():
    monthly = [_bar(1, 2, 0.5, 1.5, 30 * k) for k in range(300)]
    assert st.clean(monthly) == []
    weekdays = [_bar(1, 2, 0.5, 1.5, k) for k in range(400) if k % 7 not in (5, 6)]
    assert len(st.clean(weekdays)) == len(weekdays)
