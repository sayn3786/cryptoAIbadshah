"""
Does the daily-close market regime tilt make the 1D trades better? A
pre-registered test (written Dec 17 2026, before any data was fetched).

RESULT (Dec 17 2026): does not hold in either era - the tilt lowered total R
and avg R in 2018-21 and 2022+. Live signals no longer score rotation /
stables (signals.SCORE_ROTATION_STABLES = False); this study switches the
old scoring on only for its own replay.

Why: MARKET_REGIME_DAILY (#616) fixes the Crypto Market Regime readings at
the 00:00 UTC close, so for the first time they can be replayed. The tilt
itself (alt rotation +/-6 to alt signals, stablecoin liquidity +/-4 to
every signal) was never backtested.

THE REGIME  exactly what live computes at the close of the signal candle
            (market_regime._build, the same thresholds and points):
              rotation  median 7-day return of the alt basket minus BTC's,
                        completed daily closes; >= +3pp altseason (+6 to alt
                        signals), <= -3pp BTC-led (-6), else 0; never BTC
              stables   total stablecoin supply (DefiLlama), 30-day change
                        to the last completed day; >= +2% -> +4, <= -1% -> -4
            BTC dominance and the ALT/BTC OI split have no history, so the
            OI tilt (-6..+4) is NOT tested here.

THE TRADES  on every scan coin, the live 1D generate_signal (via
            tao_case_1d_test.signal_at, real Fear & Greed history), twice:
              BASE    no regime (as every backtest so far)
              TILTED  with the regime above in the analysis
            each book: LONG 62+ and SHORT 62+, one per coin per direction per
            20 days; 1:1 at 1.5 x 1D ATR(14), max 20 days, stop first, 0.13%
            costs. The trades only one book takes are "added" (TILTED only)
            and "removed" (BASE only).

Decided before running, in BOTH eras (2018-2021, 2022-now):
  THE TILT HOLDS  30+ changed trades (added + removed), the TILTED book's
      total R >= the BASE book's, AND its avg R per trade >= the BASE's.
  Added / removed avg R and the rotation-only / stables-only books are
  context, not verdicts. Regimes last weeks and coins move together, so there
  are far fewer real observations than trades.

    python -m regime_tilt_test --days 3400
"""
from __future__ import annotations

import sys
from typing import Callable, Dict, List, Optional, Sequence

import dxy_filter_test as dx
import market_regime as mr
import regime_switch_test as rgs
import reversal_1d_test as rv
import tao_case_1d_test as tc

DAY_MS = rv.DAY_MS
FLOOR = dx.FLOOR
MIN_CHANGED = 30
BASKET = tuple(s[:-4] for s in mr.BASKET)              # ETH, SOL, ... (scan keys)
BOOKS = ("BASE", "TILTED", "ROTATION", "STABLES")


def rotation_by_day(closes: Dict[str, Dict[int, float]], days: int) -> Dict[int, float]:
    """{candle day ms: spread pp} over the whole history, via the live series."""
    if not closes.get("BTCUSDT"):
        return {}
    end = max(closes["BTCUSDT"]) + DAY_MS            # "now" = just after the last close
    return {int(rv_day(r["day"])): r["v"] for r in mr.rotation_series(closes, end, days=days)}


def stables_by_day(chart, days: int, now_ms: int) -> Dict[int, float]:
    return {int(rv_day(r["day"])): r["v"] for r in mr.stable_series(chart, now_ms, days=days)}


def rv_day(day: str) -> int:
    from datetime import datetime, timezone
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)


def regime_for(spread: Optional[float], stable: Optional[float]) -> Optional[Dict]:
    if spread is None and stable is None:
        return None
    r = mr._build(None, None, None, None, stable, spread, None, stable_note="Total stablecoin supply")
    return r if (r["alt_tilt_pts"] or r["liq_tilt_pts"]) else None


