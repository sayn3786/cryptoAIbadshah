"""
One trade from two agreeing patterns: the 4H pattern's entry and stop, and
the 1D pattern's target for a runner? A pre-registered test (written Dec 7
2026, before any run).

Why: pattern_mtf_test found 4H breakouts WITH a confirmed 1D reversal beat
those against it (+0.06R vs -0.11R) but traded each only to its own 4H
target. The chart-reading rule is different: the lower timeframe gives the
entry and a tight stop, the higher one the direction and the final target -
so a runner to the 1D target could be worth many R.

The trades: pattern_mtf_test's AGREES group - every confirmed 4H breakout
(live detectors, closed candles only) while a 1D reversal pattern (double /
triple top or bottom, head & shoulders, inverse) confirmed in the last 20
days - on a 1D candle closed by then - points the same way. Entry at the 4H
breakout close, the 4H pattern's stop, walked on 4H candles for at most 120
candles (20 days), stop first inside a candle, 0.13% costs, R = result / the
4H risk.
  A   all at the 4H pattern's target (pattern_mtf_test's trade, longer hold)
  N   half at the 4H target, half at the 1D pattern's target; after the first
      target the stop moves to entry. When the 1D target is not beyond the 4H
      target, N = A.
(The 1D neckline cannot be TP1 here: a CONFIRMED 1D reversal has already
broken it.) Halves: OLDER / RECENT, split at the middle event.

N REPLACES A only if, in BOTH halves: N's average R per trade is >= A's + 0.10
AND > 0, AND its return / max drawdown (R curve by close time) is >= A's.
Context: how often the 1D target was reached. Coins move together, so treat a
borderline pass with care.

Before the real run: a dry run on random-walk prices (no edge by
construction) - N must not pass there more than by chance.

    python -m pattern_nested_test --days 1000 --h4-days 720
    python -m pattern_nested_test --dry-run 5
"""
from __future__ import annotations

import bisect
import sys
from typing import Callable, Dict, List, Optional, Sequence

import pattern_mtf_test as mt
import pattern_outcome_study as po

DAY_MS, H4_MS = mt.DAY_MS, mt.H4_MS
MAX_HOLD = 120
COST = po.COST
GAP_R = 0.10
VARIANTS = ("A", "N")


def walk(bull: bool, entry: float, stop: float, tps: Sequence[float], bars: Sequence[Dict]) -> Dict:
    sgn = 1 if bull else -1
    risk = abs(entry - stop)
    share = 1.0 / len(tps)
    left, banked, cur, pending, hits = 1.0, 0.0, stop, list(tps), 0
    life = list(bars[:MAX_HOLD])
    if not life:
        return {"result": "pending"}
    for k, c in enumerate(life):
        hi, lo = float(c["high"]), float(c["low"])
        if (lo <= cur) if bull else (hi >= cur):
            banked += left * sgn * (cur - entry)
            return _done(banked, entry, risk, k, "stop", hits)
        now = [p for p in pending if ((hi >= p) if bull else (lo <= p))]
        for p in now:
            banked += share * sgn * (p - entry)
            left -= share
            pending.remove(p)
            hits += 1
        if not pending:
            return _done(banked, entry, risk, k, "target", hits)
        if now:
            cur = entry
    if len(life) < MAX_HOLD:
        return {"result": "pending"}
    banked += left * sgn * (float(life[-1]["close"]) - entry)
    return _done(banked, entry, risk, len(life) - 1, "expired", hits)


def _done(banked, entry, risk, k, how, hits):
    return {"result": how, "r": banked / risk - COST * entry / risk, "bars": k + 1, "hits": hits}


def daily_reversals(evs_1d: Sequence[Dict]) -> List[Dict]:
    out = [{"known_ms": int(e["ts"]) + DAY_MS, "direction": e["direction"], "target": float(e["target"])}
           for e in evs_1d if e.get("type") in mt.REVERSALS]
    return sorted(out, key=lambda x: x["known_ms"])


