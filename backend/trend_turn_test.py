"""
On the DAILY chart, after the Reversal Radar reads BOTTOMING at HIGH: which
"the downtrend is over" trigger makes a long pay? A pre-registered test
(written Dec 16 2026, before any run).

Why: bottom_wait_test found no long that paid in the last 365 days - not at
once, not after a bullish RSI divergence, not after a close above the 5-day
high. This tests four trend-turn triggers instead, with the radar only as the
alert.

THE EVENT   as bottom_wait_test: the day the 1D radar (live code, real Fear &
            Greed history) first reads mode "bottom" at level HIGH - at most
            one per coin per 20 days.

Five longs per event, each at most ONE trade, entered at a daily close within
WINDOW (45) days of the event. Swing points are 3-bar pivots (a high/low with
3 lower highs / higher lows on each side), usable once the 3 bars after it
have closed.
  NOW            the event day's close (the baseline)
  HIGHER LOW     after the lowest low since the event, a confirmed pivot low
                 above it, then the first close above the highest high between
                 that low and the higher low (a new low starts over)
  SWING BREAK    the first close above the latest confirmed pivot high (the
                 last lower high: a bullish change of character)
  ENGINE FLIP    the first close where the live 1D signal reads LONG at
                 strength >= 62
  WEEKLY RECLAIM the first weekly close (Sunday's daily close) above the
                 previous week's high
Every trade: stop and target 1.5 x 1D ATR(14) at its entry (1:1), max 20
days, stop first inside a day, 0.13% costs. A trigger that never fires is no
trade: 0R for that event.

Decided before running, on BOTH the older years and the last 365 days (same
rule as bottom_wait_test):
  TRIGGER BETTER  its per-event avg R beats NOW's by >= 0.05R, its own trades
                  average > 0R, 30+ trades in that half
  NOW BETTER      NOW's per-event avg R beats it by >= 0.05R and NOW's trades
                  average > 0R
  NO LONG PAYS    neither averages > 0R per trade
  otherwise       no clear difference
An answer counts only if both halves give it. Coins move together, so treat
a borderline pass with care.

    python -m trend_turn_test --days 2000
"""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional, Sequence

import bottom_wait_test as bw
import reversal_1d_test as rv

DAY_MS = rv.DAY_MS
WINDOW = 45
PIV = 3
FLIP_FLOOR = 62.0
COOLDOWN = rv.HOLD_DAYS
PLANS = ("NOW", "HIGHER LOW", "SWING BREAK", "ENGINE FLIP", "WEEKLY RECLAIM")
TRIGGERS = PLANS[1:]


def state_at(window: List[Dict], sym: str, fg: Optional[int]) -> Dict:
    import tao_case_1d_test as tc
    sig = tc.signal_at(window, sym, fg) or {}
    rr = sig.get("reversal_radar") or {}
    return {"mode": rr.get("mode"), "level": rr.get("level"),
            "long62": sig.get("direction") == "LONG" and float(sig.get("strength") or 0) >= FLIP_FLOOR}


def _hi(d, k):
    return float(d[k]["high"])


def _lo(d, k):
    return float(d[k]["low"])


def pivot_high(d: Sequence[Dict], k: int) -> bool:
    if k - PIV < 0 or k + PIV >= len(d):
        return False
    return all(_hi(d, k) > _hi(d, m) for m in range(k - PIV, k + PIV + 1) if m != k)


def pivot_low(d: Sequence[Dict], k: int) -> bool:
    if k - PIV < 0 or k + PIV >= len(d):
        return False
    return all(_lo(d, k) < _lo(d, m) for m in range(k - PIV, k + PIV + 1) if m != k)


def _sunday(ts: int) -> bool:
    return datetime.fromtimestamp(ts / 1000, tz=timezone.utc).weekday() == 6


def higher_low_entry(d: Sequence[Dict], i: int, last: int) -> Optional[int]:
    for j in range(i + 1, last + 1):
        k = min(range(i, j + 1), key=lambda m: _lo(d, m))          # lowest low so far
        piv = [p for p in range(k + 2, j - PIV + 1) if pivot_low(d, p)]
        if not piv:
            continue
        p = piv[-1]
        level = max(_hi(d, m) for m in range(k + 1, p))
        if float(d[j]["close"]) > level and all(float(d[m]["close"]) <= level for m in range(p + 1, j)):
            return j
    return None


def swing_break_entry(d: Sequence[Dict], i: int, last: int) -> Optional[int]:
    for j in range(i + 1, last + 1):
        piv = [p for p in range(max(0, i - 60), j - PIV + 1) if pivot_high(d, p)]
        if piv and float(d[j]["close"]) > _hi(d, piv[-1]):
            return j
    return None


def weekly_entry(d: Sequence[Dict], i: int, last: int) -> Optional[int]:
    for j in range(i, last + 1):
        if j < 13 or not _sunday(int(d[j]["timestamp"])):
            continue
        prev = max(_hi(d, m) for m in range(j - 13, j - 6))            # the previous Mon..Sun
        if float(d[j]["close"]) > prev:
            return j
    return None


def entries(d: Sequence[Dict], states: Dict[int, Dict], i: int) -> Dict[str, Optional[int]]:
    last = min(len(d) - 1, i + WINDOW)
    flip = next((j for j in range(i + 1, last + 1) if (states.get(j) or {}).get("long62")), None)
    return {"NOW": i, "HIGHER LOW": higher_low_entry(d, i, last),
            "SWING BREAK": swing_break_entry(d, i, last), "ENGINE FLIP": flip,
            "WEEKLY RECLAIM": weekly_entry(d, i, last)}


