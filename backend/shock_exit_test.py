"""
Close a 1D trade when price moves very fast - against it or for it - before
TP1? A pre-registered test (written Dec 10 2026, before any run).

Why (owner): a fast drop or spike that does not reach a target or the stop
may be a sign to get out. Fast moves also often snap back (wicks), so the
test shows which way it goes.

The trades: tp1_only_test's population - every 1D signal at strength >= 62,
all scan coins, one per coin per direction per 7 days, the engine's entry
(filled within 24 hours) / stop / targets, thirds off, stop to entry after
TP1, 7 days max, walked on 1H candles, stop first inside an hour, 0.13% costs.
A SHOCK = the hour's close is >= 0.5R away from the close 4 hours earlier
(R = the trade's own entry -> stop), while TP1 has not been hit:
  A     as now
  ADV   a shock AGAINST the trade -> close at that hour's close
  FAV   a shock IN FAVOUR that did not reach TP1 -> close at that close (bank it)
  BOTH  either
  ADV50 / FAV50 / BOTH50   the same, but only HALF closes (once per trade);
        the rest keeps its stop and targets (added Dec 10 2026 AFTER the full
        close result - a follow-up, so read a pass with extra care)
Halves: OLDER / RECENT signals.

A SHOCK EXIT IS ADOPTED only if, in BOTH halves: its average R per trade is
>= A's + 0.03 AND its max drawdown is <= A's AND the per-trade difference vs A
(paired) has t >= 2. Context: how many trades it closed, average win / loss,
share of full losses. Coins move together, so treat a borderline pass with care.

Before the real run: a dry run on random-walk prices with random signals.

    python -m shock_exit_test --h1-days 900
    python -m shock_exit_test --dry-run 20
"""
from __future__ import annotations

import bisect
import sys
from typing import Callable, Dict, List, Sequence

import be_rule_test as bt
import cut_early_test as ce
import reversal_1d_test as rv
import tao_case_1d_test as tc
import tp_ladder_test as tl

DAY_MS = bt.DAY_MS
WINDOW_H, SHOCK_R = 4, 0.5
VARIANTS = ("A", "ADV", "FAV", "BOTH", "ADV50", "FAV50", "BOTH50")
GAP_R, MIN_T = 0.03, 2.0


def walk(direction: str, entry: float, stop: float, tps: Sequence[float], bars: Sequence[Dict],
         variant: str) -> Dict:
    sgn = 1 if direction == "LONG" else -1
    risk = abs(entry - stop)
    if risk <= 0 or not tps or sgn * (entry - stop) <= 0:
        return {"result": "skip"}
    fill = next((k for k, c in enumerate(bars[:bt.FILL_H]) if float(c["low"]) <= entry <= float(c["high"])), None)
    if fill is None:
        return {"result": "not_filled"} if len(bars) >= bt.FILL_H else {"result": "pending"}
    life = bars[fill:fill + bt.HOLD_H]
    if len(life) < bt.HOLD_H:
        return {"result": "pending"}
    share = 1.0 / len(tps)
    left, banked, cur, pending, hits, shock = 1.0, 0.0, stop, list(tps), 0, None
    closes: List[float] = []

    def done(how, k):
        return {"result": how, "r": banked / risk - bt.COST * entry / risk, "hours": fill + k + 1, "shock": shock}

    for k, c in enumerate(life):
        hi, lo, cl = float(c["high"]), float(c["low"]), float(c["close"])
        if (lo <= cur) if sgn > 0 else (hi >= cur):
            banked += left * sgn * (cur - entry)
            return done("stop", k)
        now = [p for p in pending if ((hi >= p) if sgn > 0 else (lo <= p))]
        for p in now:
            banked += share * sgn * (p - entry)
            left -= share
            pending.remove(p)
            hits += 1
        if not pending:
            return done("target", k)
        if now and hits >= 1:
            cur = entry
        closes.append(cl)
        half = variant.endswith("50")
        base = variant[:-2] if half else variant
        if variant != "A" and hits == 0 and shock is None and len(closes) > WINDOW_H:
            move = sgn * (cl - closes[-1 - WINDOW_H]) / risk
            if (move <= -SHOCK_R and base in ("ADV", "BOTH")) or (move >= SHOCK_R and base in ("FAV", "BOTH")):
                shock = "against" if move < 0 else "favour"
                if not half:
                    banked += left * sgn * (cl - entry)
                    return done("shock", k)
                part = left / 2                            # half out; the rest rides on
                banked += part * sgn * (cl - entry)
                left -= part
                share = left / max(1, len(pending))        # remaining targets split what is left
    banked += left * sgn * (float(life[-1]["close"]) - entry)
    return done("expired", len(life) - 1)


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
        res = {v: walk(d, entry, stop, tps, bars, v) for v in VARIANTS}
        if res["A"]["result"] in ("skip", "pending"):
            continue
        last[d] = i
        out.append({"symbol": sym, "ts": ts, "direction": d, **res})
    return out


