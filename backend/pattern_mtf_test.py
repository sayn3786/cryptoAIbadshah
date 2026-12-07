"""
Do 4H chart patterns work better when a confirmed 1D reversal pattern points
the same way? A pre-registered test (written Dec 7 2026, before any run).

Why: on the coin page a lower-timeframe pattern (e.g. a 4H bear flag) often
sits under a 1D pattern (a double top). The idea: the higher timeframe sets
the direction, the lower one times it - so lower-timeframe breakouts WITH a
confirmed 1D reversal should do better than ones without, and ones AGAINST it
worse.

The trades (pattern_outcome_study, the live detectors replayed candle by
candle, closed candles only): every CONFIRMED 4H breakout (flags, double /
triple tops and bottoms, head & shoulders, triangles / wedges) as its own
trade - entry at the breakout close, the pattern's own target and stop, at
most 50 candles, 0.13% costs; R and the fair "chance" (stop / (stop +
target)) as in that study. Each is grouped by the 1D chart at that moment:
  AGREES    a 1D reversal pattern (double / triple top or bottom, head &
            shoulders, inverse) confirmed in the last 20 days - on a 1D candle
            that had CLOSED by the 4H breakout's close - points the same way
            (the latest one, if several)
  OPPOSES   it points the other way
  NONE      no confirmed 1D reversal in the last 20 days
Halves: OLDER / RECENT, split at the middle 4H event.

MULTI-TIMEFRAME AGREEMENT WORKS only if, in BOTH halves, the AGREES group has
30+ resolved trades, hits its target >= 8 points more often than its chance,
averages >= +0.15R, AND averages >= the NONE group's + 0.10R; and over the
whole period the AGREES group's hits vs chance have z >= 2. OPPOSES is
context. Coins move together, so z overstates certainty.

Before the real run: a dry run on random-walk prices (no edge by
construction) - the rule must not pass there more than by chance.

    python -m pattern_mtf_test --days 1000 --h4-days 720
    python -m pattern_mtf_test --dry-run 5
"""
from __future__ import annotations

import bisect
import sys
from typing import Callable, Dict, List, Optional, Sequence

import pattern_outcome_study as po

DAY_MS, HOUR_MS = po.DAY_MS, po.HOUR_MS
H4_MS = 4 * HOUR_MS
WINDOW_D = 20
REVERSALS = ("double top", "double bottom", "triple top", "triple bottom", "head & shoulders",
             "inverse head & shoulders")
GROUPS = ("AGREES", "NONE", "OPPOSES")
MIN_N, EDGE_PTS, MIN_R, GAP_R, MIN_Z = 30, 8.0, 0.15, 0.10, 2.0
LOOKBACK = {"4H": 240, "1D": 240}


def daily_reversals(evs_1d: Sequence[Dict]) -> List[Dict]:
    """Confirmed 1D reversal events as {known_ms, direction}, by when they were known."""
    out = [{"known_ms": int(e["ts"]) + DAY_MS, "direction": e["direction"]}
           for e in evs_1d if e.get("type") in REVERSALS]
    return sorted(out, key=lambda x: x["known_ms"])


def group(ev: Dict, rev: Sequence[Dict], known: Sequence[int]) -> str:
    t = int(ev["ts"]) + H4_MS                            # the 4H breakout candle's close
    j = bisect.bisect_right(known, t)
    if j == 0:
        return "NONE"
    last = rev[j - 1]
    if t - last["known_ms"] > WINDOW_D * DAY_MS:
        return "NONE"
    return "AGREES" if last["direction"] == ev["direction"] else "OPPOSES"


def half_eval(evs: Sequence[Dict]) -> Dict:
    st = {g: po.stats([e for e in evs if e["group"] == g]) for g in GROUPS}
    a, n = st["AGREES"], st["NONE"]
    ok = bool(a["resolved"] >= MIN_N and a["edge_pts"] is not None and a["edge_pts"] >= EDGE_PTS
              and a["avg_r"] is not None and a["avg_r"] >= MIN_R
              and n["avg_r"] is not None and a["avg_r"] >= n["avg_r"] + GAP_R)
    return {"stats": st, "ok": ok}


