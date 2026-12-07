"""
When to trade the 1D picks: three filters in one pre-registered test
(written Dec 7 2026, before any run).

Why: exits are settled (seven tests); the 1D result swings by period (-0.029R
vs +0.091R per trade). Defensive ideas helped in the weak period and cost in
the good one. These three try to tell the periods apart, each read only from
what was known at the pick's daily close:
  E  equity curve: the book's own last 30 picks that CLOSED before this one
     opened (A's result) - trade only while their average R is >= 0 (fewer
     than 30 closed: trade)
  B  breadth: the share of scan coins whose daily close is above their own
     50-day EMA - LONGs only when >= 50%, SHORTs only when < 50% (fewer than
     10 coins with a read: trade)
  R  short-term reversal: each coin's 7-day return ranked across coins - no
     LONG on a top-20% gainer, no SHORT on a bottom-20% loser (don't chase an
     extreme week; fewer than 10 coins: trade)
  A  every pick (as now)

The trades: tp1_only_test's population - every 1D signal at strength >= 62,
all scan coins, one per coin per direction per 7 days, the engine's entry
(filled within 24 hours) / stop / targets, thirds off, stop to entry after
TP1, 7 days max, 1H candles, 0.13% costs; A's result. Halves: OLDER / RECENT
signals (split at the middle signal).

Three filters at once, so the bar is STRICTER than single tests. A FILTER IS
ADDED only if, in BOTH halves: its average R per trade is >= A's + 0.05 AND
its return / max drawdown is >= A's AND it keeps >= 30% of the trades AND
random subsets of the same size (100 draws) reach its average R in <= 5% of
draws. Of those that pass, the one with the higher worse-half average R.
Context: the dropped picks' average R. Coins move together, so treat a
borderline pass with care.

Before the real run: a dry run on random-walk prices with random signals
(no edge by construction) - a filter must not pass there more than by chance.

    python -m regime_combo_test --h1-days 900
    python -m regime_combo_test --dry-run 20
"""
from __future__ import annotations

import bisect
import random
import sys
from typing import Dict, List, Optional, Sequence

import be_rule_test as bt
import sl_tp1_test as sp
import tp1_only_test as to
import tp_ladder_test as tl

DAY_MS, HOUR_MS = bt.DAY_MS, bt.HOUR_MS
FILTERS = ("E", "B", "R")
BOOK_N, EMA_N, REV_D, REV_CUT, MIN_COINS = 30, 50, 7, 0.20, 10
GAP_R, MIN_KEEP, MAX_RANDOM_PCT, DRAWS = 0.05, 0.30, 5, 100


def _ema_flags(closes: Sequence[float]) -> List[Optional[bool]]:
    out, e, k = [], None, 2 / (EMA_N + 1)
    for i, c in enumerate(closes):
        if i + 1 < EMA_N:
            out.append(None)
            continue
        e = sum(closes[:EMA_N]) / EMA_N if e is None else e + k * (c - e)
        out.append(c > e)
    return out


def breadth(series: Dict[str, Dict[str, List[Dict]]]) -> Dict[int, float]:
    """daily candle ts -> share of coins above their 50-day EMA (days with >= MIN_COINS reads)."""
    per: Dict[int, List[bool]] = {}
    for v in series.values():
        d = v["1D"]
        for c, f in zip(d, _ema_flags([float(x["close"]) for x in d])):
            if f is not None:
                per.setdefault(int(c["timestamp"]), []).append(f)
    return {t: sum(fs) / len(fs) for t, fs in per.items() if len(fs) >= MIN_COINS}


def week_ranks(series: Dict[str, Dict[str, List[Dict]]]) -> Dict[int, Dict[str, float]]:
    """daily candle ts -> {symbol: percentile of its 7-day return} (0 = worst week)."""
    closes = {s: {int(b["timestamp"]): float(b["close"]) for b in v["1D"]} for s, v in series.items()}
    out = {}
    for t in sorted({t for c in closes.values() for t in c}):
        ret = {s: c[t] / c[t - REV_D * DAY_MS] - 1 for s, c in closes.items()
               if c.get(t) and c.get(t - REV_D * DAY_MS)}
        if len(ret) < MIN_COINS:
            continue
        order = sorted(ret, key=lambda s: ret[s])
        n = len(order)
        out[t] = {s: i / (n - 1) for i, s in enumerate(order)}
    return out


def equity_ok(evs: List[Dict]) -> Dict[int, bool]:
    """id(event) -> the last BOOK_N picks closed before it opened averaged >= 0R (or too few)."""
    closed = sorted((e["ts"] + DAY_MS + e["A"]["hours"] * HOUR_MS, e["A"]["r"]) for e in evs if "r" in e["A"])
    times = [t for t, _ in closed]
    out = {}
    for e in evs:
        j = bisect.bisect_left(times, e["ts"] + DAY_MS)
        last = [r for _, r in closed[max(0, j - BOOK_N):j]]
        out[id(e)] = len(last) < BOOK_N or sum(last) / len(last) >= 0
    return out


def tag(evs: List[Dict], br: Dict[int, float], wr: Dict[int, Dict[str, float]]) -> List[Dict]:
    eq = equity_ok(evs)
    for e in evs:
        long = e["direction"] == "LONG"
        b = br.get(e["ts"])
        w = (wr.get(e["ts"]) or {}).get(e["symbol"])
        e["keep"] = {"E": eq[id(e)],
                     "B": True if b is None else (b >= 0.5 if long else b < 0.5),
                     "R": True if w is None else (w < 1 - REV_CUT if long else w > REV_CUT)}
    return evs


