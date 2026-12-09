"""
Add to an open 1D trade when a new same-way pick comes in? A pre-registered
test (written Dec 9 2026, before any run).

Why (owner): when a new pick arrives for a coin already being traded the same
way, the live book skips it (one trade per coin). Owner's idea: add it when
its entry is better, and move the position's stop / targets to the new pick.
For a short, a better (higher) entry means price went AGAINST the open trade,
so this adds to a loser and widens its stop - the test shows if that pays.

Replay: per coin, every 1D signal at strength >= 62 (tao_case_1d_test.
signal_at on UTC days from 1H candles + Fear & Greed), NO cooldown - a pick
can arrive while a trade is open, as live. One position per coin, walked on
1H candles as live: limit entry at the engine's price (cancelled after 24h),
the engine's stop and targets, a third off at each target, stop to the
(weighted) entry after the first target, closed at market after 7 days, stop
first inside an hour, 0.13% costs per unit. Each unit is sized to the same $
risk at ITS OWN stop at entry, so a unit's R = its result / its own risk.
A new pick while a trade is open the SAME way:
  A     skipped (as now). Other way or nothing open: a new trade as now.
  ADD   if the open trade has not hit TP1 and the new entry is BETTER than its
        entry (short: higher, long: lower): a second unit (limit, 24h); once it
        fills, the whole position takes the new pick's stop and targets and a
        new 7-day limit (2 units at most)
  SAFE  if the open trade HAS hit TP1 (stop at entry): the new pick opens as a
        second, separate trade with its own levels (2 at most)
Halves: OLDER / RECENT by when each position opened.

A VARIANT IS ADOPTED only if, in BOTH halves: its R per unit of risk is >= A's
+ 0.03 AND its max drawdown (R, by close) is <= A's AND its share of BIG
losses (a position losing <= -1.5R in total) is <= A's. Context: how often it
added. Coins move together, so treat a borderline pass with care.

Before the real run: a dry run on random-walk prices with random signals.

    python -m add_on_test --h1-days 900
    python -m add_on_test --dry-run 10
"""
from __future__ import annotations

import bisect
import sys
from typing import Callable, Dict, List, Optional, Sequence

import be_rule_test as bt
import reversal_1d_test as rv
import tao_case_1d_test as tc
import tp_ladder_test as tl

DAY_MS, HOUR_MS = bt.DAY_MS, bt.HOUR_MS
FILL_H, HOLD_H = bt.FILL_H, bt.HOLD_H
VARIANTS = ("A", "ADD", "SAFE")
GAP_R, BIG_LOSS = 0.03, -1.5


