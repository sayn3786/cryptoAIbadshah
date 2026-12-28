"""
SHADOW record: the 1D picks closed fully at TP1 while BTC is weak
(Dec 6 2026) - PRE-REGISTERED, written before any forward data. Paper only;
the real picks, their exits and the Hyperliquid book are NOT changed.

Why: tp1_weak_test (switch B) beat the thirds in BOTH halves of ~2 years of
1D picks but by +0.022R per trade overall, below its +0.03R bar. So it is
watched forward, on picks it has never seen.

THE SHADOW RULE (fixed now)
  every CLOSED 1D pick published from START_MS on (cancelled / never filled
  ones left out). BTC is weak when BTC's 1D close on the pick's signal day
  (the candle that closed at the pick's candle_close_time) is below its
  50-day EMA. Then:
    real (as now)  the tracker's own result: thirds at TP1 / 2 / 3, stop to
                   entry after TP1
    shadow B       BTC weak AND TP1 was hit: everything closed at TP1
                   otherwise the same as real
  R = return / the pick's risk (entry -> original stop); same basis for both.

VERDICT (after 60 days AND 40+ closed picks)
  "B HELD" only if the shadow's average R per pick is >= the real's + 0.02
  (the edge the backtest showed). Even then it is a prompt to decide, not an
  automatic switch.

SHADOW T (added Dec 6 2026, same pre-registration, before any forward data):
rs_1d_test's filter T split by period (older half +0.064R per trade and a
third of the drawdown, recent half worse than A). Watched forward too:
  relative strength = each scan coin's 30-day return minus BTC's at the pick's
  signal-day close, ranked across coins (needs 10+ coins), 0 weakest .. 1
  strongest. T keeps a LONG in the top third and a SHORT in the bottom third
  (no read: kept). Shadow T = the real results of the picks T keeps.
  "T HELD" (same 60 days / 40 closed picks) only if T keeps >= 30% of the
  picks AND their average R is >= the real's (all picks) + 0.03.

SHADOW R (added Dec 7 2026, before any forward data): regime_combo_test's
short-term reversal filter (recent half +0.152R vs +0.091R, older half no
help). Each scan coin's 7-day return at the pick's signal-day close, ranked
across coins (10+ needed): R drops a LONG on a top-20% week and a SHORT on a
bottom-20% week (no read: kept). Shadow R = the real results of the picks it
keeps. "R HELD" by the same rule as T (60 days / 40 closed picks; keeps >= 30%
AND average R >= all picks' + 0.03).

SHADOW O (added Dec 28 2026, before any of its forward data): exit_1d_unseen_test
found "everything at TP1" better than the thirds in BOTH halves of 2,066 picks
no exit study had read (mid-2021 - May 2024: +0.019R and +0.027R a pick, lower
drawdown) but below its +0.03R bar. Watched forward on picks published from
O_START_MS on, whatever BTC does:
    shadow O   TP1 was hit: everything closed at TP1; otherwise the real result
  "O HELD" only after 60 days from O_START_MS AND 40+ of those picks closed,
  and only if the shadow's average R per pick is >= the real's (same picks)
  + 0.03. Even then a prompt to decide, not an automatic switch.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence

START_MS = 1_796_601_600_000          # 2026-12-07 00:00 UTC: the first shadow day
O_START_MS = 1_798_502_400_000        # 2026-12-29 00:00 UTC: shadow O's first day
O_EDGE_R = 0.03
DAY_MS = 86_400_000
EMA_N = 50
MIN_DAYS, MIN_PICKS, EDGE_R = 60, 40, 0.02
RS_LOOK_D, RS_MIN_COINS, T_CUT, T_EDGE_R, T_MIN_KEEP = 30, 10, 1 / 3, 0.03, 0.30
REV_D, REV_CUT = 7, 0.20
SKIP = ("CANCELLED",)


def _ms(v: Any) -> Optional[int]:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return int(v)
    try:
        return int(datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp() * 1000)
    except ValueError:
        return None


def btc_weak_by_close(btc_daily: Sequence[Dict]) -> Dict[int, Optional[bool]]:
    """candle CLOSE ms -> True if that close is below the 50-day EMA (None: too little history)."""
    out, e, k = {}, None, 2 / (EMA_N + 1)
    closes = [float(c["close"]) for c in btc_daily]
    for i, c in enumerate(btc_daily):
        if i + 1 >= EMA_N:
            e = sum(closes[:EMA_N]) / EMA_N if e is None else e + k * (closes[i] - e)
        out[int(c["timestamp"]) + DAY_MS] = None if e is None else closes[i] < e
    return out


def week_by_close(daily: Dict[str, Sequence[Dict]]) -> Dict[int, Dict[str, float]]:
    """candle CLOSE ms -> {symbol: percentile of its 7-day return} (0 = worst week; days with 10+ coins)."""
    closes = {s: {int(c["timestamp"]) + DAY_MS: float(c["close"]) for c in v} for s, v in daily.items()}
    out = {}
    for t in sorted({t for c in closes.values() for t in c}):
        ret = {s: c[t] / c[t - REV_D * DAY_MS] - 1 for s, c in closes.items()
               if c.get(t) and c.get(t - REV_D * DAY_MS)}
        if len(ret) < RS_MIN_COINS:
            continue
        order = sorted(ret, key=lambda s: ret[s])
        n = len(order)
        out[t] = {s: i / (n - 1) for i, s in enumerate(order)}
    return out


def r_keeps(symbol: str, direction: str, day: Optional[Dict[str, float]]) -> bool:
    if not day or symbol not in day:
        return True
    p = day[symbol]
    return p < 1 - REV_CUT if direction == "LONG" else p > REV_CUT


def rs_by_close(daily: Dict[str, Sequence[Dict]], btc_key: str = "BTC") -> Dict[int, Dict[str, float]]:
    """candle CLOSE ms -> {symbol: percentile of (30-day return - BTC's)} (days with 10+ coins)."""
    closes = {s: {int(c["timestamp"]) + DAY_MS: float(c["close"]) for c in v} for s, v in daily.items()}
    btc = closes.get(btc_key) or {}
    out = {}
    for t in sorted({t for c in closes.values() for t in c}):
        b0, b1 = btc.get(t - RS_LOOK_D * DAY_MS), btc.get(t)
        bret = (b1 / b0 - 1) if b0 and b1 else 0.0
        rel = {s: (c[t] / c[t - RS_LOOK_D * DAY_MS] - 1) - bret for s, c in closes.items()
               if c.get(t) and c.get(t - RS_LOOK_D * DAY_MS)}
        if len(rel) < RS_MIN_COINS:
            continue
        order = sorted(rel, key=lambda s: rel[s])
        n = len(order)
        out[t] = {s: i / (n - 1) for i, s in enumerate(order)}
    return out


def t_keeps(symbol: str, direction: str, day: Optional[Dict[str, float]]) -> bool:
    if not day or symbol not in day:
        return True
    p = day[symbol]
    return p >= 1 - T_CUT if direction == "LONG" else p <= T_CUT


def score(row: Dict, weak: Dict[int, Optional[bool]],
          rs: Optional[Dict[int, Dict[str, float]]] = None,
          wk: Optional[Dict[int, Dict[str, float]]] = None) -> Optional[Dict]:
    """One closed 1D pick -> {real_r, shadow_r, btc_weak, switched} (None: not counted)."""
    if str(row.get("timeframe") or "").upper() != "1D" or row.get("status") in SKIP:
        return None
    if (_ms(row.get("generated_at")) or 0) < START_MS or row.get("realized_return_pct") is None:
        return None
    try:
        entry, stop = float(row["entry_price"]), float(row["stop_loss"])
        real_pct = float(row["realized_return_pct"])
    except (KeyError, TypeError, ValueError):
        return None
    risk_pct = 100 * abs(entry - stop) / entry if entry else 0
    if risk_pct <= 0:
        return None
    tps = sorted(row.get("targets") or [], key=lambda t: int(t.get("target_number") or 0))
    tp1 = tps[0] if tps else None
    w = weak.get(_ms(row.get("candle_close_time")) or -1)
    real_r = real_pct / risk_pct
    shadow_r, switched = real_r, False
    tp1_r = None
    if tp1 and tp1.get("hit_at"):
        sgn = 1 if row.get("direction") == "LONG" else -1
        tp1_r = sgn * (float(tp1["target_price"]) - entry) / entry * 100 / risk_pct
    if w and tp1_r is not None:
        shadow_r, switched = tp1_r, True
    sym = str(row.get("symbol") or "").upper().split("/")[0]
    sym = sym[:-4] if sym.endswith("USDT") and len(sym) > 4 else sym
    cms = _ms(row.get("candle_close_time")) or -1
    day = (rs or {}).get(cms)
    wday = (wk or {}).get(cms)
    d = str(row.get("direction") or "")
    return {"real_r": real_r, "shadow_r": shadow_r, "btc_weak": w, "switched": switched,
            "o_r": real_r if tp1_r is None else tp1_r,
            "o_in": (_ms(row.get("generated_at")) or 0) >= O_START_MS,
            "t_keep": t_keeps(sym, d, day), "t_read": bool(day and sym in day),
            "r_keep": r_keeps(sym, d, wday), "r_read": bool(wday and sym in wday)}


def summary(rows: Sequence[Dict], btc_daily: Sequence[Dict], now_ms: int,
            all_daily: Optional[Dict[str, Sequence[Dict]]] = None) -> Dict[str, Any]:
    weak = btc_weak_by_close(btc_daily)
    rs = rs_by_close(all_daily) if all_daily else {}
    wk = week_by_close(all_daily) if all_daily else {}
    got = [s for s in (score(r, weak, rs, wk) for r in rows) if s]
    n = len(got)
    days = max(0, (now_ms - START_MS) // DAY_MS)
    out: Dict[str, Any] = {"days": days, "n": n, "weak_n": sum(1 for s in got if s["btc_weak"]),
                           "switched_n": sum(1 for s in got if s["switched"])}
    if n:
        out["real_avg_r"] = round(sum(s["real_r"] for s in got) / n, 3)
        out["shadow_avg_r"] = round(sum(s["shadow_r"] for s in got) / n, 3)
        out["real_total_r"] = round(sum(s["real_r"] for s in got), 1)
        out["shadow_total_r"] = round(sum(s["shadow_r"] for s in got), 1)
    kept = [s for s in got if s["t_keep"]]
    out["t"] = {"on": bool(rs), "kept_n": len(kept), "read_n": sum(1 for s in got if s["t_read"]),
                "avg_r": round(sum(s["real_r"] for s in kept) / len(kept), 3) if kept else None,
                "total_r": round(sum(s["real_r"] for s in kept), 1) if kept else None}
    rk = [s for s in got if s["r_keep"]]
    out["r"] = {"on": bool(wk), "kept_n": len(rk), "read_n": sum(1 for s in got if s["r_read"]),
                "avg_r": round(sum(s["real_r"] for s in rk) / len(rk), 3) if rk else None,
                "total_r": round(sum(s["real_r"] for s in rk), 1) if rk else None}
    oo = [s for s in got if s["o_in"]]
    o_days = max(0, (now_ms - O_START_MS) // DAY_MS)
    out["o"] = {"n": len(oo), "days": o_days,
                "real_avg_r": round(sum(s["real_r"] for s in oo) / len(oo), 3) if oo else None,
                "avg_r": round(sum(s["o_r"] for s in oo) / len(oo), 3) if oo else None,
                "switched_n": sum(1 for s in oo if s["o_r"] != s["real_r"])}
    if o_days < MIN_DAYS or len(oo) < MIN_PICKS:
        out["o"]["verdict"] = (f"in progress: day {o_days} of {MIN_DAYS}, "
                               f"{len(oo)} of {MIN_PICKS} closed picks")
    else:
        out["o"]["verdict"] = ("O HELD ✅ (decide whether to switch)"
                               if out["o"]["avg_r"] >= out["o"]["real_avg_r"] + O_EDGE_R
                               else "O did not hold ❌ (keep the thirds)")
    if days < MIN_DAYS or n < MIN_PICKS:
        prog = f"in progress: day {days} of {MIN_DAYS}, {n} of {MIN_PICKS} closed picks"
        out["verdict"] = out["t"]["verdict"] = out["r"]["verdict"] = prog
    else:
        held = out["shadow_avg_r"] >= out["real_avg_r"] + EDGE_R
        out["verdict"] = ("B HELD ✅ (decide whether to switch)" if held
                          else "B did not hold ❌ (keep the thirds)")
        t = out["t"]
        t_held = (t["avg_r"] is not None and len(kept) >= T_MIN_KEEP * n
                  and t["avg_r"] >= out["real_avg_r"] + T_EDGE_R)
        t["verdict"] = ("T HELD ✅ (decide whether to filter)" if t_held
                        else "T did not hold ❌ (keep every pick)")
        r = out["r"]
        r_held = (r["avg_r"] is not None and len(rk) >= T_MIN_KEEP * n
                  and r["avg_r"] >= out["real_avg_r"] + T_EDGE_R)
        r["verdict"] = ("R HELD ✅ (decide whether to filter)" if r_held
                        else "R did not hold ❌ (keep every pick)")
    return out


def lines(s: Optional[Dict]) -> List[str]:
    if not s:
        return []
    L = ["Shadow test · 1D picks all-out at TP1 while BTC < 1D 50 EMA (from Dec 7)"]
    if not s.get("n"):
        return L + [f"• no closed 1D picks yet · {s['verdict']}"] + _o_lines(s.get("o")) + [""]
    L += [f"• Closed picks: {s['n']} · BTC weak on {s['weak_n']} · switched {s['switched_n']}",
          f"• Real (thirds): avg {s['real_avg_r']:+.3f}R, total {s['real_total_r']:+.1f}R",
          f"• Shadow B: avg {s['shadow_avg_r']:+.3f}R, total {s['shadow_total_r']:+.1f}R",
          f"• {s['verdict']}"]
    t = s.get("t") or {}
    if t.get("on"):
        L += ["Shadow test · 1D picks only with relative strength (LONG top third / SHORT bottom third vs BTC, 30 days)",
              f"• Kept {t['kept_n']} of {s['n']} (strength read on {t['read_n']})"
              + (f" · avg {t['avg_r']:+.3f}R, total {t['total_r']:+.1f}R" if t.get("avg_r") is not None else ""),
              f"• {t.get('verdict')}"]
    else:
        L.append("• relative strength: candles unavailable this week")
    r = s.get("r") or {}
    if r.get("on"):
        L += ["Shadow test · 1D picks without chasing an extreme week (no LONG on a top-20% week, no SHORT on a bottom-20%)",
              f"• Kept {r['kept_n']} of {s['n']} (week read on {r['read_n']})"
              + (f" · avg {r['avg_r']:+.3f}R, total {r['total_r']:+.1f}R" if r.get("avg_r") is not None else ""),
              f"• {r.get('verdict')}"]
    L += _o_lines(s.get("o"))
    return L + [""]


def _o_lines(o: Optional[Dict]) -> List[str]:
    if not o:
        return []
    L = ["Shadow test · 1D picks all-out at TP1, any market (from Dec 29)"]
    if not o.get("n"):
        return L + [f"• no closed picks yet · {o['verdict']}"]
    return L + [f"• Closed picks: {o['n']} · TP1 hit on {o['switched_n']}",
                f"• Real (thirds): avg {o['real_avg_r']:+.3f}R · Shadow O: avg {o['avg_r']:+.3f}R",
                f"• {o['verdict']}"]
