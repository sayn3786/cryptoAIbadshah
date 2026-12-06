"""
Closer TP2 / TP3 on 1D picks? A pre-registered test (written Dec 6 2026,
before any run).

Why: today's 1D picks had TP2 18-33% and TP3 30-50% from entry - mostly the
R-multiple ladder hitting its distance caps - while TP1 sat 6-13% away. The
v48 analytics found TP2 reached ~6% of the time. If the last two thirds
almost never bank, closer targets may pay more.

The trades: be_rule_test's population - every 1D signal at strength >= 62
(tao_case_1d_test.signal_at on UTC days built from 1H candles + Fear &
Greed), all scan coins, one per coin per direction per 7 days; the ENGINE's
entry (filled within 24 hours), stop and TP1; a third off at each target;
the stop to entry after TP1 (the live rule); closed at market after 7 days;
walked on 1H candles, stop first inside an hour; 0.13% costs. R = result /
the original risk. Only TP2 and TP3 change, and only ever CLOSER (a target
the engine already put closer stays where it is). d1/d2/d3 = the engine's
TP distances from entry, R = entry -> stop:
  A   as now: the engine's TP2 / TP3
  H   half step: TP2 halfway between TP1 and the engine's TP2; TP3 = the
      engine's TP2
  R   fixed R: TP2 = min(d2, 1.5R), TP3 = min(d3, 2.5R)
  K   from TP1: TP2 = min(d2, 1.6 x d1), TP3 = min(d3, 2.4 x d1)
  (each rung kept >= 1.15 x the one before it, so they stay in order)
Hourly history reaches ~2.5 years: OLDER and RECENT halves of the signals
(split at the middle signal).

A LADDER REPLACES A only if, in BOTH halves: its average R per trade is
>= A's + 0.03 AND its return / max drawdown is >= A's. Of those that pass,
the one with the higher worse-half average R. How often TP2 / TP3 were
reached is context. Coins move together, so treat a borderline pass with care.

Before the real run: a dry run on random-walk prices with random signals
(no edge by construction) - a ladder must not pass there more than by chance.

    python -m tp_ladder_test --h1-days 900
    python -m tp_ladder_test --dry-run 20
"""
from __future__ import annotations

import bisect
import random
import sys
from typing import Callable, Dict, List, Optional, Sequence

import be_rule_test as bt
import reversal_1d_test as rv
import tao_case_1d_test as tc

DAY_MS, HOUR_MS = bt.DAY_MS, bt.HOUR_MS
VARIANTS = ("A", "H", "R", "K")
GAP_R = 0.03
STEP = 1.15


def ladder(direction: str, entry: float, stop: float, tps: Sequence[float], variant: str) -> Optional[List[float]]:
    """The variant's TP1/2/3 prices (TP1 and the stop never change)."""
    tps = list(tps)
    if len(tps) < 3:
        return tps if tps else None
    sgn = 1 if direction == "LONG" else -1
    risk = abs(entry - stop)
    d1, d2, d3 = (abs(t - entry) for t in tps[:3])
    if variant == "A":
        n2, n3 = d2, d3
    elif variant == "H":
        n2, n3 = d1 + (d2 - d1) / 2, d2
    elif variant == "R":
        n2, n3 = min(d2, 1.5 * risk), min(d3, 2.5 * risk)
    elif variant == "K":
        n2, n3 = min(d2, 1.6 * d1), min(d3, 2.4 * d1)
    else:
        raise ValueError(variant)
    if variant != "A":
        n2 = min(d2, max(n2, d1 * STEP))
        n3 = min(d3, max(n3, n2 * STEP))
    return [tps[0], entry + sgn * n2, entry + sgn * n3]


def reached(direction: str, entry: float, stop: float, tps: Sequence[float], bars: Sequence[Dict]) -> int:
    """How many of the targets the trade reached (live rule: stop to entry after TP1)."""
    sgn = 1 if direction == "LONG" else -1
    fill = next((k for k, c in enumerate(bars[:bt.FILL_H]) if float(c["low"]) <= entry <= float(c["high"])), None)
    if fill is None:
        return 0
    cur, hits, pending = stop, 0, list(tps)
    for c in bars[fill:fill + bt.HOLD_H]:
        hi, lo = float(c["high"]), float(c["low"])
        if (lo <= cur) if sgn > 0 else (hi >= cur):
            return hits
        now = [p for p in pending if ((hi >= p) if sgn > 0 else (lo <= p))]
        for p in now:
            pending.remove(p)
            hits += 1
        if not pending:
            return hits
        if now and hits >= 1:
            cur = entry
    return hits


