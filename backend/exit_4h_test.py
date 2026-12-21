"""
The 4H channel's exit plan: keep it, close everything at TP1, or hold the
stop until TP2? A pre-registered test (written Dec 20 2026, before any run).

Why: signal_breakdown on the live v53_4h_avg record (297 decided trades) found
the channel right 57.6% of the time but losing -0.45% a trade: 142 of 171 wins
hit only TP1 (at ~0.93R), where half the position is closed and the stop moves
to entry, so the average win is ~0.45R against a full -1R loss. Break-even
needs a 68% win rate.

The trades: channel_exit_compare's replay - production's screen, ranking and
top three of every 4h slot (portfolio_backtest.replay), all scan coins; each
published signal traded the way a channel member would: limit fill at the
signal's entry within 24h, closed at market after 72h, 1H candles, a candle
that touches the stop and a target counts as the stop, fees + slippage on
every leg, no position caps. Stop and target prices never change:
  A   as now: 50/30/20 at TP1 / TP2 / TP3, stop to entry once TP1 fills
  O   everything closed at TP1
  C   half at TP1, half at TP2, the original stop stays until TP2
      (then the trade is over)

Two OLDER periods, 120 days each, that neither the live record (Sep 2026 on)
nor the earlier channel-exits runs (windows ending 0 and 135 days before Dec
2026) cover: ending 240 and 420 days before the run.

A PLAN REPLACES A only if, in BOTH periods: its average % per trade is
>= A's + 0.05 AND its total / max drawdown is >= A's. Of those that pass, the
one with the higher worse-period average. Price-only replay; coins move
together and trades overlap, so treat a borderline pass with care. A pass is
a candidate for a new strategy version, never a live change by itself.

    python -m exit_4h_test [--days 120 --ends 240,420]
"""
from __future__ import annotations

import argparse
import sys
from typing import Dict, List, Optional, Sequence

import channel_exit_compare as cec

HOUR_MS = cec.HOUR_MS
GAP_PCT = 0.05
PLANS = (
    ("A", "as now: 50/30/20, stop to entry at TP1", {"shares": (0.5, 0.3, 0.2), "be": "tp1"}),
    ("O", "all at TP1", {"shares": (1.0,), "be": None}),
    ("C", "50/50 at TP1/TP2, stop stays until TP2", {"shares": (0.5, 0.5), "be": None}),
)


def ret_dd(m: Dict) -> Optional[float]:
    if not m.get("trades"):
        return None
    dd = m.get("max_dd_pct") or 0.0
    return round(m["total_pct"] / dd, 2) if dd > 0 else float("inf")


def run_period(published: Sequence[Dict], market: Dict) -> Dict[str, Dict]:
    out = {}
    for key, _label, cfg in PLANS:
        trades = [cec.simulate(r, (market.get(r["symbol"]) or {}).get("1H") or [],
                               shares=cfg["shares"], be=cfg["be"]) for r in published]
        m = cec.metrics(trades)
        m["ret_dd"] = ret_dd(m)
        out[key] = m
    return out


def verdict(periods: Sequence[Dict[str, Dict]]) -> Dict:
    """periods: [{plan: metrics}] -> {"passed": [...], "winner": key|None, "why": {...}}"""
    why, passed = {}, []
    for key, _l, _c in PLANS[1:]:
        reasons = []
        for i, p in enumerate(periods):
            a, v = p.get("A") or {}, p.get(key) or {}
            if not a.get("trades") or not v.get("trades"):
                reasons.append(f"period {i + 1}: no trades")
                continue
            if v["avg_pct"] < a["avg_pct"] + GAP_PCT:
                reasons.append(f"period {i + 1}: avg {v['avg_pct']:+.3f}% < A {a['avg_pct']:+.3f}% + {GAP_PCT}")
            nv = float("-inf") if v.get("ret_dd") is None else v["ret_dd"]
            na = float("-inf") if a.get("ret_dd") is None else a["ret_dd"]
            if nv < na:
                reasons.append(f"period {i + 1}: return/DD {v['ret_dd']} < A {a['ret_dd']}")
        why[key] = reasons
        if not reasons:
            passed.append(key)
    winner = max(passed, key=lambda k: min(p[k]["avg_pct"] for p in periods)) if passed else None
    return {"passed": passed, "winner": winner, "why": why}


def render_telegram(res: Dict) -> str:
    lines = ["🎯 4H channel exit rules (pre-registered, published top 3 every 4h)",
             "Limit fill at the entry within 24h, closed after 72h, 1H candles, "
             "stop first inside a candle, fees + slippage, no caps. Price-only replay.",
             "Rule: a plan replaces A only if in BOTH periods avg/trade >= A + "
             f"{GAP_PCT} pts AND total/max DD >= A's."]
    for p in res["periods"]:
        w = p["window"]
        lines += ["", f"━━ {w['start'][:10]} → {w['end'][:10]} · {p['signals']} published signals"]
        for key, label, _c in PLANS:
            m = p["plans"][key]
            if not m.get("trades"):
                lines.append(f"{key} {label}: no trades")
                continue
            lines += [f"{key} {label}",
                      f"  {m['trades']} trades · win {m['win_pct']}% · avg {m['avg_pct']:+.3f}% · "
                      f"win {m['avg_win']:+.2f}% / loss {m['avg_loss']:+.2f}%",
                      f"  total {m['total_pct']:+.2f}% · max DD {m['max_dd_pct']}% · "
                      f"total/DD {m['ret_dd']} · PF {m['pf']}"]
    v = res["verdict"]
    lines += ["", "━━ Verdict"]
    for key, label, _c in PLANS[1:]:
        r = v["why"].get(key) or []
        lines.append(f"{key} {label}: " + ("PASSES" if not r else "fails - " + "; ".join(r)))
    lines.append(f"→ adopt {v['winner']} as a candidate new strategy version (needs your approval)"
                 if v["winner"] else "→ keep A: no plan beat it in both periods")
    lines.append("Nothing changed live. Trades overlap; coins move together.")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="exit_4h_test", description=__doc__.split("\n\n")[0])
    ap.add_argument("--days", type=float, default=120)
    ap.add_argument("--ends", default="240,420", help="period ends, days before now")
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
                        "plans": run_period(pub, market)})
        print(f"period {len(periods)}: coins {len(market)}; signals {len(pub)}")
    res = {"periods": periods, "verdict": verdict([p["plans"] for p in periods])}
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
