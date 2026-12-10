"""
Two 1D book rules, one pre-registered test (written Dec 10 2026, before any run).

Why (owner): "small loss, no big loss".
  1. SAME-DIRECTION CAP - coins move together, so 6-8 longs at once act like one
     big bet. At most N picks (waiting or open) in one direction at a time; when
     several picks arrive together the strongest go first, the rest are skipped.
  2. MISSED-MOVE CANCEL - the entry is a limit order that waits up to 24 hours.
     If price reaches TP1 BEFORE the entry fills, the move happened without us:
     cancel the order instead of buying the pullback. (A candle that touches
     both the entry and TP1 counts as filled.)

The trades: shock_15m_test's population - every 1D signal at strength >= 62,
all scan coins, one per coin per direction per 7 days, the engine's entry
(filled within 24 hours) / stop / targets, thirds off, stop to entry after
TP1, 7 days max, costs, AND the live fast-drop exit (half15: half closes on a
0.5R move against in 4h, checked at every 15m close, before TP1) - walked on
15-MINUTE candles (stop first inside a candle).
  H15     as live (the baseline)
  MISS    H15 + the missed-move cancel (a cancelled pick scores 0R)
  CAP3    H15, at most 3 picks per direction at once
  CAP5    H15, at most 5 picks per direction at once
Halves: OLDER / RECENT signals.

MISS IS ADOPTED only if, in BOTH halves: avg R per pick >= H15's + 0.01 (it
touches few picks) AND the paired per-pick difference has t >= 2 AND its max
drawdown is <= H15's.
A CAP IS ADOPTED only if, in BOTH halves: its max drawdown <= 80% of H15's AND
its avg R per trade >= H15's - 0.01 AND its drawdown is lower than 90% of 200
RANDOM subsets of H15's trades of the same size (fewer trades alone shrink a
drawdown; the cap has to beat skipping at random). If both caps pass, the one
with the better worse-half avg R is named.
Coins move together, so treat a borderline pass with care.

Before the real run: a dry run on random-walk prices with random signals.

    python -m cap_miss_test --days 900
    python -m cap_miss_test --dry-run 10
"""
from __future__ import annotations

import bisect
import random
import sys
from typing import Callable, Dict, List, Sequence

import be_rule_test as bt
import reversal_1d_test as rv
import shock_15m_test as s15
import tao_case_1d_test as tc

DAY_MS, M15 = bt.DAY_MS, s15.M15
FILL_B, HOLD_B, WINDOW, SHOCK_R = s15.FILL_B, s15.HOLD_B, 16, 0.5
CAPS = {"CAP3": 3, "CAP5": 5}
MISS_GAP, MIN_T, CAP_DD, CAP_R, RAND_N, RAND_Q = 0.01, 2.0, 0.8, 0.01, 200, 0.9


def walk(direction: str, entry: float, stop: float, tps: Sequence[float], bars: Sequence[Dict],
         miss: bool = False) -> Dict:
    sgn = 1 if direction == "LONG" else -1
    risk = abs(entry - stop)
    if risk <= 0 or not tps or sgn * (entry - stop) <= 0:
        return {"result": "skip"}
    tp1 = tps[0]
    fill = None
    for k, c in enumerate(bars[:FILL_B]):
        hi, lo = float(c["high"]), float(c["low"])
        if lo <= entry <= hi:
            fill = k
            break
        if miss and ((hi >= tp1) if sgn > 0 else (lo <= tp1)):
            return {"result": "cancelled", "r": 0.0, "bars": k + 1}
    if fill is None:
        return {"result": "not_filled", "bars": FILL_B} if len(bars) >= FILL_B else {"result": "pending"}
    life = bars[fill:fill + HOLD_B]
    if len(life) < HOLD_B:
        return {"result": "pending"}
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
        if hits == 0 and not cut and len(closes) > WINDOW and sgn * (cl - closes[-1 - WINDOW]) / risk <= -SHOCK_R:
            cut = True
            part = left / 2
            banked += part * sgn * (cl - entry)
            left -= part
            share = left / max(1, len(pending))
    banked += left * sgn * (float(life[-1]["close"]) - entry)
    return done("expired", len(life) - 1)