def scan(h1: Sequence[Dict], daily: Sequence[Dict], sym: str, fg: Dict[int, int], *,
         signal_fn: Callable = tc.signal_at) -> List[Dict]:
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
        j0 = bisect.bisect_left(starts, ts + DAY_MS)
        bars = h1[j0:j0 + bt.FILL_H + bt.HOLD_H]
        res, hit = {}, {}
        for v in VARIANTS:
            lv = ladder(d, entry, stop, tps, v)
            res[v] = bt.walk(d, entry, stop, lv, bars, "A")
            hit[v] = reached(d, entry, stop, lv, bars) if "r" in res[v] else None
        if res["A"]["result"] in ("skip", "pending"):
            continue
        last[d] = i
        risk = abs(entry - stop)
        out.append({"symbol": sym, "ts": ts, "direction": d, "hits": hit,
                    "d2_r": abs(tps[1] - entry) / risk if len(tps) > 1 and risk else None,
                    "changed": ladder(d, entry, stop, tps, "R") != ladder(d, entry, stop, tps, "A"), **res})
    return out


def half_eval(evs: Sequence[Dict]) -> Dict:
    st = {v: bt.stats(evs, v) for v in VARIANTS}
    for v in VARIANTS:
        h = [e["hits"][v] for e in evs if e["hits"][v] is not None]
        st[v]["tp2_pct"] = round(100 * sum(x >= 2 for x in h) / len(h), 1) if h else None
        st[v]["tp3_pct"] = round(100 * sum(x >= 3 for x in h) / len(h), 1) if h else None
    a = st["A"]
    ok = {v: bool(st[v]["avg_r"] is not None and a["avg_r"] is not None and st[v]["avg_r"] >= a["avg_r"] + GAP_R
                  and st[v]["ratio"] is not None and (a["ratio"] is None or st[v]["ratio"] >= a["ratio"]))
          for v in VARIANTS[1:]}
    return {"stats": st, "ok": ok}


