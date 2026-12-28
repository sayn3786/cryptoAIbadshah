"""
The "15-minute loudness" rule from a social-media post: does it make money?
A pre-registered test (written Dec 28 2026, before any run).

The post's rule (it claims $100 -> $3,601 in 12 hours, 48 rounds, no losing
round):
  every 15 minutes, for each market: loudness L = |P_t / P_t-15 - 1| x the
  market's max leverage; the 20 loudest of the scan coins are traded, 5% of
  the balance each at that leverage, for 15 minutes; a trade's loss is capped
  at -25% of its margin (a stop 25% / leverage away); round R = the average of
  the 20 trade returns; the balance compounds round by round.
The post never says which WAY to trade a loud market, so both are tested:
  FOLLOW   trade in the direction of the last 15m move
  FADE     trade against it

Here, on Binance 15m candles of the scan coins (scalp_compare.fetch_15m):
  * the move is the last CLOSED candle's close vs the one before; entry at the
    next candle's open, exit at its close (15 minutes); the stop is checked
    on that candle's high / low first (a gap past it fills at the open)
  * leverage: Hyperliquid's own max leverage per coin (public meta; if it
    cannot be read, a fixed table: BTC 40, ETH 25, SOL / XRP 20, the rest 10 -
    the report says which)
  * costs: the live scalp book's - 4.5 bps taker + 2 bps slippage per side
    (0.13% round trip, x leverage on the margin); the post's 0.09% is shown
    as context. Funding over 15 minutes is ignored (small; it flatters the rule)
  * the balance: 20 x 5% = the whole balance as margin each round, so a round
    multiplies it by (1 + R); at zero it is ruined and stays there
Baseline: the same 20 picks every round with a coin-flip direction, 50 runs.

Two never-read 60-day periods ending 60 and 420 days before the run.

PASS - worth a paper test, never real money by itself - only if, for FOLLOW
or FADE, in BOTH periods:
  * the average trade makes money after costs (at 1x, i.e. before leverage)
  * that average beats the best 5% of the random runs
  * $100 compounded ends above $100
Otherwise the rule fails. Nothing here trades.

    python -m loudness_15m_test [--days 60 --ends 60,420 --runs 50]
"""
from __future__ import annotations

import argparse
import random
import sys
from typing import Dict, List, Optional, Sequence

M15 = 15 * 60_000
TOP_N, SHARE, LOSS_CAP = 20, 0.05, 0.25
COST_RT = 2 * (4.5 + 2.0) / 10_000          # 0.13% round trip, live scalp book
POST_COST_RT = 0.0009
RUNS = 50
FALLBACK_LEV = {"BTC": 40, "ETH": 25, "SOL": 20, "XRP": 20}
FALLBACK_DEFAULT = 10


def hl_leverage(symbols: Sequence[str], session=None) -> tuple:
    """({coin: max_leverage}, source)."""
    try:
        import requests
        s = session or requests.Session()
        r = s.post("https://api.hyperliquid.xyz/info", json={"type": "meta"}, timeout=20)
        r.raise_for_status()
        meta = {a["name"].upper(): int(a.get("maxLeverage") or 1)
                for a in (r.json() or {}).get("universe") or []}
        got = {c: meta[c] for c in symbols if c in meta}
        if len(got) >= len(symbols) // 2:
            return {c: got.get(c, FALLBACK_DEFAULT) for c in symbols}, "Hyperliquid meta"
    except Exception:                                    # noqa: BLE001
        pass
    return {c: FALLBACK_LEV.get(c, FALLBACK_DEFAULT) for c in symbols}, "fixed table"


def trade(c: Dict, sign: int, lev: float, cost: float) -> Dict:
    """One 15m trade on candle c (entry at its open). -> {move_1x, r} where
    move_1x is the price return at 1x after costs and r the return on margin."""
    o, h, lo, cl = (float(c[k]) for k in ("open", "high", "low", "close"))
    stop_move = LOSS_CAP / lev
    if sign > 0:
        stop = o * (1 - stop_move)
        exit_px = (o if o <= stop else stop) if lo <= stop else cl
    else:
        stop = o * (1 + stop_move)
        exit_px = (o if o >= stop else stop) if h >= stop else cl
    move = sign * (exit_px - o) / o - cost
    return {"move_1x": move, "r": max(-1.0, lev * move)}


