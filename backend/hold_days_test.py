"""
How long should a 1D trade be held? A pre-registered test (written Dec 14
2026, before any run).

Why (owner): the live book closes a trade at market after 7 days. That limit
was a design choice (Nov 25, PR #482), never tested against other lengths -
and we do not know how many days the trades take to reach their targets.

The trades: exit8h_recheck_test's population - every 1D signal at strength
>= 62, all scan coins, one per coin per direction per 7 days, the engine's
entry (filled within 24 hours) / stop / targets, thirds off, stop to entry
after TP1, half15 fast-drop exit, the 8H early exit (close all, as live),
costs - walked on 15-MINUTE candles. Only the maximum hold differs:
  D5    closed at market 5 days after the fill
  D7    7 days (as live)
  D10   10 days
  D14   14 days
A trade counts only when all four have their full history.
Halves: OLDER / RECENT signals.

Context (no verdict): days from the fill to TP1 / TP2 / TP3 (median, 75th and
90th percentile) for the trades that reach them within 14 days; how many D7
trades are still open at day 7, and what those same trades go on to do with 14.

ANOTHER LENGTH REPLACES D7 only if, in BOTH halves: its avg R per trade is >=
D7's + 0.03 AND the paired per-trade difference vs D7 has t >= 2. If several
pass, the one with the better worse-half avg R is named. Coins move together,
so treat a borderline pass with care.

Before the real run: a dry run on random-walk prices with random signals.

    python -m hold_days_test --days 900
    python -m hold_days_test --dry-run 10
"""
from __future__ import annotations

import sys
from typing import Dict, List, Optional, Sequence

import be_rule_test as bt
import exit8h_recheck_test as er
import shock_15m_test as s15

PER_DAY = 96
HOLDS = {"D5": 5 * PER_DAY, "D7": 7 * PER_DAY, "D10": 10 * PER_DAY, "D14": 14 * PER_DAY}
BASE = "D7"
GAP_R, MIN_T = 0.03, 2.0


def _pct(xs: Sequence[float], q: float) -> Optional[float]:
    if not xs:
        return None
    ys = sorted(xs)
    return round(ys[min(len(ys) - 1, int(q * (len(ys) - 1) + 0.5))], 1)


def timing(evs: Sequence[Dict]) -> Dict:
    """Days from the fill to each target, from the 14-day walk."""
    filled = [e["D14"] for e in evs if "r" in e["D14"]]
    out = {"filled": len(filled)}
    for i, name in enumerate(("tp1", "tp2", "tp3")):
        days = [(w["tp_bars"][i] - w["fill_bars"]) / PER_DAY for w in filled if len(w.get("tp_bars") or []) > i]
        out[name] = {"n": len(days), "pct": round(100 * len(days) / len(filled), 1) if filled else None,
                     "p50": _pct(days, 0.5), "p75": _pct(days, 0.75), "p90": _pct(days, 0.9)}
    open7 = [e for e in evs if e[BASE].get("result") == "expired"]
    out["open_at_7"] = {"n": len(open7), "pct": round(100 * len(open7) / len(filled), 1) if filled else None,
                        "avg_r_7": round(sum(e[BASE]["r"] for e in open7) / len(open7), 3) if open7 else None,
                        "avg_r_14": round(sum(e["D14"]["r"] for e in open7) / len(open7), 3) if open7 else None}
    return out


def half_eval(evs: Sequence[Dict]) -> Dict:
    st = {v: s15.stats(evs, v) for v in HOLDS}
    tt = {v: s15.paired_t(evs, v, base=BASE) for v in HOLDS if v != BASE}
    base = st[BASE]["avg_r"]
    ok = {v: bool(st[v]["avg_r"] is not None and base is not None and st[v]["avg_r"] >= base + GAP_R
                  and tt[v] is not None and tt[v] >= MIN_T) for v in tt}
    return {"stats": st, "t": tt, "ok": ok, "timing": timing(evs)}


