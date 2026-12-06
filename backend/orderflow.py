"""
Order flow on Hyperliquid for the 15m scalp: a forward record, and the test
it is for - PRE-REGISTERED Dec 6 2026, before any data was recorded.

RECORD (orderflow_record, run by .github/workflows/orderflow.yml): Hyperliquid's
public order book + trades for the live scalp coins, nearly around the clock.
One row per coin per minute, at the minute's end:
  mid     (best bid + best ask) / 2
  imb     book imbalance over the levels Hyperliquid shows (20 a side):
          (bid $ - ask $) / (bid $ + ask $), -1 .. +1
  near    the same within 0.1% of the mid (None if nothing there)
  buy     taker BUY $ traded in the minute (aggressors lifting the asks)
  sell    taker SELL $ traded in the minute
Stored compressed in the app's KV, one key per recording session.

THE TEST (fixed now; run once 30+ recording days exist):
  for every coin and every 15m candle (closing on :00 / :15 / :30 / :45) with
  all 15 minutes recorded:
    flow  = (buy - sell) / (buy + sell) over the candle's 15 minutes
    book  = imb at the candle's close
    next  = the next 15 minutes' mid-to-mid return
  For each of flow and book: the candles in the top 10% vs the bottom 10% (per
  coin). AN EDGE only if: (mean next return of the top 10%) - (that of the bottom
  10%) >= 0.10 % (above a round trip's cost), with z >= 2, AND the same sign and
  >= 0.05 % in BOTH halves of the recording days. Then (and only then) a
  second pre-registered test: the live scalp's trades that agree with it vs
  against it. Before the real run: a dry run on random-walk data must not pass.
"""
from __future__ import annotations

import base64
import gzip
import json
from typing import Dict, List, Optional, Sequence, Tuple

MINUTE_MS = 60_000
NEAR = 0.001


def imbalance(bids: Sequence[Tuple[float, float]], asks: Sequence[Tuple[float, float]],
              mid: Optional[float] = None, within: Optional[float] = None) -> Optional[float]:
    def tot(side):
        return sum(px * sz for px, sz in side if within is None or abs(px - mid) <= within * mid)
    b, a = tot(bids), tot(asks)
    return round((b - a) / (b + a), 4) if b + a > 0 else None


class Minutes:
    """Folds one coin's book and trade messages into one row per minute."""

    def __init__(self, coin: str):
        self.coin = coin
        self.rows: List[list] = []
        self.cur: Optional[int] = None
        self.buy = self.sell = 0.0
        self.book: Optional[Tuple[list, list]] = None

    def _roll(self, t: int) -> None:
        m = t // MINUTE_MS * MINUTE_MS
        if self.cur is None:
            self.cur = m
            return
        while m > self.cur:                              # close every minute up to this one
            self._close()
            self.cur += MINUTE_MS

    def _close(self) -> None:
        mid = imb = near = None
        if self.book and self.book[0] and self.book[1]:
            bids, asks = self.book
            mid = (bids[0][0] + asks[0][0]) / 2
            imb = imbalance(bids, asks)
            near = imbalance(bids, asks, mid, NEAR)
        self.rows.append([self.cur, None if mid is None else float(f"{mid:.6g}"), imb, near,
                          round(self.buy), round(self.sell)])
        self.buy = self.sell = 0.0

    def on_book(self, t: int, bids: list, asks: list) -> None:
        self._roll(t)
        self.book = (bids, asks)

    def on_trade(self, t: int, taker_side: str, px: float, sz: float) -> None:
        self._roll(t)
        if taker_side == "B":
            self.buy += px * sz
        elif taker_side == "A":
            self.sell += px * sz

    def finish(self, t: int) -> List[list]:
        self._roll(t)
        return self.rows


def pack(obj) -> str:
    return base64.b64encode(gzip.compress(json.dumps(obj, separators=(",", ":")).encode())).decode()


def unpack(s: str):
    return json.loads(gzip.decompress(base64.b64decode(s)).decode())


def candles15(rows: Sequence[list]) -> List[Dict]:
    """15m candles with all 15 minutes present: {t_close, flow, book, mid}."""
    by = {int(r[0]): r for r in rows}
    out = []
    if not by:
        return out
    start = min(by) // (15 * MINUTE_MS) * (15 * MINUTE_MS)
    for t0 in range(start, max(by) + 1, 15 * MINUTE_MS):
        mins = [by.get(t0 + k * MINUTE_MS) for k in range(15)]
        if any(m is None or m[1] is None for m in mins):
            continue
        b, s = sum(m[4] for m in mins), sum(m[5] for m in mins)
        out.append({"t_close": t0 + 15 * MINUTE_MS, "flow": (b - s) / (b + s) if b + s > 0 else 0.0,
                    "book": mins[-1][2], "mid": mins[-1][1]})
    return out