def half_eval(evs: Sequence[Dict], seed: int) -> Dict:
    a = {**bt.stats(evs, "A"), **sp.wl(evs, "A")}
    st, ok, dropped, rnd = {"A": a}, {}, {}, {}
    for f in FILTERS:
        kept = [e for e in evs if e["keep"][f]]
        gone = [e for e in evs if not e["keep"][f]]
        s = {**bt.stats(kept, "A"), **sp.wl(kept, "A")}
        st[f] = s
        dropped[f] = bt.stats(gone, "A")["avg_r"] if gone else None
        r = random.Random(f"{seed}:{f}")
        beat = 0
        for _ in range(DRAWS):
            ra = bt.stats(r.sample(list(evs), len(kept)), "A")["avg_r"]
            beat += ra is not None and s["avg_r"] is not None and ra >= s["avg_r"]
        rnd[f] = round(100 * beat / DRAWS)
        ok[f] = bool(s["avg_r"] is not None and a["avg_r"] is not None and s["avg_r"] >= a["avg_r"] + GAP_R
                     and s["ratio"] is not None and (a["ratio"] is None or s["ratio"] >= a["ratio"])
                     and len(kept) >= MIN_KEEP * len(evs) and rnd[f] <= MAX_RANDOM_PCT)
    return {"stats": st, "ok": ok, "dropped_avg_r": dropped, "random_beats_pct": rnd}


def judge(evs: List[Dict]) -> Dict:
    if not evs:
        return {"halves": {}, "adopt": None, "coins": [], "split": None, "from": None, "n": 0}
    ts = sorted(e["ts"] for e in evs)
    split = ts[len(ts) // 2]
    halves = {"older": half_eval([e for e in evs if e["ts"] < split], 1),
              "recent": half_eval([e for e in evs if e["ts"] >= split], 2)}
    passed = [f for f in FILTERS if all(h["ok"][f] for h in halves.values())]
    adopt = max(passed, key=lambda f: min(h["stats"][f]["avg_r"] for h in halves.values())) if passed else None
    return {"halves": halves, "adopt": adopt, "coins": sorted({e["symbol"] for e in evs}), "split": split,
            "from": ts[0], "n": len(evs)}


def run(series: Dict[str, Dict[str, List[Dict]]], fg: Dict[int, int], *, log=print, **kw) -> Dict:
    evs = []
    for sym, s in series.items():
        evs += to.scan(s["1H"], s["1D"], sym, fg, **kw)
        log(f"  {sym}: scanned")                         # no results in the public log
    return judge(tag(evs, breadth(series), week_ranks(series)))


def dry_run(n: int = 20) -> Dict:
    passes = {f: 0 for f in FILTERS}
    for s in range(n):
        res = run(tl.simulate(s, coins=12), {}, log=lambda m: None, signal_fn=tl.random_signal(s))
        for f in passes:
            passes[f] += bool(res["halves"]) and all(h["ok"][f] for h in res["halves"].values())
    return {"runs": n, "passes": passes}


NAMES = {"A": "A · every pick (as now)", "E": "E · only while the last 30 closed picks ≥ 0R",
         "B": "B · breadth: LONG when ≥ 50% of coins above their 50 EMA, SHORT when below",
         "R": "R · no LONG on a top-20% week, no SHORT on a bottom-20% week"}


def render_telegram(res: Dict) -> str:
    L = ["🧭 When to trade the 1D picks: equity curve / breadth / short-term reversal (pre-registered)",
         f"1D 62+ engine trades: {res['n']}, {len(res['coins'])} coins from {bt._d(res['from'])} · as live: engine "
         f"levels, thirds, stop to entry after TP1, 7 days max, costs · halves split {bt._d(res['split'])}"]
    if not res["halves"]:
        return "\n".join(L + ["no trades"])
    L.append("")
    for h, nm in (("older", "older half"), ("recent", "recent half")):
        e = res["halves"][h]
        L.append(f"━━ {nm}")
        L.append(f"  {NAMES['A']}: {sp._s(e['stats']['A'])}")
        for f in FILTERS:
            d = e["dropped_avg_r"][f]
            L.append(f"  {NAMES[f]}: {sp._s(e['stats'][f])} · dropped picks avg "
                     f"{'-' if d is None else f'{d:+.3f}R'} · random same-size beats it {e['random_beats_pct'][f]}%"
                     + (" ✅" if e["ok"][f] else " ❌"))
        L.append("")
    L.append("Verdict: " + (f"ADD {NAMES[res['adopt']]} ✅" if res["adopt"] else "no filter beats A ❌ (trade every pick)"))
    L.append(f"Rule fixed before the run (stricter: 3 filters at once): avg R ≥ A's + {GAP_R:g} AND return/DD ≥ "
             f"A's AND keeps ≥ {int(MIN_KEEP * 100)}% AND random same-size subsets reach it in ≤ {MAX_RANDOM_PCT}% "
             "of draws, in BOTH halves. Coins move together.")
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="regime_combo_test", description=__doc__.split("\n\n")[0])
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
