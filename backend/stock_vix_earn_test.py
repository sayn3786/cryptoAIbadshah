"""
The 1D engine on stocks WITH VIX and an earnings skip. A pre-registered test
(written Dec 18 2026, before any data was fetched), the follow-up to
stock_1d_test (which failed: crypto-only inputs missing, earnings gaps).

THE TWO ADDITIONS (both fixed before the run, no tuning):
  VIX       fed to the engine through its existing Fear & Greed input:
            fg = 100 - percentile of today's VIX close within the past 252
            trading days (VIX at a 1-year high -> fg 0 "Extreme Fear"). The
            engine's own contrarian F&G scoring then applies - no new rule.
  EARNINGS  never hold through an earnings release. Release day = the filing
            date of an 8-K with Item 2.02 (or 12, pre-Aug-2004) "Results of
            Operations" on SEC EDGAR. A trade exits at the close of the bar
            BEFORE the release day; no entry if the next bar is release day.
            Index ETFs have no earnings. Stocks before EDGAR coverage are
            traded without the skip (coverage is shown in the report).

SYMBOLS     NVDA, TSLA, QQQ (as before) + SPY and DIA (never tested: guards
            against building on QQQ's look in the first run).
TRADES      as stock_1d_test: LONG / SHORT 62+, 20-bar cooldown, 1:1 at 1.5 x
            ATR(14), max 20 bars, gap-aware stops, 0.20% costs.
BOOKS       BASE (engine as before) · VIX · EARN · BOTH. Baselines: the same
            trade on EVERY bar, with the same exits as the book (the earnings
            books' baseline also skips earnings).
ERAS        A: before 2016-01-01   B: 2016 -> now   (pooled over the 5 symbols)

THE RULE (fixed before the run), per direction, on the BOTH book:
            30+ trades, avg R > 0 after costs, AND avg R > its every-bar
            baseline, in BOTH eras. VIX-only / EARN-only / per-symbol rows
            are context only.

Run (CI only):  python -m stock_vix_earn_test --telegram
"""
from __future__ import annotations

import sys
from bisect import bisect_left
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional, Sequence, Set

import dxy_filter_test as dx
import reversal_1d_test as rv
import stock_1d_test as st
import tao_case_1d_test as tc

DAY_MS = st.DAY_MS
SYMBOLS = {"NVDA": "NVDA", "TSLA": "TSLA", "QQQ": "QQQ (Nasdaq-100)", "SPY": "SPY (S&P 500)",
           "DIA": "DIA (Dow)"}
CIK = {"NVDA": 1045810, "TSLA": 1318605}
VIX_LOOKBACK = 252
BOOKS = ("BASE", "VIX", "EARN", "BOTH")
SEC_UA = {"User-Agent": "cryptoaibadshah-backtest research@example.com"}


