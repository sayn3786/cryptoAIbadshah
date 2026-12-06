"""
Close the 1D pick fully at TP1 only in a weak market? A pre-registered test
(written Dec 6 2026, before any run).

Why: tp1_only_test found that closing everything at TP1 (O) beat the thirds
(A) by +0.049R per trade in the older, choppy half (Jan - Sep 2025) but lost
0.013R in the recent, trending half. So: use O only when the market looks
weak, A otherwise. The weak-market read must be known when the trade opens.

The trades: tp1_only_test's population (every 1D signal at strength >= 62,
all scan coins, one per coin per direction per 7 days, engine entry / stop /
targets, stop to entry after TP1, 7 days max, 1H candles, 0.13% costs).
Each trade takes A's or O's result, by a switch read at the signal's close:
  A   always thirds (as now)
  O   always everything at TP1 (context only, not a candidate)
  B   BTC: O when BTC's 1D close is below its 50-day EMA, else A
  D   against BTC's trend: O for a LONG while BTC is below its 1D 50 EMA or
      a SHORT while it is above, else A (trades WITH BTC's trend keep the
      runners - a weak BTC is a tailwind for shorts; added before any result)
  K   the book itself: O when the last 30 trades that CLOSED before this one
      opened averaged below 0R (with A's rule), else A (A until 30 have closed)
Hourly history reaches ~2.5 years: OLDER and RECENT halves of the signals
(split at the middle signal).

A SWITCH REPLACES A only if: in BOTH halves its average R per trade is >= A's
AND its return / max drawdown is >= A's, AND over the whole period its
average R is >= A's + 0.03. Of those that pass, the one with the higher
whole-period average R. Coins move together, so treat a borderline pass with
care.

Before the real run: a dry run on random-walk prices with random signals
(no edge by construction) - a switch must not pass there more than by chance.

    python -m tp1_weak_test --h1-days 900
    python -m tp1_weak_test --dry-run 20
"""
from __future__ import annotations

import bisect
import sys
from typing import Dict, List, Optional, Sequence

import be_rule_test as bt
import sl_tp1_test as sp
import tp1_only_test as to
import tp_ladder_test as tl

DAY_MS, HOUR_MS = bt.DAY_MS, bt.HOUR_MS
SWITCHES = ("B", "D", "K")
SHOWN = ("A", "O", "B", "D", "K")
GAP_R = 0.03
EMA_N = 50
BOOK_N = 30


def ema_series(closes: Sequence[float], n: int = EMA_N) -> List[Optional[float]]:
    out, e, k = [], None, 2 / (n + 1)
    for i, c in enumerate(closes):
        if i + 1 < n:
            out.append(None)
            continue
        e = sum(closes[:n]) / n if e is None else e + k * (c - e)
        out.append(e)
    return out


def btc_weak(btc_daily: Sequence[Dict]):
    """ts of a daily candle -> True if that close is below the 50-day EMA (None: not enough history)."""
    closes = [float(b["close"]) for b in btc_daily]
    em = ema_series(closes)
    return {int(b["timestamp"]): (None if em[i] is None else closes[i] < em[i]) for i, b in enumerate(btc_daily)}


def _close_ms(e: Dict) -> int:
    return e["ts"] + DAY_MS + e["A"]["hours"] * HOUR_MS


def apply_switches(evs: List[Dict], weak: Dict[int, Optional[bool]]) -> List[Dict]:
    evs = sorted(evs, key=lambda e: e["ts"])
    closed = sorted((_close_ms(e), e["A"]["r"]) for e in evs if "r" in e["A"])
    times = [t for t, _ in closed]
    for e in evs:
        w = weak.get(e["ts"])
        e["B"] = e["O"] if w else e["A"]
        against = w is not None and ((e["direction"] == "LONG") == bool(w))
        e["D"] = e["O"] if against else e["A"]
        j = bisect.bisect_left(times, e["ts"] + DAY_MS)      # closed before this trade could open
        last = [r for _, r in closed[max(0, j - BOOK_N):j]]
        e["K"] = e["O"] if len(last) >= BOOK_N and sum(last) / len(last) < 0 else e["A"]
        e["weak_b"], e["weak_d"], e["weak_k"] = e["B"] is e["O"], e["D"] is e["O"], e["K"] is e["O"]
    return evs


def half_eval(evs: Sequence[Dict]) -> Dict:
    st = {v: {**bt.stats(evs, v), **sp.wl(evs, v)} for v in SHOWN}
    a = st["A"]
    ok = {v: bool(st[v]["avg_r"] is not None and a["avg_r"] is not None and st[v]["avg_r"] >= a["avg_r"]
                  and st[v]["ratio"] is not None and (a["ratio"] is None or st[v]["ratio"] >= a["ratio"]))
          for v in SWITCHES}
    on = {v: round(100 * sum(e[f"weak_{v.lower()}"] for e in evs) / len(evs), 1) if evs else None
          for v in SWITCHES}
    return {"stats": st, "ok": ok, "on_pct": on}


