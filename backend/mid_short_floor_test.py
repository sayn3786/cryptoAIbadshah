"""
In the halving MID phase (6-18 months after a halving), do 1D SHORTS pay if
only the strong ones are taken? A pre-registered test (written Dec 16 2026,
before any run).

Why: halving_cycle_test found SHORT 62+ consistently worse in the mid phase
(2020: -0.29R, 2024: 0.00R per trade). The owner prefers raising the short
bar in that phase over skipping shorts. This tests which bar, if any.

THE TRADES  on every scan coin, the live 1D generate_signal (via
            tao_case_1d_test.signal_at, real Fear & Greed history): SHORTs
            at strength >= FLOOR, one per coin per 20 days for each floor;
            1:1 at 1.5 x 1D ATR(14), max 20 days, stop first, 0.13% costs.
FLOORS      62 (today), 69, 75, 80.
PHASES      halving_cycle_test.phase_of (the live boundaries). The MID phase
            of the 2020 and 2024 cycles decides; other phases are context.

Decided before running, for each raised floor (69, 75, 80), in the mid phase
of BOTH the 2020 and the 2024 cycle:
  PASS  20+ trades, the shorts average > 0R AND beat the 62 floor's average
        by >= 0.10R per trade
The answer is the LOWEST floor that passes (keeps the most trades). If none
passes: no floor rescues mid-phase shorts (skipping or halving them remain
the options). Only two cycles - a pass is suggestive, not proof.

LATE PHASE (added Dec 16 2026, before its run): `--phase late` asks the same
of the late phase (18-36 months), where halving_cycle_test's context rows
hinted higher floors did better (all cycles pooled: 62+ +0.16R -> 80+
+0.26R). Because that hint was seen first, the late rule is per cycle: a
cycle (2016 tail, 2020, 2024 so far) COUNTS when the raised floor has 20+
trades there; PASS needs 2+ counted cycles and, in EVERY one, avg R > 0 and
>= 0.10R better than the 62 floor. The lowest passing floor wins.

    python -m mid_short_floor_test --days 3400
    python -m mid_short_floor_test --days 3400 --phase late
"""
from __future__ import annotations

import sys
from typing import Callable, Dict, List, Sequence

import halving_cycle_test as hc
import reversal_1d_test as rv
import tao_case_1d_test as tc

DAY_MS = rv.DAY_MS
FLOORS = (62.0, 69.0, 75.0, 80.0)
RAISED = FLOORS[1:]
DECIDE = ("2020", "2024")
MIN_N = 20
EDGE_R = 0.10


