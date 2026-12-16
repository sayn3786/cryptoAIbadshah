"""
Take profit on an open 1D SHORT when the Reversal Radar hits BOTTOMING HIGH?
A pre-registered test (written Dec 16 2026, before any run).

Why: bottom_wait_test, trend_turn_test and regime_filter_test found no way
to make the bottoming radar a long entry. The remaining use: a warning to
open shorts. This asks whether closing them on it pays.

The trades, exactly as combo_exit_test: every 1D SHORT at strength >= 62
(the live generate_signal via tao_case_1d_test.signal_at, real Fear & Greed
history), all scan coins, 2018 -> now, one per coin per direction per 20
days; 1:1 at 1.5 x 1D ATR from the close, max 20 days, stop first, 0.13%
costs.
  base     the opposite-signal exit (out at the daily close when the coin's 1D
           signal reads LONG 62+), as combo_exit_test
  high     base + out at the daily close when the radar HITS bottoming HIGH
           while the short is open (turns HIGH from below; if it was already
           HIGH at entry, only once it drops below and comes back)
  profit   as high, but only when the short is in profit at that close
           (otherwise keep holding) - "take profit"
Context only (decides nothing): the mirror on 1D LONG 62+ trades with the
radar hitting topping HIGH.

AN EXIT IS ADOPTED only if, in BOTH eras (2018-2021, 2022-now): on the
trades it actually closed, 30+ of them, closing SAVED R on average versus
leaving them to the base exit (paired, trade by trade) with z >= 2, AND the
variant's overall average R is >= the base's. Of those that pass, the
higher average R across the eras. The last 365 days are shown as context.
Coins move together.

    python -m radar_exit_test --days 3400
"""
from __future__ import annotations

import sys
from typing import Callable, Dict, List, Optional, Sequence

import exit_rule_test as er
import regime_switch_test as rgs
import reversal_1d_test as rv
import tao_case_1d_test as tc

DAY_MS = rv.DAY_MS
FLOOR = 62.0
VARIANTS = ("base", "high", "profit")
AGAINST = {"SHORT": "bottom", "LONG": "top"}


def _high(sig: Optional[Dict], mode: str) -> bool:
    rr = (sig or {}).get("reversal_radar") or {}
    return rr.get("mode") == mode and rr.get("level") == "high"


def manage(direction: str, entry: float, atr: float, after: Sequence[Dict],
           entry_sig: Dict, later_sigs: Sequence[Optional[Dict]], variant: str) -> Dict:
    sgn = 1 if direction == "LONG" else -1
    risk = rv.ATR_MULT * atr
    stop, tgt = entry - sgn * risk, entry + sgn * risk
    cost_r = rv.COST * entry / risk
    mode = AGAINST[direction]
    prev = _high(entry_sig, mode)
    for k, c in enumerate(after[:rv.HOLD_DAYS]):
        hi, lo, close = float(c["high"]), float(c["low"]), float(c["close"])
        if (lo <= stop) if sgn > 0 else (hi >= stop):
            return {"result": "stop", "r": -1 - cost_r, "days": k + 1}
        if (hi >= tgt) if sgn > 0 else (lo <= tgt):
            return {"result": "target", "r": 1 - cost_r, "days": k + 1}
        s = later_sigs[k] if k < len(later_sigs) else None
        r_now = sgn * (close - entry) / risk - cost_r
        if s and s.get("direction") in ("LONG", "SHORT") and s["direction"] != direction \
                and float(s.get("strength") or 0) >= FLOOR:
            return {"result": "early", "r": r_now, "days": k + 1}
        now_high = _high(s, mode)
        hit = now_high and not prev
        prev = now_high
        if hit and variant == "high":
            return {"result": "radar", "r": r_now, "days": k + 1}
        if hit and variant == "profit" and sgn * (close - entry) > 0:
            return {"result": "radar", "r": r_now, "days": k + 1}
    if len(after) < rv.HOLD_DAYS:
        return {"result": "pending", "r": None}
    last = float(after[rv.HOLD_DAYS - 1]["close"])
    return {"result": "time", "r": sgn * (last - entry) / risk - cost_r, "days": rv.HOLD_DAYS}


