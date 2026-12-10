"""
The live fast-drop exit (HL_1D_SHOCK_EXIT=half) checks hourly closes. Would
checking 15-minute candles do better? A pre-registered test (written Dec 10
2026, before any run).

Why (owner): a 15m view sees a fast drop sooner. It also sees more noise.

The trades: every 1D signal at strength >= 62 (tao_case_1d_test.signal_at on
UTC days built from 15m candles + Fear & Greed), all scan coins, one per coin
per direction per 7 days, the engine's entry (filled within 24 hours) / stop /
targets, thirds off, stop to entry after TP1, 7 days max, costs - walked on
15-MINUTE candles (stop first inside a candle). Every variant closes HALF
once, before TP1, when the move against the trade reaches 0.5R (R = entry ->
stop) over its window:
  NONE    no fast-drop exit
  H1      as live: checked at each hourly close, window 4 hours
  M15_4H  checked at every 15m close, window 4 hours
  M15_1H  checked at every 15m close, window 1 hour (a faster shock)
Halves: OLDER / RECENT signals.

A 15m VERSION REPLACES H1 only if, in BOTH halves: its average R per trade is
>= H1's + 0.03 AND the per-trade difference vs H1 (paired) has t >= 2.
Context: full-loss share, average loss, drawdown, how many trades it cut.
Coins move together, so treat a borderline pass with care.

Before the real run: a dry run on random-walk prices with random signals.

    python -m shock_15m_test --days 900
    python -m shock_15m_test --dry-run 10
"""
from __future__ import annotations

import bisect
import random
import sys
from typing import Callable, Dict, List, Sequence

import be_rule_test as bt
import reversal_1d_test as rv
import tao_case_1d_test as tc

DAY_MS, HOUR_MS = bt.DAY_MS, bt.HOUR_MS
M15 = 15 * 60_000
PER_H = 4
FILL_B, HOLD_B = 24 * PER_H, 7 * 24 * PER_H
SHOCK_R = 0.5
VARIANTS = ("NONE", "H1", "M15_4H", "M15_1H")
RULES = {"H1": (PER_H, 4 * PER_H), "M15_4H": (1, 4 * PER_H), "M15_1H": (1, PER_H)}   # (check every, window) in 15m bars
GAP_R, MIN_T = 0.03, 2.0


