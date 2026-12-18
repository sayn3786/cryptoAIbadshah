"""
The coin's OWN volatility: skip 1D picks in an expansion, or trade them at
half risk? Two pre-registered questions, one replay (written Dec 18 2026,
before any run).

Why: the "regime filters" idea - ATR < 0.7x its average = compression
(breakout coming), > 1.8x = expansion (cut lot size 50%). vol_regime_1d_test
ranked BTC's volatility (market-wide); the coin's own ratio was never tested.

THE MEASURE  ratio = the coin's ATR(14) on the pick's candle / the mean of its
             ATR(14) over the previous 100 days (known at entry):
               compression  < 0.7     normal  0.7 - 1.8     expansion  > 1.8

THE TRADES   every 1D signal at strength >= 62 (tao_case_1d_test.signal_at,
             real Fear & Greed), all scan coins, 2018 -> now, one per coin per
             direction per 20 days; reversal_1d_test.walk: 1:1 at 1.5 x ATR,
             20 days max, stop first, 0.13% costs.

Q1 FILTER    NO 1D picks in an expansion only if, in BOTH eras (2018-2021,
             2022-now): 30+ expansion picks AND their avg R below the other
             picks' by z <= -2 (Welch).
Q2 SIZING    every pick kept; expansion picks at HALF risk (their R x 0.5).
             Holds only if, in BOTH eras: 30+ expansion picks AND the sized
             book's total R / max drawdown is at least 10% above the full-size
             book's. Drawdown = deepest fall of cumulative R, trades in entry
             order (overlapping trades counted at entry - an approximation).

Context only: each band's avg R, longs / shorts; compression picks.

    python -m atr_ratio_1d_test --days 3400
"""
from __future__ import annotations

import sys
from typing import Callable, Dict, List, Optional, Sequence

import regime_switch_test as rgs
import reversal_1d_test as rv
import tao_case_1d_test as tc
import vol_regime_1d_test as vr

DAY_MS = rv.DAY_MS
FLOOR = 62.0
AVG_DAYS = 100
LO, HI = 0.7, 1.8
BANDS = ("compression", "normal", "expansion")
MIN_N, MAX_Z = 30, -2.0
SIZE_GAIN = 1.10


def atr_series(daily: Sequence[Dict], n: int = 14) -> List[Optional[float]]:
    """ATR(n) (simple mean of true range, as rv._atr) at every index."""
    trs = [None] + [max(float(daily[k]["high"]) - float(daily[k]["low"]),
                        abs(float(daily[k]["high"]) - float(daily[k - 1]["close"])),
                        abs(float(daily[k]["low"]) - float(daily[k - 1]["close"])))
                    for k in range(1, len(daily))]
    out: List[Optional[float]] = [None] * len(daily)
    for i in range(n, len(daily)):
        out[i] = sum(trs[i - n + 1:i + 1]) / n
    return out


def ratio_at(atrs: Sequence[Optional[float]], i: int) -> Optional[float]:
    prev = [a for a in atrs[max(0, i - AVG_DAYS):i] if a]
    if len(prev) < AVG_DAYS or not atrs[i]:
        return None
    m = sum(prev) / len(prev)
    return atrs[i] / m if m > 0 else None


def band(r: Optional[float]) -> Optional[str]:
    if r is None:
        return None
    return "compression" if r < LO else "expansion" if r > HI else "normal"


def scan(daily: Sequence[Dict], sym: str, fg: Dict[int, int], *,
         signal_fn: Callable = tc.signal_at) -> List[Dict]:
    out, last = [], {}
    atrs = atr_series(daily)
    for i in range(rv.LOOKBACK - 1, len(daily)):
        b = band(ratio_at(atrs, i))
        if b is None:
            continue
        window = list(daily[i - rv.LOOKBACK + 1:i + 1])
        ts = int(window[-1]["timestamp"])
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
        out.append({"symbol": sym, "ts": ts, "direction": d, "band": b, "r": res["r"]})
    return out


def curve(rs_in_order: Sequence[float]) -> Dict:
    cum = peak = dd = 0.0
    for r in rs_in_order:
        cum += r
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
    return {"total_r": round(cum, 1), "max_dd": round(dd, 1),
            "ratio": round(cum / dd, 2) if dd > 0 else None}


