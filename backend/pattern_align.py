"""
Pattern alignment across timeframes for the coin page (Dec 7 2026). DISPLAY
ONLY - it never changes a signal, a pick or an order.

Reads the live pattern detectors' output on 1D, 4H and 1H (flags, reversal
patterns, triangles / wedges) and says whether the CONFIRMED, still-live ones
point the same way. The rule (the chart-reading rule; pattern_mtf_test is the
pre-registered test of whether it adds an edge):
  - only confirmed patterns whose target is not reached count; forming ones
    are listed with the close that would confirm them
  - 1D sets the direction, 4H / 1H only time it
  aligned up / down   1D confirmed one way, lower timeframes not against it
  conflicting         confirmed patterns point both ways
  lower only          4H / 1H confirmed one way, nothing confirmed on 1D
  none                nothing confirmed
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

TFS = ("1D", "4H", "1H")
NAMES = {"double_top": "double top", "double_bottom": "double bottom", "triple_top": "triple top",
         "triple_bottom": "triple bottom", "head_shoulders": "head & shoulders",
         "inverse_head_shoulders": "inverse head & shoulders"}


def _dir(p: Dict, kind: str) -> Optional[str]:
    d = p.get("direction")
    if kind == "tri" and p.get("confirmed"):
        bd = p.get("breakout_dir")
        if bd in ("up", "down"):
            return "up" if bd == "up" else "down"
    return {"bullish": "up", "bearish": "down"}.get(d)


def _name(p: Dict, kind: str) -> str:
    if kind == "flag":
        return "bull flag" if p.get("direction") == "bullish" else "bear flag"
    t = str(p.get("type") or "")
    return NAMES.get(t, p.get("label") or t.replace("_", " ") or kind)


def _level(p: Dict, kind: str) -> Optional[float]:
    for k in ("neckline", "break_level", "breakout_level", "level"):
        if p.get(k) is not None:
            try:
                return float(p[k])
            except (TypeError, ValueError):
                pass
    return None


def items(tf: str, analysis: Dict) -> List[Dict[str, Any]]:
    out = []
    for key, kind in (("reversal_patterns", "rev"), ("flags", "flag"), ("triangle_patterns", "tri")):
        for p in (analysis or {}).get(key) or []:
            st = str(p.get("status") or "")
            if st not in ("confirmed", "forming") or p.get("target_reached") or p.get("tracked_only"):
                continue
            d = _dir(p, kind)
            if d is None:
                continue
            out.append({"tf": tf, "kind": kind, "type": p.get("type") or (
                "bull_flag" if kind == "flag" and p.get("direction") == "bullish" else
                "bear_flag" if kind == "flag" else ""), "name": _name(p, kind), "direction": d,
                "status": st, "level": _level(p, kind), "target": p.get("target")})
    return out


def verdict(rows: List[Dict]) -> Dict[str, Any]:
    conf = [r for r in rows if r["status"] == "confirmed"]
    hi = {r["direction"] for r in conf if r["tf"] == "1D"}
    lo = {r["direction"] for r in conf if r["tf"] != "1D"}
    if len(hi) > 1 or (not hi and len(lo) > 1):
        return {"state": "conflicting", "direction": None,
                "text": "Conflicting: confirmed patterns point both ways"}
    if hi:
        d = next(iter(hi))
        if lo and d not in lo:
            return {"state": "conflicting", "direction": None,
                    "text": f"Conflicting: 1D points {d}, the lower timeframes point the other way"}
        return {"state": "aligned", "direction": d,
                "text": f"Aligned {d}: 1D confirmed {d}" + (", lower timeframes agree" if lo else
                                                            ", nothing confirmed lower yet")}
    if lo:
        d = next(iter(lo))
        return {"state": "lower_only", "direction": d,
                "text": f"Lower timeframes only: {d} - nothing confirmed on 1D (timing, not a trend)"}
    return {"state": "none", "direction": None, "text": "No confirmed patterns - forming ones only"}


def summarize(by_tf: Dict[str, Dict]) -> Dict[str, Any]:
    rows: List[Dict] = []
    signals = {}
    for tf in TFS:
        a = by_tf.get(tf)
        if not a:
            continue
        rows += items(tf, a)
        s = a.get("signal") or {}
        signals[tf] = {"direction": s.get("direction"), "strength": s.get("strength", s.get("score"))}
    rows.sort(key=lambda r: (TFS.index(r["tf"]), r["status"] != "confirmed"))
    return {"timeframes": [tf for tf in TFS if by_tf.get(tf)], "patterns": rows,
            "verdict": verdict(rows), "signals": signals}