def judge(evs: List[Dict]) -> Dict:
    if not evs:
        return {"halves": {}, "adopt": None, "coins": [], "split": None, "from": None, "n": 0}
    ts = sorted(e["ts"] for e in evs)
    split = ts[len(ts) // 2]
    halves = {"older": half_eval([e for e in evs if e["ts"] < split]),
              "recent": half_eval([e for e in evs if e["ts"] >= split])}
    whole = {v: bt.stats(evs, v) for v in SHOWN}
    gap = {v: bool(whole[v]["avg_r"] is not None and whole["A"]["avg_r"] is not None
                   and whole[v]["avg_r"] >= whole["A"]["avg_r"] + GAP_R) for v in SWITCHES}
    passed = [v for v in SWITCHES if gap[v] and all(halves[h]["ok"][v] for h in halves)]
    adopt = max(passed, key=lambda v: whole[v]["avg_r"]) if passed else None
    return {"halves": halves, "whole": whole, "gap": gap, "adopt": adopt,
            "coins": sorted({e["symbol"] for e in evs}), "split": split, "from": ts[0], "n": len(evs)}


def run(series: Dict[str, Dict[str, List[Dict]]], fg: Dict[int, int], *, log=print, btc_key: str = "BTC",
        **kw) -> Dict:
    evs = []
    for sym, s in series.items():
        evs += to.scan(s["1H"], s["1D"], sym, fg, **kw)
        log(f"  {sym}: scanned")                         # no results in the public log
    key = btc_key if btc_key in series else next(iter(series), None)
    weak = btc_weak(series[key]["1D"]) if key else {}
    return judge(apply_switches(evs, weak))


def dry_run(n: int = 20) -> Dict:
    passes = {v: 0 for v in SWITCHES}
    for s in range(n):
        res = run(tl.simulate(s), {}, log=lambda m: None, signal_fn=tl.random_signal(s))
        for v in passes:
            passes[v] += bool(res["halves"]) and res["gap"][v] and all(res["halves"][h]["ok"][v]
                                                                       for h in res["halves"])
    return {"runs": n, "passes": passes}


NAMES = {"A": "A · thirds always (as now)", "O": "O · everything at TP1 always (context)",
         "B": "B · TP1-only when BTC < 1D 50 EMA",
         "D": "D · TP1-only when the trade goes against BTC's 50 EMA trend", "K": "K · TP1-only when the last 30 trades < 0R"}


def render_telegram(res: Dict) -> str:
    L = ["🌧 1D picks: everything at TP1 only in a weak market? (pre-registered, 1H candles)",
         f"1D 62+ engine trades: {res['n']}, {len(res['coins'])} coins from {bt._d(res['from'])} · engine entry / "
         f"stop / targets, stop to entry after TP1, 7 days max, costs · halves split {bt._d(res['split'])}"]
    if not res["halves"]:
        return "\n".join(L + ["no trades"])
    L.append("")
    for h, nm in (("older", "older half"), ("recent", "recent half")):
        e = res["halves"][h]
        L.append(f"━━ {nm} · TP1-only on: BTC switch {e['on_pct']['B']}% of trades, against-BTC {e['on_pct']['D']}%, book switch {e['on_pct']['K']}%")
        for v in SHOWN:
            mark = (" ✅" if e["ok"][v] else " ❌") if v in SWITCHES else ""
            L.append(f"  {NAMES[v]}: {sp._s(e['stats'][v])}{mark}")
        L.append("")
    w = res["whole"]
    L.append("━━ whole period")
    for v in SHOWN:
        mark = (" ✅" if res["gap"][v] else " ❌") if v in SWITCHES else ""
        L.append(f"  {NAMES[v]}: avg {w[v]['avg_r']:+.3f}R · total {w[v]['total_r']:+.0f}R · "
                 f"max DD {w[v]['max_dd']}R · return/DD {w[v]['ratio']}{mark}")
    L.append("")
    L.append("Verdict: " + (f"REPLACE A with {NAMES[res['adopt']]} ✅" if res["adopt"]
                            else "no switch beats A ❌ (keep a third at each target)"))
    L.append(f"Rule fixed before the run: in BOTH halves avg R ≥ A's AND return/DD ≥ A's, AND over the whole "
             f"period avg R ≥ A's + {GAP_R:g}. Coins move together.")
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="tp1_weak_test", description=__doc__.split("\n\n")[0])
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
    import tao_case_1d_test as tc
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
