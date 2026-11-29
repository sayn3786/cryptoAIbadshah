"""
Reversal patterns breaking INTO exhaustion: does a double top that breaks
down while RSI is already oversold (and the reversal radar says "bottoming")
still beat chance? A pre-registered test (written Nov 29 2026, before any
run).

Why: the owner's 1D double top (track record 70.1% vs 60.7% by chance) is
forming while RSI is oversold and several reversal indicators point up. A
pattern's overall record can hide that breakdowns into exhaustion behave
differently.

The events: every CONFIRMED double / triple top / bottom and head & shoulders
/ inverse breakout, replayed exactly as the cards' track record
(pattern_outcome_study: the live detectors, entry at the breakout close, the
pattern's own target, stop where the pattern is wrong, 50 candles, 0.13%
costs), all scan coins, 1D (2000 days) and 4H (720 days), pooled.
  exhausted   the breakout runs INTO exhaustion: a bearish break with RSI(14)
              <= 35 at the breakout close OR <= 30 on any of the 5 closes
              before it (a bullish break: >= 65, or >= 70 in the 5 before).
              (Set BEFORE the real run: the random-walk dry run showed a
              neckline break almost never comes with RSI already <= 30 - none
              of 141 - so the first definition could never decide anything.)
  the rest    every other breakout
Context only (decides nothing): 1D bearish breaks while the reversal radar is
"bottoming" at ELEVATED / HIGH (and bullish breaks into "topping").
Periods: OLDER and RECENT halves of the events (split at the middle one).

A CAUTION ON THE CARDS ("breaking into oversold - these did worse") only if,
in BOTH halves: 30+ resolved exhausted breakouts AND their average R is below
the rest's; AND over both halves together the gap has z <= -2 (Welch). If
instead exhausted breakouts did BETTER the same way, the card says that.
Otherwise nothing changes. Coins move together.

    python -m reversal_exhaustion_test --days 2000 --h4-days 720
"""
from __future__ import annotations

import sys
from typing import Dict, List, Optional, Sequence

import indicators as ind
import pattern_outcome_study as po

REV_TYPES = ("double_top", "double_bottom", "triple_top", "triple_bottom", "head_shoulders",
             "inverse_head_shoulders")
OVERSOLD, OVERBOUGHT = 30.0, 70.0          # on any of the LOOKBACK_BARS closes before the break
AT_BREAK_LO, AT_BREAK_HI = 35.0, 65.0      # at the breakout close
LOOKBACK_BARS = 5
MIN_N, MIN_Z = 30, 2.0


def detect_rev(window: List[Dict], tf: str) -> List[Dict]:
    import patterns as pt
    try:
        return [{**p, "_kind": "reversal"} for p in pt.detect_reversals(window, tf) if p.get("type") in REV_TYPES]
    except Exception:                                    # noqa: BLE001
        return []


def tag(evs: List[Dict], candles: Sequence[Dict], tf: str, *, radar_fn=None, sym: str = "") -> None:
    """Add rsi / exhausted / radar_against to each event (in place)."""
    closes = [float(c["close"]) for c in candles]
    rsi = ind.calculate_rsi_series(closes, 14)
    at = {int(c["timestamp"]): i for i, c in enumerate(candles)}
    for e in evs:
        i = at.get(int(e["ts"]))
        r = rsi[i] if i is not None else None
        e["rsi"] = r
        bear = e["direction"] == "bearish"
        before = [x for x in (rsi[max(0, i - LOOKBACK_BARS):i] if i is not None else []) if x is not None]
        e["exhausted"] = r is not None and (
            (r <= AT_BREAK_LO or any(x <= OVERSOLD for x in before)) if bear
            else (r >= AT_BREAK_HI or any(x >= OVERBOUGHT for x in before)))
        e["radar_against"] = None
        if radar_fn is not None and tf == "1D" and i is not None and i >= 239:
            try:
                rr = radar_fn(list(candles[i - 239:i + 1]), sym) or {}
                hot = rr.get("level") in ("elevated", "high")
                e["radar_against"] = bool(hot and rr.get("mode") == ("bottom" if bear else "top"))
            except Exception:                            # noqa: BLE001
                e["radar_against"] = None


def _rs(evs):
    return [e["r"] for e in evs if e["result"] in ("target", "stop", "open") and e["r"] is not None]


def _z(a: Sequence[float], b: Sequence[float]) -> Optional[float]:
    if len(a) < 2 or len(b) < 2:
        return None
    ma, mb = sum(a) / len(a), sum(b) / len(b)
    va = sum((x - ma) ** 2 for x in a) / (len(a) - 1)
    vb = sum((x - mb) ** 2 for x in b) / (len(b) - 1)
    se = (va / len(a) + vb / len(b)) ** 0.5
    return round((ma - mb) / se, 2) if se > 0 else None


def half(evs: Sequence[Dict]) -> Dict:
    ex = [e for e in evs if e["exhausted"]]
    rest = [e for e in evs if not e["exhausted"]]
    return {"exhausted": po.stats(ex), "rest": po.stats(rest), "z": _z(_rs(ex), _rs(rest)),
            "by_dir": {d: {"exhausted": po.stats([e for e in ex if e["direction"] == d]),
                           "rest": po.stats([e for e in rest if e["direction"] == d])}
                       for d in ("bearish", "bullish")}}


