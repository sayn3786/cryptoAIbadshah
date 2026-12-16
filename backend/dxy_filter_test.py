"""
Does the US dollar's trend tell the 1D bot which trades to avoid? A
pre-registered test (written Dec 16 2026, before any data was fetched).

Why: the dashboard shows a "US Dollar Index" backdrop and the engine reads a
rising dollar as bearish for crypto, but the dollar was only ever tested
paired with the Nasdaq, as a market-wide ENTRY lean (risk_lean_test). This
asks the filter question on the bot's own trades.

THE DOLLAR  FRED broad dollar index DTWEXBGS (a close stand-in for DXY),
            the same series the dashboard uses. Its 20-observation change from
            values dated at least 7 days before the trade (it is published
            weekly - no look-ahead):
              RISING   change >= +1%      FALLING  change <= -1%     else FLAT
CONTEXT     the US 10-year yield (FRED DGS10), 20-observation change from
            values at least 1 day old: RISING >= +0.25 points, FALLING <=
            -0.25 points. Decides nothing.

THE TRADES  on every scan coin, the live 1D generate_signal (via
            tao_case_1d_test.signal_at, real Fear & Greed history): LONG 62+
            and SHORT 62+, one per coin per direction per 20 days; 1:1 at
            1.5 x 1D ATR(14), max 20 days, stop first, 0.13% costs.

Decided before running, in BOTH eras (2018-2021, 2022-now):
  SKIP LONGS WHEN THE DOLLAR RISES   longs on RISING-dollar days: 30+ trades,
      their avg R at least 0.10R BELOW the other longs' avg R
  SKIP SHORTS WHEN THE DOLLAR FALLS  shorts on FALLING-dollar days: 30+
      trades, their avg R at least 0.10R BELOW the other shorts' avg R
A filter that holds in both eras would go to a shadow check before any live
use. Coins move together and the dollar trend lasts weeks, so the real
number of independent observations is far smaller than the trade count.

    python -m dxy_filter_test --days 3400
"""
from __future__ import annotations

import bisect
import sys
from typing import Callable, Dict, List, Optional, Sequence

import regime_switch_test as rgs
import reversal_1d_test as rv
import tao_case_1d_test as tc

DAY_MS = rv.DAY_MS
FLOOR = 62.0
DOLLAR_OBS, DOLLAR_LAG_DAYS, DOLLAR_PCT = 20, 7, 1.0
YIELD_OBS, YIELD_LAG_DAYS, YIELD_PTS = 20, 1, 0.25
MIN_N = 30
EDGE_R = 0.10
TESTS = (("LONG", "dollar", "RISING"), ("SHORT", "dollar", "FALLING"))


def _trend(series: Dict[int, float], keys: List[int], day: int, lag_days: int, obs: int,
           pct: Optional[float] = None, pts: Optional[float] = None) -> Optional[str]:
    j = bisect.bisect_right(keys, day - lag_days * DAY_MS) - 1
    if j < obs:
        return None
    a, b = series[keys[j - obs]], series[keys[j]]
    if pct is not None:
        if not a:
            return None
        chg = (b / a - 1) * 100
        lim = pct
    else:
        chg, lim = b - a, pts
    return "RISING" if chg >= lim else "FALLING" if chg <= -lim else "FLAT"


def tagger(dollar: Dict[int, float], yld: Dict[int, float]) -> Callable[[int], Dict]:
    dk, yk = sorted(dollar), sorted(yld)

    def tag(ts: int) -> Dict:
        day = ts // DAY_MS * DAY_MS
        return {"dollar": _trend(dollar, dk, day, DOLLAR_LAG_DAYS, DOLLAR_OBS, pct=DOLLAR_PCT),
                "yield": _trend(yld, yk, day, YIELD_LAG_DAYS, YIELD_OBS, pts=YIELD_PTS)}
    return tag


