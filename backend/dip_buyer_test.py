"""
A standalone DIP-BUYER beside the 1D engine? A pre-registered test (written
Dec 10 2026, before any run).

Why (owner): the NostalgiaForInfinity idea (buy sharp dips inside an uptrend)
never matches an engine pick (dip_trend_test: 0 of 1408 - the engine buys
strength), so it is tested as its OWN picks, re-written from the idea only.
At each UTC daily close, per coin (one per coin per direction per 7 days):
  LONG   close > its 100-day average AND close >= 1 ATR(14) below its 20-day EMA
  SHORT  close < its 100-day average AND close >= 1 ATR(14) above its 20-day EMA
  entry  that close (a limit order, filled within 24 hours)
  stop   1.5 ATR away; targets 1R / 2R / 3R
and then exactly the live management: thirds, stop to entry after TP1, half15
fast-drop exit, 7 days max, costs - walked on 15-MINUTE candles.
Control: the SAME rules on every in-trend day (trend only, no dip), same
cooldown and exits - the dip has to beat simply buying the trend.
Halves: OLDER / RECENT signals.

THE DIP-BUYER PASSES only if, in BOTH halves: >= 40 trades AND avg R >= +0.05
AND its avg R beats 95% of 1000 random same-size sets of control trades.
Context: full losses, drawdown, longs vs shorts, and how its weekly R moves
with the 1D engine's (correlation; lower = smoother together).
Coins move together, so treat a borderline pass with care.

Before the real run: a dry run on random-walk prices.

    python -m dip_buyer_test --days 900
    python -m dip_buyer_test --dry-run 10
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

DAY_MS, WEEK_MS = bt.DAY_MS, 7 * bt.DAY_MS
SMA_N, EMA_N, ATR_N, DIP_ATR, STOP_ATR = 100, 20, 14, 1.0, 1.5
MIN_N, MIN_R, RAND_N, RAND_Q, COOLDOWN = 40, 0.05, 1000, 0.95, 7


def setup(daily: Sequence[Dict]) -> Optional[Dict]:
    """{"direction", "trend": bool, "dip": bool, "entry", "atr"} at the last close."""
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
    if atr <= 0 or c == sma:
        return None
    d = "LONG" if c > sma else "SHORT"
    sgn = 1 if d == "LONG" else -1
    return {"direction": d, "trend": True, "dip": sgn * (ema - c) >= DIP_ATR * atr, "entry": c, "atr": atr}


def levels(s: Dict) -> Dict:
    sgn = 1 if s["direction"] == "LONG" else -1
    e, r = s["entry"], STOP_ATR * s["atr"]
    return {"entry": e, "sl": e - sgn * r, "tps": [e + sgn * r * m for m in (1, 2, 3)]}


def scan(m15: Sequence[Dict], sym: str) -> Dict[str, List[Dict]]:
    """{"DIP": [...], "CONTROL": [...]} trades for one coin."""
    daily = s15.daily_from_15m(m15)
    starts = [int(b["timestamp"]) for b in m15]
    out: Dict[str, List[Dict]] = {"DIP": [], "CONTROL": []}
    last: Dict[str, Dict[str, int]] = {"DIP": {}, "CONTROL": {}}
    for i in range(SMA_N + 5, len(daily)):
        s = setup(daily[max(0, i - rv.LOOKBACK + 1):i + 1])
        if s is None:
            continue
        ts = int(daily[i]["timestamp"])
        lv = levels(s)
        if lv["tps"][2] <= 0 or lv["sl"] <= 0:
            continue
        j0 = bisect.bisect_left(starts, ts + DAY_MS)
        bars = m15[j0:j0 + s15.FILL_B + s15.HOLD_B]
        for kind, want in (("DIP", s["dip"]), ("CONTROL", True)):
            d = s["direction"]
            if not want or (d in last[kind] and i - last[kind][d] < COOLDOWN):
                continue
            res = cm.walk(d, lv["entry"], lv["sl"], lv["tps"], bars)
            if res["result"] in ("skip", "pending"):
                continue
            last[kind][d] = i
            out[kind].append({"symbol": sym, "ts": ts, "direction": d, "H15": res})
    return out


def weekly(evs: Sequence[Dict]) -> Dict[int, float]:
    w: Dict[int, float] = {}
    for e in evs:
        if "r" in e["H15"]:
            k = (e["ts"] + DAY_MS + e["H15"]["bars"] * s15.M15) // WEEK_MS
            w[k] = w.get(k, 0.0) + e["H15"]["r"]
    return w


def corr(a: Dict[int, float], b: Dict[int, float]) -> Optional[float]:
    keys = sorted(set(a) | set(b))
    if len(keys) < 10:
        return None
    x, y = [a.get(k, 0.0) for k in keys], [b.get(k, 0.0) for k in keys]
    mx, my = sum(x) / len(x), sum(y) / len(y)
    sx = sum((v - mx) ** 2 for v in x) ** 0.5
    sy = sum((v - my) ** 2 for v in y) ** 0.5
    return round(sum((p - mx) * (q - my) for p, q in zip(x, y)) / (sx * sy), 2) if sx and sy else None


def half_eval(dip: Sequence[Dict], ctrl: Sequence[Dict], eng: Sequence[Dict], seed: int) -> Dict:
    dp = [e for e in dip if "r" in e["H15"]]
    cr = [e["H15"]["r"] for e in ctrl if "r" in e["H15"]]
    st = s15.stats(dp, "H15") if dp else {"n": 0, "avg_r": None}
    st["longs"] = sum(1 for e in dp if e["direction"] == "LONG")
    cst = s15.stats([e for e in ctrl if "r" in e["H15"]], "H15") if cr else {"n": 0, "avg_r": None}
    est = s15.stats([e for e in eng if "r" in e["H15"]], "H15") if eng else {"n": 0, "avg_r": None}
    rnd = random.Random(seed)
    n = st["n"]
    beat = None
    if 0 < n <= len(cr):
        rand = [sum(rnd.sample(cr, n)) / n for _ in range(RAND_N)]
        beat = round(sum(1 for x in rand if st["avg_r"] > x) / RAND_N, 3)
    ok = bool(n >= MIN_N and st["avg_r"] is not None and st["avg_r"] >= MIN_R and beat is not None and beat >= RAND_Q)
    both = s15.stats([e for e in list(dp) + [e for e in eng if "r" in e["H15"]]], "H15") if (dp or eng) else None
    return {"dip": st, "control": cst, "engine": est, "both": both, "beat": beat, "ok": ok,
            "corr": corr(weekly(dp), weekly(eng))}


def judge(dip: List[Dict], ctrl: List[Dict], eng: List[Dict], seed: int = 3) -> Dict:
    allts = sorted(e["ts"] for e in list(ctrl) + list(eng))
    if not allts:
        return {"halves": {}, "adopt": False, "coins": [], "split": None, "from": None, "n": 0}
    split = allts[len(allts) // 2]
    part = lambda xs, old: [e for e in xs if (e["ts"] < split) == old]   # noqa: E731
    halves = {"older": half_eval(part(dip, True), part(ctrl, True), part(eng, True), seed),
              "recent": half_eval(part(dip, False), part(ctrl, False), part(eng, False), seed + 1)}
    return {"halves": halves, "adopt": all(h["ok"] for h in halves.values()),
            "coins": sorted({e["symbol"] for e in list(ctrl) + list(eng)}), "split": split, "from": allts[0],
            "n": len(dip)}


def dry_run(n: int = 10) -> Dict:
    passes = 0
    for s in range(n):
        dip, ctrl = [], []
        for sym, m15 in s15.simulate15(s).items():
            got = scan(m15, sym)
            dip += got["DIP"]
            ctrl += got["CONTROL"]
        res = judge(dip, ctrl, [])
        passes += bool(res["halves"]) and res["adopt"]
    return {"runs": n, "passes": passes}


def _s(st: Optional[Dict]) -> str:
    if not st or not st.get("n"):
        return "no trades"
    lg = f" ({st['longs']} long)" if "longs" in st else ""
    return (f"{st['n']}{lg} · avg {st['avg_r']:+.3f}R · total {st['total_r']:+.0f}R · "
            f"full losses {st['full_loss_pct']}% · max DD {st['max_dd']}R")


def render_telegram(res: Dict) -> str:
    L = ["🪝 Standalone dip-buyer (the NostalgiaForInfinity idea, own picks) - pre-registered, 15m candles",
         f"dip trades: {res['n']}, {len(res['coins'])} coins from {bt._d(res['from'])} · stop 1.5 ATR, targets "
         f"1R/2R/3R, managed as live (thirds, stop to entry after TP1, half15, 7 days, costs) · halves split "
         f"{bt._d(res['split'])}"]
    if not res["halves"]:
        return "\n".join(L + ["no trades"])
    L.append("")
    for h, nm in (("older", "older half"), ("recent", "recent half")):
        e = res["halves"][h]
        L.append(f"━━ {nm}")
        L.append(f"  DIP · dip inside the trend: {_s(e['dip'])}"
                 + (f" · beats {round(100 * e['beat'])}% of random trend-days" if e["beat"] is not None else "")
                 + (" ✅" if e["ok"] else " ❌"))
        L.append(f"  control · every in-trend day, same exits: {_s(e['control'])}")
        L.append(f"  1D engine picks (as live, for reference): {_s(e['engine'])}")
        L.append(f"  engine + dip-buyer together: {_s(e['both'])} · weekly R correlation {e['corr']}")
        L.append("")
    L.append("Verdict: " + ("the dip-buyer PASSES - worth a shadow book ✅" if res["adopt"]
                            else "no - the dip-buyer does not earn a place ❌"))
    L.append(f"Rule fixed before the run, in BOTH halves: ≥ {MIN_N} trades, avg R ≥ +{MIN_R:g}, beats "
             f"{int(RAND_Q * 100)}% of random same-size sets of in-trend days. Coins move together.")
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="dip_buyer_test", description=__doc__.split("\n\n")[0])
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
    dip, ctrl, eng = [], [], []
    for sym in appmod.SCAN_SYMBOLS:                      # one coin at a time: 15m history is large
        got = sc.fetch_15m({sym: appmod.SYMBOLS[sym]}, args.days + 45, log=log)
        if sym in got:
            g = scan(got[sym], sym)
            dip += g["DIP"]
            ctrl += g["CONTROL"]
            eng += cm.scan(got[sym], sym, fg)
        log(f"  {sym}: scanned")                         # no results in the public log
    res = judge(dip, ctrl, eng)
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