def _with_regime(signal_fn: Callable, regime: Optional[Dict]) -> Callable:
    if not regime:
        return signal_fn

    def fn(window, sym, fg):
        import candle_analysis as ca
        import signals
        a = ca.build_candle_analysis(window, "1D", sym)
        if fg is not None:
            a["fear_greed"] = {"value": fg, "label": tc._cls(fg), "classification": tc._cls(fg)}
        a["regime"] = regime
        prev = signals.SCORE_ROTATION_STABLES
        signals.SCORE_ROTATION_STABLES = True     # replay the old (removed) scoring
        try:
            return signals.generate_signal(a)
        finally:
            signals.SCORE_ROTATION_STABLES = prev
    return fn


def scan(daily: Sequence[Dict], sym: str, fg: Dict[int, int], rot: Dict[int, float],
         stab: Dict[int, float], *, signal_fn: Callable = tc.signal_at,
         regime_signal: Optional[Callable] = None) -> Dict[str, List[Dict]]:
    """One pass over a coin, four books. regime_signal(window, sym, fg, regime)
    is injectable for tests; by default the regime goes into the analysis."""
    books = {b: [] for b in BOOKS}
    last = {b: {} for b in BOOKS}
    for i in range(rv.LOOKBACK - 1, len(daily)):
        window = list(daily[i - rv.LOOKBACK + 1:i + 1])
        ts = int(window[-1]["timestamp"])
        day = ts // DAY_MS * DAY_MS
        f = fg.get(day)
        base = signal_fn(window, sym, f) or {}
        spread, stable = rot.get(day), stab.get(day)
        regimes = {"BASE": None, "TILTED": regime_for(spread, stable),
                   "ROTATION": regime_for(spread, None), "STABLES": regime_for(None, stable)}
        sigs = {}
        for b, reg in regimes.items():
            if reg is None:
                sigs[b] = base
                continue
            key = (reg["alt_tilt_pts"] if sym != "BTC" else 0, reg["liq_tilt_pts"])
            if key == (0, 0):
                sigs[b] = base                           # BTC on a rotation-only day
                continue
            cached = next((sigs[o] for o, r2 in regimes.items() if o in sigs and r2 and
                           (r2["alt_tilt_pts"] if sym != "BTC" else 0, r2["liq_tilt_pts"]) == key), None)
            if cached is not None:
                sigs[b] = cached
            elif regime_signal is not None:
                sigs[b] = regime_signal(window, sym, f, reg) or {}
            else:
                sigs[b] = _with_regime(signal_fn, reg)(window, sym, f) or {}
        atr = None
        for b in BOOKS:
            s = sigs[b]
            d, st = s.get("direction"), float(s.get("strength") or 0)
            if d not in ("LONG", "SHORT") or st < FLOOR:
                continue
            if d in last[b] and i - last[b][d] < rv.HOLD_DAYS:
                continue
            atr = atr if atr is not None else rv._atr(window)
            if not atr:
                continue
            last[b][d] = i
            t = rv.walk(d, float(window[-1]["close"]), atr, daily[i + 1:])
            if t["r"] is None:
                continue
            books[b].append({"symbol": sym, "ts": ts, "direction": d, "r": t["r"],
                             "win": t["result"] == "target"})
    return books


def _key(e):
    return (e["symbol"], e["ts"], e["direction"])


def era(books: Dict[str, List[Dict]]) -> Dict:
    st = {b: dx._st(rows) for b, rows in books.items()}
    bk = {_key(e) for e in books["BASE"]}
    tk = {_key(e) for e in books["TILTED"]}
    added = [e for e in books["TILTED"] if _key(e) not in bk]
    removed = [e for e in books["BASE"] if _key(e) not in tk]
    b, t = st["BASE"], st["TILTED"]
    changed = len(added) + len(removed)
    ok = (changed >= MIN_CHANGED and b["n"] and t["n"]
          and t["total_r"] >= b["total_r"] and t["avg_r"] >= b["avg_r"])
    sides = {(bn, d): dx._st([e for e in books[bn] if e["direction"] == d])
             for bn in ("BASE", "TILTED") for d in ("LONG", "SHORT")}
    return {"books": st, "added": dx._st(added), "removed": dx._st(removed),
            "changed": changed, "pass": bool(ok), "sides": sides}


def summarize(books: Dict[str, List[Dict]]) -> Dict:
    a = era({b: [e for e in rows if e["ts"] < rgs.ERA_SPLIT] for b, rows in books.items()})
    z = era({b: [e for e in rows if e["ts"] >= rgs.ERA_SPLIT] for b, rows in books.items()})
    return {"A": a, "B": z, "holds": a["pass"] and z["pass"]}


