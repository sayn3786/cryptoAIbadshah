"""
1D picks: TP2 at an agreeing confirmed 4H pattern's target, TP3 dropped? A
pre-registered test (written Dec 7 2026, before any run).

Why: pattern_nested_test found the far (1D) target is reached only ~17% of
the time and the money is made at the nearer 4H target. The 1D picks' own
TP2 / TP3 are reached ~a fifth of the time. Owner's idea: when a confirmed 4H
pattern points the same way as the 1D pick, take TP2 at THAT pattern's target
and skip TP3 - after TP1 the stop moves to entry, at TP2 the trade is closed.

The trades: tp1_only_test's population - every 1D signal at strength >= 62,
all scan coins, one per coin per direction per 7 days, the engine's entry
(filled within 24 hours), stop and TP1, stop to entry after TP1, 7 days max,
walked on 1H candles, stop first, 0.13% costs; R = result / the risk.
An AGREEING 4H PATTERN: a confirmed 4H breakout (live detectors, closed 4H
candles only) the same way as the pick, its breakout candle closed in the 3
days up to the pick's daily close, its target beyond the pick's TP1 and not
yet reached by that close (the latest one, if several).
  A   as now: thirds at the engine's TP1 / TP2 / TP3
  P   with an agreeing 4H pattern: half at TP1, half at the 4H target (TP3
      dropped); otherwise as A
  K   with an agreeing 4H pattern: thirds at TP1, the 4H target, the engine's
      TP3 (only when TP3 is beyond the 4H target; else as P); otherwise as A
Hourly history reaches ~2.5 years: OLDER and RECENT halves of the signals.

A VARIANT REPLACES A only if, in BOTH halves, on the picks that HAD an
agreeing 4H pattern (30+ per half): its average R per trade is >= A's + 0.03
AND its return / max drawdown is >= A's AND the per-trade difference vs A
(the same trades, paired) has t >= 2 (added after the first dry run passed 1
of 5 noise runs, before any real data). Of those that pass, the one with the
higher worse-half average R. Context: how many picks had one, and all picks.
Coins move together, so treat a borderline pass with care.

Before the real run: a dry run on random-walk prices with random signals
(no edge by construction) - a variant must not pass there more than by chance.

    python -m tp_4h_pattern_test --h1-days 900
    python -m tp_4h_pattern_test --dry-run 5
"""
from __future__ import annotations

import bisect
import sys
from typing import Callable, Dict, List, Optional, Sequence

import be_rule_test as bt
import pattern_outcome_study as po
import reversal_1d_test as rv
import sl_tp1_test as sp
import tao_case_1d_test as tc
import tp_ladder_test as tl

DAY_MS, HOUR_MS = bt.DAY_MS, bt.HOUR_MS
H4_MS = 4 * HOUR_MS
FRESH_D = 3
VARIANTS = ("A", "P", "K")
GAP_R, MIN_N, MIN_T = 0.03, 30, 2.0
LOOKBACK_4H = 240


def four_h_events(h4: Sequence[Dict], sym: str, detect_fn: Callable = po.detect) -> List[Dict]:
    """Confirmed 4H breakouts: {close_ms, bull, target}, by breakout close."""
    evs = [{"close_ms": int(e["ts"]) + H4_MS, "bull": e["direction"] == "bullish", "target": float(e["target"])}
           for e in po.scan(h4, "4H", LOOKBACK_4H, sym=sym, detect_fn=detect_fn)]
    return sorted(evs, key=lambda x: x["close_ms"])


def agreeing(direction: str, tp1: float, close_ms: int, evs: Sequence[Dict], closes: Sequence[int],
             h4: Sequence[Dict], h4_starts: Sequence[int]) -> Optional[float]:
    """The latest agreeing 4H target (beyond TP1, not reached by the daily close), or None."""
    bull = direction == "LONG"
    hi = bisect.bisect_right(closes, close_ms)
    for k in range(hi - 1, -1, -1):
        e = evs[k]
        if close_ms - e["close_ms"] > FRESH_D * DAY_MS:
            return None
        if e["bull"] != bull:
            continue
        t = e["target"]
        if (t - tp1) * (1 if bull else -1) <= 0:
            continue
        a = bisect.bisect_left(h4_starts, e["close_ms"])
        b = bisect.bisect_left(h4_starts, close_ms)
        seg = h4[a:b]
        if any((float(c["high"]) >= t) if bull else (float(c["low"]) <= t) for c in seg):
            continue
        return t
    return None


def scan(h1: Sequence[Dict], daily: Sequence[Dict], h4: Sequence[Dict], sym: str, fg: Dict[int, int], *,
         signal_fn: Callable = tc.signal_at, detect_fn: Callable = po.detect) -> List[Dict]:
    evs4 = four_h_events(h4, sym, detect_fn)
    closes4 = [e["close_ms"] for e in evs4]
    h4_starts = [int(c["timestamp"]) for c in h4]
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
        j0 = bisect.bisect_left(starts, ts + DAY_MS)
        bars = h1[j0:j0 + bt.FILL_H + bt.HOLD_H]
        a = bt.walk(d, entry, stop, tps, bars, "A")
        if a["result"] in ("skip", "pending"):
            continue
        last[d] = i
        t4 = agreeing(d, tps[0], ts + DAY_MS, evs4, closes4, h4, h4_starts)
        res = {"A": a, "P": a, "K": a}
        if t4 is not None:
            res["P"] = bt.walk(d, entry, stop, [tps[0], t4], bars, "A")
            sgn = 1 if d == "LONG" else -1
            k_tps = [tps[0], t4, tps[-1]] if len(tps) >= 3 and sgn * (tps[-1] - t4) > 0 else [tps[0], t4]
            res["K"] = bt.walk(d, entry, stop, k_tps, bars, "A")
        out.append({"symbol": sym, "ts": ts, "direction": d, "has4h": t4 is not None, **res})
    return out


