"""
Trade the 1D picks only in line with relative strength across coins? A
pre-registered test (written Dec 6 2026, before any run).

Why: exits are settled (six tests kept them); the 1D result swings by period
(-0.029R vs +0.091R per trade). Relative strength across coins (strong coins
keep leading, weak ones keep lagging) is one of the better-documented effects
in crypto and has not been tried here.

The trades: tp1_only_test's / be_rule_test's population - every 1D signal at
strength >= 62 (tao_case_1d_test.signal_at on UTC days built from 1H candles
+ Fear & Greed), all scan coins, one per coin per direction per 7 days, the
engine's entry (filled within 24 hours) / stop / targets, thirds off, stop to
entry after TP1, 7 days max, 1H candles, 0.13% costs; A's result (as now).

RELATIVE STRENGTH (read at the signal's daily close, nothing later): each
coin's 30-day return minus BTC's; every coin with 30 days of history that
day is ranked (BTC itself at 0), percentile 0 (weakest) .. 1 (strongest).
Days with fewer than 10 ranked coins: the pick stays (no read).
  A   every pick (as now)
  H   half: LONGs only in the top half, SHORTs only in the bottom half
  T   thirds: LONGs only in the top third, SHORTs only in the bottom third
Hourly history reaches ~2.5 years: OLDER and RECENT halves of the signals.

A FILTER REPLACES A only if, in BOTH halves: its average R per trade is
>= A's + 0.03 AND its return / max drawdown is >= A's AND it keeps >= 30% of
A's trades AND random subsets of the same size (50 draws) reach its average R
in <= 10% of draws (added after the first dry run passed 10-15% of noise runs,
before any real data). Of those that pass, the one with the higher worse-half
average R. Context: the dropped picks' average R. Coins move together, so treat
a borderline pass with care.

Before the real run: a dry run on random-walk prices with random signals
(no edge by construction) - a filter must not pass there more than by chance.

    python -m rs_1d_test --h1-days 900
    python -m rs_1d_test --dry-run 20
"""
from __future__ import annotations

import bisect
import random
import sys
from typing import Dict, List, Optional, Sequence

import be_rule_test as bt
import tp1_only_test as to
import tp_ladder_test as tl

DAY_MS = bt.DAY_MS
LOOK_D = 30
MIN_COINS = 10
FILTERS = ("H", "T")
CUT = {"H": 0.5, "T": 1 / 3}
GAP_R, MIN_KEEP, MAX_RANDOM_PCT = 0.03, 0.30, 10
RANDOM_DRAWS = 50


def ranks(series: Dict[str, Dict[str, List[Dict]]], btc_key: str = "BTC") -> Dict[int, Dict[str, float]]:
    """daily candle ts -> {symbol: percentile of (30d return - BTC's)} (days with >= MIN_COINS)."""
    closes = {s: {int(b["timestamp"]): float(b["close"]) for b in v["1D"]} for s, v in series.items()}
    btc = closes.get(btc_key) or {}
    days = sorted({t for c in closes.values() for t in c})
    out = {}
    for t in days:
        b0, b1 = btc.get(t - LOOK_D * DAY_MS), btc.get(t)
        bret = (b1 / b0 - 1) if b0 and b1 else None
        rel = {}
        for s, c in closes.items():
            p0, p1 = c.get(t - LOOK_D * DAY_MS), c.get(t)
            if p0 and p1:
                rel[s] = (p1 / p0 - 1) - (bret if bret is not None else 0.0)
        if len(rel) < MIN_COINS:
            continue
        order = sorted(rel, key=lambda s: rel[s])
        n = len(order)
        out[t] = {s: (i / (n - 1) if n > 1 else 0.5) for i, s in enumerate(order)}
    return out


def keep(e: Dict, rk: Dict[int, Dict[str, float]], f: str) -> bool:
    day = rk.get(e["ts"])
    if day is None or e["symbol"] not in day:
        return True                                     # no read: the pick stays
    p = day[e["symbol"]]
    return p >= 1 - CUT[f] if e["direction"] == "LONG" else p <= CUT[f]


def _stats(evs: Sequence[Dict]) -> Dict:
    return {**bt.stats(evs, "A"), **_wl(evs)}


def _wl(evs):
    import sl_tp1_test as sp
    return sp.wl(evs, "A")


