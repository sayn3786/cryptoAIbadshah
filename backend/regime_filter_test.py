"""
On the DAILY chart: does buying a 1D bottoming radar HIGH pay only when BTC is
above its 200-day average? A pre-registered test (written Dec 16 2026, before
any run).

Why: bottom_wait_test and trend_turn_test found the long at the radar-HIGH
close paid in the older years (+0.09R) and lost in the last 365 days (-0.22R),
whatever the trigger - the market regime looked like the deciding factor. A
regime split chosen after seeing that could be luck, so it must hold on three
separate periods, one of them history neither earlier test read.

THE EVENT and THE TRADE   exactly as bottom_wait_test's NOW plan: the day the
            1D radar (live code, real Fear & Greed history) first reads mode
            "bottom" at level HIGH, at most one per coin per 20 days; a long at
            that close, 1:1 at 1.5 x 1D ATR(14), max 20 days, stop first inside
            a day, 0.13% costs. (Its DIVERGENCE plan is shown as context.)

THE FILTER  BTC's daily close on the event day vs BTC's 200-day simple moving
            average: UP (above) or DOWN (below). Context only, deciding
            nothing: BTC vs its 50-day average, and the coin vs its own
            200-day average.

PERIODS     FRESH  everything before the last 2000 days (~2018 to mid 2021;
                   never read by the earlier tests)
            OLDER  2000 to 365 days ago
            RECENT the last 365 days

Decided before running, per period, counting a period only when BOTH regimes
have 30+ trades:
  PASS   UP trades average > 0R AND beat DOWN trades by >= 0.10R per trade
  FAIL   otherwise
CONFIRMED only if at least 2 periods count and every counted period passes.
Coins move together, so treat a borderline pass with care.

    python -m regime_filter_test --days 3400
"""
from __future__ import annotations

import sys
from typing import Dict, List, Optional, Sequence

import bottom_wait_test as bw
import reversal_1d_test as rv

DAY_MS = rv.DAY_MS
SEEN_DAYS = 2000
MIN_N = 30
EDGE_R = 0.10
PERIODS = ("fresh", "older", "recent")
FILTERS = ("BTC vs 200D", "BTC vs 50D (context)", "coin vs own 200D (context)")
PLANS = ("NOW", "DIVERGENCE")