def scan(daily: Sequence[Dict], sym: str, fg: Dict[int, int], *,
         signal_fn: Callable = tc.signal_at) -> List[Dict]:
    sigs: Dict[int, Dict] = {}
    for i in range(rv.LOOKBACK - 1, len(daily)):
        window = list(daily[i - rv.LOOKBACK + 1:i + 1])
        ts = int(window[-1]["timestamp"])
        sigs[i] = signal_fn(window, sym, fg.get(ts // DAY_MS * DAY_MS)) or {}
    out, last = [], {}
    for i, sig in sigs.items():
        d, s = sig.get("direction"), float(sig.get("strength") or 0)
        if d not in ("LONG", "SHORT") or s < FLOOR:
            continue
        if d in last and i - last[d] < rv.HOLD_DAYS:
            continue
        atr = rv._atr(daily[max(0, i - 20):i + 1])
        if not atr:
            continue
        last[d] = i
        after = daily[i + 1:]
        later = [sigs.get(i + 1 + k) for k in range(min(len(after), rv.HOLD_DAYS))]
        entry = float(daily[i]["close"])
        out.append({"symbol": sym, "ts": int(daily[i]["timestamp"]), "direction": d,
                    **{v: manage(d, entry, atr, after, sig, later, v) for v in VARIANTS}})
    return out


def saved(evs: Sequence[Dict], v: str) -> Dict:
    d = [e[v]["r"] - e["base"]["r"] for e in evs
         if e[v]["result"] == "radar" and e[v]["r"] is not None and e["base"]["r"] is not None]
    n = len(d)
    if n < 2:
        return {"n": n, "mean": round(d[0], 3) if d else None, "z": None}
    m = sum(d) / n
    sd = (sum((x - m) ** 2 for x in d) / (n - 1)) ** 0.5
    return {"n": n, "mean": round(m, 3), "z": round(m / (sd / n ** 0.5), 2) if sd > 0 else None}


def era(evs: Sequence[Dict]) -> Dict:
    st = {v: er.stats(evs, v) for v in VARIANTS}
    for v in VARIANTS:
        st[v]["alert_exits"] = sum(1 for e in evs if e[v]["result"] == "radar")
    b = st["base"]
    sv = {v: saved(evs, v) for v in VARIANTS[1:]}
    passes = {v: (sv[v]["n"] >= 30 and (sv[v]["mean"] or 0) > 0 and (sv[v]["z"] or 0) >= 2
                  and st[v]["avg_r"] is not None and b["avg_r"] is not None
                  and st[v]["avg_r"] >= b["avg_r"])
              for v in VARIANTS[1:]}
    return {"stats": st, "saved": sv, "passes": passes}


def run(daily_by_coin: Dict[str, List[Dict]], fg: Dict[int, int], *, end_ms: int, log=print,
        **kw) -> Dict:
    evs = []
    for sym, daily in daily_by_coin.items():
        evs += scan(daily, sym, fg, **kw)
        log(f"  {sym}: scanned")                         # no results in the public log
    shorts = [e for e in evs if e["direction"] == "SHORT"]
    longs = [e for e in evs if e["direction"] == "LONG"]
    cut = end_ms - rv.HOLDOUT_DAYS * DAY_MS
    a = era([e for e in shorts if e["ts"] < rgs.ERA_SPLIT])
    b = era([e for e in shorts if e["ts"] >= rgs.ERA_SPLIT])
    ok = [v for v in VARIANTS[1:] if a["passes"][v] and b["passes"][v]]
    best = max(ok, key=lambda v: a["stats"][v]["avg_r"] + b["stats"][v]["avg_r"]) if ok else None
    return {"eras": {"A": a, "B": b}, "recent": era([e for e in shorts if e["ts"] >= cut]),
            "mirror": era(longs), "adopt": best, "coins": sorted({e["symbol"] for e in evs})}


NAMES = {"base": "opposite-signal exit (base)",
         "high": "+ out when the radar hits HIGH",
         "profit": "+ out when it hits HIGH and the trade is in profit"}


def _s(st: Dict) -> str:
    if not st["n"]:
        return "no trades"
    loss = f" · avg loss {st['avg_loss']:+.2f}R" if st["avg_loss"] is not None else ""
    ex = f" · {st['alert_exits']} closed by the radar" if st.get("alert_exits") else ""
    return (f"{st['n']} · win {st['win_pct']}% · avg {st['avg_r']:+.3f}R{loss} · "
            f"total {st['total_r']:+.0f}R{ex}")


def _block(L: List[str], title: str, e: Dict, marks: bool) -> None:
    L.append(f"━━ {title}")
    for v in VARIANTS:
        mark = "" if v == "base" or not marks else (" ✅" if e["passes"][v] else " ❌")
        L.append(f"  {NAMES[v]}: {_s(e['stats'][v])}{mark}")
        if v != "base" and e["saved"][v]["n"]:
            sv = e["saved"][v]
            L.append(f"      on the {sv['n']} trades it closed: {sv['mean']:+.3f}R each vs holding"
                     + (f" (z {sv['z']:+.2f})" if sv["z"] is not None else ""))
    L.append("")


def render_telegram(res: Dict) -> str:
    L = ["🎯 Take profit on open 1D SHORTS when the radar hits BOTTOMING HIGH? (pre-registered)",
         f"{len(res['coins'])} coins · 1D SHORT ≥ 62 · 1:1 at 1.5×ATR · 20 days max · 0.13% costs · "
         "one per coin per 20 days", ""]
    _block(L, "SHORTS 2018 → 2021", res["eras"]["A"], True)
    _block(L, "SHORTS 2022 → now", res["eras"]["B"], True)
    _block(L, "SHORTS last 365 days (context)", res["recent"], False)
    _block(L, "Mirror: LONGS closed when the radar hits TOPPING HIGH, all years (context)",
           res["mirror"], False)
    L.append(f"Verdict: {'ADOPT ' + NAMES[res['adopt']] + ' ✅' if res['adopt'] else 'no radar exit passes ❌'}")
    L.append("Rule fixed before the run: on the trades it closed, 30+ and R saved vs holding with z ≥ 2, "
             "and overall avg R ≥ the base's, in BOTH eras. Coins move together.")
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    import time
    ap = argparse.ArgumentParser(prog="radar_exit_test", description=__doc__.split("\n\n")[0])
    ap.add_argument("--days", type=int, default=3400)
    ap.add_argument("--telegram", action="store_true")
    args = ap.parse_args(argv)
    import app as appmod
    import continuation_short_confirm as cs
    import entry_exit_compare as ee
    log = lambda m: print(m, file=sys.stderr)          # noqa: E731
    try:
        fg = tc.fetch_fear_greed()
    except Exception:                                    # noqa: BLE001
        fg = {}
    daily = cs.fetch_deep({s: appmod.SYMBOLS[s] for s in appmod.SCAN_SYMBOLS}, args.days, log=log)
    end_ms = int(time.time() * 1000) // DAY_MS * DAY_MS
    res = run(daily, fg, end_ms=end_ms, log=log)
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