def agreeing(ev: Dict, rev: Sequence[Dict], known: Sequence[int]) -> Optional[Dict]:
    t = int(ev["ts"]) + H4_MS
    j = bisect.bisect_right(known, t)
    if j == 0:
        return None
    last = rev[j - 1]
    if t - last["known_ms"] > mt.WINDOW_D * DAY_MS or last["direction"] != ev["direction"]:
        return None
    return last


def scan_coin(sym: str, h4: Sequence[Dict], d1: Sequence[Dict], *, detect_fn: Callable = po.detect) -> List[Dict]:
    rev = daily_reversals(po.scan(d1, "1D", mt.LOOKBACK["1D"], sym=sym, detect_fn=detect_fn))
    known = [r["known_ms"] for r in rev]
    starts = [int(c["timestamp"]) for c in h4]
    out = []
    for e in po.scan(h4, "4H", mt.LOOKBACK["4H"], sym=sym, detect_fn=detect_fn):
        d = agreeing(e, rev, known)
        if not d:
            continue
        bull = e["direction"] == "bullish"
        sgn = 1 if bull else -1
        i = bisect.bisect_left(starts, int(e["ts"]))
        bars = h4[i + 1:]
        a = walk(bull, e["entry"], e["stop"], [e["target"]], bars)
        if a["result"] == "pending":
            continue
        far = sgn * (d["target"] - e["target"]) > 0
        n = walk(bull, e["entry"], e["stop"], [e["target"], d["target"]], bars) if far else a
        out.append({"symbol": sym, "ts": int(e["ts"]), "A": a, "N": n, "far": far,
                    "d1_r": abs(d["target"] - e["entry"]) / abs(e["entry"] - e["stop"])})
    return out


def stats(evs: Sequence[Dict], v: str) -> Dict:
    done = sorted((e["ts"] + e[v]["bars"] * H4_MS, e[v]["r"]) for e in evs if "r" in e[v])
    rs = [r for _, r in done]
    eq = peak = dd = 0.0
    for _, r in done:
        eq += r
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    n, tot = len(rs), sum(rs)
    return {"n": n, "avg_r": round(tot / n, 3) if n else None, "total_r": round(tot, 1),
            "win_pct": round(100 * sum(r > 0 for r in rs) / n, 1) if n else None,
            "max_dd": round(dd, 1), "ratio": round(tot / dd, 2) if dd > 0 else None,
            "d1_hit_pct": (round(100 * sum(1 for e in evs if e["far"] and e["N"].get("hits", 0) >= 2)
                                 / max(1, sum(1 for e in evs if e["far"])), 1) if v == "N" else None)}


def half_eval(evs: Sequence[Dict]) -> Dict:
    a, n = stats(evs, "A"), stats(evs, "N")
    ok = bool(n["avg_r"] is not None and a["avg_r"] is not None and n["avg_r"] >= a["avg_r"] + GAP_R
              and n["avg_r"] > 0 and n["ratio"] is not None and (a["ratio"] is None or n["ratio"] >= a["ratio"]))
    return {"stats": {"A": a, "N": n}, "ok": ok}


