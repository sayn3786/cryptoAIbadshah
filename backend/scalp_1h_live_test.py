"""
The LIVE scalp rules on 1H candles instead of 15m, with the 15m read as the
confirmation. A pre-registered test (written Dec 6 2026, before any run).

Why (the owner): keep everything the live scalp does, but move it up one
timeframe - the 1H candle is the trade, the 15m read is the +/- 5 check
(the live scalp: the 15m candle is the trade, the 1H read is the check).

The live rules (scalp_live.blend), at every 1H close for each scalp coin:
  score = the 1H ENGINE read (240 closed 1H candles)
        + context, capped at 25: SMC sequence +20 or sweep -> FVG +10 (completed
          the same way in the last 4 1H candles), fresh bottom / top,
          divergence, Fib zone, S/R (15 each, together <= 15 by the live caps)
        + 5 if the coin's 15m engine read at that close agrees, - 5 if it
          points the other way
  a trade at score >= 100; exits as live (scalp_live.exits on the 1H
  candles: swing stop when 0.2-3% away, else 1.5 x ATR(14); swing target,
  else 1.5R); entry at the next 15m open; max 24 hours; one position per
  coin; $5 risk; walked on 15m candles, stop first; costs as live.
Rows:
  H     the live rules on 1H with the 15m check
  H0    the same without the 15m check (does the check add anything?)
  L     the LIVE 15m scalp itself (15m trade, 1H check), the most recent
        period only (the 15m replay is 4x the work) - the benchmark
Each with RANDOM directions on the same entries (50 runs).
Periods: three 60-day windows ending 0, 135 and 270 days ago. The live
book's own guards (max open, longs / shorts caps, flip block) are not
modelled - the same for every row.

H WORKS only if, in at least 2 of the 3 periods, it PASSES (30+ trades, a
profit, PF >= 1.2 AND above the best 5% of the random runs) AND it makes a
profit in all 3. To be worth moving the testnet scalp to 1H it must also
make more $ than L in the recent period.

Before the real run: a dry run on random-walk prices with random reads -
nothing may pass there.

    python -m scalp_1h_live_test --telegram
    python -m scalp_1h_live_test --dry-run 5
"""
from __future__ import annotations

import random
import sys
from contextlib import contextmanager
from typing import Callable, Dict, List, Optional, Sequence

import scalp_baseline as sb
import scalp_compare as sc
import scalp_live as sl
import sweep_fvg as sf

M15, HOUR_MS = sc.M15, sc.HOUR_MS
LIVE_BARS = 245                 # the closed candles the live scalp reads
PERIODS = (0, 135, 270)
DAYS = 60
SEEDS = 50
HOLD_H = 24
FLOOR = 100.0
NAMES = {"H": "H · live rules on 1H + 15m check", "H0": "H0 · live rules on 1H, no 15m check",
         "L": "L · the live 15m scalp (benchmark)"}


@contextmanager
def _tf(step_ms: int):
    """scalp_live times its reversal reads in 15m candles; on 1H they count hours."""
    old = sl.M15_MS
    sl.M15_MS = step_ms
    try:
        yield
    finally:
        sl.M15_MS = old


def real_read(win: Sequence[Dict], tf: str, sym: str) -> Dict:
    """{"direction", "strength", "rev": {dir: {read: w}}} - the engine read and
    the scalp's fresh reversal reads on the same analysis."""
    import candle_analysis
    import signals
    a = candle_analysis.build_candle_analysis(list(win), tf, sym)
    sig = signals.generate_signal(a) or {}
    with _tf(HOUR_MS if tf == "1H" else M15):
        rev = sl.reversal_reads(a, list(win))
    return {"direction": sig.get("direction"), "strength": float(sig.get("strength") or 0), "rev": rev}


