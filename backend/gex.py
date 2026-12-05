"""
GEX - options dealers' gamma exposure for BTC and ETH (Deribit), Dec 5 2026.

Dealers hedge the options they hold by trading the coin. The usual reading:
POSITIVE net gamma -> they buy dips / sell rips: price PINNED and calm;
NEGATIVE -> they chase moves: price TRENDS and swings more. Key levels:
the GAMMA FLIP (where net gamma changes sign), the CALL WALL (the strike
with the most call gamma - often resistance) and the PUT WALL (most put
gamma - often support).

Data: Deribit's public option book summary (one call per coin): every
option's open interest, mark IV and the underlying price. Gamma is computed
here with Black-Scholes (r = 0), so no per-instrument calls are needed.
Convention (the standard simplification): dealers are long calls and short
puts -> call gamma counts +, put gamma -. GEX is in $ of the coin the dealers
must trade per 1% move: gamma x OI x S^2 x 0.01.

Display / context only until the pre-registered tests (gex_test) pass.
"""
from __future__ import annotations

import math
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional, Sequence

DERIBIT = "https://www.deribit.com/api/v2/public/get_book_summary_by_currency"
COINS = ("BTC", "ETH")
MONTHS = {m: i for i, m in enumerate(("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP",
                                      "OCT", "NOV", "DEC"), start=1)}
YEAR_S = 365.0 * 86_400
FLIP_RANGE, FLIP_STEPS = 0.20, 81           # sweep spot +-20% for the gamma flip
WALL_RANGE = 0.25                           # walls: strikes within +-25% of spot


def parse_instrument(name: str) -> Optional[Dict]:
    """'BTC-27DEC26-100000-C' -> {expiry_ms, strike, call}; None if not an option."""
    try:
        _coin, exp, strike, kind = name.split("-")
        d, mon, yy = int(exp[:-5]), MONTHS[exp[-5:-2]], 2000 + int(exp[-2:])
        expiry = datetime(yy, mon, d, 8, 0, tzinfo=timezone.utc)            # Deribit expiries: 08:00 UTC
        return {"expiry_ms": int(expiry.timestamp() * 1000), "strike": float(strike), "call": kind == "C"}
    except (ValueError, KeyError, IndexError):
        return None


def bs_gamma(s: float, k: float, t_years: float, iv: float) -> float:
    """Black-Scholes gamma (r = 0) per 1 unit of the coin."""
    if s <= 0 or k <= 0 or t_years <= 0 or iv <= 0:
        return 0.0
    sq = iv * math.sqrt(t_years)
    d1 = (math.log(s / k) + 0.5 * iv * iv * t_years) / sq
    return math.exp(-0.5 * d1 * d1) / math.sqrt(2 * math.pi) / (s * sq)


def options_from(summary: Sequence[Dict], now_ms: int) -> List[Dict]:
    out = []
    for r in summary or []:
        p = parse_instrument(str(r.get("instrument_name") or ""))
        oi, iv = r.get("open_interest"), r.get("mark_iv")
        if not p or not oi or not iv or p["expiry_ms"] <= now_ms:
            continue
        out.append({**p, "oi": float(oi), "iv": float(iv) / 100.0,
                    "t": (p["expiry_ms"] - now_ms) / 1000 / YEAR_S})
    return out


def net_gex(opts: Sequence[Dict], spot: float) -> float:
    """Net dealer gamma at `spot`, $ per 1% move (calls +, puts -)."""
    tot = 0.0
    for o in opts:
        g = bs_gamma(spot, o["strike"], o["t"], o["iv"]) * o["oi"] * spot * spot * 0.01
        tot += g if o["call"] else -g
    return tot


def analyse(summary: Sequence[Dict], *, now_ms: Optional[int] = None, spot: Optional[float] = None) -> Dict:
    now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    if spot is None:
        spots = [float(r["underlying_price"]) for r in summary or [] if r.get("underlying_price")]
        spot = sorted(spots)[len(spots) // 2] if spots else None
    opts = options_from(summary, now_ms)
    if not spot or not opts:
        return {"ok": False, "reason": "no options data"}
    by: Dict[float, Dict[str, float]] = {}
    for o in opts:
        g = bs_gamma(spot, o["strike"], o["t"], o["iv"]) * o["oi"] * spot * spot * 0.01
        b = by.setdefault(o["strike"], {"call": 0.0, "put": 0.0})
        b["call" if o["call"] else "put"] += g
    near = {k: v for k, v in by.items() if abs(k / spot - 1) <= WALL_RANGE}
    call_wall = max(near, key=lambda k: near[k]["call"]) if near else None
    put_wall = max(near, key=lambda k: near[k]["put"]) if near else None
    total = net_gex(opts, spot)
    # the gamma flip: the price, closest to spot, where net gamma changes sign
    levels = [spot * (1 - FLIP_RANGE + 2 * FLIP_RANGE * i / (FLIP_STEPS - 1)) for i in range(FLIP_STEPS)]
    vals = [net_gex(opts, x) for x in levels]
    flips = []
    for i in range(1, len(levels)):
        a, b = vals[i - 1], vals[i]
        if a == 0 or (a < 0) != (b < 0):
            x = levels[i - 1] + (levels[i] - levels[i - 1]) * (abs(a) / (abs(a) + abs(b)) if a != b else 0)
            flips.append(x)
    flip = min(flips, key=lambda x: abs(x - spot)) if flips else None
    nxt = min(o["expiry_ms"] for o in opts)
    nxt_opts = [o for o in opts if o["expiry_ms"] == nxt]
    return {"ok": True, "spot": round(spot, 2), "net_gex_usd": round(total), "regime": "positive" if total >= 0 else "negative",
            "gamma_flip": round(flip, 2) if flip else None,
            "call_wall": call_wall, "put_wall": put_wall,
            "call_wall_gex_usd": round(near[call_wall]["call"]) if call_wall else None,
            "put_wall_gex_usd": round(near[put_wall]["put"]) if put_wall else None,
            "next_expiry_ms": nxt, "next_expiry_oi": round(sum(o["oi"] for o in nxt_opts), 2),
            "options": len(opts), "at_ms": now_ms,
            "strikes": [{"strike": k, "call_usd": round(v["call"]), "put_usd": round(v["put"])}   # sizes (both >= 0)
                        for k, v in sorted(near.items())]}


def fetch(coin: str, *, session=None) -> List[Dict]:
    import requests
    s = session or requests
    r = s.get(DERIBIT, params={"currency": coin, "kind": "option"}, timeout=20)
    r.raise_for_status()
    return (r.json() or {}).get("result") or []


def snapshot(coins=COINS, *, session=None) -> Dict[str, Dict]:
    out = {}
    for c in coins:
        try:
            out[c] = analyse(fetch(c, session=session))
        except Exception as exc:                         # noqa: BLE001
            out[c] = {"ok": False, "reason": type(exc).__name__}
    return out
