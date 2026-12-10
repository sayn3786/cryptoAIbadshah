"""
15m scalp: lower the score to 90 but only take setups with a good R:R? A
pre-registered replay (written Dec 10 2026, before any run).

Why (owner): more scalps from score 90+, kept to the ones with room to run.
On Nov 1 the owner went back from 88 to 100 (88 lost more in three replays);
R:R was never a filter (every target is >= 1.5R by construction, so a useful
bar is 2R: a real swing target).

The replay uses the LIVE scalp code (scalp_live.blend: the 15m engine read +
capped structure / reversal context + the 1H read; scalp_live.exits: swing or
ATR stop, swing or 1.5R target) on every closed 15m candle of the 18 scalp
coins, then trades it as live: market entry at the next open, stop to entry
once 1R in favour, closed after 24 hours, one position per coin, costs (entry
/ stop / time exit 6.5 bps, target 1.5 bps). Results in R. Not replayed: the
session / lean filters, the entry-quality guard, the 4-open cap, flips.
  LIVE       score >= 100 (today's default)
  S90        score >= 90 (context)
  S100_RR2   score >= 100 and R:R >= 2 (context)
  S90_RR2    score >= 90 and R:R >= 2 (the proposal)
Halves: OLDER / RECENT setups.

S90_RR2 IS ADOPTED only if, in BOTH halves: >= 30 trades AND avg R > 0 AND its
total R >= LIVE's AND its total R beats 95% of 1000 runs with each trade's
DIRECTION flipped at random (same coins, times and exit rules - the direction
has to be skill, not the timing). Coins move together; scalps are noisy.

    python -m scalp_rr_test --days 120
    python -m scalp_rr_test --dry-run 5
"""
from __future__ import annotations

import bisect
import random
import sys
from typing import Callable, Dict, List, Optional, Sequence

import scalp_live as sl
import sweep_fvg as sf

M15, H1 = sl.M15_MS, 3_600_000
HOLD_B = 96
COST_TAKER, COST_MAKER = 0.00065, 0.00015
FLOOR = 85.0
VARIANTS = {"LIVE": (100.0, 0.0), "S90": (90.0, 0.0), "S100_RR2": (100.0, 2.0), "S90_RR2": (90.0, 2.0)}
MIN_N, RAND_N, RAND_Q = 30, 1000, 0.95


def hourly(m15: Sequence[Dict]) -> List[Dict]:
    out, cur = [], None
    for b in m15:
        h = int(b["timestamp"]) // H1 * H1
        if cur is None or cur["timestamp"] != h:
            if cur is not None and cur["_n"] == 4:
                out.append(cur)
            cur = {"timestamp": h, "open": b["open"], "high": b["high"], "low": b["low"], "close": b["close"],
                   "volume": float(b.get("volume") or 0), "_n": 1}
        else:
            cur.update(high=max(cur["high"], b["high"]), low=min(cur["low"], b["low"]), close=b["close"],
                       volume=cur["volume"] + float(b.get("volume") or 0), _n=cur["_n"] + 1)
    if cur is not None and cur["_n"] == 4:
        out.append(cur)
    return out


def walk(direction: str, close: float, sl_px: float, target: float, fwd: Sequence[Dict]) -> Optional[Dict]:
    """Market entry at fwd[0]'s open; stop to entry at +1R; 24h max. R from the close."""
    if len(fwd) < HOLD_B:
        return None
    sgn = 1 if direction == "LONG" else -1
    risk = abs(close - sl_px)
    if risk <= 0:
        return None
    entry = float(fwd[0]["open"])
    if sgn * (entry - sl_px) <= 0 or sgn * (target - entry) <= 0:
        return {"r": 0.0, "bars": 1, "how": "gapped"}          # gapped through a level: no trade
    stop, moved = sl_px, False
    for k, c in enumerate(fwd[:HOLD_B]):
        hi, lo = float(c["high"]), float(c["low"])
        if (lo <= stop) if sgn > 0 else (hi >= stop):
            return {"r": (sgn * (stop - entry) - COST_TAKER * entry - COST_TAKER * stop) / risk, "bars": k + 1,
                    "how": "stop" if not moved else "breakeven"}
        if (hi >= target) if sgn > 0 else (lo <= target):
            return {"r": (sgn * (target - entry) - COST_TAKER * entry - COST_MAKER * target) / risk,
                    "bars": k + 1, "how": "target"}
        if not moved and sgn * ((hi if sgn > 0 else lo) - entry) >= risk:
            stop, moved = entry, True
    px = float(fwd[HOLD_B - 1]["close"])
    return {"r": (sgn * (px - entry) - 2 * COST_TAKER * entry) / risk, "bars": HOLD_B, "how": "time"}


