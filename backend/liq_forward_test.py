"""
Hyperliquid liquidation data: two PRE-REGISTERED tests, run by
.github/workflows/liq-forward.yml (Jan 20 2027, then the 1st of each month).

1. CLUSTER MAGNET - rules fixed Nov 21 2026 in hl_liq_levels, before any
   data: for each coin-day snapshot (logged at the daily close) where BOTH
   sides have a cluster within 10% of price, does price reach the side with
   the LARGER cluster first, within 3 days? (The biggest bin each side within
   10%; a touch = an hourly high / low reaching its price; both in the same
   hour, or neither in 3 days = left out.) MAGNET if the larger side is hit
   first >= 55% of the time with z >= 2 (vs 50%) in BOTH halves of the
   snapshots (split at the middle date). Needs 60+ logged days.

2. WHALE HUNTING - rules fixed Nov 30 2026, before any event was logged:
   every whale alert (a $10M+ Hyperliquid position newly within 3% of its
   liquidation) is an event, with the price when it was seen. Does price
   REACH that liquidation price within 72 hours (hourly highs / lows) more
   often than chance? Chance = how often the same coin moved that far that
   way within 72 hours from any hour of the 60 days before the event. HUNTED
   only with 30+ events, a hit rate >= the average chance + 10 points AND z >=
   2 (hits vs the sum of each event's chance). One period only, so the
   stricter margin. The 24h rate is shown as context.

Either passing earns a forward paper record and a look at trading it -
never a live change straight from this. Nothing here prints results to the
public log.

    python -m liq_forward_test --telegram
"""
from __future__ import annotations

import bisect
import os
import sys
from datetime import datetime, timezone
from typing import Dict, List, Optional, Sequence

HOUR_MS, DAY_MS = 3_600_000, 86_400_000
MAG_RANGE, MAG_DAYS, MAG_MIN_DAYS = 10.0, 3, 60
MAG_RATE, MAG_Z = 0.55, 2.0
HUNT_H, HUNT_CONTEXT_H = 72, 24
HUNT_BASE_DAYS = 60
HUNT_MIN_N, HUNT_GAP, HUNT_Z = 30, 0.10, 2.0


def _day_ms(date: str) -> int:
    return int(datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)


def _first_touch(bars: Sequence[Dict], start: int, hi_px: float, lo_px: float, hours: int) -> Optional[str]:
    """'up' / 'down' / None (neither, or both in the same hour) from bars[start:]."""
    for b in bars[start:start + hours]:
        up, dn = float(b["high"]) >= hi_px, float(b["low"]) <= lo_px
        if up and dn:
            return None
        if up:
            return "up"
        if dn:
            return "down"
    return None


def _z_binom(hits: int, n: int, p: float) -> Optional[float]:
    if n <= 0:
        return None
    var = n * p * (1 - p)
    return round((hits - n * p) / var ** 0.5, 2) if var > 0 else None


def magnet_events(snaps: Sequence[Dict], h1: Dict[str, List[Dict]]) -> List[Dict]:
    out = []
    for s in snaps:
        t0 = _day_ms(s["date"])                      # logged at that day's 00:00 UTC close
        for sym, c in (s.get("coins") or {}).items():
            ups = [b for b in c.get("above") or [] if abs(b.get("pct") or 99) <= MAG_RANGE]
            dns = [b for b in c.get("below") or [] if abs(b.get("pct") or 99) <= MAG_RANGE]
            if not ups or not dns:
                continue
            u, d = max(ups, key=lambda b: b["usd"]), max(dns, key=lambda b: b["usd"])
            if u["usd"] == d["usd"]:
                continue
            bars = h1.get(sym) or []
            starts = [int(b["timestamp"]) for b in bars]
            i = bisect.bisect_left(starts, t0)
            if i >= len(bars) or len(bars) - i < MAG_DAYS * 24:
                continue
            hit = _first_touch(bars, i, float(u["px"]), float(d["px"]), MAG_DAYS * 24)
            if hit is None:
                continue
            bigger = "up" if u["usd"] > d["usd"] else "down"
            out.append({"date": s["date"], "sym": sym, "bigger": bigger, "hit": hit, "win": hit == bigger})
    return out