# ── VIX -> fear & greed style score ─────────────────────────────────────────
def vix_fg(vix: Sequence[Dict]) -> Dict[int, int]:
    """{day ms: 0..100}; 100 - percentile of the close within the past 252 closes."""
    closes = [(int(c["timestamp"]) // DAY_MS * DAY_MS, float(c["close"])) for c in vix]
    out = {}
    for i in range(VIX_LOOKBACK, len(closes)):
        win = [v for _, v in closes[i - VIX_LOOKBACK + 1:i + 1]]
        today = closes[i][1]
        pct = 100.0 * sum(1 for v in win if v < today) / (len(win) - 1)
        out[closes[i][0]] = int(round(100 - pct))
    return out


# ── earnings days from SEC EDGAR ────────────────────────────────────────────
def _earn_days(filings: Dict) -> Set[int]:
    out = set()
    forms, dates, items = (filings.get(k) or [] for k in ("form", "filingDate", "items"))
    for f, d, it in zip(forms, dates, items + [""] * (len(forms) - len(items))):
        if not str(f).startswith("8-K"):
            continue
        codes = {x.strip() for x in str(it or "").split(",")}
        if "2.02" in codes or "12" in codes:
            try:
                out.add(int(datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000))
            except (TypeError, ValueError):
                continue
    return out


def fetch_earnings(sym: str, session=None, log=print) -> Set[int]:
    import requests
    s = session or requests.Session()
    base = "https://data.sec.gov/submissions/"
    try:
        j = s.get(f"{base}CIK{CIK[sym]:010d}.json", headers=SEC_UA, timeout=30).json()
        days = _earn_days((j.get("filings") or {}).get("recent") or {})
        for f in (j.get("filings") or {}).get("files") or []:
            days |= _earn_days(s.get(base + f["name"], headers=SEC_UA, timeout=30).json())
    except Exception as exc:                             # noqa: BLE001
        log(f"  {sym}: EDGAR failed ({type(exc).__name__})")
        return set()
    log(f"  {sym}: {len(days)} earnings days")
    return days


def cut_index(day_ts: Sequence[int], earn: Sequence[int], i: int) -> Optional[int]:
    """Bars a trade entered at bar i may hold before the next release day:
    the release-day bar is index i+k -> hold k-1 bars (exit at the close before)."""
    k = bisect_left(earn, day_ts[i] + 1)
    if k >= len(earn):
        return None
    j = bisect_left(day_ts, earn[k])
    return None if j >= len(day_ts) else j - i - 1


# ── trades ──────────────────────────────────────────────────────────────────
def walk_cut(direction: str, entry: float, atr: float, after: Sequence[Dict],
             hold: Optional[int]) -> Optional[Dict]:
    """stock_1d_test.walk, but out at the close of bar `hold` if earnings is next."""
    if hold is None or hold >= st.HOLD:
        return st.walk(direction, entry, atr, after)
    if hold <= 0:
        return {"skip": True}
    t = st.walk(direction, entry, atr, after[:hold])
    if t is not None:
        return t                                         # stop / target before earnings
    if len(after) < hold:
        return None
    sgn, risk = (1 if direction == "LONG" else -1), st.ATR_MULT * atr
    r = sgn * (float(after[hold - 1]["close"]) - entry) / risk - st.COST * entry / risk
    return {"r": r, "win": r > 0, "how": "earnings exit"}


def scan(daily: Sequence[Dict], sym: str, fg: Dict[int, int], earn: Sequence[int], *,
         signal_fn: Callable = tc.signal_at) -> Dict:
    books = {b: [] for b in BOOKS}
    base = {"plain": [], "earn": []}
    last = {b: {} for b in BOOKS}
    day_ts = [int(c["timestamp"]) // DAY_MS * DAY_MS for c in daily]
    earn = sorted(earn)
    for i in range(rv.LOOKBACK - 1, len(daily) - 1):
        window = list(daily[i - rv.LOOKBACK + 1:i + 1])
        atr = rv._atr(window)
        if not atr:
            continue
        ts, entry, after = day_ts[i], float(window[-1]["close"]), daily[i + 1:]
        hold = cut_index(day_ts, earn, i) if earn else None
        for d in ("LONG", "SHORT"):
            t = st.walk(d, entry, atr, after)
            if t:
                base["plain"].append({**t, "ts": ts, "direction": d, "sym": sym})
            t = walk_cut(d, entry, atr, after, hold)
            if t and not t.get("skip"):
                base["earn"].append({**t, "ts": ts, "direction": d, "sym": sym})
        f = fg.get(ts)
        s0 = signal_fn(window, sym, None) or {}
        s1 = signal_fn(window, sym, f) or {} if f is not None else s0
        for b, s, cut in (("BASE", s0, False), ("VIX", s1, False), ("EARN", s0, True), ("BOTH", s1, True)):
            d = s.get("direction")
            if d not in ("LONG", "SHORT") or float(s.get("strength") or 0) < st.FLOOR \
                    or i - last[b].get(d, -10 ** 9) < st.COOLDOWN:
                continue
            t = walk_cut(d, entry, atr, after, hold) if cut else st.walk(d, entry, atr, after)
            if t and not t.get("skip"):
                last[b][d] = i
                books[b].append({**t, "ts": ts, "direction": d, "sym": sym})
    return {"books": books, "base": base}


# ── verdict ─────────────────────────────────────────────────────────────────
def summarize(books: Dict[str, List[Dict]], base: Dict[str, List[Dict]], syms: Sequence[str]) -> Dict:
    out = {}
    eras = (("A", lambda e: e["ts"] < st.ERA_SPLIT), ("B", lambda e: e["ts"] >= st.ERA_SPLIT))
    for d in ("LONG", "SHORT"):
        x = {}
        for b in BOOKS:
            bl = base["earn" if b in ("EARN", "BOTH") else "plain"]
            x[b] = {k: st.judge([e for e in books[b] if e["direction"] == d and f(e)],
                                [e for e in bl if e["direction"] == d and f(e)]) for k, f in eras}
        x["holds"] = x["BOTH"]["A"]["pass"] and x["BOTH"]["B"]["pass"]
        x["per"] = {sy: st.judge([e for e in books["BOTH"] if e["direction"] == d and e["sym"] == sy],
                                 [e for e in base["earn"] if e["direction"] == d and e["sym"] == sy])
                    for sy in syms}
        x["earn_exits"] = sum(1 for e in books["BOTH"] if e["direction"] == d and e["how"] == "earnings exit")
        out[d] = x
    return out


def _row(e: Dict) -> str:
    return f"{dx._s(e['sig'])} | every bar {'none' if not e['base']['n'] else format(e['base']['avg_r'], '+.3f') + 'R'}"


def render_telegram(res: Dict) -> str:
    s = res["summary"]
    L = ["📈 1D engine on stocks + VIX + earnings skip (pre-registered)",
         "NVDA, TSLA, QQQ + SPY, DIA (new) · LONG / SHORT 62+ · 20-bar cooldown · 1:1 at 1.5 × ATR · "
         "max 20 bars · gap-aware · 0.20% costs · VIX → F&G (1-year percentile) · out before 8-K 2.02 "
         "earnings · baseline = same trade on every bar, same exits",
         "Data: " + " · ".join(f"{k} {v}" for k, v in res["data"].items()), ""]
    for d in ("LONG", "SHORT"):
        x = s[d]
        L.append(f"━━ {d}s (VIX + earnings): {'✅ HOLDS' if x['holds'] else '❌ does not hold'}")
        for k, nm in (("A", "before 2016"), ("B", "2016 → now")):
            e = x["BOTH"][k]
            L.append(f"  {nm}: {'✅' if e['pass'] else '❌'} {_row(e)} · total {e['sig']['total_r']:+.1f}R")
        for b, nm in (("BASE", "engine only"), ("VIX", "VIX only"), ("EARN", "earnings only")):
            L.append(f"  {nm}: before 2016 {dx._s(x[b]['A']['sig'])} | 2016+ {dx._s(x[b]['B']['sig'])}")
        for sy, e in x["per"].items():
            L.append(f"  {SYMBOLS.get(sy, sy)}: {_row(e)}")
        L.append(f"  earnings exits: {x['earn_exits']}")
        L.append("")
    held = [d for d in ("LONG", "SHORT") if s[d]["holds"]]
    L.append("Verdict — 1D engine + VIX + earnings skip on stocks: " +
             (f"{' and '.join(held)} HOLD ✅ (next: paper-trade, never real money first)" if held
              else "does not hold ❌ (keep the bot crypto-only)"))
    L.append(f"Rule fixed before the run, per direction, on the VIX + earnings book: {st.MIN_N}+ trades, avg R > 0 "
             "after costs AND > the every-bar baseline (same exits), in BOTH eras, pooled over 5 symbols. "
             "Other books and per-symbol rows are context. Related symbols - fewer real observations than trades.")
    return "\n".join(L)


def run(daily: Dict[str, List[Dict]], fg: Dict[int, int], earn: Dict[str, Set[int]], *, log=print, **kw) -> Dict:
    books, base = {b: [] for b in BOOKS}, {"plain": [], "earn": []}
    for sym, rows in daily.items():
        got = scan(rows, sym, fg, sorted(earn.get(sym) or ()), **kw)
        for b in BOOKS:
            books[b] += got["books"][b]
        for k in base:
            base[k] += got["base"][k]
        log(f"  {sym}: scanned")                         # no results in the public log
    return {"events": sum(len(v) for v in books.values()), "summary": summarize(books, base, list(daily)),
            "symbols": list(daily)}


def _yr(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y")


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="stock_vix_earn_test", description=__doc__.split("\n\n")[0])
    ap.add_argument("--telegram", action="store_true")
    args = ap.parse_args(argv)
    import entry_exit_compare as ee
    log = lambda m: print(m, file=sys.stderr)          # noqa: E731
    daily, data = {}, {}
    for sym in SYMBOLS:
        rows, src = st.fetch(sym, log=log)
        if rows:
            daily[sym] = rows
            data[sym] = f"{len(rows)} days from {_yr(rows[0]['timestamp'])}"
    vix, _ = st.fetch("^VIX", log=log)
    fg = vix_fg(vix) if vix else {}
    earn = {sym: fetch_earnings(sym, log=log) for sym in CIK}
    if len(daily) < len(SYMBOLS) or not fg or not all(earn.values()):
        print(f"data missing (symbols {len(daily)}/{len(SYMBOLS)}, vix days {len(fg)}, "
              f"earnings {sum(1 for v in earn.values() if v)}/{len(CIK)}); nothing sent")
        return 1
    data["VIX"] = f"{len(fg)} days from {_yr(min(fg))}"
    for sym, days in earn.items():
        data[f"{sym} earnings"] = f"{len(days)} from {_yr(min(days))}"
    res = run(daily, fg, earn, log=log)
    res["data"] = data
    text = render_telegram(res)
    if args.telegram:
        import weekly_report
        try:
            sent = ee.send_parts(ee.split_message(text), weekly_report.send_private)
        except Exception as exc:                         # noqa: BLE001
            sent = False          # never print it: the URL carries the bot token
            print(f"telegram error: {type(exc).__name__}")
        print(f"events: {res['events']}; symbols replayed: {len(res['symbols'])}; "
              f"telegram: {'sent' if sent else 'NOT sent'}")
        return 0 if sent else 1
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
