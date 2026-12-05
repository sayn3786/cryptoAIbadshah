"""
Does GEX (gex.py: BTC / ETH options dealers' gamma) say anything about price?
Two pre-registered tests (rules fixed Dec 5 2026, before any data was logged).
Data: the daily GEX log (the first snapshot of each UTC day, ~00:23 UTC), and
the coin's hourly candles.

1. REGIME - the dealer-hedging claim: NEGATIVE net gamma -> bigger moves.
   Outcome: the high-low range of the next 24 hourly candles after the
   snapshot, / the spot, DIVIDED by the coin's median daily range over the
   previous 30 days (so a market that is already wild does not count as GEX's
   doing). NEGATIVE GEX = BIGGER MOVES only if: 20+ coin-days in each regime,
   the negative days' average normalised range >= 1.2x the positive days'
   with z >= 2 (Welch), AND above it in BOTH halves of the days.

2. WALLS - the call wall (above spot) / put wall (below) as resistance /
   support. A wall HOLDS if no daily close goes beyond it in the next 7 daily
   closes. Chance: from every day of the coin's previous 365 days, how often a
   level at the same % distance was NOT closed beyond within 7 closes. A wall
   is counted once per strike (again only after 7 days). WALLS HOLD only if:
   30+ walls, hold rate >= chance + 10 points with z >= 2, and above chance in
   BOTH halves.

Neither passing = context only. Before any data: a dry run on random-walk
prices with random regimes / walls (no edge by construction) must not pass.

    python -m gex_test --telegram
"""
from __future__ import annotations

import os
import random
import sys
from typing import Dict, List, Optional, Sequence

HOUR_MS, DAY_MS = 3_600_000, 86_400_000
NORM_DAYS = 30
REG_MIN, REG_RATIO, REG_Z = 20, 1.2, 2.0
WALL_DAYS, WALL_MIN, WALL_GAP, WALL_Z, BASE_DAYS = 7, 30, 0.10, 2.0, 365


