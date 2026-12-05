"""
Do iceberg orders on Hyperliquid HOLD their price? A pre-registered test
(rules fixed Dec 5 2026, before any data was recorded; detection and outcome
rules in iceberg.py, recorded by iceberg_record twice a day).

Each settled event (the mid reached +-0.3% from the iceberg's price within 60
minutes) either HELD (moved away in the iceberg's favour first: a bid iceberg
-> up) or BROKE. Its CHANCE is the same session's baseline for that coin: from
every minute, how often the mid went that way 0.3% first.

ICEBERGS HOLD (an edge to trade WITH them) only if: 50+ settled events, the
hold rate >= the average chance + 10 points with z >= 2 (hits vs the sum of
each event's chance), AND the hold rate is above chance in BOTH halves of the
recording days.
Checked the same way the other way round: ICEBERGS BREAK (fade them) only if
the hold rate <= chance - 10 points with z <= -2 and below chance in both
halves. Neither = no edge. By coin, by side and the 0.15% move are context.

Before any data: a dry run on random-walk prices with randomly placed
"icebergs" (no edge by construction) - the rule must not pass there.

    python -m iceberg_test --telegram
"""
from __future__ import annotations

import os
import random
import sys
from typing import Dict, List, Optional

MIN_N, GAP, MIN_Z = 50, 0.10, 2.0


def settled(days: List[Dict], ctx: bool = False) -> List[Dict]:
    """[{date, coin, side, hit, p}] - every settled event with its chance."""
    key, bkey = ("hold_ctx", "base_ctx") if ctx else ("hold", "base")
    out = []
    for d in days:
        for s in d.get("sessions") or []:
            b = s.get(bkey) or {}
            up, dn = b.get("up", 0), b.get("down", 0)
            if up + dn == 0:
                continue
            for e in s.get("events") or []:
                if e.get(key) not in ("hold", "break"):
                    continue
                p = up / (up + dn) if e.get("side") == "bid" else dn / (up + dn)
                out.append({"date": d["date"], "coin": s.get("coin"), "side": e.get("side"),
                            "hit": e[key] == "hold", "p": p})
    return out


def score(rows: List[Dict]) -> Dict:
    n = len(rows)
    if not n:
        return {"n": 0, "rate": None, "chance": None, "z": None}
    hits = sum(r["hit"] for r in rows)
    exp = sum(r["p"] for r in rows)
    var = sum(r["p"] * (1 - r["p"]) for r in rows)
    return {"n": n, "rate": round(100 * hits / n, 1), "chance": round(100 * exp / n, 1),
            "z": round((hits - exp) / var ** 0.5, 2) if var > 0 else None}


