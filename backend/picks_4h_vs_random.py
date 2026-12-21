"""
Do the 4H channel's published picks choose the right DIRECTION more often than
a coin flip? A pre-registered test (written Dec 20 2026, before any run).

Why: exit_4h_test found the published top three losing ~0.2-0.35% a trade in
both of its periods under every exit plan, reaching TP1 (~0.93R) before the
stop (1R) only 51-53% of the time. If the picks have no direction skill, no
exit can rescue them. htf_vs_random asked a related question on EVERY
screened candidate with fixed 1:1 ATR exits; this one asks it of what members
actually receive: the published top three, the signal's own levels, the live
exit plan.

Signals: exit_4h_test's replay (production's screen, ranking and top three of
every 4h slot, portfolio_backtest.replay), all scan coins.
Trades: channel_exit_compare.simulate, the live plan - limit fill at the entry
within 24h, 50/30/20 at TP1/TP2/TP3, stop to entry at TP1, closed after 72h,
1H candles, stop first inside a candle, fees + slippage, no caps.
Random twin: the same coin, slot, entry and fill; its direction a fair coin
flip; when flipped, the stop and targets are mirrored around the entry (the
same distances on the other side). 50 seeded runs. REVERSED = every pick
flipped.

Two periods, 120 days each, ending 640 and 900 days before the run (about
Nov 2024 - Mar 2025 and Mar - Jul 2024), which no exit or breakdown study read.

Decided before any run:
  DIRECTION SKILL   on BOTH periods the picks' average % per trade is above
                    the best 5% of the random runs (rank > 95%) AND REVERSED
                    is not (rank of reversed <= 95%)
  WORTH KEEPING     direction skill AND the picks' average % per trade > 0 on
                    both periods
Price-only replay; trades overlap and coins move together, so the random runs
share that and the rank is the fair comparison. Nothing changes live.

    python -m picks_4h_vs_random [--days 120 --ends 640,900 --runs 50]
"""
from __future__ import annotations

import argparse
import random
import sys
from typing import Dict, List, Sequence

import channel_exit_compare as cec

HOUR_MS = cec.HOUR_MS
PLAN = {"shares": (0.5, 0.3, 0.2), "be": "tp1"}
RUNS = 50
SKILL_RANK = 95.0


def mirror(rec: Dict) -> Dict:
    e = float(rec["entry"])
    out = dict(rec)
    out["direction"] = "SHORT" if rec["direction"] == "LONG" else "LONG"
    out["sl"] = 2 * e - float(rec["sl"])
    out["tp_targets"] = [2 * e - float(t) for t in (rec.get("tp_targets") or []) if t]
    return out


def _avg(recs: Sequence[Dict], market: Dict) -> Dict:
    trades = [cec.simulate(r, (market.get(r["symbol"]) or {}).get("1H") or [],
                           shares=PLAN["shares"], be=PLAN["be"]) for r in recs]
    return cec.metrics(trades)


def rank(value: float, dist: Sequence[float]) -> float:
    """% of random runs strictly below `value` (ties count half)."""
    if not dist:
        return 0.0
    below = sum(1 for d in dist if d < value) + 0.5 * sum(1 for d in dist if d == value)
    return round(100.0 * below / len(dist), 1)