def _tot(st: Dict) -> str:
    return "none" if not st["n"] else f"{dx._s(st)} · total {st['total_r']:+.1f}R"


def render_telegram(res: Dict) -> str:
    s = res["summary"]
    L = ["🌊 Daily-close market regime tilt on 1D trades (pre-registered)",
         f"{len(res['coins'])} coins · 1D LONG / SHORT 62+ · 1:1 at 1.5 × 1D ATR · max 20 days · 0.13% "
         f"costs · rotation ±6 (alts, ±3pp) + stablecoin supply ±4 (+2% / −1%, 30d) at the close · "
         f"OI / BTC.D not tested (no history) · rotation days {res['rotation_days']}, "
         f"supply days {res['supply_days']}", ""]
    for k, nm in (("A", "2018 → 2021"), ("B", "2022 → now")):
        e = s[k]
        L.append(f"━━ {nm}: {'✅' if e['pass'] else '❌'} ({e['changed']} trades changed)")
        L.append(f"  base (no regime): {_tot(e['books']['BASE'])}")
        L.append(f"  tilted:           {_tot(e['books']['TILTED'])}")
        L.append(f"  added by tilt:    {_tot(e['added'])}")
        L.append(f"  removed by tilt:  {_tot(e['removed'])}")
        L.append(f"  rotation only:    {_tot(e['books']['ROTATION'])}")
        L.append(f"  stables only:     {_tot(e['books']['STABLES'])}")
        for d in ("LONG", "SHORT"):
            L.append(f"  {d}s base {dx._s(e['sides'][('BASE', d)])} | tilted {dx._s(e['sides'][('TILTED', d)])}")
        L.append("")
    L.append(f"Verdict — daily-close regime tilt: "
             f"{'HOLDS in both eras ✅ (keep MARKET_REGIME_DAILY on)' if s['holds'] else 'does not hold ❌'}")
    L.append(f"Rule fixed before the run: {MIN_CHANGED}+ changed trades and the tilted book's total R AND "
             "avg R per trade ≥ the base book's, in BOTH eras. Rotation-only / stables-only are context. "
             "Regimes last weeks and coins move together - far fewer real observations than trades.")
    return "\n".join(L)


def run(daily_by_coin: Dict[str, List[Dict]], fg: Dict[int, int], rot: Dict[int, float],
        stab: Dict[int, float], *, log=print, **kw) -> Dict:
    books = {b: [] for b in BOOKS}
    for sym, daily in daily_by_coin.items():
        got = scan(daily, sym, fg, rot, stab, **kw)
        for b in BOOKS:
            books[b] += got[b]
        log(f"  {sym}: scanned")                         # no results in the public log
    return {"events": sum(len(v) for v in books.values()), "summary": summarize(books),
            "coins": sorted(daily_by_coin), "rotation_days": len(rot), "supply_days": len(stab)}


def main(argv=None) -> int:
    import argparse
    import time
    ap = argparse.ArgumentParser(prog="regime_tilt_test", description=__doc__.split("\n\n")[0])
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
    chart = mr._stable_chart()
    if not chart:
        print("stablecoin supply unavailable; nothing sent")
        return 1
    pairs = {s: appmod.SYMBOLS[s] for s in appmod.SCAN_SYMBOLS}
    daily = cs.fetch_deep(pairs, args.days, log=log)
    basket = cs.fetch_deep({s: f"{s}USDT" for s in ("BTC",) + BASKET if s not in daily}, args.days, log=log)
    closes = {f"{s}USDT": {int(r["timestamp"]) // DAY_MS * DAY_MS: float(r["close"]) for r in rows}
              for s, rows in {**basket, **daily}.items() if s in ("BTC",) + BASKET}
    now_ms = int(time.time() * 1000)
    rot = rotation_by_day(closes, args.days)
    stab = stables_by_day(chart, args.days, now_ms)
    if not rot:
        print("rotation history unavailable; nothing sent")
        return 1
    res = run(daily, fg, rot, stab, log=log)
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