def rounds(m15: Dict[str, List[Dict]], lev: Dict[str, float], *, start_ms: int, end_ms: int) -> List[Dict]:
    """Each round: the top-20 loud picks [(sym, sign_of_move, next_candle)]."""
    idx = {s: {int(c["timestamp"]): i for i, c in enumerate(rows)} for s, rows in m15.items()}
    out = []
    t = (start_ms // M15) * M15
    while t + 2 * M15 <= end_ms:
        cand = []
        for s, rows in m15.items():
            i = idx[s].get(t)                    # candle that opened at t (closes at t+15m)
            if i is None or i == 0 or i + 1 >= len(rows):
                continue
            nxt = rows[i + 1]
            if int(nxt["timestamp"]) != t + M15:
                continue
            p0, p1 = float(rows[i - 1]["close"]), float(rows[i]["close"])
            if p0 <= 0:
                continue
            mv = p1 / p0 - 1
            if mv == 0:
                continue
            cand.append((abs(mv) * lev.get(s, FALLBACK_DEFAULT), s, 1 if mv > 0 else -1, nxt))
        cand.sort(key=lambda x: -x[0])
        if len(cand) >= TOP_N:
            out.append({"t": t, "picks": [(s, sg, n) for _, s, sg, n in cand[:TOP_N]]})
        t += M15
    return out


def book(rnds: Sequence[Dict], lev: Dict[str, float], signs, cost: float = COST_RT) -> Dict:
    """signs(round_i, pick_j, move_sign) -> +1/-1 trade direction."""
    bal, peak, dd, moves = 100.0, 100.0, 0.0, []
    round_r, streak, worst_streak, ruined_at = [], 0, 0, None
    for i, rd in enumerate(rnds):
        rs = []
        for j, (s, sg, c) in enumerate(rd["picks"]):
            x = trade(c, signs(i, j, sg), lev.get(s, FALLBACK_DEFAULT), cost)
            moves.append(x["move_1x"])
            rs.append(x["r"])
        R = sum(rs) / len(rs)
        round_r.append(R)
        streak = streak + 1 if R < 0 else 0
        worst_streak = max(worst_streak, streak)
        if bal > 0:
            bal = max(0.0, bal * (1 + R))
            if bal == 0 and ruined_at is None:
                ruined_at = i + 1
        peak = max(peak, bal)
        if peak > 0:
            dd = max(dd, (peak - bal) / peak)
    n = len(moves)
    srt = sorted(round_r)
    return {"trades": n, "rounds": len(round_r),
            "avg_bps": round(1e4 * sum(moves) / n, 2) if n else None,
            "win_pct": round(100 * sum(1 for m in moves if m > 0) / n, 1) if n else None,
            "round_win_pct": round(100 * sum(1 for r in round_r if r > 0) / len(round_r), 1) if round_r else None,
            "median_round_pct": round(100 * srt[len(srt) // 2], 2) if srt else None,
            "worst_round_pct": round(100 * srt[0], 1) if srt else None,
            "losing_streak": worst_streak, "final": round(bal, 2), "ruined_round": ruined_at,
            "max_dd_pct": round(100 * dd, 1)}


def run_period(rnds: Sequence[Dict], lev: Dict[str, float], *, runs: int = RUNS, seed: int = 20261228) -> Dict:
    res = {"follow": book(rnds, lev, lambda i, j, sg: sg),
           "fade": book(rnds, lev, lambda i, j, sg: -sg),
           "follow_post_cost": book(rnds, lev, lambda i, j, sg: sg, POST_COST_RT),
           "fade_post_cost": book(rnds, lev, lambda i, j, sg: -sg, POST_COST_RT)}
    rng = random.Random(seed)
    dist = []
    for _ in range(runs):
        flips = [[1 if rng.random() < 0.5 else -1 for _ in rd["picks"]] for rd in rnds]
        b = book(rnds, lev, lambda i, j, sg, f=flips: f[i][j])
        if b["avg_bps"] is not None:
            dist.append(b["avg_bps"])
    srt = sorted(dist)
    res["random"] = {"runs": len(srt), "median_bps": srt[len(srt) // 2] if srt else None,
                     "p95_bps": srt[min(len(srt) - 1, int(0.95 * len(srt)))] if srt else None}
    return res


def verdict(periods: Sequence[Dict]) -> Dict:
    out = {}
    for side in ("follow", "fade"):
        why = []
        for k, p in enumerate(periods):
            b, rnd = p[side], p["random"]
            if b["avg_bps"] is None:
                why.append(f"period {k + 1}: no trades")
                continue
            if b["avg_bps"] <= 0:
                why.append(f"period {k + 1}: loses {b['avg_bps']:+.1f} bps a trade after costs")
            if rnd["p95_bps"] is not None and b["avg_bps"] <= rnd["p95_bps"]:
                why.append(f"period {k + 1}: not above the best 5% of random")
            if b["final"] <= 100:
                why.append(f"period {k + 1}: $100 -> ${b['final']:,.2f}")
        out[side] = why
    out["pass"] = [s for s in ("follow", "fade") if not out[s]]
    return out


def _b(label: str, b: Dict) -> List[str]:
    if not b.get("trades"):
        return [f"{label}: no trades"]
    ruin = f" · RUINED at round {b['ruined_round']}" if b["ruined_round"] else ""
    return [f"{label}: {b['trades']} trades · win {b['win_pct']}% · avg {b['avg_bps']:+.1f} bps/trade at 1x",
            f"  rounds {b['rounds']} · winning rounds {b['round_win_pct']}% · median round "
            f"{b['median_round_pct']:+.2f}% · worst {b['worst_round_pct']:+.1f}% · longest losing run "
            f"{b['losing_streak']}",
            f"  $100 -> ${b['final']:,.2f} · max DD {b['max_dd_pct']}%{ruin}"]


def render_telegram(res: Dict) -> str:
    lines = ["📣 15-minute 'loudness' rule (from a post) - pre-registered backtest",
             f"Top {TOP_N} by |15m move| x max leverage, every 15 min, 5% of balance each at that "
             f"leverage, stop at -25% of margin, held 15 min, compounded. Costs 0.13% round trip "
             f"(live scalp book) x leverage. Leverage: {res['lev_source']}. Random = same picks, "
             "coin-flip direction, 50 runs."]
    for p in res["periods"]:
        r = p["result"]
        lines += ["", f"━━ {p['start'][:10]} → {p['end'][:10]} · {p['coins']} coins"]
        lines += _b("FOLLOW the move", r["follow"]) + _b("FADE the move", r["fade"])
        rd = r["random"]
        if rd["runs"]:
            lines.append(f"random direction: median {rd['median_bps']:+.1f} bps · best 5% from "
                         f"{rd['p95_bps']:+.1f} bps")
        fp, dp = r["follow_post_cost"], r["fade_post_cost"]
        lines.append(f"at the post's 0.09% cost: follow {fp['avg_bps']:+.1f} bps → ${fp['final']:,.2f} · "
                     f"fade {dp['avg_bps']:+.1f} bps → ${dp['final']:,.2f}")
    v = res["verdict"]
    lines += ["", "━━ Verdict"]
    for side in ("follow", "fade"):
        lines.append(f"{side.upper()}: " + ("PASSES" if not v[side] else "fails - " + "; ".join(v[side])))
    lines.append("→ worth a paper test only" if v["pass"] else "→ the rule fails: do not trade it")
    lines.append("Nothing traded. Funding not counted (it would make the rule worse).")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="loudness_15m_test", description=__doc__.split("\n\n")[0])
    ap.add_argument("--days", type=float, default=60)
    ap.add_argument("--ends", default="60,420")
    ap.add_argument("--runs", type=int, default=RUNS)
    ap.add_argument("--telegram", action="store_true")
    args = ap.parse_args(argv)
    import time
    import app as appmod
    import scalp_compare as sc
    from datetime import datetime, timezone
    syms = list(appmod.SCAN_SYMBOLS)
    lev, src = hl_leverage(syms)
    now = int(time.time() * 1000) // M15 * M15
    periods = []
    for ago in [float(x) for x in args.ends.split(",") if x.strip()]:
        end_ms = (now - int(ago * 86_400_000)) // M15 * M15
        start_ms = end_ms - int(args.days * 86_400_000)
        m15 = sc.fetch_15m({s: appmod.SYMBOLS[s] for s in syms}, args.days, end_ms=end_ms,
                           log=lambda m: None)
        rnds = rounds(m15, lev, start_ms=start_ms, end_ms=end_ms)
        iso = lambda ms: datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat()
        periods.append({"start": iso(start_ms), "end": iso(end_ms), "coins": len(m15),
                        "result": run_period(rnds, lev, runs=args.runs)})
        print(f"period {len(periods)}: coins {len(m15)}; rounds {len(rnds)}")
    res = {"periods": periods, "lev_source": src,
           "verdict": verdict([p["result"] for p in periods])}
    if args.telegram:
        # Public repo, public Actions log: results go to the private chat only.
        import entry_exit_compare as ee
        import weekly_report
        try:
            sent = ee.send_parts(ee.split_message(render_telegram(res)), weekly_report.send_private)
        except Exception as exc:                         # noqa: BLE001
            sent = False          # never print it: the URL carries the bot token
            print(f"telegram error: {type(exc).__name__}")
        print(f"leverage: {src}; telegram: {'sent' if sent else 'NOT sent'}")
        return 0 if sent else 1
    print(render_telegram(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
