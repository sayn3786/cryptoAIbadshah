"""
Does BTC's 4-year halving cycle change how 1D trades do, on every coin? A
pre-registered test (written Dec 16 2026, before any run).

Why: the engine scores the halving phase for BTC only (signals.py: +3 early,
+6 mid, -4 late); altcoins and the live 1D bot get no cycle factor. The
owner asked to factor the cycle in. Only ~3 cycles are in the candle data,
so each phase has happened 2-3 times: a pass here is SUGGESTIVE, not proof.

PHASES      the existing boundaries in btc_onchain._halving_phase (not fitted
            here): months since the last halving - early 0-6, mid 6-18,
            late 18-36, pre 36+. Halvings: 2016-07-09, 2020-05-11, 2024-04-20.
CYCLES      each halving's cycle on its own: "2016" (its tail, from 2018),
            "2020", "2024" (to today).

THE TRADES  on every scan coin, the live 1D generate_signal (via
            tao_case_1d_test.signal_at, real Fear & Greed history):
              LONG 62+     one per coin per 20 days
              SHORT 62+    one per coin per 20 days
              RADAR LONG   a long the day the radar first reads bottoming HIGH
                           (bottom_wait_test's NOW), one per coin per 20 days
            all 1:1 at 1.5 x 1D ATR(14), max 20 days, stop first, 0.13% costs.

THE EFFECT  for a group, phase and cycle: the phase's avg R minus the avg R of
            the same group's trades in the OTHER phases of that cycle.

Decided before running, per group and phase:
  a cycle COUNTS when the phase has 20+ trades and the rest of that cycle 20+
  CONSISTENT BETTER   2+ cycles count, the effect is >= +0.10R in every one
  CONSISTENT WORSE    2+ cycles count, the effect is <= -0.10R in every one
  otherwise           no consistent cycle effect
Coins move together inside a phase, so even a consistent result is 2-3
real observations.

    python -m halving_cycle_test --days 3400
"""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional, Sequence

import reversal_1d_test as rv
import tao_case_1d_test as tc

DAY_MS = rv.DAY_MS
FLOOR = 62.0
MIN_N = 20
EDGE_R = 0.10
HALVINGS = (("2016", datetime(2016, 7, 9, tzinfo=timezone.utc)),
            ("2020", datetime(2020, 5, 11, tzinfo=timezone.utc)),
            ("2024", datetime(2024, 4, 20, tzinfo=timezone.utc)))
PHASES = ("early", "mid", "late", "pre")
GROUPS = ("LONG 62+", "SHORT 62+", "RADAR LONG")
CYCLES = tuple(n for n, _ in HALVINGS)


def phase_of(ts: int) -> Optional[Dict]:
    t = datetime.fromtimestamp(ts / 1000, tz=timezone.utc)
    last = None
    for name, d in HALVINGS:
        if t >= d:
            last = (name, d)
    if last is None:
        return None
    months = (t - last[1]).days / 30.44
    ph = "early" if months < 6 else "mid" if months < 18 else "late" if months < 36 else "pre"
    return {"cycle": last[0], "phase": ph, "months": round(months, 1)}