def run_period(published: Sequence[Dict], market: Dict, *, runs: int = RUNS,
               seed: int = 20261220) -> Dict:
    real = _avg(published, market)
    rev = _avg([mirror(r) for r in published], market)
    rng = random.Random(seed)
    dist: List[float] = []
    for _ in range(runs):
        m = _avg([mirror(r) if rng.random() < 0.5 else r for r in published], market)
        if m.get("trades"):
            dist.append(m["avg_pct"])
    srt = sorted(dist)
    return {"real": real, "reversed": rev, "random": {
        "runs": len(dist),
        "median": srt[len(srt) // 2] if srt else None,
        "p95": srt[min(len(srt) - 1, int(0.95 * len(srt)))] if srt else None},
        "rank": rank(real.get("avg_pct", float("-inf")), dist) if real.get("trades") else 0.0,
        "rank_reversed": rank(rev.get("avg_pct", float("-inf")), dist) if rev.get("trades") else 0.0}


def verdict(periods: Sequence[Dict]) -> Dict:
    skill = bool(periods) and all(p["rank"] > SKILL_RANK and p["rank_reversed"] <= SKILL_RANK
                                  for p in periods)
    profit = bool(periods) and all((p["real"].get("avg_pct") or 0) > 0 for p in periods)
    return {"skill": skill, "keep": skill and profit}


def _m(label: str, m: Dict) -> List[str]:
    if not m.get("trades"):
        return [f"{label}: no trades"]
    return [f"{label}: {m['trades']} trades · win {m['win_pct']}% · avg {m['avg_pct']:+.3f}% · "
            f"PF {m['pf']} · total {m['total_pct']:+.2f}%"]


def render_telegram(res: Dict) -> str:
    lines = ["🎲 4H published picks vs random direction (pre-registered)",
             "Top 3 every 4h, the signal's own levels, live exit (50/30/20, stop to entry at "
             f"TP1, 72h), fees + slippage. Random twin: same coin/slot/entry, coin-flip "
             f"direction, levels mirrored. Skill = rank > {SKILL_RANK:g}% on both periods "
             "and reversed not."]
    for p in res["periods"]:
        w, r = p["window"], p["result"]
        lines += ["", f"━━ {w['start'][:10]} → {w['end'][:10]} · {p['coins']} coins · "
                      f"{p['signals']} picks"]
        lines += _m("picks", r["real"]) + _m("reversed", r["reversed"])
        rd = r["random"]
        lines.append(f"random ({rd['runs']} runs): median {rd['median']:+.3f}% · best 5% "
                     f"from {rd['p95']:+.3f}%" if rd["runs"] else "random: no runs")
        lines.append(f"rank: picks {r['rank']}% · reversed {r['rank_reversed']}% "
                     "(50% = coin flip)")
    v = res["verdict"]
    lines += ["", "━━ Verdict",
              "DIRECTION SKILL: " + ("YES" if v["skill"] else "NO"),
              "WORTH KEEPING (skill + profit on both): " + ("YES" if v["keep"] else "NO"),
              "Nothing changed live. Price-only replay; trades overlap."]
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="picks_4h_vs_random", description=__doc__.split("\n\n")[0])
    ap.add_argument("--days", type=float, default=120)
    ap.add_argument("--ends", default="640,900", help="period ends, days before now")
    ap.add_argument("--runs", type=int, default=RUNS)
    ap.add_argument("--telegram", action="store_true")
    args = ap.parse_args(argv)

    import time
    import app as appmod
    import cadence_compare as cc
    import portfolio_backtest as pbt
    core = list(appmod.SCAN_SYMBOLS)
    now = int(time.time() * 1000)
    periods = []
    for ago in [float(x) for x in args.ends.split(",") if x.strip()]:
        end_ms = (now - int(ago * 24 * HOUR_MS)) // HOUR_MS * HOUR_MS
        market = cc.fetch_history({s: appmod.SYMBOLS[s] for s in core}, args.days,
                                  end_ms=end_ms, log=lambda m: None)
        if "BTC" not in market:
            print("error: no BTC history", file=sys.stderr)
            return 2
        start = cc.common_start(market, days=args.days, warmup_hours=240)
        rep = pbt.replay(market, correlations=appmod._BTC_CORR, interval_hours=4,
                         start_ms=start, execute=False, keep_published=True,
                         reading_cache={})
        pub = [r for r in rep["published"] if r["symbol"] in set(core) & set(market)]
        periods.append({"window": {"start": pbt._iso(start), "end": pbt._iso(end_ms)},
                        "signals": len(pub), "coins": len(market),
                        "result": run_period(pub, market, runs=args.runs)})
        print(f"period {len(periods)}: coins {len(market)}; signals {len(pub)}")
    res = {"periods": periods, "verdict": verdict([p["result"] for p in periods])}
    if args.telegram:
        # Public repo, public Actions log: results go to the private chat only.
        import entry_exit_compare as ee
        import weekly_report
        try:
            sent = ee.send_parts(ee.split_message(render_telegram(res)),
                                 weekly_report.send_private)
        except Exception as exc:                         # noqa: BLE001
            sent = False          # never print it: the URL carries the bot token
            print(f"telegram error: {type(exc).__name__}")
        print(f"telegram: {'sent' if sent else 'NOT sent'}")
        return 0 if sent else 1
    print(render_telegram(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
