"""
Volatility targeting on the 1D book: risk per trade scaled by how wild the
MARKET is. A pre-registered test (written Dec 18 2026, before any run).

Why: the Man AHL idea (volatility targeting) - when market volatility rises,
cut size; when it falls, size up - keeps portfolio risk steady, because in
wild markets coins lose together. atr_ratio_1d_test Q2 only halved the
coin's own expansion picks (failed); this is the continuous, market-wide form.

THE WEIGHT (primary - the only one that decides):
  BTC's 30-day realised volatility (stdev of daily log returns) on the pick's
  candle vs its own median over the previous 365 days:
      w = clamp(median / current, 0.5, 1.5)
  (calm market -> up to 1.5x risk; wild market -> down to 0.5x). Known at entry.

THE TRADES  every 1D signal at strength >= 62 (tao_case_1d_test.signal_at,
  real Fear & Greed), all scan coins, 2018 -> now, one per coin per direction
  per 20 days; reversal_1d_test.walk: 1:1 at 1.5 x ATR, 20 days max, stop
  first, 0.13% costs. The SAME trades in every book; only their size differs.

THE RULE (fixed before the run): volatility targeting holds only if, in BOTH
  eras (2018-2021, 2022-now): the weighted book's total R / max drawdown is at
  least 10% above the flat book's, AND its total R is at least 90% of the flat
  book's (smoother, not just smaller). Drawdown = deepest fall of cumulative
  R, trades in entry order (overlaps counted at entry - an approximation).

Context only: "cut only" (w capped at 1.0 - never size up) and the coin's own
  ATR ratio as the volatility (w = clamp(1 / ratio, 0.5, 1.5)); avg weight.

    python -m vol_target_1d_test --days 3400
"""
from __future__ import annotations

import math
import sys
from typing import Callable, Dict, List, Optional, Sequence

import atr_ratio_1d_test as ar
import regime_switch_test as rgs
import reversal_1d_test as rv
import tao_case_1d_test as tc

DAY_MS = rv.DAY_MS
FLOOR = 62.0
VOL_DAYS, MED_DAYS = 30, 365
W_LO, W_HI = 0.5, 1.5
RATIO_GAIN, KEEP_R = 1.10, 0.90
BOOKS = ("flat", "target", "cut_only", "coin_own")


def clamp(x: float, lo: float = W_LO, hi: float = W_HI) -> float:
    return max(lo, min(hi, x))


