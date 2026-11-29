"""
Leverage flushes and liquidation cascades: do coins turn after them? A test
PRE-REGISTERED on Nov 29 2026 - written while only ~25 days of the data
existed and before any of it was looked at; it runs itself on Jan 5 2027
(.github/workflows/flow-forward.yml) once 60+ days are logged.

The data: flowlog - each scan coin's funding, open interest and liquidations
at every daily close since Nov 4 2026 (/api/flowlog). Prices: the coins'
daily candles.

The events (on a coin's daily close; thresholds = flow_anomalies', fixed
Nov 17 2026 before any data):
  OI flush        open interest change <= -15% AND the coin's 3-day return
                  <= -5% (longs flushed) -> LONG; the mirror (OI <= -15%
                  while up >= +5%: shorts flushed) -> SHORT
  liq cascade     24h long liquidations >= 3 x the coin's median of its
                  earlier logged days (7+ of them) AND >= $1M -> LONG; short
                  liquidations the same way -> SHORT
At most one event per coin per kind per 3 days.

The outcome: the coin's return in the event's direction over the next 3 and
7 daily closes, MINUS the average return of all logged coins over the same
closes (the market's move taken out - this asks if the COIN turns, not the
market). Market-adjusted, no costs (it is a "does it turn" question first).

AN EVENT KIND IS AN EDGE only if: 30+ events, the average market-adjusted
7-day return > 0 AND the 3-day one > 0, AND the 7-day one has z >= 2.5 with
events averaged PER DAY first (one day's events move together). A stricter
z than usual because ~60 days give ONE period, not two eras. Passing earns a
forward paper record, never a live trade. Fewer than 60 logged days: the
report says so and decides nothing.

    python -m flow_forward_test --telegram
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from typing import Dict, List, Optional, Sequence

DAY_MS = 86_400_000
MIN_DAYS = 60
FLUSH_OI, FLUSH_MOVE = -15.0, 5.0
CASCADE_X, CASCADE_MIN_USD, CASCADE_HISTORY = 3.0, 1_000_000.0, 7
COOLDOWN = 3
HORIZONS = (3, 7)
MIN_N, MIN_Z = 30, 2.5
KINDS = ("OI flush", "liq cascade")


def _ms(date: str) -> int:
    return int(datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)


def events(days: Sequence[Dict], closes: Dict[str, Dict[int, float]]) -> List[Dict]:
    """[{kind, symbol, day_ms, direction}] from the logged days, oldest first.
    `closes` {symbol: {day open ms: close}}; a record dated D is the close of
    day D-1's candle (the 00:00 UTC close)."""
    out, last = [], {}
    liq_hist: Dict[str, Dict[str, List[float]]] = {}
    for d in sorted(days, key=lambda x: x.get("date") or ""):
        day = _ms(d["date"]) - DAY_MS                    # the candle that just closed
        for sym, s in (d.get("coins") or {}).items():
            c = closes.get(sym) or {}
            now, then = c.get(day), c.get(day - 3 * DAY_MS)
            move = (now / then - 1) * 100 if now and then else None
            found = []
            oi = s.get("oi_change_pct")
            if oi is not None and move is not None and oi <= FLUSH_OI:
                if move <= -FLUSH_MOVE:
                    found.append(("OI flush", "LONG"))
                elif move >= FLUSH_MOVE:
                    found.append(("OI flush", "SHORT"))
            h = liq_hist.setdefault(sym, {"longs": [], "shorts": []})
            for side, key, direction in (("longs", "liq_longs_usd", "LONG"), ("shorts", "liq_shorts_usd", "SHORT")):
                v = s.get(key)
                if v is None:
                    continue
                prev = h[side]
                if len(prev) >= CASCADE_HISTORY:
                    med = sorted(prev)[len(prev) // 2]
                    if v >= CASCADE_MIN_USD and med > 0 and v >= CASCADE_X * med:
                        found.append(("liq cascade", direction))
                prev.append(float(v))
            for kind, direction in found:
                k = (sym, kind)
                if k in last and day - last[k] < COOLDOWN * DAY_MS:
                    continue
                last[k] = day
                out.append({"kind": kind, "symbol": sym, "day_ms": day, "direction": direction})
    return out


def outcome(ev: Dict, closes: Dict[str, Dict[int, float]], h: int) -> Optional[float]:
    """Market-adjusted return (%) over h closes in the event's direction."""
    d0, d1 = ev["day_ms"], ev["day_ms"] + h * DAY_MS
    c = closes.get(ev["symbol"]) or {}
    if not c.get(d0) or not c.get(d1):
        return None
    mine = (c[d1] / c[d0] - 1) * 100
    mkt = [(x[d1] / x[d0] - 1) * 100 for x in closes.values() if x.get(d0) and x.get(d1)]
    if not mkt:
        return None
    adj = mine - sum(mkt) / len(mkt)
    return adj if ev["direction"] == "LONG" else -adj


def kind_stats(evs: Sequence[Dict], closes: Dict[str, Dict[int, float]]) -> Dict:
    out = {}
    for h in HORIZONS:
        rows = [(e["day_ms"], r) for e in evs for r in [outcome(e, closes, h)] if r is not None]
        by_day: Dict[int, List[float]] = {}
        for dm, r in rows:
            by_day.setdefault(dm, []).append(r)
        days = [sum(v) / len(v) for v in by_day.values()]
        n = len(rows)
        mean = sum(r for _, r in rows) / n if n else None
        z = None
        if len(days) > 1:
            m = sum(days) / len(days)
            sd = (sum((x - m) ** 2 for x in days) / (len(days) - 1)) ** 0.5
            z = round(m / (sd / len(days) ** 0.5), 2) if sd > 0 else None
        out[h] = {"n": n, "days": len(days), "avg_pct": round(mean, 2) if mean is not None else None,
                  "win_pct": round(100 * sum(1 for _, r in rows if r > 0) / n, 1) if n else None, "z": z}
    s7, s3 = out[7], out[3]
    out["edge"] = bool(s7["n"] >= MIN_N and (s7["avg_pct"] or 0) > 0 and (s3["avg_pct"] or 0) > 0
                       and s7["z"] is not None and s7["z"] >= MIN_Z)
    out["by_direction"] = {d: sum(1 for e in evs if e["direction"] == d) for d in ("LONG", "SHORT")}
    return out


def run(days: Sequence[Dict], closes: Dict[str, Dict[int, float]]) -> Dict:
    logged = len([d for d in days if d.get("coins")])
    res = {"days_logged": logged, "first": min((d["date"] for d in days), default=None),
           "last": max((d["date"] for d in days), default=None), "ready": logged >= MIN_DAYS, "kinds": {}}
    if not res["ready"]:
        return res
    evs = events(days, closes)
    for k in KINDS:
        res["kinds"][k] = kind_stats([e for e in evs if e["kind"] == k], closes)
    res["n_events"] = len(evs)
    return res


def render_telegram(res: Dict) -> str:
    L = ["🌊 Leverage flushes & liquidation cascades: do coins turn? (pre-registered Nov 29 2026)",
         f"flowlog {res['first']} → {res['last']} · {res['days_logged']} days logged · returns vs the market's "
         "same-day move", ""]
    if not res["ready"]:
        L += [f"Not enough data yet: {res['days_logged']} of {MIN_DAYS} days. Nothing decided - run again later "
              "(Actions → 'Flow forward test' → Run workflow)."]
        return "\n".join(L)
    for k in KINDS:
        s = res["kinds"][k]
        L.append(f"━━ {k} ({s['by_direction']['LONG']} long / {s['by_direction']['SHORT']} short events)")
        for h in HORIZONS:
            x = s[h]
            L.append(f"  {h} days: {x['n']} events on {x['days']} days · avg {x['avg_pct']}% vs the market · "
                     f"win {x['win_pct']}% · z (per day) {x['z']}")
        L.append(f"  verdict: {'an EDGE ✅ → start a forward paper record' if s['edge'] else 'no edge ❌'}")
        L.append("")
    L.append(f"Rule fixed Nov 29 2026, before the data: 30+ events, avg 7-day AND 3-day > 0 vs the market, 7-day "
             f"z ≥ {MIN_Z:g} counted per day. One period only, hence the stricter z. A pass earns paper trading, "
             "not live.")
    return "\n".join(L)


def fetch_flowlog(app_url: str, secret: str, days: int = 200) -> List[Dict]:
    import requests
    r = requests.get(f"{app_url.rstrip('/')}/api/flowlog", params={"days": days},
                     headers={"x-cron-secret": secret}, timeout=60)
    r.raise_for_status()
    return [d for d in (r.json().get("days") or []) if isinstance(d, dict)]


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="flow_forward_test", description=__doc__.split("\n\n")[0])
    ap.add_argument("--telegram", action="store_true")
    args = ap.parse_args(argv)
    app_url, secret = os.getenv("APP_URL", ""), os.getenv("CRON_SECRET", "")
    if not app_url or not secret:
        print("error: APP_URL and CRON_SECRET are needed", file=sys.stderr)
        return 2
    try:
        days = fetch_flowlog(app_url, secret)
    except Exception as exc:                             # noqa: BLE001
        print(f"error reading flowlog: {type(exc).__name__}", file=sys.stderr)
        return 2
    closes: Dict[str, Dict[int, float]] = {}
    if len(days) >= MIN_DAYS:
        import app as appmod
        import continuation_short_confirm as cs
        syms = sorted({s for d in days for s in (d.get("coins") or {}) if s in appmod.SYMBOLS})
        daily = cs.fetch_deep({s: appmod.SYMBOLS[s] for s in syms}, len(days) + 30,
                              log=lambda m: print(m, file=sys.stderr))
        closes = {s: {int(c["timestamp"]) // DAY_MS * DAY_MS: float(c["close"]) for c in v} for s, v in daily.items()}
    res = run(days, closes)
    text = render_telegram(res)
    if args.telegram:
        import entry_exit_compare as ee
        import weekly_report
        try:
            sent = ee.send_parts(ee.split_message(text), weekly_report.send_private)
        except Exception as exc:                         # noqa: BLE001
            sent = False          # never print it: the URL carries the bot token
            print(f"telegram error: {type(exc).__name__}")
        print(f"days logged: {res['days_logged']}; telegram: {'sent' if sent else 'NOT sent'}")
        return 0 if sent else 1
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
