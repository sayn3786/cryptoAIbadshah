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

    python -m golden_cross_test --days 3400
"""
from __future__ import annotations

import random
import sys
from typing import Dict, List, Optional, Sequence

HORIZONS = (10, 20, 40)
MAIN_H = 20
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


def events(series: Dict[str, List[Dict]]) -> Dict[str, List[Dict]]:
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
            for h in HORIZONS:
                if i + h >= len(cs):
                    row[h] = row[f"raw{h}"] = None
                    continue
                d0, d1 = days[sym][i], days[sym][i + h]
                own = (px[i + h] / px[i] - 1) * 100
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
        return {"n": 0, "avg": None, "z": None, "days": 0}
    by: Dict[int, List[float]] = {}
    for d, v in pts:
        by.setdefault(d, []).append(v)
    means = [sum(v) / len(v) for v in by.values()]
    z = None
    if len(means) > 1:
        m = sum(means) / len(means)
        sd = (sum((x - m) ** 2 for x in means) / (len(means) - 1)) ** 0.5
        z = round(m / (sd / len(means) ** 0.5), 2) if sd > 0 else None
    return {"n": len(pts), "avg": round(sum(v for _, v in pts) / len(pts), 3), "z": z, "days": len(means)}


def half(cross: Sequence[Dict], trend: Sequence[Dict]) -> Dict:
    out = {}
    for name, sign in (("golden", 1), ("death", -1)):
        mine = [r for r in cross if r["sign"] == sign]
        base = [r for r in trend if r["sign"] == sign]
        s = {h: _stat(mine, h) for h in HORIZONS}
        raw = {h: _stat(mine, f"raw{h}") for h in HORIZONS}
        b = _stat(base, MAIN_H)
        m = s[MAIN_H]
        ok = (m["n"] >= MIN_N and (m["avg"] or 0) > 0 and (m["z"] or 0) >= MIN_Z
              and b["avg"] is not None and m["avg"] > b["avg"])
        out[name] = {"stats": s, "raw": raw, "in_trend": b, "passes": ok}
    return out


def run(series: Dict[str, List[Dict]]) -> Dict:
    ev = events(series)
    cross, trend = ev["cross"], ev["trend"]
    if not cross:
        return {"halves": {}, "edge": {}, "n": 0}
    ds = sorted({e["day"] for e in cross})
    split = ds[len(ds) // 2]
    hv = {"older": half([e for e in cross if e["day"] < split], [e for e in trend if e["day"] < split]),
          "recent": half([e for e in cross if e["day"] >= split], [e for e in trend if e["day"] >= split])}
    return {"halves": hv, "edge": {k: all(hv[x][k]["passes"] for x in hv) for k in ("golden", "death")},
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


def dry_run(n: int = 40) -> Dict:
    passes = {"golden": 0, "death": 0}
    for s in range(n):
        r = run(simulate(s))
        for k in passes:
            passes[k] += bool(r["edge"].get(k))
    return {"runs": n, **passes}


def _d(ms: Optional[int]) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d") if ms else "-"


def _s(st: Dict) -> str:
    if not st["n"]:
        return "none"
    return f"{st['n']} · {st['avg']:+.2f}% · z {st['z']}"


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
    args = ap.parse_args(argv)
    if args.dry_run:
        print(dry_run(args.dry_run))
        return 0
    import app as appmod
    import continuation_short_confirm as cs
    log = lambda m: print(m, file=sys.stderr)          # noqa: E731
    daily = cs.fetch_deep({s: appmod.SYMBOLS[s] for s in appmod.SCAN_SYMBOLS}, args.days, log=log)
    res = run({s: v for s, v in daily.items() if v})
    text = render_telegram(res)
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