def paired_t(evs: Sequence[Dict], v: str) -> Optional[float]:
    d = [e[v]["r"] - e["A"]["r"] for e in evs if "r" in e[v] and "r" in e["A"]]
    n = len(d)
    if n < 2:
        return None
    m = sum(d) / n
    var = sum((x - m) ** 2 for x in d) / (n - 1)
    return round(m / (var / n) ** 0.5, 2) if var > 0 else None


def half_eval(evs: Sequence[Dict]) -> Dict:
    cov = [e for e in evs if e["has4h"]]
    st = {v: {**bt.stats(cov, v), **sp.wl(cov, v)} for v in VARIANTS}
    allst = {v: bt.stats(evs, v) for v in VARIANTS}
    a = st["A"]
    ok = {v: bool(len(cov) >= MIN_N and st[v]["avg_r"] is not None and a["avg_r"] is not None
                  and st[v]["avg_r"] >= a["avg_r"] + GAP_R and st[v]["ratio"] is not None
                  and (a["ratio"] is None or st[v]["ratio"] >= a["ratio"])) for v in VARIANTS[1:]}
    tt = {v: paired_t(cov, v) for v in VARIANTS[1:]}
    ok = {v: ok[v] and tt[v] is not None and tt[v] >= MIN_T for v in ok}
    return {"stats": st, "all": allst, "ok": ok, "t": tt, "covered": len(cov), "n": len(evs)}


def judge(evs: List[Dict]) -> Dict:
    if not evs:
        return {"halves": {}, "adopt": None, "coins": [], "split": None, "from": None, "n": 0}
    ts = sorted(e["ts"] for e in evs)
    split = ts[len(ts) // 2]
    halves = {"older": half_eval([e for e in evs if e["ts"] < split]),
              "recent": half_eval([e for e in evs if e["ts"] >= split])}
    passed = [v for v in VARIANTS[1:] if all(h["ok"][v] for h in halves.values())]
    adopt = max(passed, key=lambda v: min(h["stats"][v]["avg_r"] for h in halves.values())) if passed else None
    return {"halves": halves, "adopt": adopt, "coins": sorted({e["symbol"] for e in evs}), "split": split,
            "from": ts[0], "n": len(evs)}


def run(series: Dict[str, Dict[str, List[Dict]]], fg: Dict[int, int], *, log=print, **kw) -> Dict:
    import cadence_compare as cc
    evs = []
    for sym, s in series.items():
        evs += scan(s["1H"], s["1D"], cc.aggregate(s["1H"], 4), sym, fg, **kw)
        log(f"  {sym}: scanned")                         # no results in the public log
    return judge(evs)


def dry_run(n: int = 5) -> Dict:
    passes = {v: 0 for v in VARIANTS[1:]}
    for s in range(n):
        res = run(tl.simulate(300 + s, coins=8, days=700), {}, log=lambda m: None,
                  signal_fn=tl.random_signal(300 + s))
        for v in passes:
            passes[v] += bool(res["halves"]) and all(h["ok"][v] for h in res["halves"].values())
    return {"runs": n, "passes": passes}


NAMES = {"A": "A · thirds at TP1 / TP2 / TP3 (as now)", "P": "P · half TP1, half 4H target, no TP3",
         "K": "K · thirds TP1 / 4H target / TP3"}


def render_telegram(res: Dict) -> str:
    L = ["🎯 1D picks: TP2 at an agreeing 4H pattern's target, TP3 dropped? (pre-registered, 1H candles)",
         f"1D 62+ engine trades: {res['n']}, {len(res['coins'])} coins from {bt._d(res['from'])} · engine entry / "
         f"stop / TP1, stop to entry after TP1, 7 days max, costs · agreeing 4H pattern = confirmed in the "
         f"{FRESH_D} days before the close, target beyond TP1 and not yet reached · halves split {bt._d(res['split'])}"]
    if not res["halves"]:
        return "\n".join(L + ["no trades"])
    L.append("")
    for h, nm in (("older", "older half"), ("recent", "recent half")):
        e = res["halves"][h]
        L.append(f"━━ {nm} · picks with an agreeing 4H pattern: {e['covered']} of {e['n']}")
        for v in VARIANTS:
            mark = "" if v == "A" else (f" · vs A t {e['t'][v]}" + (" ✅" if e["ok"][v] else " ❌"))
            L.append(f"  {NAMES[v]}: {sp._s(e['stats'][v])}{mark}")
        a = e["all"]
        L.append(f"  all picks: A {a['A']['avg_r']:+.3f}R · P {a['P']['avg_r']:+.3f}R · K {a['K']['avg_r']:+.3f}R")
        L.append("")
    L.append("Verdict: " + (f"REPLACE A with {NAMES[res['adopt']]} on those picks ✅" if res["adopt"]
                            else "no variant beats A ❌ (keep the engine's TP2 / TP3)"))
    L.append(f"Rule fixed before the run: on picks with an agreeing 4H pattern (30+ per half), avg R ≥ A's + "
             f"{GAP_R:g} AND return/DD ≥ A's AND paired t ≥ {MIN_T:g}, in BOTH halves. Coins move together.")
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="tp_4h_pattern_test", description=__doc__.split("\n\n")[0])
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
