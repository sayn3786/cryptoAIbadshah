"""
The 1D exit plan on picks no exit study has seen. A pre-registered test
(written Dec 28 2026, before any run).

Why: the live 1D record wins ~67% of its picks but is about flat in R, and
the stop-width check showed it is not a sizing effect: the payoff is the
problem. be_rule_test, tp1_only_test and tp1_weak_test already tried exits on
~2.5 years of hourly history (picks from about June 2024 on), and none passed
cleanly. Hourly candles go back much further, so this asks the same question
on the OLDER picks those studies never read.

The picks: be_rule_test's population - every 1D signal at strength >= 62
(tao_case_1d_test.signal_at on UTC days built from 1H candles + Fear & Greed),
all scan coins, one per coin per direction per 7 days; the ENGINE's entry
(filled within 24h), stop and targets; closed at market after 7 days; walked
on 1H candles, stop first inside an hour; 0.13% costs. R = result / the risk.
History: Binance 1H candles for the ~3.4 years ENDING 2024-06-01 (picks from
about mid-2021 - after the daily look-back - to May 2024).

Exit plans (stop and target prices never change):
  A   as now: a third at TP1 / TP2 / TP3, stop to entry after TP1
  B   the same, but the original stop stays after TP1
  C   the same, but the stop moves to entry only after TP2
  O   everything closed at TP1
  H   half at TP1, half at TP2, stop to entry after TP1
  W   the live shadow's rule: O while BTC's daily close on the signal day is
      below its 50-day EMA, otherwise A

A PLAN REPLACES A only if, in BOTH halves (OLDER / RECENT, split at the middle
pick): its average R per trade is >= A's + 0.03 AND its total R / max
drawdown is >= A's. Of those that pass, the one with the higher worse-half
average R. Coins move together, so treat a borderline pass with care. A pass
is a candidate for a new strategy version, never a live change by itself.

    python -m exit_1d_unseen_test [--end 2024-06-01 --days 1250]
"""
from __future__ import annotations

import argparse
import bisect
import sys
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional, Sequence

import be_rule_test as bt
import reversal_1d_test as rv
import shadow_tp1_btc as sh
import tao_case_1d_test as tc

DAY_MS, HOUR_MS = bt.DAY_MS, bt.HOUR_MS
PLANS = ("A", "B", "C", "O", "H", "W")
GAP_R = bt.GAP_R
NAMES = {"A": "A · thirds, stop to entry after TP1 (as now)",
         "B": "B · thirds, original stop stays",
         "C": "C · thirds, stop to entry after TP2",
         "O": "O · everything at TP1",
         "H": "H · half TP1 / half TP2, stop to entry after TP1",
         "W": "W · O while BTC < 50-day EMA, else A (the live shadow)"}


def walk_all(d: str, entry: float, stop: float, tps: Sequence[float], bars: Sequence[Dict],
             weak: Optional[bool]) -> Dict[str, Dict]:
    res = {"A": bt.walk(d, entry, stop, tps, bars, "A"),
           "B": bt.walk(d, entry, stop, tps, bars, "B"),
           "C": bt.walk(d, entry, stop, tps, bars, "C"),
           "O": bt.walk(d, entry, stop, tps[:1], bars, "A"),
           "H": bt.walk(d, entry, stop, tps[:2], bars, "A")}
    res["W"] = res["O"] if weak else res["A"]
    return res


