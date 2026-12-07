"""
Trade the 1D picks only on weekdays? A pre-registered test (written Dec 7
2026, before any run).

Why (owner): the US market is shut at the weekend; picks posted after a
weekend day may be built on thin candles. The 1D picks post at the daily close,
00:00 UTC (8 AM in the owner's time zone, UTC+8). Each pick is grouped by the
day it POSTED (UTC):
  A   every pick (as now)
  W   only picks posted Tuesday - Friday (read on Monday - Thursday candles);
      none posted Saturday, Sunday or Monday morning
  S   every pick except those posted Sunday (read on Saturday's candle)
(weekend_1d_test, Nov 27, looked at the Saturday / Sunday CANDLES on a generic
1:1 trade and changed nothing; this uses the live trade and the owner's window.)

The trades: tp1_only_test's population - every 1D signal at strength >= 62,
all scan coins, one per coin per direction per 7 days, the engine's entry
(filled within 24 hours) / stop / targets, thirds off, stop to entry after
TP1, 7 days max, 1H candles, 0.13% costs; A's result. Halves: OLDER / RECENT.

A WINDOW IS ADDED only if, in BOTH halves: its average R per trade is >= A's
+ 0.03 AND its return / max drawdown is >= A's AND random subsets of the same
size (100 draws) reach its average R in <= 5% of draws. Context: each posting
day's own average R. Coins move together, so treat a borderline pass with care.

Before the real run: a dry run on random-walk prices with random signals.

    python -m weekday_window_test --h1-days 900
    python -m weekday_window_test --dry-run 20
"""
from __future__ import annotations

import random
import sys
from datetime import datetime, timezone
from typing import Dict, List, Sequence

import be_rule_test as bt
import sl_tp1_test as sp
import tp1_only_test as to
import tp_ladder_test as tl

DAY_MS = bt.DAY_MS
DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
FILTERS = ("W", "S")
GAP_R, MAX_RANDOM_PCT, DRAWS = 0.03, 5, 100


def posted(ts: int) -> str:
    """The UTC weekday a pick posts: the close of the candle that opened at ts."""
    return DAYS[datetime.fromtimestamp((ts + DAY_MS) / 1000, tz=timezone.utc).weekday()]


def keep(e: Dict, f: str) -> bool:
    d = posted(e["ts"])
    return d in ("Tue", "Wed", "Thu", "Fri") if f == "W" else d != "Sun"


def half_eval(evs: Sequence[Dict], seed: int) -> Dict:
    a = {**bt.stats(evs, "A"), **sp.wl(evs, "A")}
    st, ok, rnd = {"A": a}, {}, {}
    for f in FILTERS:
        kept = [e for e in evs if keep(e, f)]
        s = {**bt.stats(kept, "A"), **sp.wl(kept, "A")}
        st[f] = s
        r = random.Random(f"{seed}:{f}")
        beat = sum(1 for _ in range(DRAWS)
                   if (lambda ra: ra is not None and s["avg_r"] is not None and ra >= s["avg_r"])(
                       bt.stats(r.sample(list(evs), len(kept)), "A")["avg_r"]))
        rnd[f] = round(100 * beat / DRAWS)
        ok[f] = bool(s["avg_r"] is not None and a["avg_r"] is not None and s["avg_r"] >= a["avg_r"] + GAP_R
                     and s["ratio"] is not None and (a["ratio"] is None or s["ratio"] >= a["ratio"])
                     and rnd[f] <= MAX_RANDOM_PCT)
    days = {d: bt.stats([e for e in evs if posted(e["ts"]) == d], "A") for d in DAYS}
    return {"stats": st, "ok": ok, "random_beats_pct": rnd, "days": days}