def scan(daily: Sequence[Dict], sym: str, fg: Dict[int, int], *,
         signal_fn: Callable = tc.signal_at) -> List[Dict]:
    out, last = [], {}
    for i in range(rv.LOOKBACK - 1, len(daily)):
        window = list(daily[i - rv.LOOKBACK + 1:i + 1])
        ts = int(window[-1]["timestamp"])
        sig = signal_fn(window, sym, fg.get(ts // DAY_MS * DAY_MS)) or {}
        s = float(sig.get("strength") or 0)
        if sig.get("direction") != "SHORT" or s < FLOORS[0]:
            continue
        atr, ph = rv._atr(window), hc.phase_of(ts)
        if not atr or not ph:
            continue
        t = None
        for f in FLOORS:
            if s < f or (f in last and i - last[f] < rv.HOLD_DAYS):
                continue
            last[f] = i
            if t is None:
                t = rv.walk("SHORT", float(window[-1]["close"]), atr, daily[i + 1:])
            if t["r"] is None:
                continue
            out.append({"floor": f, "symbol": sym, "ts": ts, **ph, "r": t["r"],
                        "win": t["result"] == "target"})
    return out


def _st(rows: Sequence[Dict]) -> Dict:
    rs = [x["r"] for x in rows]
    return {"n": len(rs), "avg_r": round(sum(rs) / len(rs), 3) if rs else None,
            "win_pct": round(100 * sum(x["win"] for x in rows) / len(rows), 1) if rows else None,
            "total_r": round(sum(rs), 1)}


def summarize(evs: Sequence[Dict]) -> Dict:
    cells = {}
    for f in FLOORS:
        for c in hc.CYCLES:
            for ph in hc.PHASES:
                cells[(f, c, ph)] = _st([e for e in evs if e["floor"] == f and e["cycle"] == c
                                         and e["phase"] == ph])
    passes = {}
    for f in RAISED:
        ok = True
        for c in DECIDE:
            a, base = cells[(f, c, "mid")], cells[(FLOORS[0], c, "mid")]
            ok = ok and a["n"] >= MIN_N and (a["avg_r"] or 0) > 0 and base["avg_r"] is not None \
                and (a["avg_r"] - base["avg_r"]) >= EDGE_R
        passes[f] = ok
    best = next((f for f in RAISED if passes[f]), None)
    return {"cells": cells, "passes": passes, "best": best}


def summarize_late(evs: Sequence[Dict]) -> Dict:
    base = summarize(evs)
    cells = base["cells"]
    passes, counted = {}, {}
    for f in RAISED:
        cyc = [c for c in hc.CYCLES if cells[(f, c, "late")]["n"] >= MIN_N]
        counted[f] = len(cyc)
        passes[f] = len(cyc) >= 2 and all(
            (cells[(f, c, "late")]["avg_r"] or 0) > 0
            and cells[(FLOORS[0], c, "late")]["avg_r"] is not None
            and cells[(f, c, "late")]["avg_r"] - cells[(FLOORS[0], c, "late")]["avg_r"] >= EDGE_R
            for c in cyc)
    best = next((f for f in RAISED if passes[f]), None)
    return {"cells": cells, "passes": passes, "best": best, "counted": counted}


def render_late(res: Dict) -> str:
    s = res["summary"]
    L = ["🔒 Halving LATE phase (now): do 1D shorts pay more with a higher strength bar? "
         "(pre-registered)",
         f"{len(res['coins'])} coins · late = 18-36 months after a halving · 1:1 at 1.5 × 1D ATR · "
         "max 20 days · 0.13% costs · one per coin per 20 days per floor", "",
         "━━ LATE PHASE, per cycle (decides)"]
    for f in FLOORS:
        parts = " | ".join(f"{c}: {_s(s['cells'][(f, c, 'late')])}" for c in hc.CYCLES)
        mark = "" if f == FLOORS[0] else (f"  {'✅' if s['passes'][f] else '❌'} "
                                          f"({s['counted'][f]} cycles counted)")
        L.append(f"  SHORT {f:g}+: {parts}{mark}")
    L += ["", f"Answer: {'raise the late-phase short floor to ' + format(s['best'], 'g') + ' ✅' if s['best'] else 'no higher floor passes in every cycle ❌ (keep 62)'}",
          f"Rule fixed before the run: a cycle counts with {MIN_N}+ trades at the raised floor; PASS = "
          f"2+ cycles counted and in every one avg R > 0 and ≥ {EDGE_R:g}R better than 62; the lowest "
          "passing floor wins. The pooled hint was seen first - only the per-cycle check counts."]
    return "\n".join(L)


def _s(st: Dict) -> str:
    if not st["n"]:
        return "none"
    return f"{st['n']} · win {st['win_pct']}% · {st['avg_r']:+.2f}R"


def render_telegram(res: Dict) -> str:
    s = res["summary"]
    L = ["🔒 Halving MID phase: do 1D shorts pay with a higher strength bar? (pre-registered)",
         f"{len(res['coins'])} coins · mid = 6-18 months after a halving · 1:1 at 1.5 × 1D ATR · "
         "max 20 days · 0.13% costs · one per coin per 20 days per floor", "",
         "━━ MID PHASE (decides)"]
    for f in FLOORS:
        parts = " | ".join(f"{c}: {_s(s['cells'][(f, c, 'mid')])}" for c in DECIDE)
        mark = "" if f == FLOORS[0] else ("  ✅" if s["passes"][f] else "  ❌")
        L.append(f"  SHORT {f:g}+: {parts}{mark}")
    L += ["", "━━ Other phases (context, all cycles)"]
    for ph in ("early", "late", "pre"):
        row = []
        for f in FLOORS:
            rows = [s["cells"][(f, c, ph)] for c in hc.CYCLES]
            n = sum(r["n"] for r in rows)
            tot = sum(r["total_r"] for r in rows)
            row.append(f"{f:g}+ {n} · {tot / n:+.2f}R" if n else f"{f:g}+ none")
        L.append(f"  {ph}: " + " | ".join(row))
    L += ["", f"Answer: {'raise the mid-phase short floor to ' + format(s['best'], 'g') + ' ✅' if s['best'] else 'no floor rescues mid-phase shorts ❌ (skip or halve remain the options)'}",
          f"Rule fixed before the run: in the mid phase of BOTH 2020 and 2024, {MIN_N}+ trades, avg "
          f"R > 0 and ≥ {EDGE_R:g}R better than the 62 floor; the lowest passing floor wins. Two "
          "cycles only - suggestive, not proof."]
    return "\n".join(L)


def run(daily_by_coin: Dict[str, List[Dict]], fg: Dict[int, int], *, log=print, **kw) -> Dict:
    evs = []
    for sym, daily in daily_by_coin.items():
        evs += scan(daily, sym, fg, **kw)
        log(f"  {sym}: scanned")                         # no results in the public log
    return {"events": len(evs), "summary": summarize(evs), "coins": sorted(daily_by_coin),
            "_evs": evs}


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="mid_short_floor_test", description=__doc__.split("\n\n")[0])
    ap.add_argument("--days", type=int, default=3400)
    ap.add_argument("--telegram", action="store_true")
    ap.add_argument("--phase", choices=("mid", "late"), default="mid")
    args = ap.parse_args(argv)
    import app as appmod
    import continuation_short_confirm as cs
    import entry_exit_compare as ee
    log = lambda m: print(m, file=sys.stderr)          # noqa: E731
    try:
        fg = tc.fetch_fear_greed()
    except Exception:                                    # noqa: BLE001
        fg = {}
    daily = cs.fetch_deep({s: appmod.SYMBOLS[s] for s in appmod.SCAN_SYMBOLS}, args.days, log=log)
    res = run(daily, fg, log=log)
    if args.phase == "late":
        evs_sum = res.pop("_evs")
        res["summary"] = summarize_late(evs_sum)
        text = render_late(res)
    else:
        res.pop("_evs", None)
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
