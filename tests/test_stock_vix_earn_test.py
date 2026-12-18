"""Stock 1D + VIX + earnings-skip backtest: VIX score, EDGAR parsing, cut exits, rule."""
import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import stock_vix_earn_test as sv                                       # noqa: E402

DAY = sv.DAY_MS


def _bar(o, h, lo, c, k=0):
    return {"timestamp": k * DAY, "open": o, "high": h, "low": lo, "close": c, "volume": 1.0}


def test_vix_high_is_extreme_fear():
    vix = [_bar(15, 15, 15, 15, k) for k in range(300)]
    vix[-1] = _bar(40, 40, 40, 40, 299)
    vix[-2] = _bar(10, 10, 10, 10, 298)
    fg = sv.vix_fg(vix)
    assert fg[299 * DAY] == 0 and fg[298 * DAY] == 100 and min(fg) == sv.VIX_LOOKBACK * DAY


def test_edgar_items_2_02_and_12_only():
    f = {"form": ["8-K", "8-K", "10-Q", "8-K/A", "8-K"],
         "filingDate": ["2020-02-13", "2020-03-01", "2020-02-20", "2004-05-06", "2020-05-21"],
         "items": ["2.02,9.01", "5.02", "", "12", "2.02"]}
    days = sorted(sv._earn_days(f))
    assert len(days) == 3 and days[0] < days[1] < days[2]


def test_cut_index_exits_the_close_before_release():
    day_ts = [k * DAY for k in range(30)]
    assert sv.cut_index(day_ts, [10 * DAY], 5) == 4        # bars 6..9 held, out at bar 9's close
    assert sv.cut_index(day_ts, [6 * DAY], 5) == 0         # release is the next bar: no entry
    assert sv.cut_index(day_ts, [5 * DAY], 5) is None      # already past
    assert sv.cut_index(day_ts, [], 5) is None


def test_walk_cut():
    flat = [_bar(100, 101, 99, 103)] * 25
    t = sv.walk_cut("LONG", 100.0, 10.0, flat, 4)
    assert t["how"] == "earnings exit" and abs(t["r"] - (3 / 15 - sv.st.COST * 100 / 15)) < 1e-9
    assert sv.walk_cut("LONG", 100.0, 10.0, flat, 0) == {"skip": True}
    hit = [_bar(100, 116, 99, 110)] + flat
    assert sv.walk_cut("LONG", 100.0, 10.0, hit, 4)["how"] == "target"
    assert sv.walk_cut("LONG", 100.0, 10.0, flat, None)["how"] == "time"
    assert sv.walk_cut("LONG", 100.0, 10.0, flat[:2], 4) is None


def _daily(n=320):
    return [_bar(100 + 5 * math.sin(k / 7), 103 + 5 * math.sin(k / 7), 97 + 5 * math.sin(k / 7),
                 100 + 5 * math.sin((k + 1) / 7), k) for k in range(n)]


def test_scan_books_and_vix_reaches_the_engine():
    seen = []

    def sig(w, s, f):
        seen.append(f)
        return {"direction": "LONG", "strength": 70 if f is None else 50}
    fg = {k * DAY: 10 for k in range(320)}
    got = sv.scan(_daily(), "NVDA", fg, [260 * DAY, 300 * DAY], signal_fn=sig)
    b = got["books"]
    assert b["BASE"] and not b["VIX"] and not b["BOTH"] and b["EARN"]
    assert 10 in seen and None in seen
    assert any(e["how"] == "earnings exit" for e in b["EARN"] + got["base"]["earn"])
    assert len(got["base"]["earn"]) < len(got["base"]["plain"])


def test_scan_real_engine():
    got = sv.scan(_daily(300), "SPY", {k * DAY: 50 for k in range(300)}, [])
    assert got["base"]["plain"]


def _ev(r, ts, d="LONG", sym="NVDA"):
    return {"r": r, "win": r > 0, "ts": ts, "direction": d, "sym": sym, "how": "target"}


def test_rule_on_the_both_book():
    a, z = sv.st.ERA_SPLIT - DAY, sv.st.ERA_SPLIT + DAY
    good = [_ev(0.3, a) for _ in range(30)] + [_ev(0.3, z) for _ in range(30)]
    base = [_ev(0.1, a) for _ in range(100)] + [_ev(0.1, z) for _ in range(100)]
    books = {"BASE": [], "VIX": [], "EARN": [], "BOTH": good}
    s = sv.summarize(books, {"plain": base, "earn": base}, ["NVDA"])
    assert s["LONG"]["holds"] and not s["SHORT"]["holds"]
    books2 = {"BASE": good, "VIX": good, "EARN": good, "BOTH": good[:59]}
    assert not sv.summarize(books2, {"plain": base, "earn": base}, ["NVDA"])["LONG"]["holds"]
    txt = sv.render_telegram({"summary": s, "data": {"NVDA": "7000 days from 1999"}, "symbols": ["NVDA"]})
    assert "LONGs (VIX + earnings): ✅ HOLDS" in txt and "SHORTs (VIX + earnings): ❌" in txt