def judge(evs: Sequence[Dict]) -> Dict:
    if not evs:
        return {"halves": {}, "adopt": None, "coins": [], "split": None, "from": None, "n": 0}
    ts = sorted(e["ts"] for e in evs)
    split = ts[len(ts) // 2]
    halves = {"older": half_eval([e for e in evs if e["ts"] < split]),
              "recent": half_eval([e for e in evs if e["ts"] >= split])}
    passed = [v for v in VARIANTS[1:] if halves["older"]["ok"][v] and halves["recent"]["ok"][v]]
    adopt = max(passed, key=lambda v: min(halves["older"]["stats"][v]["avg_r"],
                                          halves["recent"]["stats"][v]["avg_r"])) if passed else None
    d2 = sorted(e["d2_r"] for e in evs if e.get("d2_r"))
    return {"halves": halves, "adopt": adopt, "coins": sorted({e["symbol"] for e in evs}), "split": split,
            "from": ts[0], "n": len(evs), "changed_pct": round(100 * sum(e["changed"] for e in evs) / len(evs), 1),
            "median_tp2_r": round(d2[len(d2) // 2], 2) if d2 else None}


def run(series: Dict[str, Dict[str, List[Dict]]], fg: Dict[int, int], *, log=print, **kw) -> Dict:
    evs = []
    for sym, s in series.items():
        evs += scan(s["1H"], s["1D"], sym, fg, **kw)
        log(f"  {sym}: scanned")                         # no results in the public log
    return judge(evs)


# ── the random-walk dry run ──────────────────────────────────────────────────
def simulate(seed: int, coins: int = 12, days: int = 900) -> Dict[str, Dict[str, List[Dict]]]:
    """Random-walk 1H candles sharing a market factor - no edge anywhere."""
    import cadence_compare as cc
    rnd = random.Random(seed)
    hours = days * 24
    mkt = [rnd.gauss(0, 0.006) for _ in range(hours)]
    out = {}
    for k in range(coins):
        p, bars = 100.0, []
        beta, vol = rnd.uniform(0.6, 1.4), rnd.uniform(0.006, 0.012)
        for h in range(hours):
            o = p
            p *= max(0.5, 1 + beta * mkt[h] + rnd.gauss(0, vol))
            wig = abs(rnd.gauss(0, vol / 2))
            bars.append({"timestamp": h * HOUR_MS, "open": o, "close": p, "high": max(o, p) * (1 + wig),
                         "low": min(o, p) * (1 - wig), "volume": 1.0})
        out[f"C{k}"] = {"1H": bars, "1D": cc.aggregate(bars, 24)}
    return out


def random_signal(seed: int) -> Callable:
    """Random picks with engine-like levels: stop 6-16%, TP1 0.5-1R (support),
    TP2 / TP3 on the capped R ladder - the shape of today's picks."""
    def fn(window, sym, _fg):
        rnd = random.Random(f"{seed}:{sym}:{window[-1]['timestamp']}")
        if rnd.random() > 0.15:
            return None
        d = rnd.choice(("LONG", "SHORT"))
        sgn = 1 if d == "LONG" else -1
        e = float(window[-1]["close"]) * (1 - sgn * rnd.uniform(0, 0.01))
        r = e * rnd.uniform(0.06, 0.16)
        tps = [e + sgn * r * rnd.uniform(0.5, 1.0), e + sgn * min(r * 2.4, e * 0.30),
               e + sgn * min(r * 3.4, e * 0.50)]
        if tps[2] <= 0 or sgn * (tps[2] - tps[1]) <= 0:
            return None
        return {"direction": d, "strength": 70, "entry": e, "sl": e - sgn * r, "tp_targets": tps}
    return fn


def dry_run(n: int = 20) -> Dict:
    passes = {v: 0 for v in VARIANTS[1:]}
    for s in range(n):
        res = run(simulate(s), {}, log=lambda m: None, signal_fn=random_signal(s))
        for v in passes:
            passes[v] += all(res["halves"][h]["ok"][v] for h in res["halves"]) if res["halves"] else 0
    return {"runs": n, "passes": passes}


# ── report ───────────────────────────────────────────────────────────────────
NAMES = {"A": "A · engine TP2/TP3 (as now)", "H": "H · half step (TP3 = old TP2)",
         "R": "R · TP2 1.5R / TP3 2.5R", "K": "K · TP2 1.6× / TP3 2.4× TP1"}


def _s(st: Dict) -> str:
    if not st["n"]:
        return "no trades"
    return (f"{st['n']} · avg {st['avg_r']:+.3f}R · total {st['total_r']:+.0f}R · win {st['win_pct']}% · "
            f"max DD {st['max_dd']}R · return/DD {st['ratio']} · TP2 {st['tp2_pct']}% / TP3 {st['tp3_pct']}%")


def render_telegram(res: Dict) -> str:
    L = ["🎯 Closer TP2 / TP3 on 1D picks? (pre-registered, 1H candles)",
         f"1D 62+ engine trades: {res['n']}, {len(res['coins'])} coins from {bt._d(res['from'])} · engine entry / "
         f"stop / TP1, thirds off, stop to entry after TP1, 7 days max, costs · halves split {bt._d(res['split'])}"]
    if not res["halves"]:
        return "\n".join(L + ["no trades"])
    L += [f"engine TP2 median {res['median_tp2_r']}R from entry · ladder R moves the targets on "
          f"{res['changed_pct']}% of trades", ""]
    for h, nm in (("older", "older half"), ("recent", "recent half")):
        e = res["halves"][h]
        L.append(f"━━ {nm}")
        for v in VARIANTS:
            mark = "" if v == "A" else (" ✅" if e["ok"][v] else " ❌")
            L.append(f"  {NAMES[v]}: {_s(e['stats'][v])}{mark}")
        L.append("")
    L.append("Verdict: " + (f"REPLACE A with {NAMES[res['adopt']]} ✅" if res["adopt"]
                            else "none beats A ❌ (keep the engine's TP2 / TP3)"))
    L.append(f"Rule fixed before the run: avg R ≥ A's + {GAP_R:g} AND return/DD ≥ A's, in BOTH halves. "
             "TP1 and the stop unchanged. Coins move together.")
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="tp_ladder_test", description=__doc__.split("\n\n")[0])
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