def daily(h1: Sequence[Dict]) -> List[Dict]:
    by: Dict[int, List[Dict]] = {}
    for b in h1:
        by.setdefault(int(b["timestamp"]) // DAY_MS * DAY_MS, []).append(b)
    out = []
    for d in sorted(by):
        bs = sorted(by[d], key=lambda b: int(b["timestamp"]))
        if len(bs) < 20:
            continue
        out.append({"day": d, "open": float(bs[0]["open"]), "close": float(bs[-1]["close"]),
                    "high": max(float(b["high"]) for b in bs), "low": min(float(b["low"]) for b in bs)})
    return out


def first_snaps(days: List[Dict]) -> List[Dict]:
    """[{date, coin, snap}] - the first logged snapshot of each day per coin."""
    out = []
    for d in days:
        seen = set()
        for snap in d.get("snapshots") or []:
            for coin, v in (snap or {}).items():
                if coin in seen or not isinstance(v, dict) or not v.get("ok"):
                    continue
                seen.add(coin)
                out.append({"date": d["date"], "coin": coin, "snap": v})
    return out


def regime_rows(snaps: List[Dict], h1: Dict[str, List[Dict]]) -> List[Dict]:
    rows = []
    for s in snaps:
        bars = sorted(h1.get(s["coin"]) or [], key=lambda b: int(b["timestamp"]))
        t0, spot = int(s["snap"]["at_ms"]), float(s["snap"]["spot"])
        nxt = [b for b in bars if t0 <= int(b["timestamp"]) < t0 + 25 * HOUR_MS][:24]
        if len(nxt) < 20:
            continue
        rng = (max(float(b["high"]) for b in nxt) - min(float(b["low"]) for b in nxt)) / spot
        prev = [x for x in daily(bars) if t0 - (NORM_DAYS + 1) * DAY_MS <= x["day"] < t0 - DAY_MS]
        if len(prev) < NORM_DAYS // 2:
            continue
        r = sorted((x["high"] - x["low"]) / x["open"] for x in prev)[len(prev) // 2]
        if r <= 0:
            continue
        rows.append({"date": s["date"], "coin": s["coin"], "neg": s["snap"]["regime"] == "negative",
                     "norm": rng / r})
    return rows


def _welch(a: List[float], b: List[float]) -> Optional[float]:
    if len(a) < 2 or len(b) < 2:
        return None
    ma, mb = sum(a) / len(a), sum(b) / len(b)
    va = sum((x - ma) ** 2 for x in a) / (len(a) - 1)
    vb = sum((x - mb) ** 2 for x in b) / (len(b) - 1)
    se = (va / len(a) + vb / len(b)) ** 0.5
    return round((ma - mb) / se, 2) if se > 0 else None


def regime_stats(rows: List[Dict]) -> Dict:
    neg = [r["norm"] for r in rows if r["neg"]]
    pos = [r["norm"] for r in rows if not r["neg"]]
    mn = round(sum(neg) / len(neg), 3) if neg else None
    mp = round(sum(pos) / len(pos), 3) if pos else None
    return {"neg_n": len(neg), "pos_n": len(pos), "neg": mn, "pos": mp,
            "ratio": round(mn / mp, 2) if mn and mp else None, "z": _welch(neg, pos)}


def wall_rows(snaps: List[Dict], h1: Dict[str, List[Dict]]) -> List[Dict]:
    rows, last = [], {}
    dd = {c: daily(sorted(b, key=lambda x: int(x["timestamp"]))) for c, b in h1.items()}
    for s in sorted(snaps, key=lambda x: (x["date"], x["coin"])):
        days = dd.get(s["coin"]) or []
        spot, t0 = float(s["snap"]["spot"]), int(s["snap"]["at_ms"])
        i0 = next((i for i, x in enumerate(days) if x["day"] >= t0 // DAY_MS * DAY_MS), None)
        if i0 is None or i0 + WALL_DAYS > len(days):
            continue
        for kind, w in (("call", s["snap"].get("call_wall")), ("put", s["snap"].get("put_wall"))):
            if not w or (kind == "call" and w <= spot) or (kind == "put" and w >= spot):
                continue
            key = (s["coin"], kind, w)
            if key in last and t0 - last[key] < WALL_DAYS * DAY_MS:
                continue
            last[key] = t0
            fut = days[i0:i0 + WALL_DAYS]
            held = all(x["close"] <= w for x in fut) if kind == "call" else all(x["close"] >= w for x in fut)
            dist = w / spot - 1
            hist = days[max(0, i0 - BASE_DAYS):i0]
            tries = hits = 0
            for j in range(len(hist) - WALL_DAYS):
                lvl = hist[j]["close"] * (1 + dist)
                nx = hist[j + 1:j + 1 + WALL_DAYS]
                tries += 1
                hits += all(x["close"] <= lvl for x in nx) if kind == "call" else all(x["close"] >= lvl for x in nx)
            if tries < 60:
                continue
            rows.append({"date": s["date"], "coin": s["coin"], "kind": kind, "hit": held, "p": hits / tries})
    return rows


def wall_stats(rows: List[Dict]) -> Dict:
    n = len(rows)
    if not n:
        return {"n": 0, "rate": None, "chance": None, "z": None}
    hits, exp = sum(r["hit"] for r in rows), sum(r["p"] for r in rows)
    var = sum(r["p"] * (1 - r["p"]) for r in rows)
    return {"n": n, "rate": round(100 * hits / n, 1), "chance": round(100 * exp / n, 1),
            "z": round((hits - exp) / var ** 0.5, 2) if var > 0 else None}


def _halves(rows: List[Dict]):
    ds = sorted({r["date"] for r in rows})
    if not ds:
        return [], [], None
    split = ds[len(ds) // 2]
    return [r for r in rows if r["date"] < split], [r for r in rows if r["date"] >= split], split


def judge(days: List[Dict], h1: Dict[str, List[Dict]]) -> Dict:
    snaps = first_snaps(days)
    rr = regime_rows(snaps, h1)
    ro, rn, rs = _halves(rr)
    reg = {"all": regime_stats(rr), "older": regime_stats(ro), "recent": regime_stats(rn), "split": rs}
    a = reg["all"]
    reg["ready"] = a["neg_n"] >= REG_MIN and a["pos_n"] >= REG_MIN
    reg["edge"] = bool(reg["ready"] and (a["ratio"] or 0) >= REG_RATIO and (a["z"] or 0) >= REG_Z
                       and all((h["ratio"] or 0) > 1 for h in (reg["older"], reg["recent"])))
    wr = wall_rows(snaps, h1)
    wo, wn, ws = _halves(wr)
    wal = {"all": wall_stats(wr), "older": wall_stats(wo), "recent": wall_stats(wn), "split": ws,
           "call": wall_stats([r for r in wr if r["kind"] == "call"]),
           "put": wall_stats([r for r in wr if r["kind"] == "put"])}
    w = wal["all"]
    wal["ready"] = w["n"] >= WALL_MIN
    wal["edge"] = bool(wal["ready"] and w["rate"] >= w["chance"] + 100 * WALL_GAP and (w["z"] or 0) >= WALL_Z
                       and all(h["n"] and h["rate"] > h["chance"] for h in (wal["older"], wal["recent"])))
    return {"regime": reg, "walls": wal, "days": len(days), "snaps": len(snaps)}


def simulate(seed: int, ndays: int = 160) -> tuple:
    rnd = random.Random(seed)
    h1, days = {}, []
    start = 400 * DAY_MS
    for coin in ("BTC", "ETH"):
        p, bars = 50_000.0 if coin == "BTC" else 3_000.0, []
        for k in range((ndays + 400) * 24):
            o = p
            p *= 1 + rnd.gauss(0, 0.006)
            bars.append({"timestamp": k * HOUR_MS, "open": o, "close": p,
                         "high": max(o, p) * (1 + abs(rnd.gauss(0, 0.002))),
                         "low": min(o, p) * (1 - abs(rnd.gauss(0, 0.002)))})
        h1[coin] = bars
    for d in range(ndays - 10):
        t0 = start + d * DAY_MS + 23 * 60_000
        snap = {}
        for coin, bars in h1.items():
            spot = bars[t0 // HOUR_MS]["open"]
            snap[coin] = {"ok": True, "at_ms": t0, "spot": spot, "regime": rnd.choice(("positive", "negative")),
                          "call_wall": round(spot * rnd.uniform(1.02, 1.12), -1),
                          "put_wall": round(spot * rnd.uniform(0.88, 0.98), -1)}
        days.append({"date": f"d{d:04d}", "snapshots": [snap]})
    return days, h1


def dry_run(n: int = 20) -> Dict:
    out = {"runs": n, "regime": 0, "walls": 0}
    for s in range(n):
        j = judge(*simulate(s))
        out["regime"] += j["regime"]["edge"]
        out["walls"] += j["walls"]["edge"]
    return out


def render_telegram(j: Dict) -> str:
    r, w = j["regime"], j["walls"]
    L = ["🧲 GEX (BTC / ETH options dealers' gamma): does it say anything? (pre-registered)",
         f"{j['days']} logged days · {j['snaps']} coin-days", ""]
    a = r["all"]
    L.append(f"1) Regime: next-24h range ÷ the coin's usual range · negative GEX {a['neg_n']} days "
             f"{a['neg']} · positive {a['pos_n']} days {a['pos']} · ratio {a['ratio']} · z {a['z']}")
    if not r["ready"]:
        L.append(f"   not enough yet (need {REG_MIN}+ days of each) - nothing decided")
    else:
        L.append(f"   older half ratio {r['older']['ratio']} · recent half {r['recent']['ratio']}")
        L.append(f"   verdict: {'NEGATIVE GEX = BIGGER MOVES ✅' if r['edge'] else 'no edge ❌'}")
    b = w["all"]
    L += ["", f"2) Walls held 7 daily closes: {b['n']} walls · held {b['rate']}% vs {b['chance']}% chance · z {b['z']}"
              f" (call {w['call']['rate']}% · put {w['put']['rate']}%)"]
    if not w["ready"]:
        L.append(f"   not enough yet ({b['n']} of {WALL_MIN}) - nothing decided")
    else:
        L.append(f"   older half {w['older']['rate']}% vs {w['older']['chance']}% · recent half "
                 f"{w['recent']['rate']}% vs {w['recent']['chance']}%")
        L.append(f"   verdict: {'WALLS HOLD ✅' if w['edge'] else 'no edge ❌'}")
    L += ["", "Rules fixed before the data: regime ≥ 1.2x with z ≥ 2 and >1x in both halves (20+ days each); "
              "walls ≥ chance + 10 pts with z ≥ 2 and above chance in both halves (30+). Context only until a pass."]
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="gex_test", description=__doc__.split("\n\n")[0])
    ap.add_argument("--telegram", action="store_true")
    ap.add_argument("--dry-run", type=int, default=0)
    args = ap.parse_args(argv)
    if args.dry_run:
        print(dry_run(args.dry_run))
        return 0
    app_url, secret = os.getenv("APP_URL", ""), os.getenv("CRON_SECRET", "")
    if not app_url or not secret:
        print("error: APP_URL and CRON_SECRET are needed", file=sys.stderr)
        return 2
    import requests
    try:
        r = requests.get(f"{app_url.rstrip('/')}/api/gex/log", params={"days": 400},
                         headers={"x-cron-secret": secret}, timeout=60)
        r.raise_for_status()
        days = r.json().get("days") or []
    except Exception as exc:                             # noqa: BLE001
        print(f"error reading the GEX log: {type(exc).__name__}", file=sys.stderr)
        return 2
    h1 = {}
    if days:
        import app as appmod
        import cadence_compare as cc
        got = cc.fetch_history({c: appmod.SYMBOLS[c] for c in ("BTC", "ETH")}, len(days) + 400,
                               log=lambda m: print(m, file=sys.stderr))
        h1 = {c: v["1H"] for c, v in got.items() if v.get("1H")}
    j = judge(days, h1)
    text = render_telegram(j)
    if args.telegram:
        import entry_exit_compare as ee
        import weekly_report
        try:
            sent = ee.send_parts(ee.split_message(text), weekly_report.send_private)
        except Exception as exc:                         # noqa: BLE001
            sent = False          # never print it: the URL carries the bot token
            print(f"telegram error: {type(exc).__name__}")
        print(f"days: {j['days']}; telegram: {'sent' if sent else 'NOT sent'}")
        return 0 if sent else 1
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
