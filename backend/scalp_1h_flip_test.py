"""
The scalp turned around: TRADE the 1H signal, CONFIRM on the last four 15m
candles. A pre-registered test (written Dec 6 2026, before any run).

Why (the owner): the live scalp reads the 15m engine and asks the 1H for
agreement. A change shows up on the LOWER timeframe first, so the 1H could
pick the trade and the 15m candles say whether it is still going that way.

Note: the last four closed 15m candles ARE the 1H candle that just closed,
so their direction alone repeats the 1H candle. The confirmations look at
how that hour moved INSIDE it - did it finish its way, or fade at the end.

The trades: at every 1H close, each scalp coin's 1H ENGINE read (240 closed
1H candles built from 15m ones, no look-ahead) at strength >= 62, LONG or
SHORT; entry at the next 15m open; stop 1.5 x ATR(14) of 1H from the close,
target 1.5R; $5 risk; max 12 hours; one position per coin; walked on 15m
candles, stop first inside a candle; costs as the live book
(scalp_baseline.struct_book). Confirmations, on the 4 x 15m of that hour:
  A   none - the 1H signal alone
  B   the LAST 15m candle closed its way (up for a long)
  C   3 of the 4 closed its way
  D   the hour closed STRONG: the last 15m close in the third of the hour's
      range on its side (top third for a long)
  E   the 15m ENGINE read at that same close points the same way (any
      strength) - today's logic exactly swapped
Each is also run with RANDOM directions on the same entries (50 runs).

Periods: three 60-day windows ending 0, 135 and 270 days ago.

A CONFIRMATION WORKS only if, in at least 2 of the 3 periods, it PASSES
(30+ trades, a profit, PF >= 1.2 AND above the best 5% of the random-
direction runs) AND it makes a profit in all 3. Of those, the one with the
most total $. Coins move together; a borderline pass is a reason for a
testnet trial, not real money.

Before the real run: a dry run on random-walk prices with random 1H / 15m
reads (no edge by construction) - nothing may pass there.

    python -m scalp_1h_flip_test --telegram
    python -m scalp_1h_flip_test --dry-run 10
"""
from __future__ import annotations

import bisect
import random
import sys
from typing import Callable, Dict, List, Optional, Sequence

import scalp_baseline as sb
import scalp_compare as sc
import scalp_struct_compare as ss

M15, HOUR_MS = sc.M15, sc.HOUR_MS
FLOOR = 62.0
ATR_STOP, TARGET_R, HOLD_H = 1.5, 1.5, 12
H1_WINDOW = 240
PERIODS = (0, 135, 270)
DAYS = 60
SEEDS = 50
CONFIRMS = ("A", "B", "C", "D", "E")
NAMES = {"A": "A · 1H signal alone", "B": "B · last 15m closed its way",
         "C": "C · 3 of 4 15m its way", "D": "D · hour closed strong (last 15m in its third)",
         "E": "E · 15m engine agrees (today's logic swapped)"}


def atr(bars: Sequence[Dict], n: int = 14) -> Optional[float]:
    if len(bars) < n + 1:
        return None
    trs = [max(float(b["high"]) - float(b["low"]), abs(float(b["high"]) - float(p["close"])),
               abs(float(b["low"]) - float(p["close"]))) for p, b in zip(bars[-n - 1:-1], bars[-n:])]
    return sum(trs) / n


def confirm(kind: str, direction: str, q: Sequence[Dict], m15_dir: Optional[str]) -> bool:
    """The confirmation on the hour's four 15m candles `q` (oldest first)."""
    sgn = 1 if direction == "LONG" else -1
    way = [sgn * (float(c["close"]) - float(c["open"])) > 0 for c in q]
    if kind == "A":
        return True
    if kind == "B":
        return way[-1]
    if kind == "C":
        return sum(way) >= 3
    if kind == "D":
        hi, lo = max(float(c["high"]) for c in q), min(float(c["low"]) for c in q)
        if hi <= lo:
            return False
        pos = (float(q[-1]["close"]) - lo) / (hi - lo)
        return pos >= 2 / 3 if sgn > 0 else pos <= 1 / 3
    if kind == "E":
        return m15_dir == direction
    raise ValueError(kind)