def structure(bars: Sequence[Dict], d: str, step_ms: int) -> Optional[str]:
    """"smc" / "sweep" / None: the setup completed `d`'s way in the last 4 candles (live rule)."""
    last = len(bars) - 1
    close_ms = int(bars[last]["timestamp"]) + step_ms
    piv = sf.pivots(bars)
    start = close_ms - sl.SWEEP_RECENT * step_ms
    if any(x["direction"] == d and 0 <= last - x["ready"] < sl.SWEEP_RECENT
           for x in sf.smc_setups(bars, start_ms=start, piv=piv)):
        return "smc"
    if any(x["direction"] == d and 0 <= last - x["ready"] < sl.SWEEP_RECENT
           for x in sf.setups(bars, at=sl.ENTRY_AT, start_ms=start, piv=piv)):
        return "sweep"
    return None


def candidates(sym: str, m15: Sequence[Dict], *, tf: str, start_ms: int, end_ms: int, read_fn: Callable,
               check: bool = True) -> List[Dict]:
    """The live rules with `tf` ("1H" or "15M") as the trade candle and the other as the check."""
    h1 = sc.hourly(m15)
    main = h1 if tf == "1H" else list(m15)
    step = HOUR_MS if tf == "1H" else M15
    other_tf, other = ("15M", list(m15)) if tf == "1H" else ("1H", h1)
    other_close = [int(b["timestamp"]) + (M15 if tf == "1H" else HOUR_MS) for b in other]
    out = []
    import bisect
    for i in range(LIVE_BARS - 1, len(main)):
        close_ms = int(main[i]["timestamp"]) + step
        if close_ms < start_ms or close_ms > end_ms:
            continue
        win = main[i - LIVE_BARS + 1:i + 1]
        r = read_fn(win[-sl.WINDOW:], tf, sym) or {}
        d = r.get("direction")
        if d not in ("LONG", "SHORT"):
            continue
        rev = (r.get("rev") or {}).get(d) or {}
        best = sl.compose_score(r["strength"], structure="smc", rev_reads=rev, h1=sl.H1_POINTS, floor=FLOOR)
        if best["final"] < FLOOR:                       # cannot reach the floor even with every bonus
            continue
        st = structure(win, d, step)
        pts = 0.0
        if check:
            k = bisect.bisect_right(other_close, close_ms)     # the other read: candles closed by now
            if k >= sl.WINDOW:
                od = (read_fn(other[k - sl.WINDOW:k], other_tf, sym) or {}).get("direction")
                pts = sl.H1_POINTS if od == d else -sl.H1_POINTS if od in ("LONG", "SHORT") else 0.0
        score = sl.compose_score(r["strength"], structure=st, rev_reads=rev, h1=pts, floor=FLOOR)["final"]
        if score < FLOOR:
            continue
        ex = sl.exits(win, len(win) - 1, d, sf.pivots(win))
        if ex is None:
            continue
        out.append({"symbol": sym, "slot_ms": close_ms, "direction": d, "strength": score,
                    "entry": float(main[i]["close"]), "sl": ex["sl"], "target": ex["target"]})
    return out


def period(m15: Dict[str, List[Dict]], start_ms: int, end_ms: int, *, read_fn: Callable = real_read,
           with_live: bool = False, seeds: int = SEEDS, log=print) -> Dict:
    span = (end_ms - start_ms) / (24 * HOUR_MS)
    book = lambda cs: sb.struct_book(cs, m15, max_hold_h=HOLD_H)          # noqa: E731
    rows = {}
    for key, tf, check in (("H", "1H", True), ("H0", "1H", False)) + ((("L", "15M", True),) if with_live else ()):
        cs = []
        for sym, bars in m15.items():
            cs += candidates(sym, bars, tf=tf, start_ms=start_ms, end_ms=end_ms, read_fn=read_fn, check=check)
        rows[key] = sb.row(NAMES[key], cs, book, span, seeds)
        log(f"  {key}: done")                            # no results in the public log
    return {"window": sb.window(start_ms, end_ms), "rows": rows}


def judge(periods: Sequence[Dict]) -> Dict:
    rs = [p["rows"]["H"] for p in periods]
    n_pass = sum(sb.passes(r) for r in rs)
    all_profit = all((r.get("pnl_usd") or 0) > 0 for r in rs)
    works = n_pass >= 2 and all_profit
    live = periods[0]["rows"].get("L") if periods else None
    beats_live = bool(live is not None and (rs[0].get("pnl_usd") or 0) > (live.get("pnl_usd") or 0))
    return {"passes": n_pass, "all_profit": all_profit, "works": works, "beats_live": beats_live,
            "move": works and beats_live,
            "totals": {k: round(sum(float(p["rows"][k].get("pnl_usd") or 0) for p in periods), 2)
                       for k in ("H", "H0")}}