def sma_map(daily: Sequence[Dict], n: int) -> Dict[int, float]:
    """{day ts: close - SMA(n)} for every day with n closes of history."""
    out, closes, run = {}, [], 0.0
    for c in daily:
        x = float(c["close"])
        closes.append(x)
        run += x
        if len(closes) > n:
            run -= closes[-n - 1]
        if len(closes) >= n:
            out[int(c["timestamp"]) // DAY_MS * DAY_MS] = x - run / n
    return out


def tag(evs: List[Dict], daily_by_coin: Dict[str, List[Dict]]) -> None:
    btc = daily_by_coin.get("BTC") or []
    b200, b50 = sma_map(btc, 200), sma_map(btc, 50)
    own = {s: sma_map(d, 200) for s, d in daily_by_coin.items()}
    for e in evs:
        day = e["ts"] // DAY_MS * DAY_MS
        e["regime"] = {}
        for name, src in (("BTC vs 200D", b200), ("BTC vs 50D (context)", b50),
                          ("coin vs own 200D (context)", own.get(e["symbol"]) or {})):
            v: Optional[float] = src.get(day)
            e["regime"][name] = None if v is None else ("UP" if v > 0 else "DOWN")


def period_of(ts: int, end_ms: int) -> str:
    if ts < end_ms - SEEN_DAYS * DAY_MS:
        return "fresh"
    if ts < end_ms - rv.HOLDOUT_DAYS * DAY_MS:
        return "older"
    return "recent"


def judge(up: Dict, down: Dict) -> str:
    if (up["n"] or 0) < MIN_N or (down["n"] or 0) < MIN_N:
        return "too few"
    u, d = up["avg_r"] or 0.0, down["avg_r"] or 0.0
    return "PASS" if u > 0 and u - d >= EDGE_R else "FAIL"


def summarize(evs: Sequence[Dict], end_ms: int) -> Dict:
    out = {}
    for f in FILTERS:
        per = {}
        for p in PERIODS:
            sel = [e for e in evs if period_of(e["ts"], end_ms) == p]
            row = {}
            for side in ("UP", "DOWN"):
                part = [e for e in sel if (e.get("regime") or {}).get(f) == side]
                row[side] = {pl: bw.plan_stats(part, pl) for pl in PLANS}
            row["verdict"] = judge(row["UP"]["NOW"], row["DOWN"]["NOW"])
            per[p] = row
        counted = [per[p]["verdict"] for p in PERIODS if per[p]["verdict"] != "too few"]
        ok = len(counted) >= 2 and all(v == "PASS" for v in counted)
        out[f] = {"periods": per, "answer": "CONFIRMED ✅" if ok else "NOT confirmed ❌",
                  "counted": len(counted)}
    return out


def _s(st: Dict) -> str:
    if not st["n"]:
        return "no trades"
    return (f"{st['n']} trades · win {st['win_pct']}% · avg {st['avg_r']:+.3f}R · "
            f"total {st['total_r']:+.1f}R")


def render_telegram(res: Dict) -> str:
    s = res["summary"]
    lines = ["🌦 1D bottoming radar HIGH: buy it only when BTC is above its 200-day? "
             "(pre-registered)",
             f"{len(res['coins'])} coins · {res['from'][:10]} → today · FRESH before "
             f"{res['fresh_end'][:10]} · RECENT from {res['cutoff'][:10]} · Fear & Greed history: "
             f"{res['fg_days']} days",
             "Long at the radar-HIGH close · 1:1 at 1.5 × 1D ATR · max 20 days · 0.13% costs · "
             "one per coin per 20 days", ""]
    for f in FILTERS:
        x = s[f]
        lines.append(f"━━ {f}  →  {x['answer']}  ({x['counted']} periods counted)")
        for p in PERIODS:
            r = x["periods"][p]
            lines.append(f"  {p}: {r['verdict']}")
            lines.append(f"    UP   long now: {_s(r['UP']['NOW'])}")
            lines.append(f"    DOWN long now: {_s(r['DOWN']['NOW'])}")
            lines.append(f"    context, wait for divergence: UP {_s(r['UP']['DIVERGENCE'])} | "
                         f"DOWN {_s(r['DOWN']['DIVERGENCE'])}")
        lines.append("")
    lines.append(f"Rule fixed before the run (first filter decides): a period counts when both "
                 f"regimes have {MIN_N}+ trades; PASS = UP trades average > 0R and beat DOWN by ≥ "
                 f"{EDGE_R:g}R; CONFIRMED = 2+ periods counted and all PASS. Coins move together - "
                 "certainty is overstated.")
    return "\n".join(lines)


def run(daily_by_coin: Dict[str, List[Dict]], fg: Dict[int, int], *, end_ms: int, log=print,
        **kw) -> Dict:
    evs = []
    for sym, daily in daily_by_coin.items():
        evs += bw.scan(daily, sym, fg, **kw)
        log(f"  {sym}: scanned")                         # no results in the public log
    tag(evs, daily_by_coin)
    import scalp_baseline as sb
    first = min((e["ts"] for e in evs), default=end_ms)
    return {"events": len(evs), "summary": summarize(evs, end_ms), "coins": sorted(daily_by_coin),
            "fg_days": len(fg), "from": sb.sc._iso(first),
            "fresh_end": sb.sc._iso(end_ms - SEEN_DAYS * DAY_MS),
            "cutoff": sb.sc._iso(end_ms - rv.HOLDOUT_DAYS * DAY_MS)}


def main(argv=None) -> int:
    import argparse
    import time
    ap = argparse.ArgumentParser(prog="regime_filter_test", description=__doc__.split("\n\n")[0])
    ap.add_argument("--days", type=int, default=3400)
    ap.add_argument("--telegram", action="store_true",
                    help="send to TELEGRAM_REPORT_CHAT_ID (private); print only whether it was sent")
    args = ap.parse_args(argv)
    import app as appmod
    import continuation_short_confirm as cs
    import entry_exit_compare as ee
    import tao_case_1d_test as tc
    log = lambda m: print(m, file=sys.stderr)          # noqa: E731
    try:
        fg = tc.fetch_fear_greed()
    except Exception as exc:                             # noqa: BLE001
        log(f"  fear & greed history unavailable: {type(exc).__name__}")
        fg = {}
    daily = cs.fetch_deep({s: appmod.SYMBOLS[s] for s in appmod.SCAN_SYMBOLS}, args.days, log=log)
    end_ms = int(time.time() * 1000) // DAY_MS * DAY_MS
    res = run(daily, fg, end_ms=end_ms, log=log)
    text = render_telegram(res)
    if args.telegram:
        import weekly_report
        try:
            sent = ee.send_parts(ee.split_message(text), weekly_report.send_private)
        except Exception as exc:                         # noqa: BLE001
            sent = False          # never print it: the URL carries the bot token
            print(f"telegram error: {type(exc).__name__}")
        print(f"events: {res['events']}; coins replayed: {len(daily)}; "
              f"telegram: {'sent' if sent else 'NOT sent'}")
        return 0 if sent else 1
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
