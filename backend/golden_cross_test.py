"""
Golden cross / death cross on the daily chart: does it say where price goes
next? A pre-registered test (written Dec 5 2026, before any run).

Why: the chart and the morning Market Update now mark the SMA 50 crossing
the SMA 200 (golden = 50 over 200, death = 50 under). Famous, but is it worth
anything on these coins?

Data: each scan coin's daily candles over ~9 years (Binance, else OKX / Gate).
An EVENT is a coin's daily close on which the SMA 50 moves to the other side
of the SMA 200 (candle_analysis.ma_cross - a touch is not a cross).
Outcome: the coin's return over the next 10 / 20 / 40 daily closes MINUS the
average of all coins over the same closes (the market's move taken out),
signed the cross's way (golden up, death down).

A CROSS IS AN EDGE (golden and death each) only if, in BOTH halves of the
events (split at the middle event date): 30+ events, the average 20-day
market-adjusted return its way > 0 with z >= 2 (averaged per date first -
coins cross together), AND it beats the same coins on days the 50 was already
on that side (golden vs every day the 50 was above the 200; death vs below) -
so the CROSS, not just being in the trend, carries it. 10 and 40 days and the
raw (not market-adjusted) returns are context.

Before the run: a dry run on random-walk coins (no edge by construction) - the
rule must not pass there.

FOLLOW-UP (written Dec 5 2026 after the first run - which found no edge at
10 / 20 / 40 days - and before this one): the same crosses, the SHORT reaction:
  1d   the next daily close
  wk   the next WEEKLY close (Monday 00:00 UTC; the close of the Sunday candle)
Each judged by the same rule as above (30+, avg its way > 0 vs the market with
z >= 2 per date, above the in-trend days, BOTH halves), separately; also the
share that moved its way. Two more looks at the same events, so a lone pass
here is weaker than it reads.

    python -m golden_cross_test --days 3400
    python -m golden_cross_test --days 3400 --short
"""
from __future__ import annotations

import random
import sys
from typing import Dict, List, Optional, Sequence

HORIZONS = (10, 20, 40)
MAIN_H = 20
SHORT = ("1d", "wk")                 # the follow-up: next daily / weekly close
DAY_MS = 86_400_000
MIN_N, MIN_Z = 30, 2.0