def magnet(snaps: Sequence[Dict], h1: Dict[str, List[Dict]]) -> Dict:
    days = sorted({s["date"] for s in snaps})
    res = {"days": len(days), "ready": len(days) >= MAG_MIN_DAYS, "halves": {}, "magnet": False}
    if not res["ready"]:
        return res
    evs = magnet_events(snaps, h1)
    split = days[len(days) // 2]
    for k, part in (("older", [e for e in evs if e["date"] < split]), ("recent", [e for e in evs if e["date"] >= split])):
        n, w = len(part), sum(e["win"] for e in part)
        res["halves"][k] = {"n": n, "rate": round(100 * w / n, 1) if n else None, "z": _z_binom(w, n, 0.5)}
    res["magnet"] = all((h["rate"] or 0) >= 100 * MAG_RATE and (h["z"] or 0) >= MAG_Z for h in res["halves"].values())
    res["split"] = split
    return res


def _reach_rate(bars: Sequence[Dict], end_i: int, move: float, up: bool, hours: int) -> Optional[float]:
    """How often, from each hour of the HUNT_BASE_DAYS before end_i, price moved
    `move` (a fraction) that way within `hours`."""
    lo = max(0, end_i - HUNT_BASE_DAYS * 24)
    tries = hits = 0
    for k in range(lo, end_i - hours):
        p0 = float(bars[k]["close"])
        win = bars[k + 1:k + 1 + hours]
        tries += 1
        if up and max(float(b["high"]) for b in win) >= p0 * (1 + move):
            hits += 1
        elif not up and min(float(b["low"]) for b in win) <= p0 * (1 - move):
            hits += 1
    return hits / tries if tries >= 24 * 10 else None


def hunt(events: Sequence[Dict], h1: Dict[str, List[Dict]]) -> Dict:
    rows = []
    for e in events:
        bars = h1.get(e["sym"]) or []
        starts = [int(b["timestamp"]) for b in bars]
        i = bisect.bisect_right(starts, int(e["ts"]) * 1000)          # the first full hour after
        if i >= len(bars) or len(bars) - i < HUNT_H:
            continue                                                   # not settled yet
        up = e["side"] == "short"                                      # a short is liquidated ABOVE
        liq = float(e["liq"])
        win = bars[i:i + HUNT_H]
        reached = (max(float(b["high"]) for b in win) >= liq) if up else (min(float(b["low"]) for b in win) <= liq)
        w24 = bars[i:i + HUNT_CONTEXT_H]
        r24 = (max(float(b["high"]) for b in w24) >= liq) if up else (min(float(b["low"]) for b in w24) <= liq)
        base = _reach_rate(bars, i, abs(liq / float(e["price"]) - 1), up, HUNT_H)
        if base is None:
            continue
        rows.append({"reached": reached, "reached_24h": r24, "base": base})
    n = len(rows)
    out = {"events": len(events), "settled": n, "hunted": False}
    if not n:
        return out
    hits = sum(r["reached"] for r in rows)
    exp = sum(r["base"] for r in rows)
    var = sum(r["base"] * (1 - r["base"]) for r in rows)
    out.update(rate=round(100 * hits / n, 1), chance=round(100 * exp / n, 1),
               rate_24h=round(100 * sum(r["reached_24h"] for r in rows) / n, 1),
               z=round((hits - exp) / var ** 0.5, 2) if var > 0 else None)
    out["hunted"] = bool(n >= HUNT_MIN_N and out["rate"] >= out["chance"] + 100 * HUNT_GAP
                         and out["z"] is not None and out["z"] >= HUNT_Z)
    return out


def render_telegram(m: Dict, h: Dict) -> str:
    L = ["🧲 Hyperliquid liquidation tests (pre-registered)", ""]
    L.append(f"1) Cluster magnet (rules Nov 21): {m['days']} daily snapshots")
    if not m["ready"]:
        L.append(f"   not enough data yet ({m['days']} of {MAG_MIN_DAYS} days) - nothing decided")
    else:
        for k, v in m["halves"].items():
            L.append(f"   {k} half: {v['n']} coin-days · the bigger side hit first {v['rate']}% · z {v['z']}")
        L.append(f"   verdict: {'MAGNET ✅ - price went to the bigger cluster' if m['magnet'] else 'no magnet ❌'}")
    L += ["", f"2) Whale hunting (rules Nov 30): {h['events']} whale events, {h['settled']} settled (72h passed)"]
    if h["settled"] < HUNT_MIN_N:
        L.append(f"   not enough events yet ({h['settled']} of {HUNT_MIN_N}) - nothing decided")
        if h["settled"]:
            L.append(f"   so far: liquidation reached within 72h {h['rate']}% vs {h['chance']}% chance "
                     f"(24h {h['rate_24h']}%)")
    else:
        L.append(f"   liquidation reached within 72h: {h['rate']}% vs {h['chance']}% by chance · z {h['z']} "
                 f"(within 24h: {h['rate_24h']}%)")
        L.append(f"   verdict: {'HUNTED ✅ - whales near liquidation got hit more than chance' if h['hunted'] else 'no hunting edge ❌'}")
    L += ["", "Rules fixed before the data: magnet ≥ 55% with z ≥ 2 in both halves; hunting 30+ events, ≥ chance + "
              "10 pts and z ≥ 2. A pass earns a paper record, not a live change."]
    return "\n".join(L)


def fetch_log(app_url: str, secret: str) -> Dict:
    import requests
    r = requests.get(f"{app_url.rstrip('/')}/api/hl-liq/log", params={"days": 200},
                     headers={"x-cron-secret": secret}, timeout=60)
    r.raise_for_status()
    return r.json()


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="liq_forward_test", description=__doc__.split("\n\n")[0])
    ap.add_argument("--telegram", action="store_true")
    args = ap.parse_args(argv)
    app_url, secret = os.getenv("APP_URL", ""), os.getenv("CRON_SECRET", "")
    if not app_url or not secret:
        print("error: APP_URL and CRON_SECRET are needed", file=sys.stderr)
        return 2
    try:
        data = fetch_log(app_url, secret)
    except Exception as exc:                             # noqa: BLE001
        print(f"error reading the liquidation log: {type(exc).__name__}", file=sys.stderr)
        return 2
    snaps, events = data.get("snapshots") or [], data.get("whale_events") or []
    syms = sorted({s for x in snaps for s in (x.get("coins") or {})} | {e["sym"] for e in events})
    h1: Dict[str, List[Dict]] = {}
    if syms and (len(snaps) >= MAG_MIN_DAYS or events):
        import app as appmod
        import cadence_compare as cc
        got = cc.fetch_history({s: appmod.SYMBOLS[s] for s in syms if s in appmod.SYMBOLS}, 200,
                               log=lambda m: print(m, file=sys.stderr))
        h1 = {s: v["1H"] for s, v in got.items() if v.get("1H")}
    m, h = magnet(snaps, h1), hunt(events, h1)
    text = render_telegram(m, h)
    if args.telegram:
        import entry_exit_compare as ee
        import weekly_report
        try:
            sent = ee.send_parts(ee.split_message(text), weekly_report.send_private)
        except Exception as exc:                         # noqa: BLE001
            sent = False          # never print it: the URL carries the bot token
            print(f"telegram error: {type(exc).__name__}")
        print(f"snapshots: {m['days']}; whale events: {h['events']}; telegram: {'sent' if sent else 'NOT sent'}")
        return 0 if sent else 1
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
