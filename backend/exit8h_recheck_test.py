"""
Is the 8H early exit still worth it now that half15 and the crowd sizing are
live? A pre-registered test (written Dec 11 2026, before any run).

Why (owner): HYPE SHORT (Dec 6-10) was closed by the 8H exit at 64.06 near
its top; it then fell to 57, below the entry. The 8H exit was adopted on Nov 22
(exit_8h_test) BEFORE the fast-drop exit (half15) existed - it may now be less
needed, or a softer version may be better.

The trades: cap_miss_test's population - every 1D signal at strength >= 62,
all scan coins, one per coin per direction per 7 days, the engine's entry
(filled within 24 hours) / stop / targets, thirds off, stop to entry after
TP1, half15 fast-drop exit, 7 days max, costs - walked on 15-MINUTE candles.
At every 8H close while the trade is open (before or after TP1, as live), the
coin's 8H engine signal (on 8H candles built from the 15m ones, real Fear &
Greed) pointing the OTHER way at 62+:
  FULL   closes what is left at that 8H close (as live)
  HALF   closes HALF of what is left, once per trade; the rest keeps its stop
         and targets
  NONE   no 8H exit
Halves: OLDER / RECENT signals.

HALF or NONE REPLACES FULL only if, in BOTH halves: its avg R per trade is
>= FULL's + 0.03 AND the paired per-trade difference vs FULL has t >= 2. If
both pass, the one with the better worse-half avg R is named. Context: full
losses, average loss, drawdown, how many trades the 8H exit touched.
Coins move together, so treat a borderline pass with care.

Before the real run: a dry run on random-walk prices with random signals.

    python -m exit8h_recheck_test --days 900
    python -m exit8h_recheck_test --dry-run 10
"""
from __future__ import annotations

import bisect
import random
import sys
from typing import Callable, Dict, List, Optional, Sequence

import be_rule_test as bt
import reversal_1d_test as rv
import shock_15m_test as s15
import tao_case_1d_test as tc

DAY_MS, M15 = bt.DAY_MS, s15.M15
H8 = 8 * 3_600_000
FILL_B, HOLD_B, WINDOW, SHOCK_R = s15.FILL_B, s15.HOLD_B, 16, 0.5
FLOOR, H8_LOOKBACK = 62.0, 240
VARIANTS = ("FULL", "HALF", "NONE")
GAP_R, MIN_T = 0.03, 2.0


def h8_bars(m15: Sequence[Dict]) -> List[Dict]:
    out, cur = [], None
    for b in m15:
        k = int(b["timestamp"]) // H8 * H8
        if cur is None or cur["timestamp"] != k:
            if cur is not None and cur["_n"] == 32:
                out.append({x: cur[x] for x in ("timestamp", "open", "high", "low", "close", "volume")})
            cur = {"timestamp": k, "open": b["open"], "high": b["high"], "low": b["low"], "close": b["close"],
                   "volume": float(b.get("volume") or 0), "_n": 1}
        else:
            cur.update(high=max(cur["high"], b["high"]), low=min(cur["low"], b["low"]), close=b["close"],
                       volume=cur["volume"] + float(b.get("volume") or 0), _n=cur["_n"] + 1)
    if cur is not None and cur["_n"] == 32:
        out.append({x: cur[x] for x in ("timestamp", "open", "high", "low", "close", "volume")})
    return out