def _sma(xs: Sequence[float], n: int) -> List[Optional[float]]:
    out: List[Optional[float]] = [None] * len(xs)
    s = 0.0
    for i, x in enumerate(xs):
        s += x
        if i >= n:
            s -= xs[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def end_index(days: Sequence[int], i: int, h) -> Optional[int]:
    """Index of the close `h` after day i: an int = that many daily closes;
    "1d" = the next one; "wk" = the next weekly close (the first later candle
    opening on a Sunday UTC - it closes at Monday 00:00)."""
    if h == "1d":
        h = 1
    if isinstance(h, int):
        return i + h if i + h < len(days) else None
    from datetime import datetime, timezone
    for j in range(i + 1, min(len(days), i + 8)):
        if datetime.fromtimestamp(days[j] / 1000, tz=timezone.utc).weekday() == 6:
            return j
    return None


def events(series: Dict[str, List[Dict]], horizons=HORIZONS) -> Dict[str, List[Dict]]:
    """{"cross": [...], "trend": [...]} - every cross, and every in-trend day
    (the 50 already on a side, not a cross day) as the baseline."""
    closes = {s: {int(c["timestamp"]): float(c["close"]) for c in cs} for s, cs in series.items()}
    days = {s: [int(c["timestamp"]) for c in cs] for s, cs in series.items()}
    cross, trend = [], []
    mkt_cache: Dict[tuple, float] = {}
    for sym, cs in series.items():
        px = [float(c["close"]) for c in cs]
        a, b = _sma(px, 50), _sma(px, 200)
        prev = None
        for i in range(len(cs)):
            if a[i] is None or b[i] is None:
                continue
            side = 1 if a[i] > b[i] else -1 if a[i] < b[i] else 0
            if not side:
                continue
            row = {"sym": sym, "day": days[sym][i], "sign": side}
            for h in horizons:
                j = end_index(days[sym], i, h)
                if j is None:
                    row[h] = row[f"raw{h}"] = None
                    continue
                d0, d1 = days[sym][i], days[sym][j]
                own = (px[j] / px[i] - 1) * 100
                if (d0, d1) not in mkt_cache:
                    mkt = [(cc[d1] / cc[d0] - 1) * 100 for cc in closes.values() if d0 in cc and d1 in cc]
                    mkt_cache[(d0, d1)] = sum(mkt) / len(mkt)
                row[h] = side * (own - mkt_cache[(d0, d1)])
                row[f"raw{h}"] = side * own
            (cross if prev and side != prev else trend).append(row)
            prev = side
    return {"cross": cross, "trend": trend}


def _stat(rows: Sequence[Dict], key) -> Dict:
    pts = [(r["day"], r[key]) for r in rows if r.get(key) is not None]
    if not pts:
        return {"n": 0, "avg": None, "z": None, "days": 0, "its_way": None}
    by: Dict[int, List[float]] = {}
    for d, v in pts:
        by.setdefault(d, []).append(v)
    means = [sum(v) / len(v) for v in by.values()]
    z = None
    if len(means) > 1:
        m = sum(means) / len(means)
        sd = (sum((x - m) ** 2 for x in means) / (len(means) - 1)) ** 0.5
        z = round(m / (sd / len(means) ** 0.5), 2) if sd > 0 else None
    return {"n": len(pts), "avg": round(sum(v for _, v in pts) / len(pts), 3), "z": z, "days": len(means),
            "its_way": round(100 * sum(1 for _, v in pts if v > 0) / len(pts))}


def _passes(m: Dict, b: Dict) -> bool:
    return bool(m["n"] >= MIN_N and (m["avg"] or 0) > 0 and (m["z"] or 0) >= MIN_Z
                and b["avg"] is not None and m["avg"] > b["avg"])


def half(cross: Sequence[Dict], trend: Sequence[Dict], horizons=HORIZONS, judge=(MAIN_H,)) -> Dict:
    out = {}
    for name, sign in (("golden", 1), ("death", -1)):
        mine = [r for r in cross if r["sign"] == sign]
        base = [r for r in trend if r["sign"] == sign]
        s = {h: _stat(mine, h) for h in horizons}
        raw = {h: _stat(mine, f"raw{h}") for h in horizons}
        bt = {h: _stat(base, h) for h in judge}
        by = {h: _passes(s[h], bt[h]) for h in judge}
        out[name] = {"stats": s, "raw": raw, "in_trend": bt[judge[0]], "in_trend_by": bt, "passes_by": by,
                     "passes": by[judge[0]]}
    return out


def run(series: Dict[str, List[Dict]], horizons=HORIZONS, judge=(MAIN_H,)) -> Dict:
    ev = events(series, horizons)
    cross, trend = ev["cross"], ev["trend"]
    if not cross:
        return {"halves": {}, "edge": {}, "n": 0}
    ds = sorted({e["day"] for e in cross})
    split = ds[len(ds) // 2]
    hv = {"older": half([e for e in cross if e["day"] < split], [e for e in trend if e["day"] < split],
                        horizons, judge),
          "recent": half([e for e in cross if e["day"] >= split], [e for e in trend if e["day"] >= split],
                         horizons, judge)}
    return {"halves": hv, "edge": {k: all(hv[x][k]["passes"] for x in hv) for k in ("golden", "death")},
            "edge_by": {k: {h: all(hv[x][k]["passes_by"][h] for x in hv) for h in judge}
                        for k in ("golden", "death")},
            "horizons": list(horizons), "judge": list(judge),
            "n": len(cross), "split": split, "coins": len(series)}


def simulate(seed: int, coins: int = 30, days: int = 3000) -> Dict[str, List[Dict]]:
    """Random-walk coins sharing a common market factor - no edge in a cross."""
    rnd = random.Random(seed)
    mkt = [rnd.gauss(0, 0.025) for _ in range(days)]
    out = {}
    for k in range(coins):
        p, cs = 100.0, []
        beta, vol = rnd.uniform(0.6, 1.4), rnd.uniform(0.02, 0.05)
        start = rnd.randrange(0, days // 3)
        for d in range(start, days):
            p *= max(0.2, 1 + beta * mkt[d] + rnd.gauss(0, vol))
            cs.append({"timestamp": d * 86_400_000, "close": p})
        out[f"C{k}"] = cs
    return out


def dry_run(n: int = 40, short: bool = False) -> Dict:
    passes = {"golden": 0, "death": 0}
    for s in range(n):
        r = run(simulate(s), SHORT, SHORT) if short else run(simulate(s))
        for k in passes:
            passes[k] += any(r["edge_by"][k].values())
    return {"runs": n, **passes}


def _d(ms: Optional[int]) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d") if ms else "-"


def _s(st: Dict) -> str:
    if not st["n"]:
        return "none"
    return f"{st['n']} · {st['avg']:+.2f}% · z {st['z']}"


def render_short(res: Dict) -> str:
    """The follow-up: the next daily and the next weekly close after a cross."""
    L = ["✕ Golden / death cross: the reaction at the NEXT daily and NEXT weekly close (follow-up, pre-registered)",
         "vs the market (its move taken out) · golden counted up, death down · 'its way' = share that moved its way", ""]
    if not res.get("halves"):
        return "\n".join(L + ["no data"])
    L.append(f"{res['n']} crosses, {res['coins']} coins · halves split {_d(res['split'])}")
    lab = {"1d": "next day", "wk": "next weekly close"}
    for k, h in res["halves"].items():
        L += ["", f"━━ {k} half"]
        for name in ("golden", "death"):
            x = h[name]
            for hz in res["horizons"]:
                st, raw, bt = x["stats"][hz], x["raw"][hz], x["in_trend_by"][hz]
                if not st["n"]:
                    continue
                L.append(f"  {name} · {lab[hz]}: {st['avg']:+.2f}% vs mkt · z {st['z']} · its way {st['its_way']}% "
                         f"of {st['n']} {'✅' if x['passes_by'][hz] else '❌'}")
                L.append(f"     raw {raw['avg']:+.2f}% (its way {raw['its_way']}%) · no-cross days in that trend "
                         f"{bt['avg']:+.2f}%")
    L += ["", "Verdict: " + " · ".join(
              f"{k} {lab[hz]} {'IS an edge ✅' if v else 'no ❌'}"
              for k, by in res["edge_by"].items() for hz, v in by.items()),
          "Same rule as before, per horizon: 30+ crosses, avg its way > 0 vs the market with z ≥ 2 (per date) AND "
          "above no-cross days in that trend, in BOTH halves. A follow-up look at the same events."]
    return "\n".join(L)


def render_telegram(res: Dict) -> str:
    L = ["✕ Golden / death cross (SMA 50 vs SMA 200, 1D): does it point the way? (pre-registered)",
         "next 10 / 20 / 40 daily closes, the market's move taken out · golden counted up, death down", ""]
    if not res.get("halves"):
        return "\n".join(L + ["no data"])
    L.append(f"{res['n']} crosses, {res['coins']} coins · halves split {_d(res['split'])}")
    for k, h in res["halves"].items():
        L += ["", f"━━ {k} half"]
        for name in ("golden", "death"):
            x = h[name]
            L.append(f"  {name}: 10d {_s(x['stats'][10])} | 20d {_s(x['stats'][20])} "
                     f"{'✅' if x['passes'] else '❌'} | 40d {_s(x['stats'][40])}")
            L.append(f"     already in that trend (no cross), 20d: {_s(x['in_trend'])}")
            L.append(f"     raw (market not taken out), 20d: {_s(x['raw'][20])}")
    L += ["", "Verdict: " + " · ".join(f"{k} {'IS an edge ✅' if v else 'no edge ❌'}" for k, v in res["edge"].items()),
          "Rule fixed before the run: 30+ crosses, 20-day avg its way > 0 vs the market with z ≥ 2 (per date) AND "
          "above days already in that trend, in BOTH halves."]
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="golden_cross_test", description=__doc__.split("\n\n")[0])
    ap.add_argument("--days", type=int, default=3400)
    ap.add_argument("--telegram", action="store_true")
    ap.add_argument("--dry-run", type=int, default=0)
    ap.add_argument("--short", action="store_true", help="the follow-up: next daily / weekly close")
    args = ap.parse_args(argv)
    if args.dry_run:
        print(dry_run(args.dry_run, short=args.short))
        return 0
    import app as appmod
    import continuation_short_confirm as cs
    log = lambda m: print(m, file=sys.stderr)          # noqa: E731
    daily = cs.fetch_deep({s: appmod.SYMBOLS[s] for s in appmod.SCAN_SYMBOLS}, args.days, log=log)
    data = {s: v for s, v in daily.items() if v}
    res = run(data, SHORT, SHORT) if args.short else run(data)
    text = render_short(res) if args.short else render_telegram(res)
    if args.telegram:
        import entry_exit_compare as ee
        import weekly_report
        try:
            sent = ee.send_parts(ee.split_message(text), weekly_report.send_private)
        except Exception as exc:                         # noqa: BLE001
            sent = False          # never print it: the URL carries the bot token
            print(f"telegram error: {type(exc).__name__}")
        print(f"crosses: {res['n']}; telegram: {'sent' if sent else 'NOT sent'}")
        return 0 if sent else 1
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