def candidates(sym: str, m15: Sequence[Dict], *, start_ms: int, end_ms: int,
               read_fn: Callable = sc.engine_read) -> List[Dict]:
    """Every 1H read at FLOOR+ in [start_ms, end_ms], with which confirmations hold."""
    h1 = sc.hourly(m15)
    t15 = [int(b["timestamp"]) for b in m15]
    out = []
    for i in range(H1_WINDOW - 1, len(h1)):
        close_ms = int(h1[i]["timestamp"]) + HOUR_MS
        if close_ms < start_ms or close_ms > end_ms:
            continue
        sig = read_fn(h1[i - H1_WINDOW + 1:i + 1], "1H", sym) or {}
        d = sig.get("direction")
        if d not in ("LONG", "SHORT") or float(sig.get("strength") or 0) < FLOOR:
            continue
        j = bisect.bisect_left(t15, close_ms)                  # the first 15m candle after the hour
        if j < 4 or int(m15[j - 1]["timestamp"]) + M15 != close_ms:
            continue
        q = m15[j - 4:j]
        a = atr(h1[:i + 1])
        if not a:
            continue
        entry = float(h1[i]["close"])
        sgn = 1 if d == "LONG" else -1
        m15_dir = None
        if j >= sc.WINDOW:
            m15_dir = (read_fn(m15[j - sc.WINDOW:j], "15M", sym) or {}).get("direction")
        out.append({"symbol": sym, "slot_ms": close_ms, "direction": d, "strength": float(sig["strength"]),
                    "entry": entry, "sl": entry - sgn * ATR_STOP * a, "target": entry + sgn * TARGET_R * ATR_STOP * a,
                    "ok": {k: confirm(k, d, q, m15_dir) for k in CONFIRMS}})
    return out


def period(m15: Dict[str, List[Dict]], start_ms: int, end_ms: int, *, read_fn: Callable = sc.engine_read,
           seeds: int = SEEDS, log=print) -> Dict:
    cands = []
    for sym, bars in m15.items():
        cands += candidates(sym, bars, start_ms=start_ms, end_ms=end_ms, read_fn=read_fn)
        log(f"  {sym}: read")                            # no results in the public log
    span = (end_ms - start_ms) / (24 * HOUR_MS)
    book = lambda cs: sb.struct_book(cs, m15, max_hold_h=HOLD_H)       # noqa: E731
    rows = {k: sb.row(NAMES[k], [c for c in cands if c["ok"][k]], book, span, seeds) for k in CONFIRMS}
    return {"window": sb.window(start_ms, end_ms), "rows": rows}


def judge(periods: Sequence[Dict]) -> Dict:
    res = {}
    for k in CONFIRMS:
        rs = [p["rows"][k] for p in periods]
        n_pass = sum(sb.passes(r) for r in rs)
        all_profit = all((r.get("pnl_usd") or 0) > 0 for r in rs)
        res[k] = {"passes": n_pass, "all_profit": all_profit, "works": n_pass >= 2 and all_profit,
                  "total": round(sum(float(r.get("pnl_usd") or 0) for r in rs), 2)}
    good = [k for k in CONFIRMS if res[k]["works"]]
    return {"by": res, "adopt": max(good, key=lambda k: res[k]["total"]) if good else None}


# ── the random-walk dry run ──────────────────────────────────────────────────
def simulate(seed: int, coins: int = 6, days: int = 75) -> Dict[str, List[Dict]]:
    rnd = random.Random(seed)
    n = days * 96
    mkt = [rnd.gauss(0, 0.0015) for _ in range(n)]
    out = {}
    for k in range(coins):
        p, bars = 100.0, []
        beta, vol = rnd.uniform(0.6, 1.4), rnd.uniform(0.0015, 0.003)
        for t in range(n):
            o = p
            p *= 1 + beta * mkt[t] + rnd.gauss(0, vol)
            w = abs(rnd.gauss(0, vol / 2))
            bars.append({"timestamp": t * M15, "open": o, "close": p, "high": max(o, p) * (1 + w),
                         "low": min(o, p) * (1 - w), "volume": 1.0})
        out[f"C{k}"] = bars
    return out


def random_read(seed: int) -> Callable:
    def fn(win, tf, sym):
        rnd = random.Random(f"{seed}:{tf}:{sym}:{win[-1]['timestamp']}")
        if tf == "1H" and rnd.random() > 0.12:
            return {}
        return {"direction": rnd.choice(("LONG", "SHORT")), "strength": 70}
    return fn