def run(series: Dict[str, Dict[str, List[Dict]]], *, log=print, lookback=None, radar_fn=None) -> Dict:
    evs = []
    for sym, by_tf in series.items():
        for tf, candles in by_tf.items():
            got = po.scan(candles, tf, lookback or _lookback(tf), sym=sym, detect_fn=detect_rev)
            tag(got, candles, tf, radar_fn=radar_fn, sym=sym)
            evs += got
        log(f"  {sym}: scanned")                         # no results in the public log
    if not evs:
        return {"halves": {}, "verdict": None, "n": 0}
    ts = sorted(e["ts"] for e in evs)
    split = ts[len(ts) // 2]
    hv = {"older": half([e for e in evs if e["ts"] < split]), "recent": half([e for e in evs if e["ts"] >= split])}
    z_all = _z(_rs([e for e in evs if e["exhausted"]]), _rs([e for e in evs if not e["exhausted"]]))
    enough = all(h["exhausted"]["resolved"] >= MIN_N for h in hv.values())
    worse = enough and z_all is not None and z_all <= -MIN_Z and all(
        (h["exhausted"]["avg_r"] or 0) < (h["rest"]["avg_r"] or 0) for h in hv.values())
    better = enough and z_all is not None and z_all >= MIN_Z and all(
        (h["exhausted"]["avg_r"] or 0) > (h["rest"]["avg_r"] or 0) for h in hv.values())
    radar = [e for e in evs if e.get("radar_against")]
    return {"halves": hv, "z_all": z_all, "verdict": "worse" if worse else "better" if better else None,
            "n": len(evs), "split": split, "exhausted_share": round(100 * sum(e["exhausted"] for e in evs) / len(evs), 1),
            "radar_context": {"against": po.stats(radar),
                              "rest_1d": po.stats([e for e in evs if e["tf"] == "1D" and e.get("radar_against") is False])},
            "coins": len({e["symbol"] for e in evs})}


def _lookback(tf: str) -> int:
    import app as appmod
    return appmod.TF_LIMIT.get(tf, 240)


def _d(ms: Optional[int]) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d") if ms else "-"


def _s(st: Dict) -> str:
    if not st.get("resolved"):
        return f"{st.get('n', 0)}, none resolved"
    return (f"{st['resolved']} · hit {st['hit_pct']}% vs {st['chance_pct']}% chance ({st['edge_pts']:+} pts) · "
            f"avg {st['avg_r']:+.2f}R")


def render_telegram(res: Dict) -> str:
    L = ["🔋 Reversal patterns breaking INTO oversold / overbought: still an edge? (pre-registered)",
         "double / triple tops & bottoms, H&S + inverse · 1D (2000d) + 4H (720d) · own target, stop where the "
         "pattern is wrong, 50 candles, costs · exhausted = a bearish break at RSI ≤ 35 or after RSI ≤ 30 in the 5 candles before (bullish: ≥ 65 / ≥ 70)", ""]
    if not res.get("halves"):
        return "\n".join(L + ["no events"])
    L.append(f"{res['n']} breakouts, {res['coins']} coins · {res['exhausted_share']}% broke into exhaustion · "
             f"halves split {_d(res['split'])}")
    for k, h in res["halves"].items():
        L += ["", f"━━ {k} half (exhausted vs the rest: z {h['z']})",
              f"  into exhaustion: {_s(h['exhausted'])}", f"  the rest: {_s(h['rest'])}"]
        for d, v in h["by_dir"].items():
            L.append(f"    {d}: exhausted {_s(v['exhausted'])} | rest {_s(v['rest'])}")
    rc = res["radar_context"]
    L += ["", f"Context (1D, decides nothing): breaks against a hot reversal radar: {_s(rc['against'])} | "
              f"the other 1D breaks: {_s(rc['rest_1d'])}"]
    v = res["verdict"]
    L += ["", "Verdict: " + ("breaking INTO exhaustion did WORSE ✅ → a caution on the cards" if v == "worse" else
                             "breaking into exhaustion did BETTER ✅ → the card says so" if v == "better" else
                             "no consistent difference ❌ - the pattern's record applies as is"),
          f"Rule fixed before the run: 30+ resolved exhausted breakouts per half, the same sign in BOTH halves, "
          f"and z ≤ −{MIN_Z:g} (or ≥ +{MIN_Z:g}) over both. Coins move together."]
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="reversal_exhaustion_test", description=__doc__.split("\n\n")[0])
    ap.add_argument("--days", type=int, default=2000)
    ap.add_argument("--h4-days", type=int, default=720)
    ap.add_argument("--telegram", action="store_true")
    args = ap.parse_args(argv)
    import app as appmod
    import cadence_compare as cc
    import entry_exit_compare as ee
    import read_study as rs
    import reversal_1d_test as rv
    log = lambda m: print(m, file=sys.stderr)          # noqa: E731
    syms = {s: appmod.SYMBOLS[s] for s in appmod.SCAN_SYMBOLS}
    daily = rs.fetch_daily(syms, args.days, log=log)
    h1 = cc.fetch_history(syms, args.h4_days, log=log) if args.h4_days else {}
    series = {}
    for s in syms:
        by = {}
        if s in h1:
            by["4H"] = cc.aggregate(h1[s]["1H"], 4)
        if s in daily:
            by["1D"] = daily[s]
        if by:
            series[s] = by
    res = run(series, log=log, radar_fn=rv.radar_at)
    text = render_telegram(res)
    if args.telegram:
        import weekly_report
        try:
            sent = ee.send_parts(ee.split_message(text), weekly_report.send_private)
        except Exception as exc:                         # noqa: BLE001
            sent = False          # never print it: the URL carries the bot token
            print(f"telegram error: {type(exc).__name__}")
        print(f"breakouts: {res['n']}; telegram: {'sent' if sent else 'NOT sent'}")
        return 0 if sent else 1
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