def judge(evs: List[Dict]) -> Dict:
    if not evs:
        return {"halves": {}, "works": False, "n": 0, "coins": [], "split": None, "from": None}
    ts = sorted(e["ts"] for e in evs)
    split = ts[len(ts) // 2]
    halves = {"older": half_eval([e for e in evs if e["ts"] < split]),
              "recent": half_eval([e for e in evs if e["ts"] >= split])}
    whole = {g: po.stats([e for e in evs if e["group"] == g]) for g in GROUPS}
    z = whole["AGREES"]["z"]
    works = all(h["ok"] for h in halves.values()) and z is not None and z >= MIN_Z
    return {"halves": halves, "whole": whole, "works": works, "n": len(evs),
            "coins": sorted({e["symbol"] for e in evs}), "split": split, "from": ts[0]}


def scan_coin(sym: str, h4: Sequence[Dict], d1: Sequence[Dict], *, detect_fn: Callable = po.detect) -> List[Dict]:
    rev = daily_reversals(po.scan(d1, "1D", LOOKBACK["1D"], sym=sym, detect_fn=detect_fn))
    known = [r["known_ms"] for r in rev]
    out = []
    for e in po.scan(h4, "4H", LOOKBACK["4H"], sym=sym, detect_fn=detect_fn):
        if e["result"] == "pending":
            continue
        out.append({**e, "group": group(e, rev, known)})
    return out


def run(series: Dict[str, Dict[str, List[Dict]]], *, log=print, **kw) -> Dict:
    evs = []
    for sym, s in series.items():
        if "4H" in s and "1D" in s:
            evs += scan_coin(sym, s["4H"], s["1D"], **kw)
        log(f"  {sym}: scanned")                         # no results in the public log
    return judge(evs)


def dry_run(n: int = 5, coins: int = 6, days: int = 500) -> Dict:
    import cadence_compare as cc
    import tp_ladder_test as tl
    passes = 0
    for s in range(n):
        sim = tl.simulate(100 + s, coins=coins, days=days)
        series = {k: {"4H": cc.aggregate(v["1H"], 4), "1D": v["1D"]} for k, v in sim.items()}
        passes += run(series, log=lambda m: None)["works"]
    return {"runs": n, "passes": passes}


def _s(st: Dict) -> str:
    if not st["resolved"]:
        return f"{st['n']} trades, none resolved"
    return (f"{st['resolved']} resolved · target {st['hit_pct']}% vs {st['chance_pct']}% by chance "
            f"({st['edge_pts']:+} pts, z {st['z']}) · avg {st['avg_r']:+.2f}R")


def render_telegram(res: Dict) -> str:
    L = ["🧭 4H patterns with / against a confirmed 1D reversal (pre-registered)",
         f"{res['n']} confirmed 4H breakouts, {len(res['coins'])} coins from {_d(res['from'])} · each traded "
         f"to its own target / stop (50 candles max, costs) · 1D reversal = confirmed in the last {WINDOW_D} "
         f"days · halves split {_d(res['split'])}"]
    if not res["halves"]:
        return "\n".join(L + ["no trades"])
    L.append("")
    for h, nm in (("older", "older half"), ("recent", "recent half")):
        e = res["halves"][h]
        L.append(f"━━ {nm} {'✅' if e['ok'] else '❌'}")
        for g in GROUPS:
            L.append(f"  {g}: {_s(e['stats'][g])}")
        L.append("")
    L.append("━━ whole period")
    for g in GROUPS:
        L.append(f"  {g}: {_s(res['whole'][g])}")
    L.append("")
    L.append("Verdict: " + ("1D agreement WORKS ✅ (a candidate for the signal, tested next)" if res["works"]
                            else "1D agreement does not add an edge ❌ (keep it as chart reading only)"))
    L.append(f"Rule fixed before the run: AGREES in BOTH halves 30+ resolved, ≥ {EDGE_PTS:g} pts over chance, "
             f"avg ≥ +{MIN_R:g}R and ≥ NONE + {GAP_R:g}R; whole period z ≥ {MIN_Z:g}. Coins move together.")
    return "\n".join(L)


def _d(ms: Optional[int]) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d") if ms else "-"


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="pattern_mtf_test", description=__doc__.split("\n\n")[0])
    ap.add_argument("--days", type=int, default=1000)
    ap.add_argument("--h4-days", type=int, default=720)
    ap.add_argument("--telegram", action="store_true")
    ap.add_argument("--dry-run", type=int, default=0)
    args = ap.parse_args(argv)
    if args.dry_run:
        print(dry_run(args.dry_run))
        return 0
    import app as appmod
    import cadence_compare as cc
    import entry_exit_compare as ee
    import read_study as rs
    log = lambda m: print(m, file=sys.stderr)          # noqa: E731
    syms = {s: appmod.SYMBOLS[s] for s in appmod.SCAN_SYMBOLS}
    daily = rs.fetch_daily(syms, args.days, log=log)
    h1 = cc.fetch_history(syms, args.h4_days, log=log)
    series = {s: {"4H": cc.aggregate(h1[s]["1H"], 4), "1D": daily[s]} for s in syms if s in h1 and s in daily}
    res = run(series, log=log)
    text = render_telegram(res)
    if args.telegram:
        import weekly_report
        try:
            sent = ee.send_parts(ee.split_message(text), weekly_report.send_private)
        except Exception as exc:                         # noqa: BLE001
            sent = False          # never print it: the URL carries the bot token
            print(f"telegram error: {type(exc).__name__}")
        print(f"coins replayed: {len(series)}; telegram: {'sent' if sent else 'NOT sent'}")
        return 0 if sent else 1
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
