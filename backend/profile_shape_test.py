"""
Volume-profile SHAPES (P / b / D / thin): does a day's shape say where price
goes next? A pre-registered test (written Dec 2 2026, before any run).

Why: a reel taught "sirf 4 shapes kaafi hai": P (volume piled at the top,
thin below) = buyers in control, b (piled at the bottom) = sellers in control,
D (balanced) = no trade in the middle, thin (no big node) = trend, don't fight
it. The app's value-area-edge test found no edge (Nov 22); the SHAPES were
never tested.

The profile: each coin's UTC day from its 24 hourly candles, each candle's
volume spread evenly over its high-low into 24 bins of the day's range.
  POC   the fullest bin;  VA  the 70% value area grown around it
  thin  the value area covers >= 80% of the day's range (volume spread out)
  P     else, POC in the top 35% of the range
  b     else, POC in the bottom 35%
  D     else
The outcome: the coin's return over the next 1 and 3 daily closes, MINUS the
average of all coins over the same closes (the market's move out), signed the
shape's way (P up, b down).

A SHAPE IS AN EDGE (P and b each) only if, in BOTH halves of the days: 30+
days with it, the average 3-day market-adjusted return its way > 0 with z >= 2
(averaged per date first - one day's coins move together), AND it beats days
that closed the same way without the shape (P vs other days closing in the top
third of their range; b vs the bottom third) - so the SHAPE, not just a strong
close, carries it. D and thin are context.

    python -m profile_shape_test --h1-days 900
"""
from __future__ import annotations

import sys
from typing import Dict, List, Optional, Sequence

DAY_MS, HOUR_MS = 86_400_000, 3_600_000
BINS, VA = 24, 0.70
THIN_VA, TOP, BOTTOM = 0.80, 0.65, 0.35
HORIZONS = (1, 3)
MIN_N, MIN_Z = 30, 2.0
SHAPES = ("P", "b", "D", "thin")


def shape_of(bars: Sequence[Dict]) -> Optional[Dict]:
    """The day's shape from its hourly candles, or None."""
    hi = max(float(b["high"]) for b in bars)
    lo = min(float(b["low"]) for b in bars)
    rng = hi - lo
    if rng <= 0:
        return None
    vol = [0.0] * BINS
    for b in bars:
        h, l, v = float(b["high"]), float(b["low"]), float(b.get("volume") or 0)
        if v <= 0:
            continue
        i0 = min(BINS - 1, int((l - lo) / rng * BINS))
        i1 = min(BINS - 1, int((h - lo) / rng * BINS))
        share = v / (i1 - i0 + 1)
        for i in range(i0, i1 + 1):
            vol[i] += share
    tot = sum(vol)
    if tot <= 0:
        return None
    poc = max(range(BINS), key=lambda i: vol[i])
    a = z = poc
    got = vol[poc]
    while got < VA * tot and (a > 0 or z < BINS - 1):
        left = vol[a - 1] if a > 0 else -1
        right = vol[z + 1] if z < BINS - 1 else -1
        if right >= left:
            z += 1
            got += vol[z]
        else:
            a -= 1
            got += vol[a]
    va_frac = (z - a + 1) / BINS
    pos = (poc + 0.5) / BINS
    close = float(bars[-1]["close"])
    cpos = (close - lo) / rng
    shape = "thin" if va_frac >= THIN_VA else "P" if pos >= TOP else "b" if pos <= BOTTOM else "D"
    return {"shape": shape, "poc_pos": round(pos, 3), "va_frac": round(va_frac, 3), "close_pos": round(cpos, 3),
            "close": close}


