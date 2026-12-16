"""
Does stablecoin supply tell the 1D bot which trades to avoid? A
pre-registered test (written Dec 16 2026, before any data was fetched).

Why: macro_lean_test (Nov 22 2026) found the stablecoin supply lean held in
both eras as a market-wide ENTRY signal (new dollars in = long). This asks
the filter question on the bot's own trades, as dxy_filter_test did for the
US dollar.

THE SUPPLY  total stablecoin supply (DefiLlama, the same source and the same
            thresholds as macro_lean_test), the 30-day change, read from the
            value dated the day BEFORE the trade (no look-ahead):
              GROWING   change >= +2%      SHRINKING  change < 0%   else STEADY

THE TRADES  on every scan coin, the live 1D generate_signal (via
            tao_case_1d_test.signal_at, real Fear & Greed history): LONG 62+
            and SHORT 62+, one per coin per direction per 20 days; 1:1 at
            1.5 x 1D ATR(14), max 20 days, stop first, 0.13% costs.

Decided before running, in BOTH eras (2018-2021, 2022-now):
  SKIP LONGS WHEN SUPPLY SHRINKS   longs on SHRINKING days: 30+ trades, avg R
      at least 0.10R BELOW the other longs' avg R (30+ of those too)
  SKIP SHORTS WHEN SUPPLY GROWS    shorts on GROWING days: the same, vs the
      other shorts
A filter that holds goes to a shadow check (record only) before any live
use. Supply trends last weeks and coins move together, so there are far
fewer real observations than trades.

    python -m stable_filter_test --days 3400
"""
from __future__ import annotations

import sys
from typing import Callable, Dict, List, Optional, Sequence

import dxy_filter_test as dx
import regime_switch_test as rgs
import reversal_1d_test as rv
import tao_case_1d_test as tc

DAY_MS = rv.DAY_MS
STABLE_UP, STABLE_DOWN, STABLE_DAYS, LAG_DAYS = 2.0, 0.0, 30, 1
MIN_N = 30
EDGE_R = 0.10
TESTS = (("LONG", "SHRINKING"), ("SHORT", "GROWING"))
NAMES = {"LONG SHRINKING": "skip LONGS when stablecoin supply is shrinking",
         "SHORT GROWING": "skip SHORTS when stablecoin supply is growing"}


def supply_trend(supply: Dict[int, float], ts: int) -> Optional[str]:
    day = ts // DAY_MS * DAY_MS - LAG_DAYS * DAY_MS
    now, past = supply.get(day), supply.get(day - STABLE_DAYS * DAY_MS)
    if not now or not past:
        return None
    chg = (now / past - 1) * 100
    return "GROWING" if chg >= STABLE_UP else "SHRINKING" if chg < STABLE_DOWN else "STEADY"


def era(evs: Sequence[Dict]) -> Dict:
    out = {}
    for d, bad in TESTS:
        side = [e for e in evs if e["direction"] == d and e.get("stable")]
        a = dx._st([e for e in side if e["stable"] == bad])
        b = dx._st([e for e in side if e["stable"] != bad])
        ok = a["n"] >= MIN_N and b["n"] >= MIN_N and a["avg_r"] is not None and b["avg_r"] is not None \
            and (b["avg_r"] - a["avg_r"]) >= EDGE_R
        out[f"{d} {bad}"] = {"against": a, "rest": b, "pass": ok}
    ctx = {(d, v): dx._st([e for e in evs if e["direction"] == d and e.get("stable") == v])
           for d in ("LONG", "SHORT") for v in ("GROWING", "STEADY", "SHRINKING")}
    return {"tests": out, "ctx": ctx}


def summarize(evs: Sequence[Dict]) -> Dict:
    a = era([e for e in evs if e["ts"] < rgs.ERA_SPLIT])
    b = era([e for e in evs if e["ts"] >= rgs.ERA_SPLIT])
    return {"A": a, "B": b, "holds": {k: a["tests"][k]["pass"] and b["tests"][k]["pass"] for k in a["tests"]}}