def btc_weights(btc: Sequence[Dict]) -> Dict[int, float]:
    """{day ms: w} from BTC's 30-day realised vol vs its previous 365-day median."""
    closes = [float(c["close"]) for c in btc]
    rets = [None] + [math.log(closes[k] / closes[k - 1]) if closes[k - 1] > 0 and closes[k] > 0 else None
                     for k in range(1, len(closes))]
    vols: List[Optional[float]] = [None] * len(btc)
    for i in range(VOL_DAYS, len(btc)):
        w = [r for r in rets[i - VOL_DAYS + 1:i + 1] if r is not None]
        if len(w) >= VOL_DAYS - 2:
            m = sum(w) / len(w)
            vols[i] = (sum((x - m) ** 2 for x in w) / (len(w) - 1)) ** 0.5
    out = {}
    for i in range(len(btc)):
        prev = sorted(v for v in vols[max(0, i - MED_DAYS):i] if v)
        if len(prev) < MED_DAYS // 2 or not vols[i]:
            continue
        med = prev[len(prev) // 2]
        out[int(btc[i]["timestamp"]) // DAY_MS * DAY_MS] = clamp(med / vols[i])
    return out


def scan(daily: Sequence[Dict], sym: str, fg: Dict[int, int], weights: Dict[int, float], *,
         signal_fn: Callable = tc.signal_at) -> List[Dict]:
    out, last = [], {}
    atrs = ar.atr_series(daily)
    for i in range(rv.LOOKBACK - 1, len(daily)):
        ts = int(daily[i]["timestamp"])
        w = weights.get(ts // DAY_MS * DAY_MS)
        ratio = ar.ratio_at(atrs, i)
        if w is None or ratio is None:
            continue
        window = list(daily[i - rv.LOOKBACK + 1:i + 1])
        sig = signal_fn(window, sym, fg.get(ts // DAY_MS * DAY_MS)) or {}
        d, s = sig.get("direction"), float(sig.get("strength") or 0)
        if d not in ("LONG", "SHORT") or s < FLOOR:
            continue
        if d in last and i - last[d] < rv.HOLD_DAYS:
            continue
        atr = rv._atr(daily[max(0, i - 20):i + 1])
        if not atr:
            continue
        res = rv.walk(d, float(daily[i]["close"]), atr, daily[i + 1:])
        if res["r"] is None:
            continue
        last[d] = i
        out.append({"symbol": sym, "ts": ts, "direction": d, "r": res["r"],
                    "w": {"flat": 1.0, "target": w, "cut_only": min(1.0, w),
                          "coin_own": clamp(1.0 / ratio) if ratio > 0 else 1.0}})
    return out


def era(evs: Sequence[Dict]) -> Dict:
    evs = sorted(evs, key=lambda e: e["ts"])
    books = {}
    for b in BOOKS:
        c = ar.curve([e["r"] * e["w"][b] for e in evs])
        c["avg_w"] = round(sum(e["w"][b] for e in evs) / len(evs), 2) if evs else None
        books[b] = c
    f, t = books["flat"], books["target"]
    ok = bool(evs and f["ratio"] is not None and t["ratio"] is not None and f["ratio"] > 0 and f["total_r"] > 0
              and t["ratio"] >= f["ratio"] * RATIO_GAIN and t["total_r"] >= f["total_r"] * KEEP_R)
    return {"n": len(evs), "books": books, "pass": ok}


def run(daily_by_coin: Dict[str, List[Dict]], fg: Dict[int, int], *, log=print, **kw) -> Dict:
    weights = btc_weights(daily_by_coin.get("BTC") or [])
    evs = []
    for sym, daily in daily_by_coin.items():
        evs += scan(daily, sym, fg, weights, **kw)
        log(f"  {sym}: scanned")                         # no results in the public log
    a = era([e for e in evs if e["ts"] < rgs.ERA_SPLIT])
    b = era([e for e in evs if e["ts"] >= rgs.ERA_SPLIT])
    return {"eras": {"A": a, "B": b}, "holds": a["pass"] and b["pass"],
            "coins": sorted({e["symbol"] for e in evs}), "n": len(evs), "weight_days": len(weights)}


NAMES = {"flat": "flat (as live)", "target": "vol targeted", "cut_only": "cut only (≤1×)",
         "coin_own": "coin's own ATR"}


def render_telegram(res: Dict) -> str:
    L = ["🎚️ Volatility targeting on 1D risk (pre-registered)",
         f"{len(res['coins'])} coins · 1D signal ≥ 62 · 1:1 at 1.5×ATR · 20 days · 0.13% costs · same trades, "
         f"size × w · w = BTC {VOL_DAYS}d realised vol median({MED_DAYS}d) / now, clamped {W_LO}–{W_HI}× · "
         f"weight days {res['weight_days']}", ""]
    for k, nm in (("A", "2018 → 2021"), ("B", "2022 → now")):
        e = res["eras"][k]
        L.append(f"━━ {nm}: {'✅' if e['pass'] else '❌'} ({e['n']} trades)")
        for b in BOOKS:
            c = e["books"][b]
            L.append(f"  {NAMES[b]}: total {c['total_r']:+.1f}R · max drawdown {c['max_dd']:.1f}R · "
                     f"return/drawdown {c['ratio']} · avg size {c['avg_w']}×")
        L.append("")
    L.append("Verdict — volatility-targeted risk on 1D: " +
             ("HOLDS in both eras ✅" if res["holds"] else "does not hold ❌ (keep flat risk)"))
    L.append(f"Rule fixed before the run, BOTH eras: the vol-targeted book's return/drawdown ≥ "
             f"{int(round((RATIO_GAIN - 1) * 100))}% above flat AND its total R ≥ {int(KEEP_R * 100)}% of flat. "
             "Cut-only / coin's-own rows are context. Drawdown counts overlapping trades at entry.")
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="vol_target_1d_test", description=__doc__.split("\n\n")[0])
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
    if not daily.get("BTC"):
        print("error: no BTC history", file=sys.stderr)
        return 2
    res = run(daily, fg, log=log)
    text = render_telegram(res)
    if args.telegram:
        import weekly_report
        try:
            sent = ee.send_parts(ee.split_message(text), weekly_report.send_private)
        except Exception as exc:                         # noqa: BLE001
            sent = False          # never print it: the URL carries the bot token
            print(f"telegram error: {type(exc).__name__}")
        print(f"picks replayed: {res['n']}; coins: {len(res['coins'])}; telegram: {'sent' if sent else 'NOT sent'}")
        return 0 if sent else 1
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