def scan(m15: Sequence[Dict], sym: str, fg: Dict[int, int], *, signal_fn: Callable = tc.signal_at) -> List[Dict]:
    daily = s15.daily_from_15m(m15)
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
        base = walk(d, entry, stop, tps, bars)
        if base["result"] in ("skip", "pending"):
            continue
        last[d] = i
        miss = walk(d, entry, stop, tps, bars, miss=True)
        if base["result"] == "not_filled":
            miss = base                                  # never filled either way: not a trade in both
        out.append({"symbol": sym, "ts": ts, "direction": d, "strength": s, "H15": base, "MISS": miss})
    return out


def apply_cap(evs: Sequence[Dict], cap: int) -> List[bool]:
    """Which picks the book takes with at most `cap` waiting/open per direction.
    A pick holds its slot from the order (day close) until it is closed or cancelled."""
    order = sorted(range(len(evs)), key=lambda i: (evs[i]["ts"], -evs[i]["strength"], evs[i]["symbol"]))
    taken = [False] * len(evs)
    active: Dict[str, List[int]] = {"LONG": [], "SHORT": []}
    for i in order:
        e = evs[i]
        start = e["ts"] + DAY_MS
        for d in active:
            active[d] = [end for end in active[d] if end > start]
        if len(active[e["direction"]]) >= cap:
            continue
        taken[i] = True
        active[e["direction"]].append(start + int(e["H15"].get("bars") or FILL_B) * M15)
    return taken


def apply_cap_count(evs: Sequence[Dict]) -> List[int]:
    pts = []
    for e in evs:
        start = e["ts"] + DAY_MS
        pts.append((start, 1, e["direction"]))
        pts.append((start + int(e["H15"].get("bars") or FILL_B) * M15, -1, e["direction"]))
    cur, peaks = {"LONG": 0, "SHORT": 0}, [0]
    for t, dlt, d in sorted(pts, key=lambda x: (x[0], x[1])):
        cur[d] += dlt
        peaks.append(cur[d])
    return peaks


def _dd(evs: Sequence[Dict]) -> float:
    return s15.stats(evs, "H15")["max_dd"] if evs else 0.0


def half_eval(evs: Sequence[Dict], taken: Dict[str, List[bool]], idx: Sequence[int], seed: int) -> Dict:
    sub = [evs[i] for i in idx]
    st = {"H15": s15.stats(sub, "H15"), "MISS": s15.stats(sub, "MISS")}
    st["MISS"]["cancelled_n"] = sum(1 for e in sub if e["MISS"]["result"] == "cancelled")
    base = st["H15"]
    t_miss = s15.paired_t(sub, "MISS", base="H15")
    ok = {"MISS": bool(st["MISS"]["avg_r"] is not None and base["avg_r"] is not None
                       and st["MISS"]["avg_r"] >= base["avg_r"] + MISS_GAP and t_miss is not None
                       and t_miss >= MIN_T and st["MISS"]["max_dd"] <= base["max_dd"])}
    rnd = random.Random(seed)
    pool = [e for e in sub if "r" in e["H15"]]
    beat = {}
    for v in CAPS:
        kept = [evs[i] for i in idx if taken[v][i]]
        st[v] = s15.stats(kept, "H15")
        st[v]["skipped_n"] = len(sub) - len(kept)
        size = sum(1 for e in kept if "r" in e["H15"])
        rand = [_dd(rnd.sample(pool, size)) for _ in range(RAND_N)] if 0 < size <= len(pool) else []
        beat[v] = round(sum(1 for x in rand if st[v]["max_dd"] < x) / len(rand), 2) if rand else None
        ok[v] = bool(st[v]["avg_r"] is not None and base["avg_r"] is not None and base["max_dd"] > 0
                     and st[v]["max_dd"] <= CAP_DD * base["max_dd"] and st[v]["avg_r"] >= base["avg_r"] - CAP_R
                     and beat[v] is not None and beat[v] >= RAND_Q)
    return {"stats": st, "ok": ok, "t": t_miss, "beat": beat}