def stats(evs: Sequence[Dict], v: str) -> Dict:
    st = bt.stats(evs, v)
    rs = [e[v]["r"] for e in evs if "r" in e[v]]
    losses, wins = [r for r in rs if r <= 0], [r for r in rs if r > 0]
    st["avg_loss"] = round(sum(losses) / len(losses), 3) if losses else None
    st["avg_win"] = round(sum(wins) / len(wins), 3) if wins else None
    st["full_loss_pct"] = round(100 * sum(r <= -0.9 for r in rs) / len(rs), 1) if rs else None
    st["shock_n"] = sum(1 for e in evs if e[v].get("shock"))
    return st


def half_eval(evs: Sequence[Dict]) -> Dict:
    st = {v: stats(evs, v) for v in VARIANTS}
    tt = {v: ce.paired_t(evs, v) for v in VARIANTS[1:]}
    a = st["A"]
    ok = {v: bool(st[v]["avg_r"] is not None and a["avg_r"] is not None and st[v]["avg_r"] >= a["avg_r"] + GAP_R
                  and st[v]["max_dd"] <= a["max_dd"] and tt[v] is not None and tt[v] >= MIN_T) for v in VARIANTS[1:]}
    return {"stats": st, "ok": ok, "t": tt}


def judge(evs: List[Dict]) -> Dict:
    if not evs:
        return {"halves": {}, "adopt": None, "coins": [], "split": None, "from": None, "n": 0}
    ts = sorted(e["ts"] for e in evs)
    split = ts[len(ts) // 2]
    halves = {"older": half_eval([e for e in evs if e["ts"] < split]),
              "recent": half_eval([e for e in evs if e["ts"] >= split])}
    passed = [v for v in VARIANTS[1:] if all(h["ok"][v] for h in halves.values())]
    adopt = max(passed, key=lambda v: min(h["stats"][v]["avg_r"] for h in halves.values())) if passed else None
    return {"halves": halves, "adopt": adopt, "coins": sorted({e["symbol"] for e in evs}), "split": split,
            "from": ts[0], "n": len(evs)}


def run(series: Dict[str, Dict[str, List[Dict]]], fg: Dict[int, int], *, log=print, **kw) -> Dict:
    evs = []
    for sym, s in series.items():
        evs += scan(s["1H"], s["1D"], sym, fg, **kw)
        log(f"  {sym}: scanned")                         # no results in the public log
    return judge(evs)


def dry_run(n: int = 20) -> Dict:
    passes = {v: 0 for v in VARIANTS[1:]}
    for s in range(n):
        res = run(tl.simulate(s), {}, log=lambda m: None, signal_fn=tl.random_signal(s))
        for v in passes:
            passes[v] += bool(res["halves"]) and all(h["ok"][v] for h in res["halves"].values())
    return {"runs": n, "passes": passes}


NAMES = {"A": "A · as now", "ADV": "ADV · fast move against (0.5R in 4h) → close",
         "FAV": "FAV · fast spike in favour, no TP1 → close", "BOTH": "BOTH · either",
         "ADV50": "ADV50 · fast move against → close HALF", "FAV50": "FAV50 · fast spike → bank HALF",
         "BOTH50": "BOTH50 · either → close HALF"}


def _s(st: Dict) -> str:
    if not st["n"]:
        return "no trades"
    return (f"{st['n']} · avg {st['avg_r']:+.3f}R · total {st['total_r']:+.0f}R · win {st['win_pct']}% "
            f"(avg win {st['avg_win']}R / loss {st['avg_loss']}R) · full losses {st['full_loss_pct']}% · "
            f"closed by shock {st['shock_n']} · max DD {st['max_dd']}R")


def render_telegram(res: Dict) -> str:
    L = ["⚡ Close a 1D trade (all or half) on a fast move (≥ 0.5R in 4h, before TP1)? (pre-registered; half is a follow-up)",
         f"1D 62+ engine trades: {res['n']}, {len(res['coins'])} coins from {bt._d(res['from'])} · as live: engine "
         f"levels, thirds, stop to entry after TP1, 7 days max, costs · halves split {bt._d(res['split'])}"]
    if not res["halves"]:
        return "\n".join(L + ["no trades"])
    L.append("")
    for h, nm in (("older", "older half"), ("recent", "recent half")):
        e = res["halves"][h]
        L.append(f"━━ {nm}")
        for v in VARIANTS:
            mark = "" if v == "A" else (f" · vs A t {e['t'][v]}" + (" ✅" if e["ok"][v] else " ❌"))
            L.append(f"  {NAMES[v]}: {_s(e['stats'][v])}{mark}")
        L.append("")
    L.append("Verdict: " + (f"ADOPT {NAMES[res['adopt']]} ✅" if res["adopt"] else "no shock exit beats A ❌ (keep the trade as is)"))
    L.append(f"Rule fixed before the run: avg R ≥ A's + {GAP_R:g} AND max DD ≤ A's AND paired t ≥ {MIN_T:g}, "
             "in BOTH halves. Coins move together.")
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="shock_exit_test", description=__doc__.split("\n\n")[0])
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
