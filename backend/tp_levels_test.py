"""
TP2 / TP3 on PATTERN targets and FIB levels? A pre-registered test (written
Dec 6 2026, before any run).

Why (the owner): the engine puts TP2 / TP3 on zones, trend-lines, swings,
the macro line and liquidity pools - or, with none in reach, on R multiples
cut by distance caps. It never looks at the chart patterns' own measured
targets (flags, double / triple tops and bottoms, head and shoulders,
triangles, wedges) or at the Fib levels of the last swing.

The trades: tp_ladder_test's population - every 1D signal at strength 62+,
all scan coins, one per coin per direction per 7 days; the ENGINE's entry
(filled within 24 hours), stop and TP1; a third off at each target; the stop
to entry after TP1; closed at market after 7 days; walked on 1H candles,
stop first inside an hour; 0.13% costs. Only TP2 / TP3 move:
  A    as now: the engine's TP2 / TP3
  F    FIB: the swing's retracement levels (0.236 .. 0.786), its two ends and
       the 1.272 / 1.618 extensions past the far end
  P    PATTERNS: the measured target of every flag / reversal pattern /
       triangle or wedge on that day pointing the trade's way (not failed,
       target not yet reached)
  FP   both
Snapping (the same for F / P / FP): TP2 -> the level nearest the engine's
TP2 between 1.15 x TP1's distance and the engine's TP3, placed 3% short of
it (as the engine front-runs a wall); TP3 -> the level nearest the engine's
TP3 between 1.12 x the new TP2 and 1.25 x the engine's TP3. No level in the
band: that target stays the engine's.
Hourly history reaches ~2.5 years: OLDER and RECENT halves of the signals.

A VARIANT REPLACES A only if, in BOTH halves: average R per trade >= A's +
0.03 AND return / max drawdown >= A's. Of those that pass, the higher
worse-half average R. Coins move together.

Before the real run: a dry run on random-walk prices with random signals and
random "levels" - a variant must not pass there.

    python -m tp_levels_test --h1-days 900
    python -m tp_levels_test --dry-run 20
"""
from __future__ import annotations

import bisect
import random
import sys
from typing import Callable, Dict, List, Optional, Sequence

import be_rule_test as bt
import reversal_1d_test as rv
import tao_case_1d_test as tc
import tp_ladder_test as tl

DAY_MS = bt.DAY_MS
VARIANTS = ("A", "F", "P", "FP")
GAP_R = 0.03
STEP2, STEP3, FRONT, REACH3 = 1.15, 1.12, 0.97, 1.25
EXT = (1.272, 1.618)
NAMES = {"A": "A · engine TP2/TP3 (as now)", "F": "F · Fib levels", "P": "P · pattern targets",
         "FP": "FP · Fib + patterns"}


# ── the levels ───────────────────────────────────────────────────────────────
def fib_levels(fib: Optional[Dict]) -> List[float]:
    if not fib:
        return []
    hi, lo = fib.get("swing_high"), fib.get("swing_low")
    out = [float(v) for v in (fib.get("levels") or {}).values() if v]
    if hi and lo and hi > lo:
        rng = hi - lo
        out += [hi, lo] + [hi + (e - 1) * rng for e in EXT] + [lo - (e - 1) * rng for e in EXT]
    return [x for x in out if x > 0]


def pattern_levels(a: Dict, direction: str) -> List[float]:
    want = "bullish" if direction == "LONG" else "bearish"
    out = []
    for key in ("flags", "reversal_patterns", "triangle_patterns"):
        for p in a.get(key) or []:
            if not isinstance(p, dict) or p.get("direction") != want:
                continue
            if p.get("status") == "failed" or p.get("target_reached"):
                continue
            try:
                t = float(p.get("target") or 0)
            except (TypeError, ValueError):
                continue
            if t > 0:
                out.append(t)
    return out


def signal_with_levels(window: List[Dict], sym: str, fg: Optional[int]) -> Dict:
    """tao_case_1d_test.signal_at, plus the day's Fib and pattern levels."""
    import candle_analysis as ca
    import signals
    a = ca.build_candle_analysis(window, "1D", sym)
    if fg is not None:
        a["fear_greed"] = {"value": fg, "label": tc._cls(fg), "classification": tc._cls(fg)}
    sig = signals.generate_signal(a) or {}
    d = sig.get("direction")
    if d in ("LONG", "SHORT"):
        sig["_levels"] = {"F": fib_levels(a.get("fib")), "P": pattern_levels(a, d)}
    return sig