def judge(evs: List[Dict], seed: int = 7) -> Dict:
    if not evs:
        return {"halves": {}, "miss": False, "cap": None, "coins": [], "split": None, "from": None, "n": 0, "peak": 0}
    taken = {v: apply_cap(evs, n) for v, n in CAPS.items()}
    ts = sorted(e["ts"] for e in evs)
    split = ts[len(ts) // 2]
    halves = {"older": half_eval(evs, taken, [i for i, e in enumerate(evs) if e["ts"] < split], seed),
              "recent": half_eval(evs, taken, [i for i, e in enumerate(evs) if e["ts"] >= split], seed + 1)}
    passed = [v for v in CAPS if all(h["ok"][v] for h in halves.values())]
    cap = max(passed, key=lambda v: min(h["stats"][v]["avg_r"] for h in halves.values())) if passed else None
    return {"halves": halves, "miss": all(h["ok"]["MISS"] for h in halves.values()), "cap": cap,
            "coins": sorted({e["symbol"] for e in evs}), "split": split, "from": ts[0], "n": len(evs),
            "peak": max(apply_cap_count(evs))}


def dry_run(n: int = 10) -> Dict:
    import tp_ladder_test as tl
    passes = {"MISS": 0, "CAP3": 0, "CAP5": 0}
    for s in range(n):
        evs = []
        for sym, m15 in s15.simulate15(s).items():
            evs += scan(m15, sym, {}, signal_fn=tl.random_signal(s))
        res = judge(evs)
        if res["halves"]:
            passes["MISS"] += res["miss"]
            for v in CAPS:
                passes[v] += all(h["ok"][v] for h in res["halves"].values())
    return {"runs": n, "passes": passes}


def _s(st: Dict) -> str:
    if not st["n"]:
        return "no trades"
    return (f"{st['n']} · avg {st['avg_r']:+.3f}R · total {st['total_r']:+.0f}R · avg loss {st['avg_loss']}R · "
            f"full losses {st['full_loss_pct']}% · max DD {st['max_dd']}R")


def render_telegram(res: Dict) -> str:
    L = ["🧱 Same-direction cap + missed-move cancel (pre-registered, 15m candles)",
         f"1D 62+ engine picks: {res['n']}, {len(res['coins'])} coins from {bt._d(res['from'])} · as live: engine "
         f"levels, thirds, stop to entry after TP1, half15 fast-drop exit, 7 days max, costs · halves split "
         f"{bt._d(res['split'])} · most picks one way at once (no cap): {res['peak']}"]
    if not res["halves"]:
        return "\n".join(L + ["no trades"])
    L.append("")
    for h, nm in (("older", "older half"), ("recent", "recent half")):
        e = res["halves"][h]
        st = e["stats"]
        L.append(f"━━ {nm}")
        L.append(f"  H15 · as live: {_s(st['H15'])}")
        L.append(f"  MISS · cancel if TP1 prints before the fill: {_s(st['MISS'])} · cancelled "
                 f"{st['MISS']['cancelled_n']} · vs live t {e['t']}" + (" ✅" if e["ok"]["MISS"] else " ❌"))
        for v, n in CAPS.items():
            L.append(f"  {v} · max {n} per direction: {_s(st[v])} · skipped {st[v]['skipped_n']} · DD beats "
                     f"{int(100 * (e['beat'][v] or 0))}% of random skips" + (" ✅" if e["ok"][v] else " ❌"))
        L.append("")
    L.append("Verdict: missed-move cancel " + ("ADD ✅" if res["miss"] else "no ❌") + " · cap "
             + (f"ADD {res['cap']} ✅" if res["cap"] else "no ❌"))
    L.append(f"Rules fixed before the run, in BOTH halves - MISS: avg ≥ live + {MISS_GAP:g}, paired t ≥ {MIN_T:g}, "
             f"DD ≤ live. CAP: DD ≤ {int(CAP_DD * 100)}% of live, avg ≥ live − {CAP_R:g}, DD lower than "
             f"{int(RAND_Q * 100)}% of random same-size skips. Coins move together.")
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="cap_miss_test", description=__doc__.split("\n\n")[0])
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