def walk(direction: str, entry: float, stop: float, tps: Sequence[float], bars: Sequence[Dict], variant: str,
         flip: Callable[[int], bool], hold_b: int = HOLD_B, shock: bool = True) -> Dict:
    """`flip(close_ms)`: the coin's 8H signal at the 8H close ending at close_ms
    points the other way at 62+."""
    sgn = 1 if direction == "LONG" else -1
    risk = abs(entry - stop)
    if risk <= 0 or not tps or sgn * (entry - stop) <= 0:
        return {"result": "skip"}
    fill = next((k for k, c in enumerate(bars[:FILL_B]) if float(c["low"]) <= entry <= float(c["high"])), None)
    if fill is None:
        return {"result": "not_filled"} if len(bars) >= FILL_B else {"result": "pending"}
    life = bars[fill:fill + hold_b]
    if len(life) < hold_b:
        return {"result": "pending"}
    share = 1.0 / len(tps)
    left, banked, cur, pending, hits, cut, flipped = 1.0, 0.0, stop, list(tps), 0, False, False
    closes: List[float] = []
    tp1_at: List[int] = []                               # bars from the order to the end of the TP1 candle
    tp_at: List[int] = []                                # the same for every target hit, in order

    def done(how, k):
        return {"result": how, "r": banked / risk - bt.COST * entry / risk, "bars": fill + k + 1,
                "cut": cut, "flipped": flipped, "tp1_bars": tp1_at[0] if tp1_at else None,
                "fill_bars": fill, "tp_bars": list(tp_at)}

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
        if now and not tp1_at:
            tp1_at.append(fill + k + 1)
        tp_at.extend([fill + k + 1] * len(now))
        if not pending or left <= 1e-12:
            return done("target", k)
        if now and hits >= 1:
            cur = entry
        closes.append(cl)
        if shock and hits == 0 and not cut and len(closes) > WINDOW and sgn * (cl - closes[-1 - WINDOW]) / risk <= -SHOCK_R:
            cut = True
            part = left / 2
            banked += part * sgn * (cl - entry)
            left -= part
            share = left / max(1, len(pending))
        close_ms = int(c["timestamp"]) + M15
        if variant != "NONE" and close_ms % H8 == 0 and not (variant == "HALF" and flipped) and flip(close_ms):
            flipped = True
            if variant == "FULL":
                banked += left * sgn * (cl - entry)
                return done("flip", k)
            part = left / 2
            banked += part * sgn * (cl - entry)
            left -= part
            share = left / max(1, len(pending))
    banked += left * sgn * (float(life[-1]["close"]) - entry)
    return done("expired", len(life) - 1)


def signal_8h(window: List[Dict], sym: str, fg: Optional[int]) -> Dict:
    import exit_8h_test as e8
    return e8.signal_8h(window, sym, fg)