def daily_from_15m(m15: Sequence[Dict]) -> List[Dict]:
    buckets: Dict[int, List[Dict]] = {}
    for c in m15:
        buckets.setdefault(int(c["timestamp"]) // DAY_MS * DAY_MS, []).append(c)
    out = []
    for ts in sorted(buckets):
        b = buckets[ts]
        if len(b) != 96:
            continue
        out.append({"timestamp": ts, "open": b[0]["open"], "close": b[-1]["close"],
                    "high": max(x["high"] for x in b), "low": min(x["low"] for x in b),
                    "volume": sum(float(x.get("volume") or 0) for x in b)})
    return out


def walk(direction: str, entry: float, stop: float, tps: Sequence[float], bars: Sequence[Dict], variant: str) -> Dict:
    sgn = 1 if direction == "LONG" else -1
    risk = abs(entry - stop)
    if risk <= 0 or not tps or sgn * (entry - stop) <= 0:
        return {"result": "skip"}
    fill = next((k for k, c in enumerate(bars[:FILL_B]) if float(c["low"]) <= entry <= float(c["high"])), None)
    if fill is None:
        return {"result": "not_filled"} if len(bars) >= FILL_B else {"result": "pending"}
    life = bars[fill:fill + HOLD_B]
    if len(life) < HOLD_B:
        return {"result": "pending"}
    every, window = RULES.get(variant, (0, 0))
    share = 1.0 / len(tps)
    left, banked, cur, pending, hits, cut = 1.0, 0.0, stop, list(tps), 0, False
    closes: List[float] = []

    def done(how, k):
        return {"result": how, "r": banked / risk - bt.COST * entry / risk, "bars": fill + k + 1, "cut": cut}

    for k, c in enumerate(life):
        hi, lo, cl = float(c["high"]), float(c["low"]), float(c["close"])
        if (lo <= cur) if sgn > 0 else (hi >= cur):
            banked += left * sgn * (cur - entry)
            return done("stop", k)
        now = [p for p in pending if ((hi >= p) if sgn > 0 else (lo <= p))]
        for p in now:
            take = min(share, left)
            banked += take * sgn * (p - entry)
            left -= take
            pending.remove(p)
            hits += 1
        if not pending or left <= 1e-12:
            return done("target", k)
        if now and hits >= 1:
            cur = entry
        closes.append(cl)
        if every and not cut and hits == 0 and (k + 1) % every == 0 and len(closes) > window:
            if sgn * (cl - closes[-1 - window]) / risk <= -SHOCK_R:
                cut = True
                part = left / 2
                banked += part * sgn * (cl - entry)
                left -= part
                share = left / max(1, len(pending))
    banked += left * sgn * (float(life[-1]["close"]) - entry)
    return done("expired", len(life) - 1)


def scan(m15: Sequence[Dict], sym: str, fg: Dict[int, int], *, signal_fn: Callable = tc.signal_at) -> List[Dict]:
    daily = daily_from_15m(m15)
    starts = [int(b["timestamp"]) for b in m15]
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
        bars = m15[j0:j0 + FILL_B + HOLD_B]
        res = {v: walk(d, entry, stop, tps, bars, v) for v in VARIANTS}
        if res["NONE"]["result"] in ("skip", "pending"):
            continue
        last[d] = i
        out.append({"symbol": sym, "ts": ts, "direction": d, **res})
    return out


def paired_t(evs: Sequence[Dict], v: str, base: str = "H1"):
    d = [e[v]["r"] - e[base]["r"] for e in evs if "r" in e[v] and "r" in e[base]]
    n = len(d)
    if n < 2:
        return None
    m = sum(d) / n
    var = sum((x - m) ** 2 for x in d) / (n - 1)
    return round(m / (var / n) ** 0.5, 2) if var > 0 else None


def stats(evs: Sequence[Dict], v: str) -> Dict:
    rows = sorted((e["ts"] + DAY_MS + e[v]["bars"] * M15, e[v]["r"]) for e in evs if "r" in e[v])
    rs = [r for _, r in rows]
    eq = peak = dd = 0.0
    for _, r in rows:
        eq += r
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    n = len(rs)
    losses = [r for r in rs if r <= 0]
    return {"n": n, "avg_r": round(sum(rs) / n, 3) if n else None, "total_r": round(sum(rs), 1),
            "max_dd": round(dd, 1), "avg_loss": round(sum(losses) / len(losses), 3) if losses else None,
            "full_loss_pct": round(100 * sum(r <= -0.9 for r in rs) / n, 1) if n else None,
            "cut_n": sum(1 for e in evs if e[v].get("cut"))}


def half_eval(evs: Sequence[Dict]) -> Dict:
    st = {v: stats(evs, v) for v in VARIANTS}
    tt = {v: paired_t(evs, v) for v in ("M15_4H", "M15_1H")}
    h1 = st["H1"]
    ok = {v: bool(st[v]["avg_r"] is not None and h1["avg_r"] is not None and st[v]["avg_r"] >= h1["avg_r"] + GAP_R
                  and tt[v] is not None and tt[v] >= MIN_T) for v in tt}
    return {"stats": st, "ok": ok, "t": tt}


def judge(evs: List[Dict]) -> Dict:
    if not evs:
        return {"halves": {}, "adopt": None, "coins": [], "split": None, "from": None, "n": 0}
    ts = sorted(e["ts"] for e in evs)
    split = ts[len(ts) // 2]
    halves = {"older": half_eval([e for e in evs if e["ts"] < split]),
              "recent": half_eval([e for e in evs if e["ts"] >= split])}
    passed = [v for v in ("M15_4H", "M15_1H") if all(h["ok"][v] for h in halves.values())]
    adopt = max(passed, key=lambda v: min(h["stats"][v]["avg_r"] for h in halves.values())) if passed else None
    return {"halves": halves, "adopt": adopt, "coins": sorted({e["symbol"] for e in evs}), "split": split,
            "from": ts[0], "n": len(evs)}


def simulate15(seed: int, coins: int = 8, days: int = 600) -> Dict[str, List[Dict]]:
    rnd = random.Random(seed)
    n = days * 96
    mkt = [rnd.gauss(0, 0.003) for _ in range(n)]
    out = {}
    for k in range(coins):
        p, bars = 100.0, []
        beta, vol = rnd.uniform(0.6, 1.4), rnd.uniform(0.003, 0.006)
        for i in range(n):
            o = p
            p *= max(0.5, 1 + beta * mkt[i] + rnd.gauss(0, vol))
            w = abs(rnd.gauss(0, vol / 2))
            bars.append({"timestamp": i * M15, "open": o, "close": p, "high": max(o, p) * (1 + w),
                         "low": min(o, p) * (1 - w), "volume": 1.0})
        out[f"C{k}"] = bars
    return out


def dry_run(n: int = 10) -> Dict:
    import tp_ladder_test as tl
    passes = {"M15_4H": 0, "M15_1H": 0}
    for s in range(n):
        evs = []
        for sym, m15 in simulate15(s).items():
            evs += scan(m15, sym, {}, signal_fn=tl.random_signal(s))
        res = judge(evs)
        for v in passes:
            passes[v] += bool(res["halves"]) and all(h["ok"][v] for h in res["halves"].values())
    return {"runs": n, "passes": passes}


NAMES = {"NONE": "no fast-drop exit", "H1": "H1 · as live: hourly check, 0.5R in 4h → close half",
         "M15_4H": "M15_4H · 15m check, 0.5R in 4h → close half", "M15_1H": "M15_1H · 15m check, 0.5R in 1h → close half"}


def _s(st: Dict) -> str:
    if not st["n"]:
        return "no trades"
    return (f"{st['n']} · avg {st['avg_r']:+.3f}R · total {st['total_r']:+.0f}R · avg loss {st['avg_loss']}R · "
            f"full losses {st['full_loss_pct']}% · cut {st['cut_n']} · max DD {st['max_dd']}R")


def render_telegram(res: Dict) -> str:
    L = ["⏱ Fast-drop exit: hourly check (live) vs 15-minute checks (pre-registered, 15m candles)",
         f"1D 62+ engine trades: {res['n']}, {len(res['coins'])} coins from {bt._d(res['from'])} · as live: engine "
         f"levels, thirds, stop to entry after TP1, 7 days max, costs · every variant closes HALF once before TP1 · "
         f"halves split {bt._d(res['split'])}"]
    if not res["halves"]:
        return "\n".join(L + ["no trades"])
    L.append("")
    for h, nm in (("older", "older half"), ("recent", "recent half")):
        e = res["halves"][h]
        L.append(f"━━ {nm}")
        for v in VARIANTS:
            mark = "" if v in ("NONE", "H1") else (f" · vs H1 t {e['t'][v]}" + (" ✅" if e["ok"][v] else " ❌"))
            L.append(f"  {NAMES[v]}: {_s(e['stats'][v])}{mark}")
        L.append("")
    L.append("Verdict: " + (f"SWITCH the live check to {NAMES[res['adopt']]} ✅" if res["adopt"]
                            else "keep the hourly check ❌ (no 15m version beats it)"))
    L.append(f"Rule fixed before the run: avg R ≥ H1's + {GAP_R:g} AND paired t ≥ {MIN_T:g} vs H1, in BOTH halves. "
             "Coins move together.")
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="shock_15m_test", description=__doc__.split("\n\n")[0])
    ap.add_argument("--days", type=int, default=900)
    ap.add_argument("--telegram", action="store_true")
    ap.add_argument("--dry-run", type=int, default=0)
    args = ap.parse_args(argv)
    if args.dry_run:
        print(dry_run(args.dry_run))
        return 0
    import app as appmod
    import entry_exit_compare as ee
    import scalp_compare as sc
    log = lambda m: print(m, file=sys.stderr)          # noqa: E731
    try:
        fg = tc.fetch_fear_greed()
    except Exception:                                    # noqa: BLE001
        fg = {}
    evs = []
    for sym in appmod.SCAN_SYMBOLS:                      # one coin at a time: 15m history is large
        got = sc.fetch_15m({sym: appmod.SYMBOLS[sym]}, args.days + 45, log=log)
        if sym in got:
            evs += scan(got[sym], sym, fg)
        log(f"  {sym}: scanned")                         # no results in the public log
    res = judge(evs)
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