def judge(evs: List[Dict]) -> Dict:
    if not evs:
        return {"halves": {}, "adopt": False, "n": 0, "coins": [], "split": None, "from": None}
    ts = sorted(e["ts"] for e in evs)
    split = ts[len(ts) // 2]
    halves = {"older": half_eval([e for e in evs if e["ts"] < split]),
              "recent": half_eval([e for e in evs if e["ts"] >= split])}
    d1r = sorted(e["d1_r"] for e in evs if e["far"])
    return {"halves": halves, "adopt": all(h["ok"] for h in halves.values()), "n": len(evs),
            "far_pct": round(100 * sum(e["far"] for e in evs) / len(evs), 1),
            "median_d1_r": round(d1r[len(d1r) // 2], 1) if d1r else None,
            "coins": sorted({e["symbol"] for e in evs}), "split": split, "from": ts[0]}


def run(series: Dict[str, Dict[str, List[Dict]]], *, log=print, **kw) -> Dict:
    evs = []
    for sym, s in series.items():
        if "4H" in s and "1D" in s:
            evs += scan_coin(sym, s["4H"], s["1D"], **kw)
        log(f"  {sym}: scanned")                         # no results in the public log
    return judge(evs)


def dry_run(n: int = 5, coins: int = 6, days: int = 500) -> Dict:
    import cadence_compare as cc
    import tp_ladder_test as tl
    passes = 0
    for s in range(n):
        sim = tl.simulate(200 + s, coins=coins, days=days)
        series = {k: {"4H": cc.aggregate(v["1H"], 4), "1D": v["1D"]} for k, v in sim.items()}
        passes += run(series, log=lambda m: None)["adopt"]
    return {"runs": n, "passes": passes}


NAMES = {"A": "A · all at the 4H target", "N": "N · half 4H target, half 1D target (stop to entry after the first)"}


def _s(st: Dict) -> str:
    if not st["n"]:
        return "no trades"
    return (f"{st['n']} · avg {st['avg_r']:+.3f}R · total {st['total_r']:+.0f}R · win {st['win_pct']}% · "
            f"max DD {st['max_dd']}R · return/DD {st['ratio']}"
            + (f" · 1D target reached {st['d1_hit_pct']}%" if st.get("d1_hit_pct") is not None else ""))


def render_telegram(res: Dict) -> str:
    L = ["🪜 One trade from two agreeing patterns: 4H entry & stop, 1D target runner (pre-registered)",
         f"{res['n']} 4H breakouts agreeing with a confirmed 1D reversal, {len(res['coins'])} coins from "
         f"{mt._d(res['from'])} · 4H stop, 120 candles max, costs · halves split {mt._d(res['split'])}"]
    if not res["halves"]:
        return "\n".join(L + ["no trades"])
    L += [f"1D target beyond the 4H target on {res['far_pct']}% of trades · median {res['median_d1_r']}R away", ""]
    for h, nm in (("older", "older half"), ("recent", "recent half")):
        e = res["halves"][h]
        L.append(f"━━ {nm}")
        L.append(f"  {NAMES['A']}: {_s(e['stats']['A'])}")
        L.append(f"  {NAMES['N']}: {_s(e['stats']['N'])}{' ✅' if e['ok'] else ' ❌'}")
        L.append("")
    L.append("Verdict: " + ("the 1D-target runner WORKS ✅ (a candidate setup)" if res["adopt"]
                            else "the runner does not beat the 4H target ❌"))
    L.append(f"Rule fixed before the run: N avg R ≥ A's + {GAP_R:g} AND > 0 AND return/DD ≥ A's, in BOTH halves. "
             "Coins move together.")
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="pattern_nested_test", description=__doc__.split("\n\n")[0])
    ap.add_argument("--days", type=int, default=1000)
    ap.add_argument("--h4-days", type=int, default=720)
    ap.add_argument("--telegram", action="store_true")
    ap.add_argument("--dry-run", type=int, default=0)
    args = ap.parse_args(argv)
    if args.dry_run:
        print(dry_run(args.dry_run))
        return 0
    import app as appmod
    import cadence_compare as cc
    import entry_exit_compare as ee
    import read_study as rs
    log = lambda m: print(m, file=sys.stderr)          # noqa: E731
    syms = {s: appmod.SYMBOLS[s] for s in appmod.SCAN_SYMBOLS}
    daily = rs.fetch_daily(syms, args.days, log=log)
    h1 = cc.fetch_history(syms, args.h4_days, log=log)
    series = {s: {"4H": cc.aggregate(h1[s]["1H"], 4), "1D": daily[s]} for s in syms if s in h1 and s in daily}
    res = run(series, log=log)
    text = render_telegram(res)
    if args.telegram:
        import weekly_report
        try:
            sent = ee.send_parts(ee.split_message(text), weekly_report.send_private)
        except Exception as exc:                         # noqa: BLE001
            sent = False          # never print it: the URL carries the bot token
            print(f"telegram error: {type(exc).__name__}")
        print(f"coins replayed: {len(series)}; telegram: {'sent' if sent else 'NOT sent'}")
        return 0 if sent else 1
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
