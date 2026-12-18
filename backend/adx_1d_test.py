"""
Do 1D picks lose in SIDEWAYS markets? The coin's daily ADX as a filter - a
pre-registered test (written Dec 18 2026, before any run).

Why: the "regime filters" idea - ADX(14) < 25 = range (mean reversion), > 30 =
trend (counter-trend banned). Tested on the 4-hourly signal before
(trend_filter_test), never on the 1D picks the bots trade.

The measure (one measure decides; the rest is context):
  the coin's OWN 1D ADX(14) (Wilder, trend_regime.adx) on the signal candle -
    sideways   ADX < 20
    middle     20 <= ADX < 25
    trending   ADX >= 25

The trades: every 1D signal at strength >= 62 (tao_case_1d_test.signal_at,
real Fear & Greed), all scan coins, 2018 -> now, one per coin per direction
per 20 days; the standard trade (reversal_1d_test.walk): 1:1 at 1.5 x ATR,
20 days max, stop first, 0.13% costs. Same as vol_regime_1d_test.

THE RULE (fixed before the run):
  NO 1D picks when ADX < 20 only if, in BOTH eras (2018-2021, 2022-now):
  30+ sideways picks AND their average R is below the other picks' (ADX >= 20)
  by z <= -2 (Welch). Otherwise no change.

Context only (never the verdict): each band's avg R and longs / shorts; and,
when ADX >= 30, picks WITH the trend (+DI > -DI for a LONG) vs AGAINST it
(the reel's "counter-trend banned").

    python -m adx_1d_test --days 3400
"""
from __future__ import annotations

import sys
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import regime_switch_test as rgs
import reversal_1d_test as rv
import tao_case_1d_test as tc
import trend_regime as tr
import vol_regime_1d_test as vr

DAY_MS = rv.DAY_MS
FLOOR = 62.0
BANDS = ("sideways", "middle", "trending")
MIN_N, MAX_Z = 30, -2.0
STRONG = 30.0


def band(adx: Optional[float]) -> Optional[str]:
    if adx is None:
        return None
    return "sideways" if adx < 20 else "middle" if adx < 25 else "trending"


def di(bars: Sequence[Dict], n: int = 14) -> Optional[Tuple[float, float]]:
    """Wilder +DI / -DI on the last bar (same smoothing as trend_regime.adx)."""
    if len(bars) < n + 2:
        return None
    tr_s = pdm_s = mdm_s = 0.0
    for i in range(1, len(bars)):
        up = float(bars[i]["high"]) - float(bars[i - 1]["high"])
        dn = float(bars[i - 1]["low"]) - float(bars[i]["low"])
        pdm = up if up > dn and up > 0 else 0.0
        mdm = dn if dn > up and dn > 0 else 0.0
        t = tr._tr(bars, i)
        if i <= n:
            tr_s, pdm_s, mdm_s = tr_s + t, pdm_s + pdm, mdm_s + mdm
        else:
            tr_s, pdm_s, mdm_s = tr_s - tr_s / n + t, pdm_s - pdm_s / n + pdm, mdm_s - mdm_s / n + mdm
    if tr_s <= 0:
        return None
    return 100 * pdm_s / tr_s, 100 * mdm_s / tr_s