def scan(daily: Sequence[Dict], sym: str = "", fg: Optional[Dict[int, int]] = None, *,
         state_fn: Callable = state_at) -> List[Dict]:
    fg = fg or {}
    states: Dict[int, Dict] = {}
    for i in range(rv.LOOKBACK - 1, len(daily)):
        window = list(daily[i - rv.LOOKBACK + 1:i + 1])
        ts = int(window[-1]["timestamp"])
        states[i] = state_fn(window, sym, fg.get(ts // DAY_MS * DAY_MS)) or {}
    out, last_ev, prev_high = [], None, False
    for i in sorted(states):
        s = states[i]
        high = s.get("mode") == "bottom" and s.get("level") == "high"
        fresh = high and not prev_high
        prev_high = high
        if not fresh or (last_ev is not None and i - last_ev < COOLDOWN):
            continue
        last_ev = i
        ev = {"symbol": sym, "ts": int(daily[i]["timestamp"]), "plans": {}}
        for plan, j in entries(daily, states, i).items():
            atr = rv._atr(daily[max(0, j - rv.LOOKBACK + 1):j + 1]) if j is not None else None
            if not atr:
                ev["plans"][plan] = None
                continue
            t = rv.walk("LONG", float(daily[j]["close"]), atr, daily[j + 1:])
            ev["plans"][plan] = {**t, "wait_days": j - i}
        out.append(ev)
    return out


def summarize(evs: Sequence[Dict], cutoff_ms: int) -> Dict:
    halves = {"older": [e for e in evs if e["ts"] < cutoff_ms],
              "recent": [e for e in evs if e["ts"] >= cutoff_ms]}
    stats = {h: {p: bw.plan_stats(sel, p) for p in PLANS} for h, sel in halves.items()}
    answers = {}
    for t in TRIGGERS:
        per = {h: bw.judge(stats[h]["NOW"], stats[h][t]).replace("WAIT BETTER", "TRIGGER BETTER")
               for h in halves}
        same = per["older"] == per["recent"] and per["older"] in (
            "TRIGGER BETTER", "NOW BETTER", "NO LONG PAYS")
        answers[t] = {"per": per, "answer": per["older"] if same else "no consistent answer"}
    return {"stats": stats, "answers": answers}


def render_telegram(res: Dict) -> str:
    s = res["summary"]
    lines = ["🔁 1D bottoming radar HIGH: which trend-turn trigger makes a long pay? (pre-registered)",
             f"{len(res['coins'])} coins · {res['days']} days · split at {res['cutoff'][:10]} "
             f"(older / last 365 days) · Fear & Greed history: {res['fg_days']} days",
             "Long only · 1:1 at 1.5 × 1D ATR · max 20 days · 0.13% costs · a trigger that never "
             f"fires within {WINDOW} days = 0R · swings are 3-bar pivots", ""]
    for h in ("older", "recent"):
        lines.append(f"━━ {h.upper()}")
        for p in PLANS:
            lines.append(f"  {p}: {bw._line(s['stats'][h][p])}")
        lines.append("")
    lines.append("━━ ANSWERS (vs long NOW)")
    for t in TRIGGERS:
        a = s["answers"][t]
        lines.append(f"  {t}: {a['answer']}  (older {a['per']['older']} · recent "
                     f"{a['per']['recent']})")
    lines += ["", f"Rule fixed before the run: {bw.MIN_N}+ trades; a plan beats the other by ≥ "
              f"{bw.EDGE_R:g}R per event and its trades average > 0R; both halves must agree. "
              "Coins move together - certainty is overstated."]
    return "\n".join(lines)


def run(daily_by_coin: Dict[str, List[Dict]], fg: Dict[int, int], *, end_ms: int, log=print,
        **kw) -> Dict:
    evs = []
    for sym, daily in daily_by_coin.items():
        evs += scan(daily, sym, fg, **kw)
        log(f"  {sym}: scanned")                         # no results in the public log
    cutoff = end_ms - rv.HOLDOUT_DAYS * DAY_MS
    import scalp_baseline as sb
    return {"events": len(evs), "summary": summarize(evs, cutoff), "cutoff": sb.sc._iso(cutoff),
            "coins": sorted(daily_by_coin), "fg_days": len(fg)}


def main(argv=None) -> int:
    import argparse
    import time
    ap = argparse.ArgumentParser(prog="trend_turn_test", description=__doc__.split("\n\n")[0])
    ap.add_argument("--days", type=int, default=2000)
    ap.add_argument("--telegram", action="store_true",
                    help="send to TELEGRAM_REPORT_CHAT_ID (private); print only whether it was sent")
    args = ap.parse_args(argv)
    import app as appmod
    import entry_exit_compare as ee
    import read_study as rs
    import tao_case_1d_test as tc
    log = lambda m: print(m, file=sys.stderr)          # noqa: E731
    try:
        fg = tc.fetch_fear_greed()
    except Exception as exc:                             # noqa: BLE001
        log(f"  fear & greed history unavailable: {type(exc).__name__}")
        fg = {}
    daily = rs.fetch_daily({s: appmod.SYMBOLS[s] for s in appmod.SCAN_SYMBOLS}, args.days, log=log)
    end_ms = int(time.time() * 1000) // DAY_MS * DAY_MS
    res = run(daily, fg, end_ms=end_ms, log=log)
    res["days"] = args.days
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
