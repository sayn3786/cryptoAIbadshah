"""
Do subnets with TAO flowing IN (and a steady price) beat the rest over the
next month? A pre-registered test (written Dec 3 2026, before any run).

Why: the owner's 10-subnet shortlist leaned on "30-day net inflow + steady
price". One day's snapshot proves nothing; Taostats keeps every subnet's
daily pool history (/v1/subnets/pools/history, by_day).

Data: each subnet's daily pool snapshot - price (TAO per Alpha) and
tao_in_pool - over the last ~400 days.
The screen, on each rebalance date (every 30 days, non-overlapping):
  eligible   tao_in_pool >= 1,000 TAO (enough liquidity) and 30 days of history
  inflow     the change in tao_in_pool over the last 30 days / tao_in_pool
             30 days ago (TAO into the pool, relative to its size)
  steady     30-day price change between -20% and +30% (not crashing, not
             already pumped)
  TOP 10     the 10 steady subnets with the highest inflow, equal weight
  ALL        every eligible subnet, equal weight (the yardstick)
Outcome: the next 30 days' price change in TAO (Alpha priced in TAO - what
holding the subnet earns or loses against holding TAO itself), no fees.
Context: the 10 with the most OUTFLOW.

THE SCREEN WORKS only if: TOP 10 beats ALL on average over the periods with
t >= 2, AND beats it on average in BOTH halves of the periods. Otherwise the
inflow screen is not a reason to pick subnets.

Note: tao_in_pool also grows with emissions injected into the pool, so
"inflow" here is swaps + emission injection, measured the same way for all.

    python -m subnet_inflow_test --days 400

Added after writing, before any run: a --dry-run on random-walk prices (no\ninflow link) - the screen must NOT pass there.
"""
from __future__ import annotations

import os
import sys
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional

BASE = "https://api.taostats.io"
DAY = 86_400
MIN_POOL = 1_000.0
STEADY = (-20.0, 30.0)
TOP_N, HOLD, LOOK = 10, 30, 30
MIN_T = 2.0
RATE_S = 15.0                       # 5 calls / minute on the free tier (shared with the app)


def _num(v) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _tao(v: Optional[float]) -> Optional[float]:
    if v is None:
        return None
    return v / 1e9 if abs(v) >= 1e9 else v


def make_get(*, key: str = "", app_url: str = "", secret: str = "", sleep=time.sleep):
    """A paced Taostats GET: direct with a key, else through the app's relay
    (/api/tao/relay, CRON_SECRET) so the key never leaves Vercel."""
    import requests
    s = requests.Session()
    if key:
        s.headers.update({"Authorization": key, "accept": "application/json"})

    def _get(path, params):
        for attempt in range(5):
            if key:
                r = s.get(f"{BASE}{path}", params=params, timeout=30)
            else:
                r = s.get(f"{app_url.rstrip('/')}/api/tao/relay", params={"ep": path, **params},
                          headers={"x-cron-secret": secret}, timeout=40)
            sleep(RATE_S)
            if r.status_code in (429, 502, 503, 504):
                sleep(30 * (attempt + 1))
                continue
            if r.status_code != 200:
                why = ""
                try:
                    why = str((r.json() or {}).get("error") or "")[:60]   # a status line, never data
                except ValueError:
                    pass
                raise RuntimeError(f"HTTP {r.status_code} {why}".strip())
            return r.json()
        raise RuntimeError("Taostats kept refusing (rate limit)")
    return _get