def scan(daily: Sequence[Dict], sym: str, fg: Dict[int, int], *,
         signal_fn: Callable = tc.signal_at) -> List[Dict]:
    out, last = [], {}
    for i in range(rv.LOOKBACK - 1, len(daily)):
        window = list(daily[i - rv.LOOKBACK + 1:i + 1])
        ts = int(window[-1]["timestamp"])
        sig = signal_fn(window, sym, fg.get(ts // DAY_MS * DAY_MS)) or {}
        d, s = sig.get("direction"), float(sig.get("strength") or 0)
        if d not in ("LONG", "SHORT") or s < FLOOR:
            continue
        if d in last and i - last[d] < rv.HOLD_DAYS:
            continue
        a = tr.adx(window)[-1]
        b = band(a)
        atr = rv._atr(daily[max(0, i - 20):i + 1])
        if b is None or not atr:
            continue
        res = rv.walk(d, float(daily[i]["close"]), atr, daily[i + 1:])
        if res["r"] is None:
            continue
        last[d] = i
        ev = {"symbol": sym, "ts": ts, "direction": d, "band": b, "adx": round(a, 1), "r": res["r"]}
        if a >= STRONG:
            p = di(window)
            if p:
                ev["with_trend"] = (p[0] > p[1]) == (d == "LONG")
        out.append(ev)
    return out


def era(evs: Sequence[Dict]) -> Dict:
    rows = {}
    for b in BANDS:
        me = vr._st([e["r"] for e in evs if e["band"] == b])
        rows[b] = {**{k: v for k, v in me.items() if not k.startswith("_")},
                   "longs": vr._st([e["r"] for e in evs if e["band"] == b and e["direction"] == "LONG"]),
                   "shorts": vr._st([e["r"] for e in evs if e["band"] == b and e["direction"] == "SHORT"])}
    side = vr._st([e["r"] for e in evs if e["band"] == "sideways"])
    rest = vr._st([e["r"] for e in evs if e["band"] != "sideways"])
    z = vr._z(side, rest)
    strong = [e for e in evs if "with_trend" in e]
    return {"bands": rows, "rest": {k: v for k, v in rest.items() if not k.startswith("_")}, "z": z,
            "worse": side["n"] >= MIN_N and z is not None and z <= MAX_Z,
            "with": vr._st([e["r"] for e in strong if e["with_trend"]]),
            "against": vr._st([e["r"] for e in strong if not e["with_trend"]])}


def run(daily_by_coin: Dict[str, List[Dict]], fg: Dict[int, int], *, log=print, **kw) -> Dict:
    evs = []
    for sym, daily in daily_by_coin.items():
        evs += scan(daily, sym, fg, **kw)
        log(f"  {sym}: scanned")                         # no results in the public log
    a = era([e for e in evs if e["ts"] < rgs.ERA_SPLIT])
    b = era([e for e in evs if e["ts"] >= rgs.ERA_SPLIT])
    return {"eras": {"A": a, "B": b}, "filter": a["worse"] and b["worse"],
            "coins": sorted({e["symbol"] for e in evs}), "n": len(evs)}


def _s(st: Dict) -> str:
    return "none" if not st["n"] else f"{st['n']} · win {st['win_pct']}% · {st['avg_r']:+.3f}R"


def render_telegram(res: Dict) -> str:
    L = ["📐 1D picks by the coin's daily ADX - sideways vs trending (pre-registered)",
         f"{len(res['coins'])} coins · 1D signal ≥ 62 · 1:1 at 1.5×ATR · 20 days · 0.13% costs · ADX(14) on the "
         "pick's own daily candles: sideways < 20 · middle 20–25 · trending ≥ 25", ""]
    for k, nm in (("A", "2018 → 2021"), ("B", "2022 → now")):
        e = res["eras"][k]
        L.append(f"━━ {nm}: sideways vs the rest z {e['z']}{' ❌ worse' if e['worse'] else ''}")
        for b in BANDS:
            r = e["bands"][b]
            L.append(f"  {b}: {_s(r)} | longs {_s(r['longs'])} | shorts {_s(r['shorts'])}")
        L.append(f"  ADX ≥ 30 with the trend: {_s(e['with'])} | against it: {_s(e['against'])}")
        L.append("")
    L.append("Verdict — skip 1D picks when ADX < 20: " +
             ("YES ✅ (sideways picks worse in both eras)" if res["filter"] else "no change ❌"))
    L.append(f"Rule fixed before the run: {MIN_N}+ sideways picks AND their avg R below the ADX ≥ 20 picks by "
             "z ≤ −2, in BOTH eras. Bands, sides and with/against-trend rows are context. Coins move together.")
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="adx_1d_test", description=__doc__.split("\n\n")[0])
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
