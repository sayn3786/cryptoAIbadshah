"""
15m scalp: a wider MINIMUM stop, so costs stop eating the losses? A
pre-registered test (written Nov 29 2026, before any run).

Why: the engine's exits (scalp_live.exits) take the swing stop when it is
0.2-3% away. A $10-risk trade with a 0.34% stop (the owner's ONDO AMD paper
trade) is a ~$2,950 position, and the ~0.13% round-trip cost of a stop-out is
~38% of the risk - it lost $13.84, not $10. At 0.2% the costs add ~65%.

The trades: the live scalp exactly as it trades (scalp_more_coins_compare's
pool: score 100+, the agree-only money-lean filter; scalp_lean_filter_compare.
book: engine exits, $10 risk at the stop, one position per coin, Mon-Fri
13-21 UTC, flat at 21:00) on the scalp's tested 14 coins. Only the floor of
the swing stop changes (STOP_MIN_PCT; a swing closer than it falls back to
max(1.5 x ATR, the floor), as now); the target stays the swing / 1.5R of
whatever risk results, the size stays $10 at the stop:
  0.2%   as now
  0.5%
  0.8%
A FLOOR REPLACES 0.2% only if, in BOTH periods (--end-days-ago 0 and 135,
60 days each): 30+ trades, profit factor >= the 0.2% book's + 0.05, AND $
P&L >= the 0.2% book's. Of those that pass, the higher worse-period PF. The
AMD paper test uses the same exits and would follow the result.

    python -m stop_floor_compare --fetch-days 60 [--end-days-ago 135]
"""
from __future__ import annotations

import argparse
import sys
from typing import Dict, List

import entry_exit_compare as ee
import scalp_chop_compare as cc
import scalp_compare as sc
import scalp_lean_filter_compare as slf
import scalp_live as sl
import scalp_more_coins_compare as smc
import scalp_struct_compare as ss

DAY_MS = slf.DAY_MS
FLOORS = (0.002, 0.005, 0.008)
MIN_TRADES, PF_GAP = 30, 0.05


def book_with_floor(pool: List[Dict], m15: Dict[str, List[Dict]], floor: float) -> List[Dict]:
    old = sl.STOP_MIN_PCT
    sl.STOP_MIN_PCT = floor
    try:
        return slf.book(pool, m15, window=smc.LIVE)
    finally:
        sl.STOP_MIN_PCT = old


def compare(m15: Dict[str, List[Dict]], leans, *, start_ms: int, end_ms: int, log=print) -> Dict:
    span = (end_ms - start_ms) / DAY_MS
    pool = smc.pool(m15, leans, start_ms=start_ms, log=log)
    rows = {}
    for f in FLOORS:
        trades = book_with_floor(pool, m15, f)
        m = ss.metrics(trades, span)
        m["per_day"] = round((m.get("trades") or 0) / span, 1) if span else None
        stops = [100 * sl.DEFAULT_RISK_USD / t["notional_risk"] for t in trades if t.get("notional_risk")]
        m["avg_stop_pct"] = round(sum(stops) / len(stops), 2) if stops else None
        rows[f] = m
    base = rows[FLOORS[0]]
    ok = {f: ((rows[f].get("trades") or 0) >= MIN_TRADES and rows[f].get("pf_usd") is not None
              and base.get("pf_usd") is not None and rows[f]["pf_usd"] >= base["pf_usd"] + PF_GAP
              and (rows[f].get("pnl_usd") or 0) >= (base.get("pnl_usd") or 0))
          for f in FLOORS[1:]}
    return {"window": {"start": sc._iso(start_ms), "end": sc._iso(end_ms), "days": round(span, 1)},
            "rows": rows, "ok": ok}


def render_telegram(res: Dict) -> str:
    w = res["window"]
    L = ["📏 15m scalp: a wider minimum stop? (pre-registered)",
         f"{w['start'][:10]} → {w['end'][:10]} ({w['days']} days) · the live scalp (100+, lean filter, engine "
         "exits, $10 at the stop, Mon–Fri 13–21 UTC), 14 coins · only the stop's floor changes", ""]
    for f in FLOORS:
        r = res["rows"][f]
        mark = "" if f == FLOORS[0] else (" ✅" if res["ok"][f] else " ❌")
        L.append(f"• floor {f * 100:g}%{' (as now)' if f == FLOORS[0] else ''}: {slf._row(r)} · avg stop "
                 f"{r.get('avg_stop_pct')}%{mark}")
    L += ["", f"This period passes: {', '.join(f'{f * 100:g}%' for f, v in res['ok'].items() if v) or 'none'}",
          f"Rule fixed before the run: 30+ trades, PF ≥ the 0.2% book's + {PF_GAP:g} AND $ P&L ≥ it, in BOTH "
          "periods (end_days_ago 0 and 135)."]
    return "\n".join(L)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="stop_floor_compare", description=__doc__.split("\n\n")[0])
    ap.add_argument("--fetch-days", type=float, default=60)
    ap.add_argument("--end-days-ago", type=float, default=0)
    ap.add_argument("--min-strength", type=float, default=None, help="unused")
    ap.add_argument("--telegram", action="store_true")
    args = ap.parse_args(argv)
    import time
    import app as appmod
    import continuation_short_confirm as cs
    now = int(time.time() * 1000) // sc.M15 * sc.M15
    end_ms = now - int(args.end_days_ago * DAY_MS) // sc.M15 * sc.M15
    log = lambda m: print(m, file=sys.stderr)        # noqa: E731
    m15 = sc.fetch_15m({s: appmod.SYMBOLS[s] for s in cc.COINS if s in appmod.SYMBOLS}, args.fetch_days,
                       end_ms=end_ms, log=log)
    daily = cs.fetch_deep({"BTC": appmod.SYMBOLS["BTC"]}, int(args.fetch_days + args.end_days_ago + 60), log=log)
    leans = slf.leans_by_day(daily.get("BTC") or [])
    if not (leans["premium"] or leans["stable"]):
        print("error: no lean data - the comparison would be meaningless", file=sys.stderr)
        return 3
    res = compare(m15, leans, start_ms=end_ms - int(args.fetch_days * DAY_MS), end_ms=end_ms, log=log)
    if args.telegram:
        import weekly_report
        try:
            sent = ee.send_parts(ee.split_message(render_telegram(res)), weekly_report.send_private)
        except Exception as exc:                         # noqa: BLE001
            sent = False          # never print it: the URL carries the bot token
            print(f"telegram error: {type(exc).__name__}")
        print(f"coins replayed: {len(m15)}; telegram: {'sent' if sent else 'NOT sent'}")
        return 0 if sent else 1
    print(render_telegram(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
