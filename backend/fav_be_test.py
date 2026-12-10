"""
After a fast move IN FAVOUR that has not reached TP1, move the stop to entry?
A pre-registered test (written Dec 10 2026, before any run).

Why (owner): a 1D trade sometimes runs fast toward TP1, stalls short of it and
reverses all the way to the stop. Banking on the fast move cut good winners
(shock_exit_test FAV/FAV50 failed), so this only protects: nothing is closed,
the stop moves to entry, and a trade that keeps going still reaches its targets.

The trades: shock_15m_test's population - every 1D signal at strength >= 62,
all scan coins, one per coin per direction per 7 days, the engine's entry
(filled within 24 hours) / stop / targets, thirds off, stop to entry after
TP1, 7 days max, costs - walked on 15-MINUTE candles (stop first inside a
candle). Variants:
  NONE    no fast-move rule (context)
  H15     as live (HL_1D_SHOCK_EXIT=half15): at each 15m close before TP1, a
          move of >= 0.5R AGAINST the trade vs the close 4h (16 bars) earlier
          closes HALF, once per trade
  H15_BE  H15, plus: at each 15m close before TP1, a move of >= 0.5R IN FAVOUR
          vs the close 4h earlier, with that close beyond entry (in profit),
          moves the stop to entry from the next candle on (once; nothing closes)
Halves: OLDER / RECENT signals.

H15_BE IS ADOPTED only if, in BOTH halves: its average R per trade is >= H15's
+ 0.03 AND the per-trade difference vs H15 (paired) has t >= 2. Context:
full-loss share, average loss, drawdown, how many trades the rule touched.
Coins move together, so treat a borderline pass with care.

Before the real run: a dry run on random-walk prices with random signals.

    python -m fav_be_test --days 900
    python -m fav_be_test --dry-run 10
"""
from __future__ import annotations

import bisect
import sys
from typing import Callable, Dict, List, Sequence

import be_rule_test as bt
import reversal_1d_test as rv
import shock_15m_test as s15
import tao_case_1d_test as tc

DAY_MS, M15 = bt.DAY_MS, s15.M15
FILL_B, HOLD_B, WINDOW = s15.FILL_B, s15.HOLD_B, 16
SHOCK_R, FAV_R = 0.5, 0.5
VARIANTS = ("NONE", "H15", "H15_BE")
GAP_R, MIN_T = 0.03, 2.0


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
    shock, fav = variant in ("H15", "H15_BE"), variant == "H15_BE"
    share = 1.0 / len(tps)
    left, banked, cur, pending, hits, cut, moved = 1.0, 0.0, stop, list(tps), 0, False, False
    closes: List[float] = []

    def done(how, k):
        return {"result": how, "r": banked / risk - bt.COST * entry / risk, "bars": fill + k + 1,
                "cut": cut, "moved": moved}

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
        if hits == 0 and len(closes) > WINDOW:
            mv = sgn * (cl - closes[-1 - WINDOW]) / risk
            if shock and not cut and mv <= -SHOCK_R:
                cut = True
                part = left / 2
                banked += part * sgn * (cl - entry)
                left -= part
                share = left / max(1, len(pending))
            elif fav and not moved and mv >= FAV_R and sgn * (cl - entry) > 0:
                moved = True
                cur = entry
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
        res = {v: walk(d, entry, stop, tps, bars, v) for v in VARIANTS}
        if res["NONE"]["result"] in ("skip", "pending"):
            continue
        last[d] = i
        out.append({"symbol": sym, "ts": ts, "direction": d, **res})
    return out


def half_eval(evs: Sequence[Dict]) -> Dict:
    st = {v: s15.stats(evs, v) for v in VARIANTS}
    st["H15_BE"]["moved_n"] = sum(1 for e in evs if e["H15_BE"].get("moved"))
    t = s15.paired_t(evs, "H15_BE", base="H15")
    a, b = st["H15_BE"]["avg_r"], st["H15"]["avg_r"]
    ok = bool(a is not None and b is not None and a >= b + GAP_R and t is not None and t >= MIN_T)
    return {"stats": st, "ok": ok, "t": t}


def judge(evs: List[Dict]) -> Dict:
    if not evs:
        return {"halves": {}, "adopt": False, "coins": [], "split": None, "from": None, "n": 0}
    ts = sorted(e["ts"] for e in evs)
    split = ts[len(ts) // 2]
    halves = {"older": half_eval([e for e in evs if e["ts"] < split]),
              "recent": half_eval([e for e in evs if e["ts"] >= split])}
    return {"halves": halves, "adopt": all(h["ok"] for h in halves.values()),
            "coins": sorted({e["symbol"] for e in evs}), "split": split, "from": ts[0], "n": len(evs)}


def dry_run(n: int = 10) -> Dict:
    import tp_ladder_test as tl
    passes = 0
    for s in range(n):
        evs = []
        for sym, m15 in s15.simulate15(s).items():
            evs += scan(m15, sym, {}, signal_fn=tl.random_signal(s))
        res = judge(evs)
        passes += bool(res["halves"]) and res["adopt"]
    return {"runs": n, "passes": passes}


NAMES = {"NONE": "no fast-move rule", "H15": "H15 · as live: half on 0.5R against in 4h (15m)",
         "H15_BE": "H15_BE · live + stop to entry on 0.5R in favour in 4h"}


def _s(st: Dict) -> str:
    if not st["n"]:
        return "no trades"
    extra = f" · stop moved {st['moved_n']}" if "moved_n" in st else ""
    return (f"{st['n']} · avg {st['avg_r']:+.3f}R · total {st['total_r']:+.0f}R · avg loss {st['avg_loss']}R · "
            f"full losses {st['full_loss_pct']}% · cut {st['cut_n']}{extra} · max DD {st['max_dd']}R")


def render_telegram(res: Dict) -> str:
    L = ["🛡 Fast move toward TP1 → stop to entry? (pre-registered, 15m candles)",
         f"1D 62+ engine trades: {res['n']}, {len(res['coins'])} coins from {bt._d(res['from'])} · as live: engine "
         f"levels, thirds, stop to entry after TP1, 7 days max, costs · halves split {bt._d(res['split'])}"]
    if not res["halves"]:
        return "\n".join(L + ["no trades"])
    L.append("")
    for h, nm in (("older", "older half"), ("recent", "recent half")):
        e = res["halves"][h]
        L.append(f"━━ {nm}")
        for v in VARIANTS:
            mark = f" · vs H15 t {e['t']}" + (" ✅" if e["ok"] else " ❌") if v == "H15_BE" else ""
            L.append(f"  {NAMES[v]}: {_s(e['stats'][v])}{mark}")
        L.append("")
    L.append("Verdict: " + ("ADD the stop-to-entry rule ✅" if res["adopt"]
                            else "keep the live rule as it is ❌ (stop to entry does not beat it)"))
    L.append(f"Rule fixed before the run: avg R ≥ H15's + {GAP_R:g} AND paired t ≥ {MIN_T:g} vs H15, in BOTH halves. "
             "Coins move together.")
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="fav_be_test", description=__doc__.split("\n\n")[0])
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
