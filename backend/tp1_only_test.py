"""
Close the whole 1D pick at TP1? A pre-registered test (written Dec 6 2026,
before any run).

Why: the 1D book wins ~60% of trades but the average win (~0.5R) is smaller
than the average loss (~0.8R); TP1 sits at a median 0.64R and TP2 is reached
on only ~a fifth of trades. Banking everything at TP1 trades the runner for a
bigger first win.

The trades: be_rule_test's / sl_tp1_test's population - every 1D signal at
strength >= 62 (tao_case_1d_test.signal_at on UTC days built from 1H candles
+ Fear & Greed), all scan coins, one per coin per direction per 7 days; the
ENGINE's entry (filled within 24 hours), stop and targets; closed at market
after 7 days; walked on 1H candles, stop first inside an hour; 0.13% costs.
R = result / the risk (entry -> stop). Stop and target prices never change:
  A   as now: a third off at TP1 / TP2 / TP3, stop to entry after TP1
  O   TP1 only: everything closed at TP1
  H   half / half: half at TP1, half at TP2, stop to entry after TP1
Hourly history reaches ~2.5 years: OLDER and RECENT halves of the signals
(split at the middle signal).

A VARIANT REPLACES A only if, in BOTH halves: its average R per trade is
>= A's + 0.03 AND its return / max drawdown is >= A's. Of those that pass,
the one with the higher worse-half average R. Coins move together, so treat
a borderline pass with care.

Before the real run: a dry run on random-walk prices with random signals
(no edge by construction) - a variant must not pass there more than by chance.

    python -m tp1_only_test --h1-days 900
    python -m tp1_only_test --dry-run 20
"""
from __future__ import annotations

import bisect
import sys
from typing import Callable, Dict, List, Optional, Sequence

import be_rule_test as bt
import reversal_1d_test as rv
import sl_tp1_test as sp
import tao_case_1d_test as tc
import tp_ladder_test as tl

DAY_MS, HOUR_MS = bt.DAY_MS, bt.HOUR_MS
VARIANTS = ("A", "O", "H")
GAP_R = 0.03


def targets(tps: Sequence[float], variant: str) -> Optional[List[float]]:
    tps = list(tps)
    if not tps:
        return None
    if variant == "A":
        return tps
    if variant == "O":
        return tps[:1]
    if variant == "H":
        return tps[:2]
    raise ValueError(variant)


def scan(h1: Sequence[Dict], daily: Sequence[Dict], sym: str, fg: Dict[int, int], *,
         signal_fn: Callable = tc.signal_at) -> List[Dict]:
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
        res = {v: bt.walk(d, entry, stop, targets(tps, v), bars, "A") for v in VARIANTS}
        if res["A"]["result"] in ("skip", "pending"):
            continue
        last[d] = i
        risk = abs(entry - stop)
        out.append({"symbol": sym, "ts": ts, "direction": d,
                    "d1_r": abs(tps[0] - entry) / risk if risk else None, **res})
    return out


def half_eval(evs: Sequence[Dict]) -> Dict:
    st = {v: {**bt.stats(evs, v), **sp.wl(evs, v)} for v in VARIANTS}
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
            "from": ts[0], "n": len(evs), "median_d1_r": sp._median([e["d1_r"] for e in evs])}


def run(series: Dict[str, Dict[str, List[Dict]]], fg: Dict[int, int], *, log=print, **kw) -> Dict:
    evs = []
    for sym, s in series.items():
        evs += scan(s["1H"], s["1D"], sym, fg, **kw)
        log(f"  {sym}: scanned")                         # no results in the public log
    return judge(evs)


def dry_run(n: int = 20) -> Dict:
    passes = {v: 0 for v in VARIANTS[1:]}
    for s in range(n):
        res = run(tl.simulate(s), {}, log=lambda m: None, signal_fn=tl.random_signal(s))
        for v in passes:
            passes[v] += all(res["halves"][h]["ok"][v] for h in res["halves"]) if res["halves"] else 0
    return {"runs": n, "passes": passes}


NAMES = {"A": "A · thirds at TP1/2/3 (as now)", "O": "O · everything at TP1",
         "H": "H · half at TP1, half at TP2"}


def render_telegram(res: Dict) -> str:
    L = ["🎯 1D picks: close everything at TP1? (pre-registered, 1H candles)",
         f"1D 62+ engine trades: {res['n']}, {len(res['coins'])} coins from {bt._d(res['from'])} · engine entry / "
         f"stop / targets, stop to entry after TP1, 7 days max, costs · halves split {bt._d(res['split'])}"]
    if not res["halves"]:
        return "\n".join(L + ["no trades"])
    L += [f"TP1 median {res['median_d1_r']}R from entry", ""]
    for h, nm in (("older", "older half"), ("recent", "recent half")):
        e = res["halves"][h]
        L.append(f"━━ {nm}")
        for v in VARIANTS:
            mark = "" if v == "A" else (" ✅" if e["ok"][v] else " ❌")
            L.append(f"  {NAMES[v]}: {sp._s(e['stats'][v])}{mark}")
        L.append("")
    L.append("Verdict: " + (f"REPLACE A with {NAMES[res['adopt']]} ✅" if res["adopt"]
                            else "none beats A ❌ (keep a third at each target)"))
    L.append(f"Rule fixed before the run: avg R ≥ A's + {GAP_R:g} AND return/DD ≥ A's, in BOTH halves. "
             "Stop and target prices unchanged. Coins move together.")
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="tp1_only_test", description=__doc__.split("\n\n")[0])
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