def signals(daily: Sequence[Dict], sym: str, fg: Dict[int, int], signal_fn: Callable) -> List[Dict]:
    out = []
    for i in range(rv.LOOKBACK - 1, len(daily)):
        window = list(daily[i - rv.LOOKBACK + 1:i + 1])
        ts = int(window[-1]["timestamp"])
        sig = signal_fn(window, sym, fg.get(ts // DAY_MS * DAY_MS)) or {}
        d, s = sig.get("direction"), float(sig.get("strength") or 0)
        if d not in ("LONG", "SHORT") or s < bt.FLOOR:
            continue
        try:
            e, sl = float(sig["entry"]), float(sig["sl"])
            tps = [float(x) for x in sig.get("tp_targets") or [] if x is not None]
        except (KeyError, TypeError, ValueError):
            continue
        sgn = 1 if d == "LONG" else -1
        if not tps or sgn * (e - sl) <= 0 or any(sgn * (t - e) <= 0 for t in tps):
            continue
        out.append({"ts": ts, "dir": d, "sgn": sgn, "entry": e, "sl": sl, "tps": sorted(tps, key=lambda t: sgn * t)})
    return out


class Pos:
    def __init__(self, sig: Dict, k: int, ts: int):
        self.sgn, self.dir = sig["sgn"], sig["dir"]
        self.units = [{"e": sig["entry"], "w": 1 / abs(sig["entry"] - sig["sl"]), "left": 1.0, "pnl": 0.0}]
        self.set_levels(sig, k)
        self.opened_ts = ts
        self.added = False

    def set_levels(self, sig: Dict, k: int) -> None:
        self.stop, self.pending, self.n = sig["sl"], list(sig["tps"]), len(sig["tps"])
        self.hits, self.deadline = 0, k + HOLD_H
        for u in self.units:
            u["share"] = u["left"] / self.n

    def avg_entry(self) -> float:
        ws = sum(u["w"] * u["left"] for u in self.units)
        return sum(u["w"] * u["left"] * u["e"] for u in self.units) / ws if ws else self.units[0]["e"]

    def _close(self, px: float) -> None:
        for u in self.units:
            u["pnl"] += u["left"] * self.sgn * (px - u["e"])
            u["left"] = 0.0

    def step(self, c: Dict, k: int) -> bool:
        """One hour; True when the position is closed."""
        hi, lo, cl = float(c["high"]), float(c["low"]), float(c["close"])
        s = self.sgn
        if (lo <= self.stop) if s > 0 else (hi >= self.stop):
            self._close(self.stop)
            return True
        now = [p for p in self.pending if ((hi >= p) if s > 0 else (lo <= p))]
        for p in now:
            for u in self.units:
                take = min(u["share"], u["left"])
                u["pnl"] += take * s * (p - u["e"])
                u["left"] -= take
            self.pending.remove(p)
            self.hits += 1
        if not self.pending:
            self._close(cl)                              # nothing left in practice
            return True
        if now:
            self.stop = self.avg_entry()
        if k + 1 >= self.deadline:
            self._close(cl)
            return True
        return False

    def result(self) -> Dict:
        rs = [u["pnl"] * u["w"] - bt.COST * u["e"] * u["w"] for u in self.units]
        return {"ts": self.opened_ts, "r": sum(rs), "units": len(rs), "added": self.added}


def simulate(h1: Sequence[Dict], sigs: Sequence[Dict], variant: str) -> List[Dict]:
    starts = [int(b["timestamp"]) for b in h1]
    at = {}
    for sg in sigs:
        at.setdefault(bisect.bisect_left(starts, sg["ts"] + DAY_MS), []).append(sg)
    out: List[Dict] = []
    positions: List[Pos] = []
    orders: List[Dict] = []                              # pending limit entries
    for k, c in enumerate(h1):
        for sg in at.get(k, []):
            same = [p for p in positions if p.dir == sg["dir"]]
            other = [p for p in positions if p.dir != sg["dir"]]
            if other or any(o["sig"]["dir"] != sg["dir"] for o in orders):
                continue
            if not positions and not orders:
                orders.append({"sig": sg, "exp": k + FILL_H, "kind": "new"})
            elif variant == "ADD" and len(same) == 1 and not orders and not same[0].added \
                    and same[0].hits == 0 and sg["sgn"] * (same[0].units[0]["e"] - sg["entry"]) > 0:
                orders.append({"sig": sg, "exp": k + FILL_H, "kind": "add", "pos": same[0]})
            elif variant == "SAFE" and len(same) == 1 and not orders and same[0].hits >= 1:
                orders.append({"sig": sg, "exp": k + FILL_H, "kind": "new"})
        hi, lo = float(c["high"]), float(c["low"])
        for o in list(orders):
            e = o["sig"]["entry"]
            if lo <= e <= hi:
                orders.remove(o)
                if o["kind"] == "new":
                    positions.append(Pos(o["sig"], k, o["sig"]["ts"]))
                elif o["pos"] in positions:
                    p = o["pos"]
                    p.units.append({"e": e, "w": 1 / abs(e - o["sig"]["sl"]), "left": 1.0, "pnl": 0.0})
                    p.set_levels(o["sig"], k)
                    p.added = True
            elif k >= o["exp"] or (o["kind"] == "add" and o["pos"] not in positions):
                orders.remove(o)
        for p in list(positions):
            if p.step(c, k):
                positions.remove(p)
                res = p.result()
                res["close_ms"] = int(c["timestamp"]) + HOUR_MS
                out.append(res)
    return out


def stats(rows: Sequence[Dict]) -> Dict:
    n = len(rows)
    units = sum(r["units"] for r in rows)
    tot = sum(r["r"] for r in rows)
    eq = peak = dd = 0.0
    for r in sorted(rows, key=lambda x: x["close_ms"]):
        eq += r["r"]
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    return {"n": n, "units": units, "r_per_unit": round(tot / units, 3) if units else None,
            "total_r": round(tot, 1), "max_dd": round(dd, 1),
            "big_pct": round(100 * sum(r["r"] <= BIG_LOSS for r in rows) / n, 1) if n else None,
            "worst": round(min((r["r"] for r in rows), default=0.0), 2),
            "added": sum(1 for r in rows if r["added"] or r["units"] > 1)}


def judge(per: Dict[str, List[Dict]]) -> Dict:
    a_all = per["A"]
    if not a_all:
        return {"halves": {}, "adopt": None, "n": 0}
    ts = sorted(r["ts"] for r in a_all)
    split = ts[len(ts) // 2]
    halves = {}
    for h, f in (("older", lambda r: r["ts"] < split), ("recent", lambda r: r["ts"] >= split)):
        st = {v: stats([r for r in per[v] if f(r)]) for v in VARIANTS}
        a = st["A"]
        ok = {v: bool(st[v]["r_per_unit"] is not None and a["r_per_unit"] is not None
                      and st[v]["r_per_unit"] >= a["r_per_unit"] + GAP_R and st[v]["max_dd"] <= a["max_dd"]
                      and st[v]["big_pct"] is not None and st[v]["big_pct"] <= (a["big_pct"] or 0))
              for v in VARIANTS[1:]}
        halves[h] = {"stats": st, "ok": ok}
    passed = [v for v in VARIANTS[1:] if all(h["ok"][v] for h in halves.values())]
    adopt = max(passed, key=lambda v: min(h["stats"][v]["r_per_unit"] for h in halves.values())) if passed else None
    return {"halves": halves, "adopt": adopt, "n": len(a_all), "split": split, "from": ts[0]}


def run(series: Dict[str, Dict[str, List[Dict]]], fg: Dict[int, int], *, log=print,
        signal_fn: Callable = tc.signal_at) -> Dict:
    per = {v: [] for v in VARIANTS}
    for sym, s in series.items():
        sigs = signals(s["1D"], sym, fg, signal_fn)
        for v in VARIANTS:
            per[v] += simulate(s["1H"], sigs, v)
        log(f"  {sym}: scanned")                         # no results in the public log
    res = judge(per)
    res["coins"] = sorted(series)
    return res


def dry_run(n: int = 10) -> Dict:
    passes = {v: 0 for v in VARIANTS[1:]}
    for s in range(n):
        res = run(tl.simulate(s), {}, log=lambda m: None, signal_fn=tl.random_signal(s))
        for v in passes:
            passes[v] += bool(res["halves"]) and all(h["ok"][v] for h in res["halves"].values())
    return {"runs": n, "passes": passes}


NAMES = {"A": "A · skip a same-way pick (as now)",
         "ADD": "ADD · add when the entry is better, move stop / targets to the new pick",
         "SAFE": "SAFE · a 2nd separate trade only once the open one hit TP1"}


def _s(st: Dict) -> str:
    if not st["n"]:
        return "no positions"
    return (f"{st['n']} positions / {st['units']} units · {st['r_per_unit']:+.3f}R per unit · total "
            f"{st['total_r']:+.0f}R · max DD {st['max_dd']}R · big losses (≤ {BIG_LOSS:g}R) {st['big_pct']}% · "
            f"worst {st['worst']}R · added {st['added']}")


def render_telegram(res: Dict) -> str:
    L = ["➕ Add to an open 1D trade when a new same-way pick comes in? (pre-registered, 1H candles)",
         f"1D 62+ picks, {len(res.get('coins') or [])} coins from {bt._d(res.get('from'))}, no cooldown · one "
         f"position per coin as live (limit entry 24h, thirds, stop to entry after TP1, 7 days, costs) · each unit "
         f"sized to the same $ risk · halves split {bt._d(res.get('split'))}"]
    if not res["halves"]:
        return "\n".join(L + ["no trades"])
    L.append("")
    for h, nm in (("older", "older half"), ("recent", "recent half")):
        e = res["halves"][h]
        L.append(f"━━ {nm}")
        for v in VARIANTS:
            mark = "" if v == "A" else (" ✅" if e["ok"][v] else " ❌")
            L.append(f"  {NAMES[v]}: {_s(e['stats'][v])}{mark}")
        L.append("")
    L.append("Verdict: " + (f"ADOPT {NAMES[res['adopt']]} ✅" if res["adopt"] else "no variant beats A ❌ (keep skipping same-way picks)"))
    L.append(f"Rule fixed before the run: R per unit ≥ A's + {GAP_R:g} AND max DD ≤ A's AND big-loss share ≤ A's, "
             "in BOTH halves. Coins move together.")
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="add_on_test", description=__doc__.split("\n\n")[0])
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