def judge(evs: List[Dict]) -> Dict:
    if not evs:
        return {"halves": {}, "adopt": None, "coins": [], "split": None, "from": None, "n": 0}
    ts = sorted(e["ts"] for e in evs)
    split = ts[len(ts) // 2]
    halves = {"older": half_eval([e for e in evs if e["ts"] < split], 1),
              "recent": half_eval([e for e in evs if e["ts"] >= split], 2)}
    passed = [f for f in FILTERS if all(h["ok"][f] for h in halves.values())]
    adopt = max(passed, key=lambda f: min(h["stats"][f]["avg_r"] for h in halves.values())) if passed else None
    return {"halves": halves, "adopt": adopt, "coins": sorted({e["symbol"] for e in evs}), "split": split,
            "from": ts[0], "n": len(evs)}


def run(series: Dict[str, Dict[str, List[Dict]]], fg: Dict[int, int], *, log=print, **kw) -> Dict:
    evs = []
    for sym, s in series.items():
        evs += to.scan(s["1H"], s["1D"], sym, fg, **kw)
        log(f"  {sym}: scanned")                         # no results in the public log
    return judge(evs)


def dry_run(n: int = 20) -> Dict:
    passes = {f: 0 for f in FILTERS}
    for s in range(n):
        res = run(tl.simulate(s), {}, log=lambda m: None, signal_fn=tl.random_signal(s))
        for f in passes:
            passes[f] += bool(res["halves"]) and all(h["ok"][f] for h in res["halves"].values())
    return {"runs": n, "passes": passes}


NAMES = {"A": "A · every pick (as now)", "W": "W · only picks posted Tue-Fri 8 AM (UTC+8)",
         "S": "S · skip only the Sunday 8 AM post"}


def render_telegram(res: Dict) -> str:
    L = ["📅 1D picks by posting day: weekdays only? (pre-registered, 1H candles)",
         f"1D 62+ engine trades: {res['n']}, {len(res['coins'])} coins from {bt._d(res['from'])} · as live: engine "
         f"levels, thirds, stop to entry after TP1, 7 days max, costs · posting day = the 00:00 UTC close "
         f"(8 AM UTC+8) · halves split {bt._d(res['split'])}"]
    if not res["halves"]:
        return "\n".join(L + ["no trades"])
    L.append("")
    for h, nm in (("older", "older half"), ("recent", "recent half")):
        e = res["halves"][h]
        L.append(f"━━ {nm}")
        L.append(f"  {NAMES['A']}: {sp._s(e['stats']['A'])}")
        for f in FILTERS:
            L.append(f"  {NAMES[f]}: {sp._s(e['stats'][f])} · random same-size beats it {e['random_beats_pct'][f]}%"
                     + (" ✅" if e["ok"][f] else " ❌"))
        L.append("  by posting day: " + " · ".join(
            f"{d} {e['days'][d]['n']} {e['days'][d]['avg_r']:+.2f}R" if e["days"][d]["n"] else f"{d} -"
            for d in DAYS))
        L.append("")
    L.append("Verdict: " + (f"ADD {NAMES[res['adopt']]} ✅" if res["adopt"] else "no window beats A ❌ (trade every day)"))
    L.append(f"Rule fixed before the run: avg R ≥ A's + {GAP_R:g} AND return/DD ≥ A's AND random same-size subsets "
             f"reach it in ≤ {MAX_RANDOM_PCT}% of draws, in BOTH halves. Coins move together.")
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="weekday_window_test", description=__doc__.split("\n\n")[0])
    ap.add_argument("--h1-days", type=int, default=900)
    ap.add_argument("--telegram", action="store_true")
    ap.add_argument("--dry-run", type=int, default=0)
    args = ap.parse_args(argv)
    if args.dry_run:
        print(dry_run(args.dry_run))
        return 0
    import app as appmod
    import cadence_compare as cc
    import entry_exit_compare as ee
    import tao_case_1d_test as tc
    log = lambda m: print(m, file=sys.stderr)          # noqa: E731
    try:
        fg = tc.fetch_fear_greed()
    except Exception:                                    # noqa: BLE001
        fg = {}
    h1 = cc.fetch_history({s: appmod.SYMBOLS[s] for s in appmod.SCAN_SYMBOLS}, args.h1_days, log=log)
    series = {s: {"1H": v["1H"], "1D": cc.aggregate(v["1H"], 24)} for s, v in h1.items()}
    res = run(series, fg, log=log)
    text = render_telegram(res)
    if args.telegram:
        import weekly_report
        try:
            sent = ee.send_parts(ee.split_message(text), weekly_report.send_private)
        except Exception as exc:                         # noqa: BLE001
            sent = False          # never print it: the URL carries the bot token
            print(f"telegram error: {type(exc).__name__}")
        print(f"coins replayed: {len(res['coins'])}; telegram: {'sent' if sent else 'NOT sent'}")
        return 0 if sent else 1
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