def scan(m15: Sequence[Dict], sym: str, read_fn: Callable, *, start_ms: int = 0) -> List[Dict]:
    """Every setup scoring FLOOR+ with its outcome both ways (as read and flipped)."""
    h1 = hourly(m15)
    h1_ts = [int(b["timestamp"]) for b in h1]
    out = []
    for i in range(sl.WINDOW - 1, len(m15) - HOLD_B - 1):
        close_ms = int(m15[i]["timestamp"]) + M15
        if close_ms < start_ms:
            continue
        bars = m15[i - sl.WINDOW + 1:i + 1]
        j = bisect.bisect_right(h1_ts, close_ms - H1)               # hourly candles closed by now
        s, _ = sl.blend(bars, sym, read_fn, now_ms=close_ms, h1_fn=lambda j=j: h1[max(0, j - sl.H1_WINDOW):j],
                        floor=FLOOR)
        if s is None:
            continue
        fwd = m15[i + 1:i + 1 + HOLD_B]
        res = walk(s["direction"], s["entry"], s["sl"], s["target"], fwd)
        if res is None:
            continue
        opp = "SHORT" if s["direction"] == "LONG" else "LONG"
        ex = sl.exits(bars, len(bars) - 1, opp, sf.pivots(bars))
        flip = walk(opp, s["entry"], ex["sl"], ex["target"], fwd) if ex else None
        out.append({"symbol": sym, "ms": close_ms, "direction": s["direction"], "score": float(s["strength"]),
                    "rr": float(s["rr"]), "res": res, "flip": flip or {"r": 0.0, "bars": 1}})
    return out


def book(setups: Sequence[Dict], score: float, rr: float) -> List[Dict]:
    """One position per coin: a setup is skipped while that coin's trade is open."""
    busy: Dict[str, int] = {}
    out = []
    for s in sorted(setups, key=lambda x: (x["ms"], x["symbol"])):
        if s["score"] < score or s["rr"] < rr or busy.get(s["symbol"], 0) > s["ms"]:
            continue
        busy[s["symbol"]] = s["ms"] + s["res"]["bars"] * M15
        out.append(s)
    return out


def stats(trades: Sequence[Dict], key: str = "res") -> Dict:
    rs = [t[key]["r"] for t in sorted(trades, key=lambda x: x["ms"])]
    eq = peak = dd = 0.0
    for r in rs:
        eq += r
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    n = len(rs)
    return {"n": n, "avg_r": round(sum(rs) / n, 3) if n else None, "total_r": round(sum(rs), 1),
            "win_pct": round(100 * sum(r > 0 for r in rs) / n, 1) if n else None, "max_dd": round(dd, 1),
            "avg_rr": round(sum(t["rr"] for t in trades) / n, 2) if n else None}


def flip_beat(trades: Sequence[Dict], seed: int) -> Optional[float]:
    if not trades:
        return None
    rnd = random.Random(seed)
    real = sum(t["res"]["r"] for t in trades)
    runs = [sum(t["flip"]["r"] if rnd.random() < 0.5 else t["res"]["r"] for t in trades) for _ in range(RAND_N)]
    return round(sum(1 for x in runs if real > x) / RAND_N, 3)


