"""
Iceberg orders on Hyperliquid: detect them, and record what price did next.
Rules fixed Dec 5 2026, BEFORE any data was recorded.

An iceberg shows only a small slice at one price and refills it as it fills,
so more trades at that price than was ever shown there. Pure logic here (fed
by iceberg_record from Hyperliquid's public trades + order book streams), so
it is unit-tested without a network.

DETECTION, per coin, per price level and side, in a rolling 10-minute window:
  * traded there (takers hitting that side) >= 3x the most ever displayed
    there in the window,
  * the displayed size refilled >= 3 times (fell to <= 30% of that max, then
    came back to >= 50% of it),
  * at least MIN_NOTIONAL traded there, and the level still displayed.
One event per level per 30 minutes.

OUTCOME of an event (iceberg_test judges these), measured from M = the MID at
the moment of detection (the same reference as the baseline - measuring from
the iceberg's own price, which sits below the mid for a bid, would favour
"hold" by construction; the random-walk dry run showed it, so this was fixed
before any data was recorded):
  a BID iceberg HOLDS if the mid reaches M x (1 + 0.3%) before M x (1 - 0.3%)
  within 60 minutes (it BREAKS the other way round); an ASK mirrors it.
  Neither within 60 minutes = left out.
BASELINE (the same session, the same coin): from every minute, how often the
mid moved +0.3% before -0.3% within 60 minutes (and the reverse) - the chance
of "holding" without any iceberg.
"""
from __future__ import annotations

from typing import Dict, List, Optional, Sequence, Tuple

WINDOW_MS = 10 * 60_000
COOLDOWN_MS = 30 * 60_000
TRADED_X = 3.0
MIN_REFILLS = 3
LOW, BACK = 0.30, 0.50
MOVE, HORIZON_MS = 0.003, 60 * 60_000
CONTEXT_MOVE = 0.0015
MIN_NOTIONAL = {"BTC": 250_000.0, "ETH": 100_000.0, "SOL": 50_000.0}
STALE_MS = 10 * 60_000


class Detector:
    def __init__(self, coin: str, min_notional: Optional[float] = None):
        self.coin = coin
        self.min_notional = float(min_notional if min_notional is not None else MIN_NOTIONAL.get(coin, 50_000.0))
        self.levels: Dict[Tuple[str, float], Dict] = {}
        self.cool: Dict[Tuple[str, float], int] = {}
        self.mids: List[Tuple[int, float]] = []
        self.events: List[Dict] = []
        self.detect = True

    # ── feeds ────────────────────────────────────────────────────────────────
    def _lvl(self, key, t: int, sz: float) -> Dict:
        s = self.levels.get(key)
        if s is None or t - s["first"] > WINDOW_MS:
            s = {"first": t, "last": t, "max": sz, "low": False, "refills": 0, "traded": 0.0, "shown": sz}
            self.levels[key] = s
        return s

    def on_book(self, t: int, bids: Sequence[Tuple[float, float]], asks: Sequence[Tuple[float, float]]) -> None:
        if bids and asks:
            mid = (bids[0][0] + asks[0][0]) / 2
            if not self.mids or t - self.mids[-1][0] >= 1000:
                self.mids.append((t, mid))
        for side, book in (("bid", bids), ("ask", asks)):
            if not book:
                continue
            now = {px: sz for px, sz in book}
            lo, hi = min(now), max(now)
            for px, sz in book:
                self._shown((side, px), t, sz)
            # tracked levels inside the visible range but absent = eaten to 0
            for key in [k for k in self.levels if k[0] == side and k[1] not in now and lo <= k[1] <= hi]:
                self._shown(key, t, 0.0)
        for key in [k for k, s in self.levels.items() if t - s["last"] > STALE_MS]:
            self.levels.pop(key, None)
        self._check(t)

    def _shown(self, key, t: int, sz: float) -> None:
        s = self._lvl(key, t, sz)
        s["last"], s["shown"] = t, sz
        if s["max"] > 0 and sz <= LOW * s["max"]:
            s["low"] = True
        elif s["low"] and sz >= BACK * s["max"]:
            s["refills"] += 1
            s["low"] = False
        s["max"] = max(s["max"], sz)

    def on_trade(self, t: int, taker_side: str, px: float, sz: float) -> None:
        """taker_side "A" (a sell) hits the bids; "B" (a buy) lifts the asks."""
        key = ("bid" if taker_side == "A" else "ask", float(px))
        s = self._lvl(key, t, self.levels.get(key, {}).get("shown", 0.0))
        s["traded"] += float(sz)
        s["last"] = t
        self._check(t)

    # ── detection ────────────────────────────────────────────────────────────
    def _check(self, t: int) -> None:
        if not self.detect:
            return
        for key, s in self.levels.items():
            side, px = key
            if (s["max"] <= 0 or s["shown"] <= 0 or s["traded"] < TRADED_X * s["max"]
                    or s["refills"] < MIN_REFILLS or s["traded"] * px < self.min_notional):
                continue
            if t - self.cool.get(key, -COOLDOWN_MS) < COOLDOWN_MS:
                continue
            self.cool[key] = t
            self.events.append({"t": t, "coin": self.coin, "side": side, "px": px,
                                "traded": round(s["traded"], 6), "shown_max": round(s["max"], 6),
                                "refills": s["refills"], "notional": round(s["traded"] * px),
                                "mid": self.mids[-1][1] if self.mids else None})

    # ── outcomes ─────────────────────────────────────────────────────────────
    def summary(self, start: int, end: int) -> Dict:
        evs = [dict(e, **{"hold": race(self.mids, e["t"], e["mid"] or e["px"], MOVE, e["side"] == "bid"),
                          "hold_ctx": race(self.mids, e["t"], e["mid"] or e["px"], CONTEXT_MOVE,
                                           e["side"] == "bid")})
               for e in self.events if e["t"] + HORIZON_MS <= end]
        return {"coin": self.coin, "start": start, "end": end, "events": evs,
                "base": baseline(self.mids, end, MOVE), "base_ctx": baseline(self.mids, end, CONTEXT_MOVE),
                "unsettled": sum(1 for e in self.events if e["t"] + HORIZON_MS > end)}


def race(mids: Sequence[Tuple[int, float]], t0: int, ref: float, move: float, up_good: bool) -> Optional[str]:
    """"hold" / "break" / None: which of ref*(1+move) / ref*(1-move) the mid
    reached first within HORIZON_MS after t0 (up is "hold" for a bid)."""
    up, dn = ref * (1 + move), ref * (1 - move)
    for t, m in mids:
        if t <= t0:
            continue
        if t - t0 > HORIZON_MS:
            break
        if m >= up:
            return "hold" if up_good else "break"
        if m <= dn:
            return "break" if up_good else "hold"
    return None


def baseline(mids: Sequence[Tuple[int, float]], end: int, move: float) -> Dict[str, int]:
    """From every minute's mid: up-first / down-first / neither within HORIZON_MS."""
    out = {"up": 0, "down": 0, "neither": 0}
    nxt = None
    for t, m in mids:
        if t + HORIZON_MS > end:
            break
        if nxt is not None and t < nxt:
            continue
        nxt = t + 60_000
        r = race(mids, t, m, move, True)
        out["up" if r == "hold" else "down" if r == "break" else "neither"] += 1
    return out
