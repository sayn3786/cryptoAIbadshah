"""
On the DAILY chart: when the Reversal Radar reads BOTTOMING at HIGH, should a
long go in at once, or wait for a bullish RSI divergence (and a confirming
close) first? A pre-registered test (written Dec 16 2026, before any run).

Why: BTC 1D showed "BOTTOMING WATCH 9/16 - HIGH" while the engine was still
SHORT. The question asked: wait for the RSI divergence before going long?

THE EVENT   the day the 1D radar (signals._reversal_radar on the dashboard's
            own 1D analysis, real Fear & Greed history) first reads mode
            "bottom" at level HIGH - at most one per coin per 20 days.
            Funding, long/short, open interest and on-chain checks have no
            history here, so fewer checks apply than live.

Four longs per event, each at most ONE trade, entered at a daily close
within WINDOW (30) days of the event:
  NOW          the event day's close
  DIVERGENCE   the first close whose 1D analysis shows a bullish RSI divergence
  DIV+CONFIRM  after that divergence, the first close above the highest high
               of the previous 5 days (within 10 days of the divergence)
  CONFIRM      the first close above the previous 5 days' highest high
               (no divergence needed; context)
Every trade: stop and target 1.5 x 1D ATR(14) at its entry (1:1), max 20
days, the stop first inside a day, 0.13% costs - so they compare on equal
terms. A wait that never triggers is no trade: 0R for that event.

Per-event R = the trade's R, or 0 when it never triggered. Decided before
running, on BOTH the older years and the last 365 days:
  WAIT BETTER   a wait's per-event avg R beats NOW's by >= 0.05R, its own
                trades average > 0R, 30+ trades in that half
  NOW BETTER    NOW's per-event avg R beats the wait's by >= 0.05R and NOW's
                trades average > 0R, 30+ trades
  NO LONG PAYS  neither the wait nor NOW averages > 0R per trade
  otherwise     no consistent difference
A wait's answer counts only if both halves give it. Coins move together, so
treat a borderline pass with care.

    python -m bottom_wait_test --days 2000
"""
from __future__ import annotations

import sys
from typing import Callable, Dict, List, Optional, Sequence

import reversal_1d_test as rv

DAY_MS = rv.DAY_MS
WINDOW = 30
CONFIRM_DAYS = 10
BREAK_N = 5
COOLDOWN = rv.HOLD_DAYS
EDGE_R = 0.05
MIN_N = rv.MIN_N
PLANS = ("NOW", "DIVERGENCE", "DIV+CONFIRM", "CONFIRM")
WAITS = PLANS[1:]


def state_at(window: List[Dict], sym: str, fg: Optional[int]) -> Dict:
    """What a 1D close looked like: radar mode / level and a bullish divergence."""
    import candle_analysis as ca
    import signals
    import tao_case_1d_test as tc
    a = ca.build_candle_analysis(window, "1D", sym)
    if fg is not None:
        a["fear_greed"] = {"value": fg, "label": tc._cls(fg), "classification": tc._cls(fg)}
    rr = signals._reversal_radar(a, cycle_ok=True) or {}
    return {"mode": rr.get("mode"), "level": rr.get("level"),
            "div": (a.get("rsi_divergence") or {}).get("type") == "bullish"}


def _broke(daily: Sequence[Dict], j: int) -> bool:
    if j < BREAK_N:
        return False
    hi = max(float(c["high"]) for c in daily[j - BREAK_N:j])
    return float(daily[j]["close"]) > hi


def entries(daily: Sequence[Dict], states: Dict[int, Dict], i: int) -> Dict[str, Optional[int]]:
    """The candle index each plan enters at for an event on day i (None = never)."""
    last = min(len(daily) - 1, i + WINDOW)
    out: Dict[str, Optional[int]] = {"NOW": i, "DIVERGENCE": None, "DIV+CONFIRM": None,
                                     "CONFIRM": None}
    for j in range(i, last + 1):
        if out["DIVERGENCE"] is None and (states.get(j) or {}).get("div"):
            out["DIVERGENCE"] = j
        if out["CONFIRM"] is None and j > i and _broke(daily, j):
            out["CONFIRM"] = j
    d = out["DIVERGENCE"]
    if d is not None:
        for j in range(d + 1, min(last, d + CONFIRM_DAYS) + 1):
            if _broke(daily, j):
                out["DIV+CONFIRM"] = j
                break
    return out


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
            if j is None:
                ev["plans"][plan] = None
                continue
            atr = rv._atr(daily[max(0, j - rv.LOOKBACK + 1):j + 1])
            if not atr:
                ev["plans"][plan] = None
                continue
            t = rv.walk("LONG", float(daily[j]["close"]), atr, daily[j + 1:])
            ev["plans"][plan] = {**t, "wait_days": j - i}
        out.append(ev)
    return out