def days_of(h1: Sequence[Dict]) -> Dict[int, List[Dict]]:
    out: Dict[int, List[Dict]] = {}
    for b in h1:
        out.setdefault(int(b["timestamp"]) // DAY_MS * DAY_MS, []).append(b)
    return {d: bs for d, bs in out.items() if len(bs) == 24}


def events(series: Dict[str, List[Dict]]) -> List[Dict]:
    per = {s: days_of(h) for s, h in series.items()}
    closes = {s: {d: float(bs[-1]["close"]) for d, bs in dd.items()} for s, dd in per.items()}
    evs = []
    for sym, dd in per.items():
        for d, bs in dd.items():
            sh = shape_of(bs)
            if not sh:
                continue
            row = {"sym": sym, "day": d, **sh}
            for h in HORIZONS:
                d1 = d + h * DAY_MS
                c0, c1 = closes[sym].get(d), closes[sym].get(d1)
                if not c0 or not c1:
                    row[h] = None
                    continue
                mkt = [(cc[d1] / cc[d] - 1) * 100 for cc in closes.values() if cc.get(d) and cc.get(d1)]
                row[h] = (c1 / c0 - 1) * 100 - sum(mkt) / len(mkt)
            evs.append(row)
    return evs


def _stat(rows: Sequence[Dict], h: int, sign: int) -> Dict:
    pts = [(r["day"], sign * r[h]) for r in rows if r.get(h) is not None]
    n = len(pts)
    if not n:
        return {"n": 0, "avg": None, "z": None, "days": 0}
    by: Dict[int, List[float]] = {}
    for d, v in pts:
        by.setdefault(d, []).append(v)
    means = [sum(v) / len(v) for v in by.values()]
    m = sum(v for _, v in pts) / n
    z = None
    if len(means) > 1:
        mm = sum(means) / len(means)
        sd = (sum((x - mm) ** 2 for x in means) / (len(means) - 1)) ** 0.5
        z = round(mm / (sd / len(means) ** 0.5), 2) if sd > 0 else None
    return {"n": n, "avg": round(m, 3), "z": z, "days": len(means)}


def half(rows: Sequence[Dict]) -> Dict:
    out = {}
    for shape, sign, same_close in (("P", 1, lambda r: r["close_pos"] >= 2 / 3),
                                    ("b", -1, lambda r: r["close_pos"] <= 1 / 3)):
        mine = [r for r in rows if r["shape"] == shape]
        rest = [r for r in rows if r["shape"] != shape and same_close(r)]
        s = {h: _stat(mine, h, sign) for h in HORIZONS}
        c = {h: _stat(rest, h, sign) for h in HORIZONS}
        ok = (s[3]["n"] >= MIN_N and (s[3]["avg"] or 0) > 0 and (s[3]["z"] or 0) >= MIN_Z
              and c[3]["avg"] is not None and s[3]["avg"] > c[3]["avg"])
        out[shape] = {"stats": s, "same_close": c, "passes": ok}
    for shape in ("D", "thin"):
        mine = [r for r in rows if r["shape"] == shape]
        out[shape] = {"stats": {h: _stat(mine, h, 1) for h in HORIZONS}}
    out["mix"] = {s: sum(1 for r in rows if r["shape"] == s) for s in SHAPES}
    return out


def run(series: Dict[str, List[Dict]], *, log=print) -> Dict:
    evs = events(series)
    log(f"  {len(series)} coins scanned")                 # no results in the public log
    if not evs:
        return {"halves": {}, "edge": {}, "n": 0}
    ds = sorted({e["day"] for e in evs})
    split = ds[len(ds) // 2]
    hv = {"older": half([e for e in evs if e["day"] < split]), "recent": half([e for e in evs if e["day"] >= split])}
    return {"halves": hv, "edge": {s: all(hv[k][s]["passes"] for k in hv) for s in ("P", "b")},
            "n": len(evs), "split": split, "coins": len(series)}


def _d(ms: Optional[int]) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d") if ms else "-"


def _s(st: Dict) -> str:
    if not st["n"]:
        return "none"
    return f"{st['n']} · {st['avg']:+.2f}% vs the market · z {st['z']}"


def render_telegram(res: Dict) -> str:
    L = ["📊 Volume-profile SHAPES (P / b / D / thin): do they point the way? (pre-registered)",
         "each coin's UTC day from 24 hourly candles · next 1 / 3 daily closes, the market's move taken out · "
         "P counted up, b down", ""]
    if not res.get("halves"):
        return "\n".join(L + ["no data"])
    L.append(f"{res['n']} coin-days, {res['coins']} coins · halves split {_d(res['split'])}")
    for k, h in res["halves"].items():
        mix = " · ".join(f"{s} {n}" for s, n in h["mix"].items())
        L += ["", f"━━ {k} half ({mix})"]
        for s in ("P", "b"):
            x = h[s]
            L.append(f"  {s}: 1d {_s(x['stats'][1])} | 3d {_s(x['stats'][3])} {'✅' if x['passes'] else '❌'}")
            L.append(f"     same close, no {s} shape: 3d {_s(x['same_close'][3])}")
        for s in ("D", "thin"):
            L.append(f"  {s} (context, counted up): 3d {_s(h[s]['stats'][3])}")
    L += ["", "Verdict: " + " · ".join(f"{s} {'IS an edge ✅' if v else 'no edge ❌'}" for s, v in res["edge"].items()),
          "Rule fixed before the run: 30+ days, 3-day avg its way > 0 vs the market with z ≥ 2 (per date) AND above "
          "days with the same close but no shape, in BOTH halves."]
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="profile_shape_test", description=__doc__.split("\n\n")[0])
    ap.add_argument("--h1-days", type=int, default=900)
    ap.add_argument("--telegram", action="store_true")
    args = ap.parse_args(argv)
    import app as appmod
    import cadence_compare as cc
    log = lambda m: print(m, file=sys.stderr)          # noqa: E731
    h1 = cc.fetch_history({s: appmod.SYMBOLS[s] for s in appmod.SCAN_SYMBOLS}, args.h1_days, log=log)
    res = run({s: v["1H"] for s, v in h1.items() if v.get("1H")}, log=log)
    text = render_telegram(res)
    if args.telegram:
        import entry_exit_compare as ee
        import weekly_report
        try:
            sent = ee.send_parts(ee.split_message(text), weekly_report.send_private)
        except Exception as exc:                         # noqa: BLE001
            sent = False          # never print it: the URL carries the bot token
            print(f"telegram error: {type(exc).__name__}")
        print(f"coin-days: {res['n']}; telegram: {'sent' if sent else 'NOT sent'}")
        return 0 if sent else 1
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