def half_eval(evs: Sequence[Dict], rk, seed: int = 0) -> Dict:
    a = _stats(evs)
    st, ok, dropped, rnd = {"A": a}, {}, {}, {}
    for f in FILTERS:
        kept = [e for e in evs if keep(e, rk, f)]
        gone = [e for e in evs if not keep(e, rk, f)]
        s = _stats(kept)
        st[f] = s
        dropped[f] = bt.stats(gone, "A")["avg_r"] if gone else None
        ok[f] = bool(s["avg_r"] is not None and a["avg_r"] is not None and s["avg_r"] >= a["avg_r"] + GAP_R
                     and s["ratio"] is not None and (a["ratio"] is None or s["ratio"] >= a["ratio"])
                     and len(kept) >= MIN_KEEP * len(evs))
        r = random.Random(f"{seed}:{f}")
        beat = 0
        for _ in range(RANDOM_DRAWS):
            pick = r.sample(list(evs), len(kept)) if len(kept) <= len(evs) else list(evs)
            ra = bt.stats(pick, "A")["avg_r"]
            beat += ra is not None and s["avg_r"] is not None and ra >= s["avg_r"]
        rnd[f] = round(100 * beat / RANDOM_DRAWS)
        ok[f] = ok[f] and rnd[f] <= MAX_RANDOM_PCT
    return {"stats": st, "ok": ok, "dropped_avg_r": dropped, "random_beats_pct": rnd}


def judge(evs: List[Dict], rk) -> Dict:
    if not evs:
        return {"halves": {}, "adopt": None, "coins": [], "split": None, "from": None, "n": 0}
    ts = sorted(e["ts"] for e in evs)
    split = ts[len(ts) // 2]
    halves = {"older": half_eval([e for e in evs if e["ts"] < split], rk, 1),
              "recent": half_eval([e for e in evs if e["ts"] >= split], rk, 2)}
    passed = [f for f in FILTERS if all(halves[h]["ok"][f] for h in halves)]
    adopt = max(passed, key=lambda f: min(halves[h]["stats"][f]["avg_r"] for h in halves)) if passed else None
    read = sum(1 for e in evs if rk.get(e["ts"]) and e["symbol"] in rk[e["ts"]])
    return {"halves": halves, "adopt": adopt, "coins": sorted({e["symbol"] for e in evs}), "split": split,
            "from": ts[0], "n": len(evs), "read_pct": round(100 * read / len(evs), 1)}


def run(series: Dict[str, Dict[str, List[Dict]]], fg: Dict[int, int], *, log=print, btc_key: str = "BTC",
        **kw) -> Dict:
    evs = []
    for sym, s in series.items():
        evs += to.scan(s["1H"], s["1D"], sym, fg, **kw)
        log(f"  {sym}: scanned")                         # no results in the public log
    key = btc_key if btc_key in series else next(iter(series), None)
    return judge(evs, ranks(series, key) if key else {})


def dry_run(n: int = 20) -> Dict:
    passes = {f: 0 for f in FILTERS}
    for s in range(n):
        res = run(tl.simulate(s), {}, log=lambda m: None, signal_fn=tl.random_signal(s))
        for f in passes:
            passes[f] += bool(res["halves"]) and all(res["halves"][h]["ok"][f] for h in res["halves"])
    return {"runs": n, "passes": passes}


NAMES = {"A": "A · every pick (as now)", "H": "H · LONG top half / SHORT bottom half",
         "T": "T · LONG top third / SHORT bottom third"}


def render_telegram(res: Dict) -> str:
    import sl_tp1_test as sp
    L = ["💪 1D picks only with relative strength across coins? (pre-registered, 1H candles)",
         f"1D 62+ engine trades: {res['n']}, {len(res['coins'])} coins from {bt._d(res['from'])} · as live: engine "
         f"levels, thirds, stop to entry after TP1, 7 days max, costs · strength = 30-day return vs BTC, ranked "
         f"across coins at the close (read on {res.get('read_pct')}% of picks) · halves split {bt._d(res['split'])}"]
    if not res["halves"]:
        return "\n".join(L + ["no trades"])
    L.append("")
    for h, nm in (("older", "older half"), ("recent", "recent half")):
        e = res["halves"][h]
        L.append(f"━━ {nm}")
        for f in ("A",) + FILTERS:
            if f == "A":
                L.append(f"  {NAMES[f]}: {sp._s(e['stats'][f])}")
                continue
            d = e["dropped_avg_r"][f]
            L.append(f"  {NAMES[f]}: {sp._s(e['stats'][f])} · dropped picks avg "
                     f"{'-' if d is None else f'{d:+.3f}R'} · random same-size beats it {e['random_beats_pct'][f]}%"
                     + (" ✅" if e["ok"][f] else " ❌"))
        L.append("")
    L.append("Verdict: " + (f"ADD the filter {NAMES[res['adopt']]} ✅" if res["adopt"]
                            else "no filter beats A ❌ (keep every pick)"))
    L.append(f"Rule fixed before the run: avg R ≥ A's + {GAP_R:g} AND return/DD ≥ A's AND keeps ≥ "
             f"{int(MIN_KEEP * 100)}% of trades AND random same-size subsets reach it in ≤ {MAX_RANDOM_PCT}% of draws, "
             "in BOTH halves. Coins move together.")
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="rs_1d_test", description=__doc__.split("\n\n")[0])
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