def judge(days: List[Dict]) -> Dict:
    rows = settled(days)
    all_ = score(rows)
    dates = sorted({r["date"] for r in rows})
    split = dates[len(dates) // 2] if dates else None
    older = score([r for r in rows if split and r["date"] < split])
    recent = score([r for r in rows if split and r["date"] >= split])
    ok_n = all_["n"] >= MIN_N
    holds = bool(ok_n and all_["rate"] >= all_["chance"] + 100 * GAP and (all_["z"] or 0) >= MIN_Z
                 and all(h["n"] and h["rate"] > h["chance"] for h in (older, recent)))
    breaks = bool(ok_n and all_["rate"] <= all_["chance"] - 100 * GAP and (all_["z"] or 0) <= -MIN_Z
                  and all(h["n"] and h["rate"] < h["chance"] for h in (older, recent)))
    return {"all": all_, "older": older, "recent": recent, "split": split, "ready": ok_n,
            "holds": holds, "breaks": breaks,
            "by_coin": {c: score([r for r in rows if r["coin"] == c]) for c in sorted({r["coin"] for r in rows})},
            "by_side": {s: score([r for r in rows if r["side"] == s]) for s in ("bid", "ask")},
            "ctx": score(settled(days, ctx=True)),
            "sessions": sum(len(d.get("sessions") or []) for d in days), "days": len(days),
            "events": sum(len(s.get("events") or []) for d in days for s in d.get("sessions") or [])}


def simulate(seed: int, days: int = 30) -> List[Dict]:
    """Random-walk mids with randomly placed 'icebergs' - no edge by construction."""
    import iceberg
    rnd = random.Random(seed)
    out = []
    for k in range(days):
        sessions = []
        for coin in ("BTC", "ETH", "SOL"):
            t, m, mids = 0, 100.0, []
            for _ in range(4 * 3600):
                m *= 1 + rnd.gauss(0, 0.00012)
                mids.append((t, m))
                t += 1000
            evs = []
            for _ in range(rnd.randint(0, 3)):
                i = rnd.randrange(0, 3 * 3600)
                side = rnd.choice(("bid", "ask"))
                px = mids[i][1] * (0.9995 if side == "bid" else 1.0005)
                evs.append({"t": mids[i][0], "side": side, "px": px, "mid": mids[i][1],
                            "hold": iceberg.race(mids, mids[i][0], mids[i][1], iceberg.MOVE, side == "bid"),
                            "hold_ctx": None})
            sessions.append({"coin": coin, "events": evs, "base": iceberg.baseline(mids, t, iceberg.MOVE),
                             "base_ctx": {"up": 0, "down": 0}})
        out.append({"date": f"2027-01-{k + 1:02d}", "sessions": sessions})
    return out


def dry_run(n: int = 20) -> Dict:
    res = [judge(simulate(s)) for s in range(n)]
    return {"runs": n, "holds": sum(r["holds"] for r in res), "breaks": sum(r["breaks"] for r in res),
            "ready": sum(r["ready"] for r in res)}


def _s(x: Dict) -> str:
    if not x["n"]:
        return "none"
    return f"{x['n']} · held {x['rate']}% vs {x['chance']}% chance · z {x['z']}"


def render_telegram(j: Dict) -> str:
    L = ["🧊 Iceberg orders on Hyperliquid: do they hold their price? (pre-registered)",
         f"{j['days']} recorded days · {j['sessions']} coin-sessions · {j['events']} icebergs detected · "
         "settled = mid moved ±0.3% within 60 min", ""]
    a = j["all"]
    if not j["ready"]:
        L += [f"not enough yet: {a['n']} of {MIN_N} settled events - nothing decided"]
        if a["n"]:
            L.append(f"so far: {_s(a)}")
        return "\n".join(L)
    L += [f"All: {_s(a)}",
          f"   older half {_s(j['older'])}", f"   recent half {_s(j['recent'])} (split {j['split']})", "",
          "By coin: " + " · ".join(f"{c} {_s(x)}" for c, x in j["by_coin"].items()),
          "By side: " + " · ".join(f"{s} {_s(x)}" for s, x in j["by_side"].items()),
          f"Context, ±0.15%: {_s(j['ctx'])}", "",
          "Verdict: " + ("icebergs HOLD ✅ - trade with them" if j["holds"] else
                         "icebergs BREAK ✅ - fade them" if j["breaks"] else "no edge ❌"),
          "Rules fixed before the data: 50+ settled, held ≥ chance + 10 pts with z ≥ 2 (or ≤ chance - 10, z ≤ -2) "
          "AND the same side of chance in both halves."]
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="iceberg_test", description=__doc__.split("\n\n")[0])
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
        r = requests.get(f"{app_url.rstrip('/')}/api/iceberg/log", params={"days": 400},
                         headers={"x-cron-secret": secret}, timeout=60)
        r.raise_for_status()
        days = r.json().get("days") or []
    except Exception as exc:                             # noqa: BLE001
        print(f"error reading the iceberg log: {type(exc).__name__}", file=sys.stderr)
        return 2
    j = judge(days)
    text = render_telegram(j)
    if args.telegram:
        import entry_exit_compare as ee
        import weekly_report
        try:
            sent = ee.send_parts(ee.split_message(text), weekly_report.send_private)
        except Exception as exc:                         # noqa: BLE001
            sent = False          # never print it: the URL carries the bot token
            print(f"telegram error: {type(exc).__name__}")
        print(f"days: {j['days']}; events: {j['events']}; telegram: {'sent' if sent else 'NOT sent'}")
        return 0 if sent else 1
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