def render_telegram(res: Dict) -> str:
    s = res["summary"]
    L = ["🪙 Stablecoin supply as a filter on 1D trades (pre-registered)",
         f"{len(res['coins'])} coins · 1D LONG / SHORT 62+ · 1:1 at 1.5 × 1D ATR · max 20 days · 0.13% "
         f"costs · supply = DefiLlama total, 30-day change (≥ +2% growing, < 0% shrinking), the day "
         f"before · supply data: {res['supply_days']} days", ""]
    for k, nm in (("A", "2018 → 2021"), ("B", "2022 → now")):
        e = s[k]
        L.append(f"━━ {nm}")
        for t, v in e["tests"].items():
            L.append(f"  {NAMES[t]}: {'✅' if v['pass'] else '❌'}")
            L.append(f"    against the supply: {dx._s(v['against'])}")
            L.append(f"    the rest:           {dx._s(v['rest'])}")
        for d in ("LONG", "SHORT"):
            cells = " | ".join(f"{v.lower()} {dx._s(e['ctx'][(d, v)])}" for v in ("GROWING", "STEADY", "SHRINKING"))
            L.append(f"  {d}s by supply: {cells}")
        L.append("")
    for t, ok in s["holds"].items():
        L.append(f"Verdict — {NAMES[t]}: {'HOLDS in both eras ✅ (shadow check next)' if ok else 'does not hold ❌'}")
    L.append(f"Rule fixed before the run: {MIN_N}+ trades each side, the against-the-supply trades ≥ "
             f"{EDGE_R:g}R per trade worse than the rest, in BOTH eras. Supply trends last weeks and coins "
             "move together - far fewer real observations than trades.")
    return "\n".join(L)


def run(daily_by_coin: Dict[str, List[Dict]], fg: Dict[int, int], supply: Dict[int, float], *,
        log=print, **kw) -> Dict:
    tag = lambda ts: {"stable": supply_trend(supply, ts)}   # noqa: E731
    evs = []
    for sym, daily in daily_by_coin.items():
        evs += dx.scan(daily, sym, fg, tag, **kw)
        log(f"  {sym}: scanned")                         # no results in the public log
    return {"events": len(evs), "summary": summarize(evs), "coins": sorted(daily_by_coin),
            "supply_days": len(supply)}


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="stable_filter_test", description=__doc__.split("\n\n")[0])
    ap.add_argument("--days", type=int, default=3400)
    ap.add_argument("--telegram", action="store_true")
    args = ap.parse_args(argv)
    import app as appmod
    import continuation_short_confirm as cs
    import entry_exit_compare as ee
    import macro_lean_test as ml
    log = lambda m: print(m, file=sys.stderr)          # noqa: E731
    try:
        fg = tc.fetch_fear_greed()
    except Exception:                                    # noqa: BLE001
        fg = {}
    try:
        supply = ml.fetch_stable_supply()
    except Exception as exc:                             # noqa: BLE001
        log(f"  stablecoin supply unavailable: {type(exc).__name__}")
        supply = {}
    if not supply:
        print("stablecoin supply unavailable; nothing sent")
        return 1
    daily = cs.fetch_deep({s: appmod.SYMBOLS[s] for s in appmod.SCAN_SYMBOLS}, args.days, log=log)
    res = run(daily, fg, supply, log=log)
    text = render_telegram(res)
    if args.telegram:
        import weekly_report
        try:
            sent = ee.send_parts(ee.split_message(text), weekly_report.send_private)
        except Exception as exc:                         # noqa: BLE001
            sent = False          # never print it: the URL carries the bot token
            print(f"telegram error: {type(exc).__name__}")
        print(f"events: {res['events']}; coins replayed: {len(res['coins'])}; "
              f"telegram: {'sent' if sent else 'NOT sent'}")
        return 0 if sent else 1
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