def scan(daily: Sequence[Dict], sym: str, fg: Dict[int, int], tag: Callable[[int], Dict], *,
         signal_fn: Callable = tc.signal_at) -> List[Dict]:
    out, last = [], {}
    for i in range(rv.LOOKBACK - 1, len(daily)):
        window = list(daily[i - rv.LOOKBACK + 1:i + 1])
        ts = int(window[-1]["timestamp"])
        sig = signal_fn(window, sym, fg.get(ts // DAY_MS * DAY_MS)) or {}
        d, s = sig.get("direction"), float(sig.get("strength") or 0)
        if d not in ("LONG", "SHORT") or s < FLOOR:
            continue
        if d in last and i - last[d] < rv.HOLD_DAYS:
            continue
        atr = rv._atr(window)
        if not atr:
            continue
        last[d] = i
        t = rv.walk(d, float(window[-1]["close"]), atr, daily[i + 1:])
        if t["r"] is None:
            continue
        out.append({"symbol": sym, "ts": ts, "direction": d, "r": t["r"],
                    "win": t["result"] == "target", **tag(ts)})
    return out


def _st(rows: Sequence[Dict]) -> Dict:
    rs = [x["r"] for x in rows]
    return {"n": len(rs), "avg_r": round(sum(rs) / len(rs), 3) if rs else None,
            "win_pct": round(100 * sum(x["win"] for x in rows) / len(rows), 1) if rows else None,
            "total_r": round(sum(rs), 1)}


def era(evs: Sequence[Dict]) -> Dict:
    out = {}
    for d, key, bad in TESTS:
        side = [e for e in evs if e["direction"] == d and e.get(key)]
        a = _st([e for e in side if e[key] == bad])
        b = _st([e for e in side if e[key] != bad])
        ok = a["n"] >= MIN_N and b["n"] >= MIN_N and a["avg_r"] is not None and b["avg_r"] is not None \
            and (b["avg_r"] - a["avg_r"]) >= EDGE_R
        out[f"{d} {key} {bad}"] = {"against": a, "rest": b, "pass": ok}
    ctx = {}
    for d in ("LONG", "SHORT"):
        for key in ("dollar", "yield"):
            for v in ("RISING", "FLAT", "FALLING"):
                ctx[(d, key, v)] = _st([e for e in evs if e["direction"] == d and e.get(key) == v])
    return {"tests": out, "ctx": ctx}


def summarize(evs: Sequence[Dict]) -> Dict:
    a = era([e for e in evs if e["ts"] < rgs.ERA_SPLIT])
    b = era([e for e in evs if e["ts"] >= rgs.ERA_SPLIT])
    holds = {k: a["tests"][k]["pass"] and b["tests"][k]["pass"] for k in a["tests"]}
    return {"A": a, "B": b, "holds": holds}


NAMES = {"LONG dollar RISING": "skip LONGS when the dollar is rising",
         "SHORT dollar FALLING": "skip SHORTS when the dollar is falling"}


def _s(st: Dict) -> str:
    if not st["n"]:
        return "none"
    return f"{st['n']} · win {st['win_pct']}% · {st['avg_r']:+.3f}R"


def render_telegram(res: Dict) -> str:
    s = res["summary"]
    L = ["💵 US dollar trend as a filter on 1D trades (pre-registered)",
         f"{len(res['coins'])} coins · 1D LONG / SHORT 62+ · 1:1 at 1.5 × 1D ATR · max 20 days · "
         "0.13% costs · dollar = FRED broad index (DTWEXBGS), 20-obs change ±1%, values ≥ 7 days "
         f"old · dollar data: {res['dollar_days']} days · 10Y data: {res['yield_days']} days", ""]
    for k, nm in (("A", "2018 → 2021"), ("B", "2022 → now")):
        e = s[k]
        L.append(f"━━ {nm}")
        for t, v in e["tests"].items():
            L.append(f"  {NAMES[t]}: {'✅' if v['pass'] else '❌'}")
            L.append(f"    against the dollar: {_s(v['against'])}")
            L.append(f"    the rest:           {_s(v['rest'])}")
        for d in ("LONG", "SHORT"):
            for key, lab in (("dollar", "dollar"), ("yield", "10Y yield (context)")):
                cells = " | ".join(f"{v.lower()} {_s(e['ctx'][(d, key, v)])}"
                                   for v in ("RISING", "FLAT", "FALLING"))
                L.append(f"  {d}s by {lab}: {cells}")
        L.append("")
    for t, ok in s["holds"].items():
        L.append(f"Verdict — {NAMES[t]}: {'HOLDS in both eras ✅ (shadow check next)' if ok else 'does not hold ❌'}")
    L.append(f"Rule fixed before the run: {MIN_N}+ trades each side, the against-the-dollar trades ≥ "
             f"{EDGE_R:g}R per trade worse than the rest, in BOTH eras. The dollar trend lasts weeks "
             "and coins move together - far fewer real observations than trades.")
    return "\n".join(L)


def run(daily_by_coin: Dict[str, List[Dict]], fg: Dict[int, int], dollar: Dict[int, float],
        yld: Dict[int, float], *, log=print, **kw) -> Dict:
    tag = tagger(dollar, yld)
    evs = []
    for sym, daily in daily_by_coin.items():
        evs += scan(daily, sym, fg, tag, **kw)
        log(f"  {sym}: scanned")                         # no results in the public log
    return {"events": len(evs), "summary": summarize(evs), "coins": sorted(daily_by_coin),
            "dollar_days": len(dollar), "yield_days": len(yld)}


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="dxy_filter_test", description=__doc__.split("\n\n")[0])
    ap.add_argument("--days", type=int, default=3400)
    ap.add_argument("--telegram", action="store_true")
    args = ap.parse_args(argv)
    import app as appmod
    import continuation_short_confirm as cs
    import entry_exit_compare as ee
    import risk_lean_test as rl
    log = lambda m: print(m, file=sys.stderr)          # noqa: E731
    try:
        fg = tc.fetch_fear_greed()
    except Exception:                                    # noqa: BLE001
        fg = {}
    series = {}
    for sid in ("DTWEXBGS", "DGS10"):
        try:
            series[sid] = rl.fetch_fred(sid)
        except Exception as exc:                         # noqa: BLE001
            log(f"  {sid} unavailable: {type(exc).__name__}")
            series[sid] = {}
    if not series["DTWEXBGS"]:
        print("dollar series unavailable; nothing sent")
        return 1
    daily = cs.fetch_deep({s: appmod.SYMBOLS[s] for s in appmod.SCAN_SYMBOLS}, args.days, log=log)
    res = run(daily, fg, series["DTWEXBGS"], series["DGS10"], log=log)
    text = render_telegram(res)
    if args.telegram:
        import weekly_report
        try:
            sent = ee.send_parts(ee.split_message(text), weekly_report.send_private)
        except Exception as exc:                         # noqa: BLE001
            sent = False          # never print it: the URL carries the bot token
            print(f"telegram error: {type(exc).__name__}")
        print(f"events: {res['events']}; coins replayed: {len(res['coins'])}; "
              f"telegram: {'sent' if sent else 'NOT sent'}")
        return 0 if sent else 1
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
