"""
Take a 1D pick only when it is a DIP INSIDE A TREND? A pre-registered test
(written Dec 10 2026, before any run).

Why (owner): the idea behind NostalgiaForInfinity (a free community strategy):
buy sharp dips, but only while the bigger trend is up. Re-written here from the
idea only - no code taken. Daily candles, known at the signal's close:
  TREND   LONG: close > its 100-day average  ·  SHORT: close < it
  DIP     LONG: close >= 1 ATR(14) BELOW its 20-day EMA
          SHORT: close >= 1 ATR(14) ABOVE it (a sharp bounce in a downtrend)
  TREND_DIP  both
The trades: cap_miss_test's population - every 1D signal at strength >= 62,
all scan coins, one per coin per direction per 7 days, the engine's entry
(filled within 24 hours) / stop / targets, thirds off, stop to entry after
TP1, half15 fast-drop exit, 7 days max, costs - walked on 15-MINUTE candles.
R per trade at full size (the live crowd sizing shrinks size, not R).
Halves: OLDER / RECENT signals.

TREND_DIP IS ADOPTED (as a filter: skip the other picks) only if, in BOTH
halves: it keeps >= 40 trades AND its avg R >= all picks' + 0.05 AND its avg R
beats 95% of 1000 random subsets of the same size. TREND and DIP alone are
shown for context only. Coins move together, so treat a borderline pass with care.

Before the real run: a dry run on random-walk prices with random signals.

    python -m dip_trend_test --days 900
    python -m dip_trend_test --dry-run 10
"""
from __future__ import annotations

import bisect
import random
import sys
from typing import Callable, Dict, List, Optional, Sequence

import be_rule_test as bt
import cap_miss_test as cm
import reversal_1d_test as rv
import shock_15m_test as s15
import tao_case_1d_test as tc

DAY_MS = bt.DAY_MS
SMA_N, EMA_N, ATR_N, DIP_ATR = 100, 20, 14, 1.0
MIN_N, GAP_R, RAND_N, RAND_Q = 40, 0.05, 1000, 0.95
FILTERS = ("TREND", "DIP", "TREND_DIP")


def features(daily: Sequence[Dict], direction: str) -> Optional[Dict[str, bool]]:
    if len(daily) < max(SMA_N, EMA_N * 3, ATR_N + 1):
        return None
    closes = [float(c["close"]) for c in daily]
    sma = sum(closes[-SMA_N:]) / SMA_N
    k = 2 / (EMA_N + 1)
    ema = closes[-EMA_N * 3]
    for c in closes[-EMA_N * 3 + 1:]:
        ema = c * k + ema * (1 - k)
    trs = []
    for a, b in zip(daily[-ATR_N - 1:-1], daily[-ATR_N:]):
        pc = float(a["close"])
        trs.append(max(float(b["high"]) - float(b["low"]), abs(float(b["high"]) - pc), abs(float(b["low"]) - pc)))
    atr = sum(trs) / ATR_N
    c = closes[-1]
    sgn = 1 if direction == "LONG" else -1
    trend = sgn * (c - sma) > 0
    dip = atr > 0 and sgn * (ema - c) >= DIP_ATR * atr
    return {"TREND": trend, "DIP": dip, "TREND_DIP": trend and dip}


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
        res = cm.walk(d, entry, stop, tps, m15[j0:j0 + s15.FILL_B + s15.HOLD_B])
        if res["result"] in ("skip", "pending"):
            continue
        last[d] = i
        f = features(window, d)
        if f is None:
            continue
        out.append({"symbol": sym, "ts": ts, "direction": d, "strength": s, "H15": res, **f})
    return out


def _avg(rs: Sequence[float]) -> Optional[float]:
    return round(sum(rs) / len(rs), 3) if rs else None


def half_eval(evs: Sequence[Dict], seed: int) -> Dict:
    pool = [e for e in evs if "r" in e["H15"]]
    rs = [e["H15"]["r"] for e in pool]
    allst = s15.stats(pool, "H15")
    rnd = random.Random(seed)
    out = {"ALL": allst}
    for f in FILTERS:
        sub = [e for e in pool if e[f]]
        st = s15.stats(sub, "H15") if sub else {"n": 0}
        st["longs"] = sum(1 for e in sub if e["direction"] == "LONG")
        n = len(sub)
        if 0 < n < len(rs):
            rand = [sum(rnd.sample(rs, n)) / n for _ in range(RAND_N)]
            st["beat"] = round(sum(1 for x in rand if st["avg_r"] > x) / RAND_N, 3)
        else:
            st["beat"] = None
        st["ok"] = bool(n >= MIN_N and allst["avg_r"] is not None and st["avg_r"] >= allst["avg_r"] + GAP_R
                        and st["beat"] is not None and st["beat"] >= RAND_Q)
        out[f] = st
    return out


def judge(evs: List[Dict], seed: int = 5) -> Dict:
    if not evs:
        return {"halves": {}, "adopt": False, "coins": [], "split": None, "from": None, "n": 0}
    ts = sorted(e["ts"] for e in evs)
    split = ts[len(ts) // 2]
    halves = {"older": half_eval([e for e in evs if e["ts"] < split], seed),
              "recent": half_eval([e for e in evs if e["ts"] >= split], seed + 1)}
    return {"halves": halves, "adopt": all(h["TREND_DIP"]["ok"] for h in halves.values()),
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


NAMES = {"TREND": "TREND only (with the 100-day average)", "DIP": "DIP only (1 ATR past the 20-day EMA)",
         "TREND_DIP": "TREND_DIP · dip inside the trend"}


def _s(st: Dict) -> str:
    if not st["n"]:
        return "no trades"
    return (f"{st['n']} ({st.get('longs', '-')} long) · avg {st['avg_r']:+.3f}R · total {st['total_r']:+.0f}R · "
            f"full losses {st['full_loss_pct']}% · max DD {st['max_dd']}R")


def render_telegram(res: Dict) -> str:
    L = ["📉📈 Dip inside the trend - the NostalgiaForInfinity idea as a filter on 1D picks (pre-registered)",
         f"1D 62+ engine trades: {res['n']}, {len(res['coins'])} coins from {bt._d(res['from'])} · as live incl. "
         f"half15 · 15m candles · R at full size · halves split {bt._d(res['split'])}"]
    if not res["halves"]:
        return "\n".join(L + ["no trades"])
    L.append("")
    for h, nm in (("older", "older half"), ("recent", "recent half")):
        e = res["halves"][h]
        a = e["ALL"]
        L.append(f"━━ {nm}")
        L.append(f"  ALL picks (as live): {a['n']} · avg {a['avg_r']:+.3f}R · total {a['total_r']:+.0f}R · "
                 f"full losses {a['full_loss_pct']}% · max DD {a['max_dd']}R")
        for f in FILTERS:
            st = e[f]
            beat = f" · beats {round(100 * st['beat'])}% of random picks" if st.get("beat") is not None else ""
            mark = (" ✅" if st["ok"] else " ❌") if f == "TREND_DIP" else " (context)"
            L.append(f"  {NAMES[f]}: {_s(st)}{beat}{mark}")
        L.append("")
    L.append("Verdict: " + ("ADD the dip-inside-trend filter ✅" if res["adopt"] else "keep all picks ❌"))
    L.append(f"Rule fixed before the run, in BOTH halves: ≥ {MIN_N} trades, avg R ≥ all picks' + {GAP_R:g}, "
             f"beats {int(RAND_Q * 100)}% of random same-size subsets. Coins move together.")
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="dip_trend_test", description=__doc__.split("\n\n")[0])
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