# ── the random-walk dry run ──────────────────────────────────────────────────
def random_read(seed: int) -> Callable:
    def fn(win, tf, sym):
        rnd = random.Random(f"{seed}:{tf}:{sym}:{win[-1]['timestamp']}")
        d = rnd.choice(("LONG", "SHORT", None, None))
        return {"direction": d, "strength": rnd.uniform(60, 110), "rev": {"LONG": {}, "SHORT": {}}}
    return fn


def dry_run(n: int = 5, seeds: int = 20) -> Dict:
    import scalp_1h_flip_test as ft
    works = 0
    for s in range(n):
        m15 = ft.simulate(s, coins=4, days=50)
        end = max(int(b["timestamp"]) for b in next(iter(m15.values()))) + M15
        ps = [period(m15, end - (o + 10) * 86_400_000, end - o * 86_400_000, read_fn=random_read(s),
                     with_live=(o == 0), seeds=seeds, log=lambda m: None) for o in (0, 10, 20)]
        works += judge(ps)["works"]
    return {"runs": n, "works": works}


# ── report ───────────────────────────────────────────────────────────────────
def render_telegram(periods: Sequence[Dict], j: Dict, coins: Sequence[str]) -> str:
    L = ["⏱ The live scalp rules on 1H (15m as the check) vs the live 15m scalp (pre-registered)",
         f"{len(coins)} coins · score = engine + capped SMC / sweep / reversal context ± 5 for the other timeframe, "
         "trade at 100+ · live exits (swing / ATR stop, swing / 1.5R target) · $5 risk · max 24h · costs as live",
         "random = the same entries with random directions (50 runs); PASS = 30+ trades, profit, PF ≥ 1.2, "
         "above the best 5% of random", ""]
    for p in periods:
        w = p["window"]
        L.append(f"━━ {w['start'][:10]} → {w['end'][:10]}")
        for k, r in p["rows"].items():
            if not r.get("trades"):
                L.append(f"  {NAMES[k]}: no trades ({r.get('signals', 0)} signals)")
                continue
            rnd = r.get("random") or {}
            L.append(f"  {'✅ ' if sb.passes(r) else ''}{NAMES[k]}: {r['trades']} trades ({r.get('per_day')}/day) · "
                     f"win {r['win_rate_pct']}% · PF {r['pf_usd']} · ${r['pnl_usd']} (DD ${r['max_dd_usd']}) · "
                     f"random best 5% ${rnd.get('net_p95')}")
        L.append("")
    L += [f"1H rules: passed {j['passes']}/3 · profit in all 3: {'yes' if j['all_profit'] else 'no'} · "
          f"total ${j['totals']['H']} (without the 15m check ${j['totals']['H0']}) · "
          f"beats the live 15m scalp in the recent period: {'yes' if j['beats_live'] else 'no'}", "",
          "Verdict: " + ("the 1H version WORKS and beats the 15m scalp ✅ - worth moving the testnet scalp to 1H"
                         if j["move"] else
                         "the 1H version works but does not beat the 15m scalp ⚠️" if j["works"] else
                         "the 1H version does not work ❌ - keep the 15m scalp"),
          "Rule fixed before the run: PASS in 2 of 3 periods AND a profit in all 3; to move, also more $ "
          "than the live 15m scalp in the recent period."]
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    import time
    ap = argparse.ArgumentParser(prog="scalp_1h_live_test", description=__doc__.split("\n\n")[0])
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
    m15 = sc.fetch_15m(syms, max(PERIODS) + DAYS + 15, end_ms=now, log=log)
    if not m15:
        print("error: no 15m history", file=sys.stderr)
        return 2
    periods = []
    for off in PERIODS:
        end = now - off * 24 * HOUR_MS
        periods.append(period(m15, end - DAYS * 24 * HOUR_MS, end, with_live=(off == 0), log=log))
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
