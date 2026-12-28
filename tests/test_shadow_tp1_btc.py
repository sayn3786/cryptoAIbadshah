import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import shadow_tp1_btc as st                                           # noqa: E402
import weekly_report as wr                                            # noqa: E402

D = st.DAY_MS
T0 = st.START_MS


def _btc(n, last_close):
    """n daily candles opening so that the last one closes at T0 + D."""
    first_open = T0 - (n - 1) * D
    return [{"timestamp": first_open + i * D, "close": 100.0} for i in range(n - 1)] + \
           [{"timestamp": T0, "close": last_close}]


def _iso(ms):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat()


def _row(direction="LONG", tp1_hit=True, real=2.0, gen=T0 + D + 60_000, tf="1D", status="CLOSED"):
    return {"symbol": "ETH", "timeframe": tf, "status": status, "direction": direction, "entry_price": "100",
            "stop_loss": "90" if direction == "LONG" else "110", "realized_return_pct": str(real),
            "generated_at": _iso(gen), "candle_close_time": _iso(T0 + D),
            "targets": [{"target_number": 1, "target_price": "106" if direction == "LONG" else "94",
                         "hit_at": _iso(gen + D) if tp1_hit else None},
                        {"target_number": 2, "target_price": "120" if direction == "LONG" else "80",
                         "hit_at": None}]}


def test_btc_weak_keyed_by_candle_close():
    w = st.btc_weak_by_close(_btc(60, 90.0))
    assert w[T0 + D] is True and w[T0] is False
    assert w[T0 - 58 * D] is None


def test_switch_only_when_weak_and_tp1_hit():
    weak = st.btc_weak_by_close(_btc(60, 90.0))
    s = st.score(_row(real=2.0), weak)                  # thirds made +2% = 0.2R
    assert s["switched"] and abs(s["real_r"] - 0.2) < 1e-9 and abs(s["shadow_r"] - 0.6) < 1e-9
    s = st.score(_row(direction="SHORT", real=2.0), weak)
    assert s["switched"] and abs(s["shadow_r"] - 0.6) < 1e-9
    s = st.score(_row(tp1_hit=False, real=-10.0), weak)
    assert not s["switched"] and s["shadow_r"] == s["real_r"] == -1.0
    strong = st.btc_weak_by_close(_btc(60, 110.0))
    s = st.score(_row(), strong)
    assert not s["switched"] and s["shadow_r"] == s["real_r"]


def test_only_closed_1d_picks_from_start():
    weak = st.btc_weak_by_close(_btc(60, 90.0))
    assert st.score(_row(tf="4H"), weak) is None
    assert st.score(_row(status="CANCELLED"), weak) is None
    assert st.score(_row(gen=T0 - 1), weak) is None


def test_summary_verdict_waits_then_judges():
    btc = _btc(60, 90.0)
    s = st.summary([_row()] * 5, btc, T0 + 10 * D)
    assert s["n"] == 5 and s["switched_n"] == 5 and s["verdict"].startswith("in progress")
    s = st.summary([_row()] * 40, btc, T0 + 61 * D)
    assert "HELD" in s["verdict"] and "✅" in s["verdict"]
    s = st.summary([_row(tp1_hit=False)] * 40, btc, T0 + 61 * D)
    assert "did not hold" in s["verdict"]


def test_weekly_report_shows_the_shadow():
    s = st.summary([_row()] * 3, _btc(60, 90.0), T0 + 5 * D)
    text = wr.build_message(week_label="2026-W50", strategy_version="v", shadow_tp1=s)
    assert "Shadow test" in text and "Shadow B: avg +0.600R" in text
    assert "Shadow test" not in wr.build_message(week_label="w", strategy_version="v")


def _daily(n_coins=12, strong="ETH"):
    """daily candles closing up to T0 + D; `strong` rises fastest, BTC flat."""
    out = {}
    syms = ["BTC", "ETH"] + [f"C{k}" for k in range(n_coins - 2)]
    for k, sym in enumerate(syms):
        g = 0.03 if sym == strong else 0.001 * k
        out[sym] = [{"timestamp": T0 - (40 - i) * D, "close": 100 * (1 + g) ** i} for i in range(41)]
    return out