def scan(m15: Sequence[Dict], sym: str, fg: Dict[int, int], *, signal_fn: Callable = tc.signal_at,
         h8_fn: Callable = signal_8h, holds: Optional[Dict[str, int]] = None) -> List[Dict]:
    """`holds` {name: max hold in 15m bars}: walk the live rule (FULL 8H exit)
    once per hold instead of the three 8H variants; a trade is kept only when
    every hold has its full history."""
    daily = s15.daily_from_15m(m15)
    h8 = h8_bars(m15)
    h8_end = {int(b["timestamp"]) + H8: i for i, b in enumerate(h8)}
    cache: Dict[int, bool] = {}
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

        def flip(close_ms, _d=d):
            j = h8_end.get(close_ms)
            if j is None or j < H8_LOOKBACK - 1:
                return False
            key = (j, _d)
            if key not in cache:
                w = list(h8[j - H8_LOOKBACK + 1:j + 1])
                hs = h8_fn(w, sym, fg.get((close_ms - H8) // DAY_MS * DAY_MS)) or {}
                cache[key] = (hs.get("direction") in ("LONG", "SHORT") and hs["direction"] != _d
                              and float(hs.get("strength") or 0) >= FLOOR)
            return cache[key]
        j0 = bisect.bisect_left(starts, ts + DAY_MS)
        if holds:
            bars = m15[j0:j0 + FILL_B + max(holds.values())]
            res = {n: walk(d, entry, stop, tps, bars, "FULL", flip, hold_b=b) for n, b in holds.items()}
            if any(x["result"] in ("skip", "pending") for x in res.values()):
                continue
        else:
            bars = m15[j0:j0 + FILL_B + HOLD_B]
            res = {v: walk(d, entry, stop, tps, bars, v, flip) for v in VARIANTS}
            if res["NONE"]["result"] in ("skip", "pending"):
                continue
        last[d] = i
        out.append({"symbol": sym, "ts": ts, "direction": d, "strength": s, **res})
    return out


def half_eval(evs: Sequence[Dict]) -> Dict:
    st = {v: s15.stats(evs, v) for v in VARIANTS}
    for v in VARIANTS:
        st[v]["flip_n"] = sum(1 for e in evs if e[v].get("flipped"))
    tt = {v: s15.paired_t(evs, v, base="FULL") for v in ("HALF", "NONE")}
    base = st["FULL"]["avg_r"]
    ok = {v: bool(st[v]["avg_r"] is not None and base is not None and st[v]["avg_r"] >= base + GAP_R
                  and tt[v] is not None and tt[v] >= MIN_T) for v in tt}
    return {"stats": st, "t": tt, "ok": ok}


def judge(evs: List[Dict]) -> Dict:
    if not evs:
        return {"halves": {}, "adopt": None, "coins": [], "split": None, "from": None, "n": 0}
    ts = sorted(e["ts"] for e in evs)
    split = ts[len(ts) // 2]
    halves = {"older": half_eval([e for e in evs if e["ts"] < split]),
              "recent": half_eval([e for e in evs if e["ts"] >= split])}
    passed = [v for v in ("HALF", "NONE") if all(h["ok"][v] for h in halves.values())]
    adopt = max(passed, key=lambda v: min(h["stats"][v]["avg_r"] for h in halves.values())) if passed else None
    return {"halves": halves, "adopt": adopt, "coins": sorted({e["symbol"] for e in evs}), "split": split,
            "from": ts[0], "n": len(evs)}


def random_h8(seed: int) -> Callable:
    def fn(window, sym, _fg):
        rnd = random.Random(f"h8:{seed}:{sym}:{window[-1]['timestamp']}")
        return {"direction": rnd.choice(("LONG", "SHORT", "NEUTRAL")), "strength": rnd.uniform(30, 90)}
    return fn


def dry_run(n: int = 10) -> Dict:
    import tp_ladder_test as tl
    passes = {"HALF": 0, "NONE": 0}
    for s in range(n):
        evs = []
        for sym, m15 in s15.simulate15(s).items():
            evs += scan(m15, sym, {}, signal_fn=tl.random_signal(s), h8_fn=random_h8(s))
        res = judge(evs)
        for v in passes:
            passes[v] += bool(res["halves"]) and all(h["ok"][v] for h in res["halves"].values())
    return {"runs": n, "passes": passes}


NAMES = {"FULL": "FULL · as live: close all on an 8H flip", "HALF": "HALF · close half on an 8H flip",
         "NONE": "NONE · no 8H exit"}


def _s(st: Dict) -> str:
    if not st["n"]:
        return "no trades"
    return (f"{st['n']} · avg {st['avg_r']:+.3f}R · total {st['total_r']:+.0f}R · avg loss {st['avg_loss']}R · "
            f"full losses {st['full_loss_pct']}% · 8H exits {st['flip_n']} · max DD {st['max_dd']}R")


def render_telegram(res: Dict) -> str:
    L = ["🔁 8H early exit re-check with half15 live (pre-registered, 15m candles)",
         f"1D 62+ engine trades: {res['n']}, {len(res['coins'])} coins from {bt._d(res['from'])} · as live: engine "
         f"levels, thirds, stop to entry after TP1, half15, 7 days max, costs · 8H flip = the coin's 8H signal the "
         f"other way at 62+ · halves split {bt._d(res['split'])}"]
    if not res["halves"]:
        return "\n".join(L + ["no trades"])
    L.append("")
    for h, nm in (("older", "older half"), ("recent", "recent half")):
        e = res["halves"][h]
        L.append(f"━━ {nm}")
        for v in VARIANTS:
            mark = "" if v == "FULL" else (f" · vs FULL t {e['t'][v]}" + (" ✅" if e["ok"][v] else " ❌"))
            L.append(f"  {NAMES[v]}: {_s(e['stats'][v])}{mark}")
        L.append("")
    L.append("Verdict: " + (f"SWITCH to {NAMES[res['adopt']]} ✅" if res["adopt"]
                            else "keep the live 8H exit (close all) ❌"))
    L.append(f"Rule fixed before the run, in BOTH halves: avg R ≥ FULL's + {GAP_R:g} AND paired t ≥ {MIN_T:g} vs "
             "FULL. Coins move together.")
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="exit8h_recheck_test", description=__doc__.split("\n\n")[0])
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