def judge(evs: List[Dict]) -> Dict:
    if not evs:
        return {"halves": {}, "adopt": None, "coins": [], "split": None, "from": None, "n": 0, "timing": {}}
    ts = sorted(e["ts"] for e in evs)
    split = ts[len(ts) // 2]
    halves = {"older": half_eval([e for e in evs if e["ts"] < split]),
              "recent": half_eval([e for e in evs if e["ts"] >= split])}
    passed = [v for v in HOLDS if v != BASE and all(h["ok"][v] for h in halves.values())]
    adopt = max(passed, key=lambda v: min(h["stats"][v]["avg_r"] for h in halves.values())) if passed else None
    return {"halves": halves, "adopt": adopt, "coins": sorted({e["symbol"] for e in evs}), "split": split,
            "from": ts[0], "n": len(evs), "timing": timing(evs)}


def scan(m15, sym, fg, **k) -> List[Dict]:
    return er.scan(m15, sym, fg, holds=HOLDS, **k)


def dry_run(n: int = 10) -> Dict:
    import tp_ladder_test as tl
    passes = {v: 0 for v in HOLDS if v != BASE}
    for s in range(n):
        evs = []
        for sym, m15 in s15.simulate15(s).items():
            evs += scan(m15, sym, {}, signal_fn=tl.random_signal(s), h8_fn=er.random_h8(s))
        res = judge(evs)
        for v in passes:
            passes[v] += bool(res["halves"]) and all(h["ok"][v] for h in res["halves"].values())
    return {"runs": n, "passes": passes}


NAMES = {"D5": "D5 · 5 days", "D7": "D7 · 7 days (as live)", "D10": "D10 · 10 days", "D14": "D14 · 14 days"}


def _s(st: Dict) -> str:
    if not st["n"]:
        return "no trades"
    return (f"{st['n']} · avg {st['avg_r']:+.3f}R · total {st['total_r']:+.0f}R · avg loss {st['avg_loss']}R · "
            f"full losses {st['full_loss_pct']}% · max DD {st['max_dd']}R")


def _t(tm: Dict) -> List[str]:
    if not tm.get("filled"):
        return ["  no filled trades"]
    L = []
    for name in ("tp1", "tp2", "tp3"):
        x = tm[name]
        L.append(f"  {name.upper()}: reached by {x['pct']}% within 14 days" + (
            f" · days from the fill: median {x['p50']} · 75% by {x['p75']} · 90% by {x['p90']}" if x["n"] else ""))
    o = tm["open_at_7"]
    L.append(f"  still open at day 7: {o['n']} ({o['pct']}%) · their avg R closed at 7 days {o['avg_r_7']} · "
             f"the same trades held to 14 days {o['avg_r_14']}")
    return L


def render_telegram(res: Dict) -> str:
    L = ["⏳ How long to hold a 1D trade (pre-registered, 15m candles)",
         f"1D 62+ engine trades: {res['n']}, {len(res['coins'])} coins from {bt._d(res['from'])} · as live: engine "
         f"levels, thirds, stop to entry after TP1, half15, 8H exit, costs · only the max hold differs · halves "
         f"split {bt._d(res['split'])}"]
    if not res["halves"]:
        return "\n".join(L + ["no trades"])
    L += ["", "━━ time to the targets (all trades, 14-day walk)"] + _t(res["timing"]) + [""]
    for h, nm in (("older", "older half"), ("recent", "recent half")):
        e = res["halves"][h]
        L.append(f"━━ {nm}")
        for v in HOLDS:
            mark = "" if v == BASE else (f" · vs D7 t {e['t'][v]}" + (" ✅" if e["ok"][v] else " ❌"))
            L.append(f"  {NAMES[v]}: {_s(e['stats'][v])}{mark}")
        o = e["timing"]["open_at_7"]
        L.append(f"  open at day 7: {o['n']} · closed at 7 → {o['avg_r_7']}R avg · held to 14 → {o['avg_r_14']}R avg")
        L.append("")
    L.append("Verdict: " + (f"CHANGE the hold to {NAMES[res['adopt']]} ✅" if res["adopt"]
                            else "keep 7 days ❌"))
    L.append(f"Rule fixed before the run, in BOTH halves: avg R ≥ D7's + {GAP_R:g} AND paired t ≥ {MIN_T:g} vs D7. "
             "Coins move together.")
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="hold_days_test", description=__doc__.split("\n\n")[0])
    ap.add_argument("--days", type=int, default=900)
    ap.add_argument("--telegram", action="store_true")
    ap.add_argument("--dry-run", type=int, default=0)
    args = ap.parse_args(argv)
    if args.dry_run:
        print(dry_run(args.dry_run))
        return 0
    import app as appmod
    import entry_exit_compare as ee
    import scalp_compare as sc
    import tao_case_1d_test as tc
    log = lambda m: print(m, file=sys.stderr)          # noqa: E731
    try:
        fg = tc.fetch_fear_greed()
    except Exception:                                    # noqa: BLE001
        fg = {}
    evs = []
    for sym in appmod.SCAN_SYMBOLS:                      # one coin at a time: 15m history is large
        got = sc.fetch_15m({sym: appmod.SYMBOLS[sym]}, args.days + 45, log=log)
        if sym in got:
            evs += scan(got[sym], sym, fg)
        log(f"  {sym}: scanned")                         # no results in the public log
    res = judge(evs)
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