def plan_stats(evs: Sequence[Dict], plan: str) -> Dict:
    trades = [e["plans"].get(plan) for e in evs]
    done = [t for t in trades if t and t["result"] in ("target", "stop", "open")]
    res = [t for t in done if t["result"] in ("target", "stop")]
    wins = sum(1 for t in res if t["result"] == "target")
    rs = [t["r"] for t in done]
    per_event = [(t["r"] if t and t["result"] in ("target", "stop", "open") else 0.0) for t in trades]
    waits = sorted(t["wait_days"] for t in done)
    return {"events": len(evs), "n": len(done), "resolved": len(res), "wins": wins,
            "win_pct": round(100 * wins / len(res), 1) if res else None,
            "avg_r": round(sum(rs) / len(rs), 3) if rs else None,
            "per_event_r": round(sum(per_event) / len(per_event), 3) if per_event else None,
            "total_r": round(sum(rs), 1) if rs else None,
            "fill_pct": round(100 * len(done) / len(evs), 1) if evs else None,
            "median_wait": waits[len(waits) // 2] if waits else None}


def judge(now: Dict, wait: Dict) -> str:
    if (wait["n"] or 0) < MIN_N or (now["n"] or 0) < MIN_N:
        return "too few"
    nr, wr = now["per_event_r"] or 0.0, wait["per_event_r"] or 0.0
    if (now["avg_r"] or 0) <= 0 and (wait["avg_r"] or 0) <= 0:
        return "NO LONG PAYS"
    if wr - nr >= EDGE_R and (wait["avg_r"] or 0) > 0:
        return "WAIT BETTER"
    if nr - wr >= EDGE_R and (now["avg_r"] or 0) > 0:
        return "NOW BETTER"
    return "no clear difference"


def summarize(evs: Sequence[Dict], cutoff_ms: int) -> Dict:
    halves = {"older": [e for e in evs if e["ts"] < cutoff_ms],
              "recent": [e for e in evs if e["ts"] >= cutoff_ms]}
    stats = {h: {p: plan_stats(sel, p) for p in PLANS} for h, sel in halves.items()}
    answers = {}
    for w in WAITS:
        per = {h: judge(stats[h]["NOW"], stats[h][w]) for h in halves}
        same = per["older"] == per["recent"] and per["older"] in (
            "WAIT BETTER", "NOW BETTER", "NO LONG PAYS")
        answers[w] = {"per": per, "answer": per["older"] if same else "no consistent answer"}
    return {"stats": stats, "answers": answers}


def _line(st: Dict) -> str:
    if not st["n"]:
        return "no trades"
    return (f"{st['n']}/{st['events']} filled ({st['fill_pct']}%) · win {st['win_pct']}% · "
            f"avg {st['avg_r']:+.3f}R/trade · {st['per_event_r']:+.3f}R/event · "
            f"total {st['total_r']:+.1f}R · median wait {st['median_wait']}d")


def render_telegram(res: Dict) -> str:
    s = res["summary"]
    lines = ["🧭 1D bottoming radar HIGH: long now, or wait for RSI divergence? (pre-registered)",
             f"{len(res['coins'])} coins · {res['days']} days · split at {res['cutoff'][:10]} "
             f"(older / last 365 days) · Fear & Greed history: {res['fg_days']} days",
             "Long only · 1:1 at 1.5 × 1D ATR · max 20 days · 0.13% costs · a wait that never "
             f"triggers within {WINDOW} days = 0R", ""]
    for h in ("older", "recent"):
        lines.append(f"━━ {h.upper()}")
        for p in PLANS:
            lines.append(f"  {p}: {_line(s['stats'][h][p])}")
        lines.append("")
    lines.append("━━ ANSWERS (vs long NOW)")
    for w in WAITS:
        a = s["answers"][w]
        lines.append(f"  {w}: {a['answer']}  (older {a['per']['older']} · recent "
                     f"{a['per']['recent']})")
    lines += ["", f"Rule fixed before the run: {MIN_N}+ trades; a plan beats the other by ≥ "
              f"{EDGE_R:g}R per event and its trades average > 0R; both halves must agree. "
              "CONFIRM (no divergence) is context. Coins move together - z-style certainty is "
              "overstated."]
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
    ap = argparse.ArgumentParser(prog="bottom_wait_test", description=__doc__.split("\n\n")[0])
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