def scan(h1: Sequence[Dict], daily: Sequence[Dict], sym: str, fg: Dict[int, int],
         weak: Dict[int, Optional[bool]], *, signal_fn: Callable = tc.signal_at) -> List[Dict]:
    starts = [int(b["timestamp"]) for b in h1]
    out, last = [], {}
    for i in range(rv.LOOKBACK - 1, len(daily)):
        window = list(daily[i - rv.LOOKBACK + 1:i + 1])
        ts = int(window[-1]["timestamp"])
        sig = signal_fn(window, sym, fg.get(ts // DAY_MS * DAY_MS)) or {}
        d, s = sig.get("direction"), float(sig.get("strength") or 0)
        if d not in ("LONG", "SHORT") or s < bt.FLOOR:
            continue
        if d in last and i - last[d] < bt.COOLDOWN_D:
            continue
        try:
            entry, stop = float(sig["entry"]), float(sig["sl"])
            tps = [float(x) for x in sig.get("tp_targets") or [] if x is not None]
        except (KeyError, TypeError, ValueError):
            continue
        if not tps:
            continue
        j0 = bisect.bisect_left(starts, ts + DAY_MS)          # the first hour after the daily close
        bars = h1[j0:j0 + bt.FILL_H + bt.HOLD_H]
        res = walk_all(d, entry, stop, tps, bars, weak.get(ts + DAY_MS))
        if res["A"]["result"] in ("skip", "pending"):
            continue
        last[d] = i
        out.append({"symbol": sym, "ts": ts, "direction": d, "weak": weak.get(ts + DAY_MS), **res})
    return out


def half_eval(evs: Sequence[Dict]) -> Dict:
    st = {v: bt.stats(evs, v) for v in PLANS}
    a = st["A"]
    ok = {}
    for v in PLANS[1:]:
        s = st[v]
        ok[v] = (s["avg_r"] is not None and a["avg_r"] is not None and s["avg_r"] >= a["avg_r"] + GAP_R
                 and s["ratio"] is not None and (a["ratio"] is None or s["ratio"] >= a["ratio"]))
    return {"stats": st, "ok": ok, "longs": sum(1 for e in evs if e["direction"] == "LONG"),
            "shorts": sum(1 for e in evs if e["direction"] == "SHORT")}


def run(series: Dict[str, Dict[str, List[Dict]]], fg: Dict[int, int], *, log=print, **kw) -> Dict:
    btc = (series.get("BTC") or {}).get("1D") or []
    weak = sh.btc_weak_by_close(btc)
    evs = []
    for sym, s in series.items():
        evs += scan(s["1H"], s["1D"], sym, fg, weak, **kw)
        log(f"  {sym}: scanned")                         # no results in the public log
    if not evs:
        return {"halves": {}, "adopt": None, "coins": [], "split": None, "from": None, "to": None, "n": 0}
    ts = sorted(e["ts"] for e in evs)
    split = ts[len(ts) // 2]
    halves = {"older": half_eval([e for e in evs if e["ts"] < split]),
              "recent": half_eval([e for e in evs if e["ts"] >= split])}
    passed = [v for v in PLANS[1:] if halves["older"]["ok"][v] and halves["recent"]["ok"][v]]
    adopt = max(passed, key=lambda v: min(halves["older"]["stats"][v]["avg_r"],
                                          halves["recent"]["stats"][v]["avg_r"])) if passed else None
    return {"halves": halves, "adopt": adopt, "coins": sorted({e["symbol"] for e in evs}),
            "split": split, "from": ts[0], "to": ts[-1], "n": len(evs),
            "weak_n": sum(1 for e in evs if e["weak"])}


def render_telegram(res: Dict) -> str:
    L = ["🚪 1D exit plans on UNSEEN picks (pre-registered)",
         f"{bt._d(res['from'])} → {bt._d(res['to'])} · {res['n']} picks · {len(res['coins'])} coins · "
         f"BTC weak on {res.get('weak_n', 0)} of them",
         "Engine picks >= 62, entry within 24h, 7-day hold, 1H walk (stop first), 0.13% costs. "
         "No exit study has read these picks.", ""]
    for nm, key in (("OLDER half", "older"), ("RECENT half", "recent")):
        e = res["halves"].get(key)
        if not e:
            continue
        L.append(f"━━ {nm} (from {bt._d(res['split'])} on)" if key == "recent" else
                 f"━━ {nm} (before {bt._d(res['split'])})")
        L.append(f"  {e['longs']} longs · {e['shorts']} shorts")
        for v in PLANS:
            mark = "" if v == "A" else (" ✅" if e["ok"][v] else "")
            L.append(f"  {NAMES[v]}: {bt._s(e['stats'][v])}{mark}")
        L.append("")
    L.append("Verdict: " + (f"{NAMES[res['adopt']]} beats A in both halves ✅ - a candidate for a new "
                            "strategy version (needs your approval)" if res["adopt"]
                            else "no plan beats A in both halves ❌ - keep the current exit"))
    L.append(f"Rule fixed before the run: avg R >= A's + {GAP_R:g} AND total/max DD >= A's, in BOTH halves. "
             "Coins move together. Nothing changed live.")
    return "\n".join(L)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="exit_1d_unseen_test", description=__doc__.split("\n\n")[0])
    ap.add_argument("--end", default="2024-06-01", help="the history ends here (UTC date)")
    ap.add_argument("--days", type=int, default=1250)
    ap.add_argument("--telegram", action="store_true")
    args = ap.parse_args(argv)
    import app as appmod
    import cadence_compare as cc
    import entry_exit_compare as ee
    log = lambda m: print(m, file=sys.stderr)          # noqa: E731
    try:
        fg = tc.fetch_fear_greed()
    except Exception:                                    # noqa: BLE001
        fg = {}
    end_ms = int(datetime.strptime(args.end, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)
    h1 = cc.fetch_history({s: appmod.SYMBOLS[s] for s in appmod.SCAN_SYMBOLS}, args.days,
                          end_ms=end_ms, log=log)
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
        print(f"coins replayed: {len(res['coins'])}; picks: {res['n']}; "
              f"telegram: {'sent' if sent else 'NOT sent'}")
        return 0 if sent else 1
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