def judge(setups: List[Dict], seed: int = 9) -> Dict:
    if not setups:
        return {"halves": {}, "adopt": False, "coins": [], "split": None, "n": 0}
    ms = sorted(s["ms"] for s in setups)
    split = ms[len(ms) // 2]
    halves = {}
    for h, part in (("older", [s for s in setups if s["ms"] < split]),
                    ("recent", [s for s in setups if s["ms"] >= split])):
        st = {v: stats(book(part, *th)) for v, th in VARIANTS.items()}
        cand = book(part, *VARIANTS["S90_RR2"])
        beat = flip_beat(cand, seed + (h == "recent"))
        c, live = st["S90_RR2"], st["LIVE"]
        ok = bool(c["n"] >= MIN_N and c["avg_r"] is not None and c["avg_r"] > 0
                  and c["total_r"] >= live["total_r"] and beat is not None and beat >= RAND_Q)
        halves[h] = {"stats": st, "beat": beat, "ok": ok}
    return {"halves": halves, "adopt": all(h["ok"] for h in halves.values()),
            "coins": sorted({s["symbol"] for s in setups}), "split": split, "from": ms[0], "to": ms[-1],
            "n": len(setups)}


def random_read(seed: int) -> Callable:
    def fn(win, tf, sym):
        rnd = random.Random(f"{seed}:{sym}:{tf}:{win[-1]['timestamp']}")
        if rnd.random() < 0.5:
            return {}
        return {"direction": rnd.choice(("LONG", "SHORT")), "strength": rnd.uniform(40, 115), "_reversal": {}}
    return fn


def dry_run(n: int = 5) -> Dict:
    import shock_15m_test as s15
    passes = 0
    for s in range(n):
        setups = []
        for sym, m15 in s15.simulate15(s, coins=6, days=60).items():
            setups += scan(m15, sym, random_read(s))
        passes += bool(judge(setups)["adopt"])
    return {"runs": n, "passes": passes}


NAMES = {"LIVE": "LIVE · score 100+ (today)", "S90": "S90 · score 90+", "S100_RR2": "S100_RR2 · 100+ and R:R ≥ 2",
         "S90_RR2": "S90_RR2 · 90+ and R:R ≥ 2 (proposal)"}


def _d(ms: Optional[int]) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d") if ms else "-"


def _s(st: Dict) -> str:
    if not st["n"]:
        return "no trades"
    return (f"{st['n']} · avg {st['avg_r']:+.3f}R · total {st['total_r']:+.1f}R · win {st['win_pct']}% · "
            f"avg R:R {st['avg_rr']} · max DD {st['max_dd']}R")


def render_telegram(res: Dict) -> str:
    L = ["🎯 15m scalp: score 90 + R:R ≥ 2 vs today's 100 (pre-registered replay of the live scalp code)",
         f"{len(res['coins'])} coins · {_d(res.get('from'))} → {_d(res.get('to'))} · market entry, stop to entry "
         f"at 1R, 24h max, one per coin, costs · results in R · halves split {_d(res.get('split'))}"]
    if not res["halves"]:
        return "\n".join(L + ["no setups"])
    L.append("")
    for h, nm in (("older", "older half"), ("recent", "recent half")):
        e = res["halves"][h]
        L.append(f"━━ {nm}")
        for v in VARIANTS:
            mark = ""
            if v == "S90_RR2":
                mark = (f" · beats {round(100 * e['beat'])}% of random directions" if e["beat"] is not None
                        else "") + (" ✅" if e["ok"] else " ❌")
            L.append(f"  {NAMES[v]}: {_s(e['stats'][v])}{mark}")
        L.append("")
    L.append("Verdict: " + ("SWITCH to score 90 + R:R ≥ 2 ✅" if res["adopt"] else "keep score 100, no R:R filter ❌"))
    L.append(f"Rule fixed before the run, in BOTH halves: ≥ {MIN_N} trades, avg R > 0, total R ≥ LIVE's, beats "
             f"{int(RAND_Q * 100)}% of random-direction runs. Not replayed: session / lean filters, entry guard, "
             "4-open cap, flips.")
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="scalp_rr_test", description=__doc__.split("\n\n")[0])
    ap.add_argument("--days", type=float, default=120)
    ap.add_argument("--telegram", action="store_true")
    ap.add_argument("--dry-run", type=int, default=0)
    args = ap.parse_args(argv)
    if args.dry_run:
        print(dry_run(args.dry_run))
        return 0
    import time
    import app as appmod
    import entry_exit_compare as ee
    import scalp_compare as sc
    log = lambda m: print(m, file=sys.stderr)          # noqa: E731
    start_ms = int(time.time() * 1000) - int(args.days * 86_400_000)
    setups = []
    for sym in [s for s in sl.SYMBOLS if s in appmod.SYMBOLS]:
        got = sc.fetch_15m({sym: appmod.SYMBOLS[sym]}, args.days, log=log)
        if sym in got:
            setups += scan(got[sym], sym, appmod._scalp_engine_read, start_ms=start_ms)
        log(f"  {sym}: scanned")                         # no results in the public log
    res = judge(setups)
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
