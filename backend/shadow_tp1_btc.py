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
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence

START_MS = 1_796_601_600_000          # 2026-12-07 00:00 UTC: the first shadow day
DAY_MS = 86_400_000
EMA_N = 50
MIN_DAYS, MIN_PICKS, EDGE_R = 60, 40, 0.02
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


def score(row: Dict, weak: Dict[int, Optional[bool]]) -> Optional[Dict]:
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
    if w and tp1 and tp1.get("hit_at"):
        sgn = 1 if row.get("direction") == "LONG" else -1
        shadow_r = sgn * (float(tp1["target_price"]) - entry) / entry * 100 / risk_pct
        switched = True
    return {"real_r": real_r, "shadow_r": shadow_r, "btc_weak": w, "switched": switched}


def summary(rows: Sequence[Dict], btc_daily: Sequence[Dict], now_ms: int) -> Dict[str, Any]:
    weak = btc_weak_by_close(btc_daily)
    got = [s for s in (score(r, weak) for r in rows) if s]
    n = len(got)
    days = max(0, (now_ms - START_MS) // DAY_MS)
    out: Dict[str, Any] = {"days": days, "n": n, "weak_n": sum(1 for s in got if s["btc_weak"]),
                           "switched_n": sum(1 for s in got if s["switched"])}
    if n:
        out["real_avg_r"] = round(sum(s["real_r"] for s in got) / n, 3)
        out["shadow_avg_r"] = round(sum(s["shadow_r"] for s in got) / n, 3)
        out["real_total_r"] = round(sum(s["real_r"] for s in got), 1)
        out["shadow_total_r"] = round(sum(s["shadow_r"] for s in got), 1)
    if days < MIN_DAYS or n < MIN_PICKS:
        out["verdict"] = f"in progress: day {days} of {MIN_DAYS}, {n} of {MIN_PICKS} closed picks"
    else:
        held = out["shadow_avg_r"] >= out["real_avg_r"] + EDGE_R
        out["verdict"] = ("B HELD ✅ (decide whether to switch)" if held
                          else "B did not hold ❌ (keep the thirds)")
    return out


def lines(s: Optional[Dict]) -> List[str]:
    if not s:
        return []
    L = ["Shadow test · 1D picks all-out at TP1 while BTC < 1D 50 EMA (from Dec 7)"]
    if not s.get("n"):
        return L + [f"• no closed 1D picks yet · {s['verdict']}", ""]
    L += [f"• Closed picks: {s['n']} · BTC weak on {s['weak_n']} · switched {s['switched_n']}",
          f"• Real (thirds): avg {s['real_avg_r']:+.3f}R, total {s['real_total_r']:+.1f}R",
          f"• Shadow B: avg {s['shadow_avg_r']:+.3f}R, total {s['shadow_total_r']:+.1f}R",
          f"• {s['verdict']}", ""]
    return L