def fetch(get, days: int, *, log=print) -> Dict[int, Dict[int, Dict]]:
    """{netuid: {day: {"price", "tao_in"}}} for every subnet, paced under the rate limit."""
    pools = get("/v1/subnets/pools", {"limit": 200})
    netuids = sorted(int(p["netuid"]) for p in pools.get("data") or [] if p.get("netuid"))
    start = int(time.time()) - days * DAY
    out: Dict[int, Dict[int, Dict]] = {}
    for i in range(0, len(netuids), 20):
        batch = netuids[i:i + 20]
        page = 1
        while True:
            j = get("/v1/subnets/pools/history", {"netuid": ",".join(map(str, batch)), "frequency": "by_day",
                                                    "timestamp_start": start, "limit": 200, "page": page,
                                                    "order_dir": "asc"})
            rows = j.get("data") or []
            for r in rows:
                try:
                    n = int(r["netuid"])
                    ts = r.get("timestamp")
                    t = int(datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()) if isinstance(ts, str) \
                        else int(ts)
                except (KeyError, TypeError, ValueError):
                    continue
                px, ti = _num(r.get("price")), _tao(_num(r.get("tao_in_pool")))
                if px and px > 1e6:
                    px /= 1e9
                if px and ti is not None:
                    out.setdefault(n, {})[t // DAY] = {"price": px, "tao_in": ti}
            nxt = (j.get("pagination") or {}).get("next_page")
            if not rows or not nxt:
                break
            page = int(nxt)
        log(f"  subnets {i + 1}-{i + len(batch)} of {len(netuids)}")
    return out


def periods(hist: Dict[int, Dict[int, Dict]]) -> List[Dict]:
    days = sorted({d for h in hist.values() for d in h})
    if not days:
        return []
    out = []
    d = days[0] + LOOK
    while d + HOLD <= days[-1]:
        rows = []
        for n, h in hist.items():
            a, b, c = h.get(d - LOOK), h.get(d), h.get(d + HOLD)
            if not (a and b and c) or b["tao_in"] < MIN_POOL or a["tao_in"] <= 0 or a["price"] <= 0 or b["price"] <= 0:
                continue
            rows.append({"netuid": n, "inflow": (b["tao_in"] - a["tao_in"]) / a["tao_in"],
                         "chg": (b["price"] / a["price"] - 1) * 100, "fwd": (c["price"] / b["price"] - 1) * 100})
        if len(rows) >= TOP_N * 2:
            steady = [r for r in rows if STEADY[0] <= r["chg"] <= STEADY[1]]
            top = sorted(steady, key=lambda r: -r["inflow"])[:TOP_N]
            bottom = sorted(rows, key=lambda r: r["inflow"])[:TOP_N]
            avg = lambda xs: sum(x["fwd"] for x in xs) / len(xs) if xs else None   # noqa: E731
            if len(top) >= TOP_N // 2:
                out.append({"day": d, "n": len(rows), "top": avg(top), "all": avg(rows), "bottom": avg(bottom),
                            "picks": [r["netuid"] for r in top]})
        d += HOLD
    return out


def _t(xs: List[float]) -> Optional[float]:
    n = len(xs)
    if n < 3:
        return None
    m = sum(xs) / n
    sd = (sum((x - m) ** 2 for x in xs) / (n - 1)) ** 0.5
    return round(m / (sd / n ** 0.5), 2) if sd > 0 else None


def judge(ps: List[Dict]) -> Dict:
    ex = [p["top"] - p["all"] for p in ps]
    h = len(ps) // 2
    a, b = ex[:h], ex[h:]
    mean = lambda xs: round(sum(xs) / len(xs), 2) if xs else None   # noqa: E731
    t = _t(ex)
    ok = bool(ex and t is not None and t >= MIN_T and (mean(a) or 0) > 0 and (mean(b) or 0) > 0)
    return {"periods": len(ps), "excess": mean(ex), "t": t, "older": mean(a), "recent": mean(b),
            "top": mean([p["top"] for p in ps]), "all": mean([p["all"] for p in ps]),
            "bottom": mean([p["bottom"] for p in ps]), "beat_pct": round(100 * sum(x > 0 for x in ex) / len(ex))
            if ex else None, "works": ok}


def simulate(seed: int, n_subnets: int = 120, days: int = 400) -> Dict[int, Dict[int, Dict]]:
    """Random-walk subnets: fat-ish daily moves, pool TAO that tracks the price
    plus its own noise - no link from inflow to the NEXT month by construction."""
    import random
    rnd = random.Random(seed)
    out: Dict[int, Dict[int, Dict]] = {}
    for n in range(1, n_subnets + 1):
        px, ti = 0.01 * rnd.uniform(0.2, 5), rnd.uniform(500, 50_000)
        vol = rnd.uniform(0.03, 0.08)
        born = rnd.randrange(0, days // 2) if rnd.random() < 0.3 else 0
        h = {}
        for d in range(born, days):
            r = rnd.gauss(0, vol) * (3 if rnd.random() < 0.03 else 1)
            px *= max(0.2, 1 + r)
            ti *= max(0.2, 1 + 0.5 * r + rnd.gauss(0.001, 0.02))
            h[d] = {"price": px, "tao_in": ti}
        out[n] = h
    return out


def dry_run(n: int = 200) -> Dict:
    passes, ts = 0, []
    for k in range(n):
        j = judge(periods(simulate(k)))
        passes += j["works"]
        if j["t"] is not None:
            ts.append(j["t"])
    return {"runs": n, "passes": passes, "pass_pct": round(100 * passes / n, 1),
            "t_max": max(ts) if ts else None}


def render_telegram(j: Dict, ps: List[Dict], n_subnets: int) -> str:
    d = lambda x: datetime.fromtimestamp(x * DAY, tz=timezone.utc).strftime("%Y-%m-%d")   # noqa: E731
    L = ["🧪 Subnet inflow screen: does it beat holding all subnets? (pre-registered)",
         f"{n_subnets} subnets · {j['periods']} non-overlapping 30-day periods"
         + (f" ({d(ps[0]['day'])} → {d(ps[-1]['day'])})" if ps else "")
         + " · returns in TAO, equal weight, no fees", ""]
    if not ps:
        return "\n".join(L + ["not enough history"])
    L += [f"TOP 10 (30d inflow, steady price): avg {j['top']:+.2f}% per 30 days",
          f"ALL eligible subnets:              avg {j['all']:+.2f}%",
          f"10 biggest OUTFLOW (context):      avg {j['bottom']:+.2f}%", "",
          f"TOP 10 minus ALL: {j['excess']:+.2f}% per period · t {j['t']} · beat ALL in {j['beat_pct']}% of periods",
          f"   older half {j['older']:+.2f}% · recent half {j['recent']:+.2f}%", "",
          f"Latest picks (netuids): {', '.join(map(str, ps[-1]['picks']))}", "",
          f"Verdict: {'the inflow screen WORKS ✅' if j['works'] else 'no edge from the inflow screen ❌'}",
          "Rule fixed before the run: TOP 10 beats ALL with t ≥ 2 and in BOTH halves of the periods."]
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="subnet_inflow_test", description=__doc__.split("\n\n")[0])
    ap.add_argument("--days", type=int, default=400)
    ap.add_argument("--telegram", action="store_true")
    ap.add_argument("--dry-run", type=int, default=0, help="random-walk runs only, no data")
    args = ap.parse_args(argv)
    if args.dry_run:
        print(dry_run(args.dry_run))
        return 0
    key = os.getenv("TAOSTATS_API_KEY", "")
    app_url, secret = os.getenv("APP_URL", ""), os.getenv("CRON_SECRET", "")
    if not key and not (app_url and secret):
        print("error: TAOSTATS_API_KEY, or APP_URL and CRON_SECRET (the app's relay), are needed", file=sys.stderr)
        return 2
    log = lambda m: print(m, file=sys.stderr)          # noqa: E731
    try:
        hist = fetch(make_get(key=key, app_url=app_url, secret=secret), args.days, log=log)
    except Exception as exc:                             # noqa: BLE001
        print(f"error reading Taostats: {type(exc).__name__}: {str(exc)[:80]}", file=sys.stderr)
        return 2
    ps = periods(hist)
    j = judge(ps)
    text = render_telegram(j, ps, len(hist))
    if args.telegram:
        import entry_exit_compare as ee
        import weekly_report
        try:
            sent = ee.send_parts(ee.split_message(text), weekly_report.send_private)
        except Exception as exc:                         # noqa: BLE001
            sent = False          # never print it: the URL carries the bot token
            print(f"telegram error: {type(exc).__name__}")
        print(f"subnets: {len(hist)}; periods: {len(ps)}; telegram: {'sent' if sent else 'NOT sent'}")
        return 0 if sent else 1
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