def era(evs: Sequence[Dict]) -> Dict:
    evs = sorted(evs, key=lambda e: e["ts"])
    rows = {}
    for b in BANDS:
        me = vr._st([e["r"] for e in evs if e["band"] == b])
        rows[b] = {**{k: v for k, v in me.items() if not k.startswith("_")},
                   "longs": vr._st([e["r"] for e in evs if e["band"] == b and e["direction"] == "LONG"])["avg_r"],
                   "shorts": vr._st([e["r"] for e in evs if e["band"] == b and e["direction"] == "SHORT"])["avg_r"]}
    exp = vr._st([e["r"] for e in evs if e["band"] == "expansion"])
    rest = vr._st([e["r"] for e in evs if e["band"] != "expansion"])
    z = vr._z(exp, rest)
    full = curve([e["r"] for e in evs])
    sized = curve([e["r"] * (0.5 if e["band"] == "expansion" else 1.0) for e in evs])
    enough = exp["n"] >= MIN_N
    size_ok = bool(enough and full["ratio"] is not None and sized["ratio"] is not None and full["ratio"] > 0
                   and sized["ratio"] >= full["ratio"] * SIZE_GAIN)
    return {"bands": rows, "z": z, "filter": bool(enough and z is not None and z <= MAX_Z),
            "full": full, "sized": sized, "size_ok": size_ok,
            "rest": {k: v for k, v in rest.items() if not k.startswith("_")}}


def run(daily_by_coin: Dict[str, List[Dict]], fg: Dict[int, int], *, log=print, **kw) -> Dict:
    evs = []
    for sym, daily in daily_by_coin.items():
        evs += scan(daily, sym, fg, **kw)
        log(f"  {sym}: scanned")                         # no results in the public log
    a = era([e for e in evs if e["ts"] < rgs.ERA_SPLIT])
    b = era([e for e in evs if e["ts"] >= rgs.ERA_SPLIT])
    return {"eras": {"A": a, "B": b}, "filter": a["filter"] and b["filter"],
            "sizing": a["size_ok"] and b["size_ok"], "coins": sorted({e["symbol"] for e in evs}), "n": len(evs)}


def _s(st: Dict) -> str:
    return "none" if not st["n"] else f"{st['n']} · win {st['win_pct']}% · {st['avg_r']:+.3f}R"


def _c(c: Dict) -> str:
    return f"total {c['total_r']:+.1f}R · max drawdown {c['max_dd']:.1f}R · return/drawdown {c['ratio']}"


def render_telegram(res: Dict) -> str:
    L = ["🌋 1D picks by the coin's own volatility - skip or half-size expansions? (pre-registered)",
         f"{len(res['coins'])} coins · 1D signal ≥ 62 · 1:1 at 1.5×ATR · 20 days · 0.13% costs · ratio = ATR(14) / "
         f"its {AVG_DAYS}-day average: compression < {LO} · normal · expansion > {HI}", ""]
    for k, nm in (("A", "2018 → 2021"), ("B", "2022 → now")):
        e = res["eras"][k]
        L.append(f"━━ {nm}: expansion vs the rest z {e['z']}{' ❌ worse' if e['filter'] else ''}")
        for b in BANDS:
            r = e["bands"][b]
            L.append(f"  {b}: {_s(r)} | longs {r['longs']}R / shorts {r['shorts']}R")
        L.append(f"  full size:          {_c(e['full'])}")
        L.append(f"  expansions at half: {_c(e['sized'])} {'✅' if e['size_ok'] else '❌'}")
        L.append("")
    L.append("Verdict Q1 — skip 1D picks in an expansion: " +
             ("YES ✅" if res["filter"] else "no change ❌"))
    L.append("Verdict Q2 — half risk in an expansion: " +
             ("YES ✅ (smoother for the same edge)" if res["sizing"] else "no change ❌"))
    L.append(f"Rules fixed before the run, BOTH eras, {MIN_N}+ expansion picks: Q1 their avg R below the rest by z ≤ −2; "
             f"Q2 return/drawdown at least {int(round((SIZE_GAIN - 1) * 100))}% better at half size. Coins move "
             "together; drawdown counts overlapping trades at entry.")
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="atr_ratio_1d_test", description=__doc__.split("\n\n")[0])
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
    if not daily:
        print("error: no history", file=sys.stderr)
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