def snap(direction: str, entry: float, tps: Sequence[float], levels: Sequence[float]) -> List[float]:
    tps = list(tps)
    if len(tps) < 3:
        return tps
    sgn = 1 if direction == "LONG" else -1
    d1, d2, d3 = (abs(t - entry) for t in tps[:3])
    dists = sorted({sgn * (lv - entry) for lv in levels if sgn * (lv - entry) > 0})
    n2 = d2
    c2 = [x for x in dists if STEP2 * d1 <= x * FRONT and x <= d3]
    if c2:
        n2 = min(c2, key=lambda x: abs(x * FRONT - d2)) * FRONT
    n3 = max(d3, n2 * STEP3)
    c3 = [x for x in dists if STEP3 * n2 <= x <= REACH3 * d3]
    if c3:
        n3 = min(c3, key=lambda x: abs(x - d3))
    return [tps[0], entry + sgn * n2, entry + sgn * n3]


def ladder(v: str, direction: str, entry: float, tps: Sequence[float], lv: Dict[str, List[float]]) -> List[float]:
    if v == "A":
        return list(tps)
    pool = (lv.get("F") or []) * ("F" in v) + (lv.get("P") or []) * ("P" in v)
    return snap(direction, entry, tps, pool)


# ── the replay ───────────────────────────────────────────────────────────────
def scan(h1: Sequence[Dict], daily: Sequence[Dict], sym: str, fg: Dict[int, int], *,
         signal_fn: Callable = signal_with_levels) -> List[Dict]:
    starts = [int(b["timestamp"]) for b in h1]
    out, last = [], {}
    for i in range(rv.LOOKBACK - 1, len(daily)):
        window = list(daily[i - rv.LOOKBACK + 1:i + 1])
        ts = int(window[-1]["timestamp"])
        sig = signal_fn(window, sym, fg.get(ts // DAY_MS * DAY_MS)) or {}
        d, s = sig.get("direction"), float(sig.get("strength") or 0)
        if d not in ("LONG", "SHORT") or s < bt.FLOOR:
            continue
        if d in last and i - last[d] < bt.COOLDOWN_D:
            continue
        try:
            entry, stop = float(sig["entry"]), float(sig["sl"])
            tps = [float(x) for x in sig.get("tp_targets") or [] if x is not None]
        except (KeyError, TypeError, ValueError):
            continue
        if not tps:
            continue
        lv = sig.get("_levels") or {}
        j0 = bisect.bisect_left(starts, ts + DAY_MS)
        bars = h1[j0:j0 + bt.FILL_H + bt.HOLD_H]
        res, hit, moved = {}, {}, {}
        for v in VARIANTS:
            lad = ladder(v, d, entry, tps, lv)
            res[v] = bt.walk(d, entry, stop, lad, bars, "A")
            hit[v] = tl.reached(d, entry, stop, lad, bars) if "r" in res[v] else None
            moved[v] = lad != tps
        if res["A"]["result"] in ("skip", "pending"):
            continue
        last[d] = i
        out.append({"symbol": sym, "ts": ts, "direction": d, "hits": hit, "moved": moved, **res})
    return out


def half_eval(evs: Sequence[Dict]) -> Dict:
    st = {v: bt.stats(evs, v) for v in VARIANTS}
    for v in VARIANTS:
        h = [e["hits"][v] for e in evs if e["hits"][v] is not None]
        st[v]["tp2_pct"] = round(100 * sum(x >= 2 for x in h) / len(h), 1) if h else None
        st[v]["tp3_pct"] = round(100 * sum(x >= 3 for x in h) / len(h), 1) if h else None
        st[v]["moved_pct"] = round(100 * sum(e["moved"][v] for e in evs) / len(evs), 1) if evs else None
    a = st["A"]
    ok = {v: bool(st[v]["avg_r"] is not None and a["avg_r"] is not None and st[v]["avg_r"] >= a["avg_r"] + GAP_R
                  and st[v]["ratio"] is not None and (a["ratio"] is None or st[v]["ratio"] >= a["ratio"]))
          for v in VARIANTS[1:]}
    return {"stats": st, "ok": ok}


def judge(evs: Sequence[Dict]) -> Dict:
    if not evs:
        return {"halves": {}, "adopt": None, "coins": [], "split": None, "from": None, "n": 0}
    ts = sorted(e["ts"] for e in evs)
    split = ts[len(ts) // 2]
    halves = {"older": half_eval([e for e in evs if e["ts"] < split]),
              "recent": half_eval([e for e in evs if e["ts"] >= split])}
    passed = [v for v in VARIANTS[1:] if halves["older"]["ok"][v] and halves["recent"]["ok"][v]]
    adopt = max(passed, key=lambda v: min(halves["older"]["stats"][v]["avg_r"],
                                          halves["recent"]["stats"][v]["avg_r"])) if passed else None
    return {"halves": halves, "adopt": adopt, "coins": sorted({e["symbol"] for e in evs}), "split": split,
            "from": ts[0], "n": len(evs)}


def run(series: Dict[str, Dict[str, List[Dict]]], fg: Dict[int, int], *, log=print, **kw) -> Dict:
    evs = []
    for sym, s in series.items():
        evs += scan(s["1H"], s["1D"], sym, fg, **kw)
        log(f"  {sym}: scanned")                         # no results in the public log
    return judge(evs)


# ── the random-walk dry run ──────────────────────────────────────────────────
def random_signal(seed: int) -> Callable:
    base = tl.random_signal(seed)

    def fn(window, sym, fg):
        sig = base(window, sym, fg)
        if not sig:
            return None
        rnd = random.Random(f"lv:{seed}:{sym}:{window[-1]['timestamp']}")
        e, sgn = sig["entry"], 1 if sig["direction"] == "LONG" else -1
        sig["_levels"] = {"F": [e * (1 + sgn * rnd.uniform(0.01, 0.4)) for _ in range(6)],
                          "P": [e * (1 + sgn * rnd.uniform(0.02, 0.3)) for _ in range(rnd.randint(0, 2))]}
        return sig
    return fn


def dry_run(n: int = 20) -> Dict:
    passes = {v: 0 for v in VARIANTS[1:]}
    for s in range(n):
        res = run(tl.simulate(s), {}, log=lambda m: None, signal_fn=random_signal(s))
        for v in passes:
            passes[v] += all(res["halves"][h]["ok"][v] for h in res["halves"]) if res["halves"] else 0
    return {"runs": n, "passes": passes}


# ── report ───────────────────────────────────────────────────────────────────
def _s(st: Dict) -> str:
    if not st["n"]:
        return "no trades"
    return (f"{st['n']} · avg {st['avg_r']:+.3f}R · total {st['total_r']:+.0f}R · win {st['win_pct']}% · "
            f"max DD {st['max_dd']}R · return/DD {st['ratio']} · TP2 {st['tp2_pct']}% / TP3 {st['tp3_pct']}% · "
            f"targets moved on {st['moved_pct']}%")


def render_telegram(res: Dict) -> str:
    L = ["📐 TP2 / TP3 on pattern targets and Fib levels? (pre-registered, 1H candles)",
         f"1D 62+ engine trades: {res['n']}, {len(res['coins'])} coins from {bt._d(res['from'])} · engine entry / "
         f"stop / TP1, thirds off, stop to entry after TP1, 7 days max, costs · halves split {bt._d(res['split'])}"]
    if not res["halves"]:
        return "\n".join(L + ["no trades"])
    L.append("")
    for h, nm in (("older", "older half"), ("recent", "recent half")):
        e = res["halves"][h]
        L.append(f"━━ {nm}")
        for v in VARIANTS:
            mark = "" if v == "A" else (" ✅" if e["ok"][v] else " ❌")
            L.append(f"  {NAMES[v]}: {_s(e['stats'][v])}{mark}")
        L.append("")
    L.append("Verdict: " + (f"REPLACE A with {NAMES[res['adopt']]} ✅" if res["adopt"]
                            else "none beats A ❌ (keep the engine's TP2 / TP3)"))
    L.append(f"Rule fixed before the run: avg R ≥ A's + {GAP_R:g} AND return/DD ≥ A's, in BOTH halves. "
             "TP1 and the stop unchanged. Coins move together.")
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="tp_levels_test", description=__doc__.split("\n\n")[0])
    ap.add_argument("--h1-days", type=int, default=900)
    ap.add_argument("--telegram", action="store_true")
    ap.add_argument("--dry-run", type=int, default=0)
    args = ap.parse_args(argv)
    if args.dry_run:
        print(dry_run(args.dry_run))
        return 0
    import app as appmod
    import cadence_compare as cc
    import entry_exit_compare as ee
    log = lambda m: print(m, file=sys.stderr)          # noqa: E731
    try:
        fg = tc.fetch_fear_greed()
    except Exception:                                    # noqa: BLE001
        fg = {}
    h1 = cc.fetch_history({s: appmod.SYMBOLS[s] for s in appmod.SCAN_SYMBOLS}, args.h1_days, log=log)
    series = {s: {"1H": v["1H"], "1D": cc.aggregate(v["1H"], 24)} for s, v in h1.items()}
    res = run(series, fg, log=log)
    text = render_telegram(res)
    if args.telegram:
        import weekly_report
        try:
            sent = ee.send_parts(ee.split_message(text), weekly_report.send_private)
        except Exception as exc:                         # noqa: BLE001
            sent = False          # never print it: the URL carries the bot token
            print(f"telegram error: {type(exc).__name__}")
        print(f"coins replayed: {len(res['coins'])}; telegram: {'sent' if sent else 'NOT sent'}")
        return 0 if sent else 1
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
