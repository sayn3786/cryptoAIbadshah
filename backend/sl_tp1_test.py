"""
The 1D picks' stop distance and TP1 distance: closer, wider, or as now?
A pre-registered test (written Dec 6 2026, before any run).

Why: the weekly report wins 57.6% of decided 1D trades yet the expectancy
is -0.45% - the losses are larger than the wins. Two target tests (closer
TP2 / TP3, then Fib / pattern TP2 / TP3) changed almost nothing, and
be_rule_test already settled when the stop moves to entry. What is left on
the exit side is how far the stop and TP1 sit from the entry.

The trades: be_rule_test's population - every 1D signal at strength >= 62
(tao_case_1d_test.signal_at on UTC days built from 1H candles + Fear &
Greed), all scan coins, one per coin per direction per 7 days; the ENGINE's
entry (filled within 24 hours) and TP2 / TP3; a third off at each target;
the stop to entry after TP1 (the live rule); closed at market after 7 days;
walked on 1H candles, stop first inside an hour; 0.13% costs. Live sizes
every trade to the same $ risk at the stop, so R = result / THIS VARIANT'S
risk (entry -> its own stop). Only the stop or TP1 changes; d1 = the
engine's TP1 distance, R = the engine's entry -> stop:
  A   as now
  S   stop 25% closer (0.75 R)
  W   stop 25% wider (1.25 R)
  N   TP1 nearer: 0.7 x d1
  F   TP1 at least 1R: max(d1, 1R)
  (TP1 is kept <= TP2 / 1.15 so the targets stay in order)
Hourly history reaches ~2.5 years: OLDER and RECENT halves of the signals
(split at the middle signal).

A VARIANT REPLACES A only if, in BOTH halves: its average R per trade is
>= A's + 0.03 AND its return / max drawdown is >= A's. Of those that pass,
the one with the higher worse-half average R. Win rate and the average win
/ loss are context. Coins move together, so treat a borderline pass with care.

Before the real run: a dry run on random-walk prices with random signals
(no edge by construction) - a variant must not pass there more than by chance.

    python -m sl_tp1_test --h1-days 900
    python -m sl_tp1_test --dry-run 20
"""
from __future__ import annotations

import bisect
import sys
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import be_rule_test as bt
import reversal_1d_test as rv
import tao_case_1d_test as tc
import tp_ladder_test as tl

DAY_MS, HOUR_MS = bt.DAY_MS, bt.HOUR_MS
VARIANTS = ("A", "S", "W", "N", "F")
GAP_R = 0.03
STEP = 1.15


def levels(direction: str, entry: float, stop: float, tps: Sequence[float],
           variant: str) -> Optional[Tuple[float, List[float]]]:
    """The variant's stop and TP1/2/3 (TP2 / TP3 never change)."""
    tps = list(tps)
    if not tps:
        return None
    sgn = 1 if direction == "LONG" else -1
    risk = abs(entry - stop)
    d1 = abs(tps[0] - entry)
    if variant == "A":
        return stop, tps
    if variant == "S":
        return entry - sgn * 0.75 * risk, tps
    if variant == "W":
        return entry - sgn * 1.25 * risk, tps
    if variant in ("N", "F"):
        n1 = 0.7 * d1 if variant == "N" else max(d1, risk)
        if variant == "F" and len(tps) > 1:        # stay below TP2, never closer than the engine's
            n1 = max(d1, min(n1, abs(tps[1] - entry) / STEP))
        return stop, [entry + sgn * n1] + tps[1:]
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
        res = {}
        for v in VARIANTS:
            st, lv = levels(d, entry, stop, tps, v)
            res[v] = bt.walk(d, entry, st, lv, bars, "A")
        if res["A"]["result"] in ("skip", "pending"):
            continue
        last[d] = i
        risk = abs(entry - stop)
        out.append({"symbol": sym, "ts": ts, "direction": d,
                    "d1_r": abs(tps[0] - entry) / risk if risk else None,
                    "stop_pct": 100 * risk / entry if entry else None, **res})
    return out


def wl(evs: Sequence[Dict], v: str) -> Dict:
    rs = [e[v]["r"] for e in evs if "r" in e[v]]
    w, lo = [r for r in rs if r > 0], [r for r in rs if r <= 0]
    return {"avg_win": round(sum(w) / len(w), 2) if w else None,
            "avg_loss": round(sum(lo) / len(lo), 2) if lo else None}


def half_eval(evs: Sequence[Dict]) -> Dict:
    st = {v: {**bt.stats(evs, v), **wl(evs, v)} for v in VARIANTS}
    a = st["A"]
    ok = {v: bool(st[v]["avg_r"] is not None and a["avg_r"] is not None and st[v]["avg_r"] >= a["avg_r"] + GAP_R
                  and st[v]["ratio"] is not None and (a["ratio"] is None or st[v]["ratio"] >= a["ratio"]))
          for v in VARIANTS[1:]}
    return {"stats": st, "ok": ok}


def _median(xs: List[float]) -> Optional[float]:
    xs = sorted(x for x in xs if x is not None)
    return round(xs[len(xs) // 2], 2) if xs else None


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
            "from": ts[0], "n": len(evs), "median_d1_r": _median([e["d1_r"] for e in evs]),
            "median_stop_pct": _median([e["stop_pct"] for e in evs])}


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


# ── report ───────────────────────────────────────────────────────────────────
NAMES = {"A": "A · engine stop & TP1 (as now)", "S": "S · stop 25% closer", "W": "W · stop 25% wider",
         "N": "N · TP1 at 0.7× its distance", "F": "F · TP1 at least 1R"}


def _s(st: Dict) -> str:
    if not st["n"]:
        return "no trades"
    return (f"{st['n']} · avg {st['avg_r']:+.3f}R · total {st['total_r']:+.0f}R · win {st['win_pct']}% "
            f"(avg win {st['avg_win']}R / loss {st['avg_loss']}R) · stopped {st['stops']} · "
            f"max DD {st['max_dd']}R · return/DD {st['ratio']}")


def render_telegram(res: Dict) -> str:
    L = ["🛑 1D picks: stop and TP1 distance (pre-registered, 1H candles)",
         f"1D 62+ engine trades: {res['n']}, {len(res['coins'])} coins from {bt._d(res['from'])} · engine entry / "
         f"TP2 / TP3, thirds off, stop to entry after TP1, 7 days max, costs · R = each variant's own risk "
         f"(live sizes to the same $ risk) · halves split {bt._d(res['split'])}"]
    if not res["halves"]:
        return "\n".join(L + ["no trades"])
    L += [f"engine stop median {res['median_stop_pct']}% from entry · TP1 median {res['median_d1_r']}R", ""]
    for h, nm in (("older", "older half"), ("recent", "recent half")):
        e = res["halves"][h]
        L.append(f"━━ {nm}")
        for v in VARIANTS:
            mark = "" if v == "A" else (" ✅" if e["ok"][v] else " ❌")
            L.append(f"  {NAMES[v]}: {_s(e['stats'][v])}{mark}")
        L.append("")
    L.append("Verdict: " + (f"REPLACE A with {NAMES[res['adopt']]} ✅" if res["adopt"]
                            else "none beats A ❌ (keep the engine's stop and TP1)"))
    L.append(f"Rule fixed before the run: avg R ≥ A's + {GAP_R:g} AND return/DD ≥ A's, in BOTH halves. "
             "TP2 / TP3 unchanged. Coins move together.")
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="sl_tp1_test", description=__doc__.split("\n\n")[0])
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