def dry_run(n: int = 10, seeds: int = 20) -> Dict:
    hits = {k: 0 for k in CONFIRMS}
    for s in range(n):
        m15 = simulate(s)
        end = max(int(b["timestamp"]) for b in next(iter(m15.values()))) + M15
        ps = [period(m15, end - (o + 20) * 86_400_000, end - o * 86_400_000, read_fn=random_read(s), seeds=seeds,
                     log=lambda m: None) for o in (0, 20, 40)]
        j = judge(ps)
        for k in CONFIRMS:
            hits[k] += j["by"][k]["works"]
    return {"runs": n, "works": hits}


# ── report ───────────────────────────────────────────────────────────────────
def render_telegram(periods: Sequence[Dict], j: Dict, coins: Sequence[str]) -> str:
    L = ["🔁 Scalp turned around: trade the 1H signal, confirm on the last four 15m (pre-registered)",
         f"{len(coins)} coins · 1H engine 62+ · stop 1.5× 1H ATR, target 1.5R, $5 risk, max 12h · costs as live",
         "random = the same entries with random directions (50 runs); PASS = 30+ trades, profit, PF ≥ 1.2, "
         "above the best 5% of random", ""]
    for p in periods:
        w = p["window"]
        L.append(f"━━ {w['start'][:10]} → {w['end'][:10]}")
        for k in CONFIRMS:
            r = p["rows"][k]
            if not r.get("trades"):
                L.append(f"  {NAMES[k]}: no trades")
                continue
            rnd = r.get("random") or {}
            L.append(f"  {'✅ ' if sb.passes(r) else ''}{NAMES[k]}: {r['trades']} trades · win {r['win_rate_pct']}% · "
                     f"PF {r['pf_usd']} · ${r['pnl_usd']} (DD ${r['max_dd_usd']}) · random best 5% ${rnd.get('net_p95')}")
        L.append("")
    L.append("Across the 3 periods:")
    for k in CONFIRMS:
        b = j["by"][k]
        L.append(f"  {NAMES[k]}: passed {b['passes']}/3 · profit in all 3: {'yes' if b['all_profit'] else 'no'} · "
                 f"total ${b['total']}")
    L += ["", "Verdict: " + (f"{NAMES[j['adopt']]} WORKS ✅ - worth a testnet trial" if j["adopt"]
                             else "no confirmation works ❌ - keep the live scalp as it is"),
          "Rule fixed before the run: PASS in 2 of 3 periods AND a profit in all 3."]
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    import time
    ap = argparse.ArgumentParser(prog="scalp_1h_flip_test", description=__doc__.split("\n\n")[0])
    ap.add_argument("--telegram", action="store_true")
    ap.add_argument("--dry-run", type=int, default=0)
    args = ap.parse_args(argv)
    if args.dry_run:
        print(dry_run(args.dry_run))
        return 0
    import app as appmod
    import entry_exit_compare as ee
    import scalp_chop_compare as cc
    log = lambda m: print(m, file=sys.stderr)          # noqa: E731
    now = int(time.time() * 1000) // HOUR_MS * HOUR_MS
    syms = {s: appmod.SYMBOLS[s] for s in cc.COINS if s in appmod.SYMBOLS}
    m15 = sc.fetch_15m(syms, max(PERIODS) + DAYS, end_ms=now, log=log)
    if not m15:
        print("error: no 15m history", file=sys.stderr)
        return 2
    periods = []
    for off in PERIODS:
        end = now - off * 24 * HOUR_MS
        periods.append(period(m15, end - DAYS * 24 * HOUR_MS, end, log=log))
    j = judge(periods)
    text = render_telegram(periods, j, sorted(m15))
    if args.telegram:
        import weekly_report
        try:
            sent = ee.send_parts(ee.split_message(text), weekly_report.send_private)
        except Exception as exc:                         # noqa: BLE001
            sent = False          # never print it: the URL carries the bot token
            print(f"telegram error: {type(exc).__name__}")
        print(f"coins replayed: {len(m15)}; telegram: {'sent' if sent else 'NOT sent'}")
        return 0 if sent else 1
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