def scan(daily: Sequence[Dict], sym: str, fg: Dict[int, int], *,
         signal_fn: Callable = tc.signal_at) -> List[Dict]:
    out, last, prev_high = [], {}, False
    for i in range(rv.LOOKBACK - 1, len(daily)):
        window = list(daily[i - rv.LOOKBACK + 1:i + 1])
        ts = int(window[-1]["timestamp"])
        sig = signal_fn(window, sym, fg.get(ts // DAY_MS * DAY_MS)) or {}
        rr = sig.get("reversal_radar") or {}
        high = rr.get("mode") == "bottom" and rr.get("level") == "high"
        fresh, prev_high = high and not prev_high, high
        groups = []
        d, s = sig.get("direction"), float(sig.get("strength") or 0)
        if d == "LONG" and s >= FLOOR:
            groups.append(("LONG 62+", "LONG"))
        if d == "SHORT" and s >= FLOOR:
            groups.append(("SHORT 62+", "SHORT"))
        if fresh:
            groups.append(("RADAR LONG", "LONG"))
        if not groups:
            continue
        atr = rv._atr(window)
        ph = phase_of(ts)
        if not atr or not ph:
            continue
        for g, side in groups:
            if g in last and i - last[g] < rv.HOLD_DAYS:
                continue
            last[g] = i
            t = rv.walk(side, float(window[-1]["close"]), atr, daily[i + 1:])
            if t["r"] is None:
                continue
            out.append({"group": g, "symbol": sym, "ts": ts, **ph, "r": t["r"],
                        "win": t["result"] == "target"})
    return out


def _st(rows: Sequence[Dict]) -> Dict:
    rs = [x["r"] for x in rows]
    return {"n": len(rs), "avg_r": round(sum(rs) / len(rs), 3) if rs else None,
            "win_pct": round(100 * sum(x["win"] for x in rows) / len(rows), 1) if rows else None}


def summarize(evs: Sequence[Dict]) -> Dict:
    out = {}
    for g in GROUPS:
        ge = [e for e in evs if e["group"] == g]
        per_phase = {}
        for ph in PHASES:
            cyc = {}
            for c in CYCLES:
                inn = [e for e in ge if e["cycle"] == c and e["phase"] == ph]
                rest = [e for e in ge if e["cycle"] == c and e["phase"] != ph]
                a, b = _st(inn), _st(rest)
                counts = a["n"] >= MIN_N and b["n"] >= MIN_N
                eff = round(a["avg_r"] - b["avg_r"], 3) if counts else None
                cyc[c] = {"in": a, "rest": b, "effect": eff}
            effs = [v["effect"] for v in cyc.values() if v["effect"] is not None]
            if len(effs) >= 2 and all(x >= EDGE_R for x in effs):
                ans = "CONSISTENT BETTER"
            elif len(effs) >= 2 and all(x <= -EDGE_R for x in effs):
                ans = "CONSISTENT WORSE"
            else:
                ans = "no consistent effect"
            per_phase[ph] = {"cycles": cyc, "answer": ans, "counted": len(effs)}
        out[g] = {"phases": per_phase, "all": _st(ge)}
    return out


def render_telegram(res: Dict) -> str:
    s = res["summary"]
    L = ["🌀 BTC halving cycle: does the phase change how 1D trades do, on every coin? "
         "(pre-registered)",
         f"{len(res['coins'])} coins · {res['from'][:10]} → today · phases from the live code: "
         "early 0-6 · mid 6-18 · late 18-36 · pre 36+ months after a halving",
         "1:1 at 1.5 × 1D ATR · max 20 days · 0.13% costs · effect = phase avg R minus the rest "
         "of the same cycle", ""]
    for g in GROUPS:
        a = s[g]["all"]
        L.append(f"━━ {g}  (all: {a['n']} trades · avg {a['avg_r']:+.3f}R)" if a["n"] else f"━━ {g}")
        for ph in PHASES:
            p = s[g]["phases"][ph]
            parts = []
            for c in CYCLES:
                v = p["cycles"][c]
                if not v["in"]["n"]:
                    continue
                eff = f"{v['effect']:+.2f}" if v["effect"] is not None else "n/a"
                parts.append(f"{c}: {v['in']['n']} · {v['in']['avg_r']:+.2f}R (effect {eff})")
            L.append(f"  {ph}: {p['answer']}  [{p['counted']} cycles counted]")
            if parts:
                L.append("    " + " | ".join(parts))
        L.append("")
    L.append(f"Rule fixed before the run: a cycle counts with {MIN_N}+ trades in the phase and "
             f"{MIN_N}+ in the rest of that cycle; CONSISTENT = 2+ cycles counted, effect ≥ "
             f"+{EDGE_R:g}R (or ≤ −{EDGE_R:g}R) in every one. Only ~3 cycles exist and coins move "
             "together - even a pass is suggestive, not proof.")
    return "\n".join(L)


def run(daily_by_coin: Dict[str, List[Dict]], fg: Dict[int, int], *, log=print, **kw) -> Dict:
    evs = []
    for sym, daily in daily_by_coin.items():
        evs += scan(daily, sym, fg, **kw)
        log(f"  {sym}: scanned")                         # no results in the public log
    import scalp_baseline as sb
    first = min((e["ts"] for e in evs), default=0)
    return {"events": len(evs), "summary": summarize(evs), "coins": sorted(daily_by_coin),
            "from": sb.sc._iso(first)}


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="halving_cycle_test", description=__doc__.split("\n\n")[0])
    ap.add_argument("--days", type=int, default=3400)
    ap.add_argument("--telegram", action="store_true")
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