def test_rs_ranks_and_t_rule():
    rs = st.rs_by_close(_daily())
    day = rs[T0 + D]
    assert day["ETH"] == 1.0 and day["BTC"] == 0.0
    assert st.t_keeps("ETH", "LONG", day) and not st.t_keeps("ETH", "SHORT", day)
    assert st.t_keeps("BTC", "SHORT", day) and st.t_keeps("ZZZ", "LONG", day) and st.t_keeps("ETH", "SHORT", None)


def test_summary_t_lines_and_verdict():
    btc = _btc(60, 90.0)
    daily = _daily()
    rows = [_row()] * 20 + [_row(direction="SHORT", real=-10.0, tp1_hit=False)] * 20
    s = st.summary(rows, btc, T0 + 61 * D, daily)
    t = s["t"]
    assert t["on"] and t["kept_n"] == 20 and t["read_n"] == 40 and t["avg_r"] == 0.2
    assert "T HELD" in t["verdict"]                       # kept 50%, +0.2R vs all -0.4R
    txt = "\n".join(st.lines(s))
    assert "relative strength" in txt and "Kept 20 of 40" in txt
    s = st.summary(rows, btc, T0 + 61 * D)                 # no candles: T off, B still judged
    assert not s["t"]["on"] and "candles unavailable" in "\n".join(st.lines(s))


def test_usdt_symbol_normalized():
    rs = st.rs_by_close(_daily())
    row = dict(_row(direction="SHORT"), symbol="ETHUSDT")
    assert st.score(row, {}, rs)["t_keep"] is False


def test_week_ranks_and_r_rule():
    wk = st.week_by_close(_daily())
    day = wk[T0 + D]
    assert day["ETH"] == 1.0 and day["BTC"] == 0.0
    assert not st.r_keeps("ETH", "LONG", day) and st.r_keeps("ETH", "SHORT", day)
    assert not st.r_keeps("BTC", "SHORT", day) and st.r_keeps("BTC", "LONG", day)
    assert st.r_keeps("ZZZ", "LONG", day) and st.r_keeps("ETH", "LONG", None)


def test_summary_r_line_and_verdict():
    btc = _btc(60, 90.0)
    rows = [_row(direction="SHORT")] * 20 + [_row(real=-10.0, tp1_hit=False)] * 20   # ETH: strongest week
    s = st.summary(rows, btc, T0 + 61 * D, _daily())
    r = s["r"]
    assert r["on"] and r["kept_n"] == 20 and r["read_n"] == 40 and r["avg_r"] == 0.2
    assert "R HELD" in r["verdict"]
    txt = "\n".join(st.lines(s))
    assert "extreme week" in txt and "Kept 20 of 40" in txt
    s = st.summary(rows, btc, T0 + 10 * D, _daily())
    assert s["r"]["verdict"].startswith("in progress")


O0 = st.O_START_MS


def test_shadow_o_any_market_from_its_own_start():
    strong = st.btc_weak_by_close(_btc(60, 110.0))     # BTC strong: B does not switch, O still does
    s = st.score(_row(gen=O0 + 60_000), strong)
    assert s["o_in"] and not s["switched"] and abs(s["o_r"] - 0.6) < 1e-9
    s = st.score(_row(tp1_hit=False, real=-10.0, gen=O0 + 60_000), strong)
    assert s["o_r"] == s["real_r"] == -1.0
    assert st.score(_row(gen=O0 - 60_000), strong)["o_in"] is False   # before O's start: B only


def test_shadow_o_verdict_waits_then_judges():
    btc = _btc(60, 110.0)
    early = [_row(gen=O0 + 60_000) for _ in range(45)]
    s = st.summary(early, btc, O0 + 10 * D)
    assert s["o"]["n"] == 45 and s["o"]["verdict"].startswith("in progress: day 10 of 60")
    s = st.summary(early, btc, O0 + 61 * D)              # +0.6R vs +0.2R a pick: held
    assert s["o"]["verdict"].startswith("O HELD")
    flat = [_row(real=6.0, gen=O0 + 60_000) for _ in range(45)]     # thirds already +0.6R
    assert st.summary(flat, btc, O0 + 61 * D)["o"]["verdict"].startswith("O did not hold")
    text = "\n".join(st.lines(st.summary(early, btc, O0 + 10 * D)))
    assert "all-out at TP1, any market (from Dec 29)" in text and "Shadow O: avg +0.600R" in text
