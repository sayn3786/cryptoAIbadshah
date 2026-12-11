"""
Why did a 1D book order end the way it did? A read-only trace (Dec 5 2026).

For one coin of a 1D book (default: the mainnet book's KAS) it lines up:
  * the book's record: signal id, when the Hyperliquid order was placed, its
    limit, stop, and why / when it ended;
  * the published tracker's record of the same signal: entry, stop, status,
    when the entry "filled" and when it closed, at what price;
  * Hyperliquid's own hourly candles from the signal's publish to now: the
    highest / lowest price after the publish and after our order went in, and
    whether they reached the entry and the stop.
So "tracker sl_hit" can be checked against what the market actually did.
Private Telegram only; the public log prints nothing but counts.

    python -m hl_1d_trace --telegram --coin KAS --net mainnet
    python -m hl_1d_trace --telegram --coin LINK --net mainnet --closed   # the last CLOSED trade

With --closed it also shows the after-TP1 path: when TP1 printed on
Hyperliquid after our fill, and when price came back to the entry after it.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from typing import Dict, List, Optional

HL_INFO = "https://api.hyperliquid.xyz/info"
HOUR_MS = 3_600_000


def _ms(v) -> Optional[int]:
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return int(v)
    try:
        return int(datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp() * 1000)
    except ValueError:
        return None


def _t(ms: Optional[int]) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%m-%d %H:%M UTC") if ms else "-"


def _f(v) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def reach(candles: List[Dict], start_ms: Optional[int], level: Optional[float], up: bool) -> Optional[int]:
    """The open time of the first hourly candle from start_ms whose high (up) /
    low (down) reached level, else None."""
    if not start_ms or level is None:
        return None
    for c in candles:
        t = int(c["t"])
        if t + HOUR_MS <= start_ms:
            continue
        if (up and float(c["h"]) >= level) or (not up and float(c["l"]) <= level):
            return t
    return None


def analyse(trade: Dict, sig: Optional[Dict], candles: List[Dict]) -> Dict:
    short = str(trade.get("direction") or "").upper() == "SHORT"
    entry, sl = _f(trade.get("entry")), _f(trade.get("sl"))
    placed = _ms(trade.get("placed_ms"))
    pub = _ms((sig or {}).get("generated_at")) or (placed - 12 * HOUR_MS if placed else None)
    after = [c for c in candles if placed and int(c["t"]) + HOUR_MS > placed]
    since_pub = [c for c in candles if pub and int(c["t"]) + HOUR_MS > pub]
    hi = lambda xs: max((float(c["h"]) for c in xs), default=None)   # noqa: E731
    lo = lambda xs: min((float(c["l"]) for c in xs), default=None)   # noqa: E731
    return {"short": short, "entry": entry, "sl": sl, "placed": placed, "published": pub,
            "hi_after_order": hi(after), "lo_after_order": lo(after),
            "hi_since_pub": hi(since_pub), "lo_since_pub": lo(since_pub),
            # a short's entry and stop are reached going UP; a long's going DOWN
            "entry_hit_after_order": reach(candles, placed, entry, up=short),
            "stop_hit_after_order": reach(candles, placed, sl, up=short),
            "entry_hit_since_pub": reach(candles, pub, entry, up=short),
            "stop_hit_since_pub": reach(candles, pub, sl, up=short),
            **after_tp1(trade, candles, short)}


def after_tp1(trade: Dict, candles: List[Dict], short: bool) -> Dict:
    """TP1 printed after our fill, and price back at the entry after that (hourly)."""
    tps = trade.get("tps") or []
    filled, entry = _ms(trade.get("filled_ms")), _f(trade.get("fill_px") or trade.get("entry"))
    tp1 = _f(tps[0]) if tps else None
    t1 = reach(candles, filled, tp1, up=not short) if filled and tp1 else None
    back = reach(candles, t1 + HOUR_MS, entry, up=short) if t1 else None
    closed = _ms(trade.get("closed_ms"))
    rows = [c for c in candles if t1 and closed and t1 <= int(c["t"]) < closed]
    return {"filled": filled, "fill_px": entry, "tp1": tp1, "tp1_hit": t1, "back_to_entry": back,
            "worst_after_tp1": (max((float(c["h"]) for c in rows), default=None) if short
                                else min((float(c["l"]) for c in rows), default=None))}


def render(coin: str, net: str, trade: Optional[Dict], sig: Optional[Dict], a: Optional[Dict]) -> str:
    L = [f"🔎 1D {net} book · {coin}: what happened (read-only)"]
    if not trade:
        return "\n".join(L + [f"no {coin} trade in the {net} book"])
    L += [f"Book: {trade.get('direction')} limit {trade.get('entry')} · stop {trade.get('sl')} · placed "
          f"{_t(_ms(trade.get('placed_ms')))} · state {trade.get('state')}"
          + (f" ({trade.get('reason')}, {_t(_ms(trade.get('closed_ms')))})" if trade.get("reason") else "")]
    if sig:
        L.append(f"Tracker: {sig.get('status')} · entry {sig.get('entry_price')} · stop {sig.get('stop_loss')} · "
                 f"published {_t(_ms(sig.get('generated_at')))} · entry filled {_t(_ms(sig.get('entry_filled_at')))}"
                 f" · closed {_t(_ms(sig.get('closed_at')))} at {sig.get('close_price')}"
                 f" ({sig.get('close_reason') or '-'}) · source {sig.get('exchange') or '-'}")
    else:
        L.append("Tracker: signal not found")
    if a:
        L += ["", "Hyperliquid hourly candles:",
              f"  since the publish: high {a['hi_since_pub']} · low {a['lo_since_pub']}",
              f"     entry reached {_t(a['entry_hit_since_pub'])} · stop reached {_t(a['stop_hit_since_pub'])}",
              f"  after OUR order went in: high {a['hi_after_order']} · low {a['lo_after_order']}",
              f"     entry reached {_t(a['entry_hit_after_order'])} · stop reached {_t(a['stop_hit_after_order'])}"]
        if a.get("filled"):
            L += [f"  our fill {_t(a['filled'])} at {a['fill_px']} · TP1 {a['tp1']} printed {_t(a['tp1_hit'])}"
                  + (f" · after TP1, price back at our entry {_t(a['back_to_entry'])}" if a.get("tp1_hit") else "")
                  + (f" · {'highest' if a['short'] else 'lowest'} after TP1 until our close: {a['worst_after_tp1']}"
                     if a.get("worst_after_tp1") is not None else "")]
        verdict = []
        if a.get("tp1_hit") and not a.get("back_to_entry") and str(trade.get("state")) == "closed":
            verdict.append("after TP1, Hyperliquid's price did NOT come back to our entry before we closed - "
                           "the close followed the tracker, not our own stop")
        if a["entry_hit_since_pub"] and a["placed"] and a["entry_hit_since_pub"] + HOUR_MS <= a["placed"]:
            verdict.append("the tracker's entry filled BEFORE our order was placed (trading was switched on later)")
        if a["stop_hit_since_pub"] and not a["stop_hit_after_order"]:
            verdict.append("the stop was reached BEFORE our order went in")
        if not a["stop_hit_since_pub"]:
            verdict.append("Hyperliquid's price never reached the stop - the tracker's SL hit came from its own "
                           "data source, not Hyperliquid")
        if a["entry_hit_after_order"]:
            verdict.append("price DID reach our limit after it was placed - it should have filled; check Hyperliquid")
        L += ["", "Reading: " + ("; ".join(verdict) if verdict else "consistent")]
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    import requests
    ap = argparse.ArgumentParser(prog="hl_1d_trace", description=__doc__.split("\n\n")[0])
    ap.add_argument("--coin", default="KAS")
    ap.add_argument("--net", default="mainnet", choices=("testnet", "mainnet"))
    ap.add_argument("--telegram", action="store_true")
    ap.add_argument("--closed", action="store_true", help="the coin's last CLOSED (filled) trade")
    args = ap.parse_args(argv)
    app_url, secret = os.getenv("APP_URL", ""), os.getenv("CRON_SECRET", "")
    if not app_url or not secret:
        print("error: APP_URL and CRON_SECRET are needed", file=sys.stderr)
        return 2
    h = {"x-cron-secret": secret}
    coin = args.coin.upper()
    try:
        book = requests.get(f"{app_url.rstrip('/')}/api/hl/1d", params={"net": args.net}, headers=h, timeout=60).json()
        trades = [t for t in book.get("trades") or [] if str(t.get("coin") or "").upper() == coin
                  and (not args.closed or (t.get("state") == "closed" and t.get("filled_ms")))]
        trade = max(trades, key=lambda t: t.get("placed_ms") or 0) if trades else None
        sig = None
        if trade:
            hist = requests.get(f"{app_url.rstrip('/')}/api/signals/history",
                                params={"symbol": coin, "timeframe": "1D", "limit": 20, "environment": "all"},
                                headers=h, timeout=60).json()
            sig = next((x for x in hist.get("items") or [] if str(x.get("id")) == str(trade.get("signal_id"))), None)
        a = None
        if trade:
            start = (_ms((sig or {}).get("generated_at")) or int(trade["placed_ms"])) - 2 * HOUR_MS
            candles = requests.post(HL_INFO, json={"type": "candleSnapshot", "req": {
                "coin": coin, "interval": "1h", "startTime": start,
                "endTime": int(datetime.now(timezone.utc).timestamp() * 1000)}}, timeout=30).json() or []
            a = analyse(trade, sig, candles)
    except Exception as exc:                             # noqa: BLE001
        print(f"error: {type(exc).__name__}", file=sys.stderr)
        return 2
    text = render(coin, args.net, trade, sig, a)
    if args.telegram:
        import weekly_report
        try:
            sent = bool(weekly_report.send_private(text))
        except Exception as exc:                         # noqa: BLE001
            sent = False          # never print it: the URL carries the bot token
            print(f"telegram error: {type(exc).__name__}")
        print(f"trade found: {bool(trade)}; telegram: {'sent' if sent else 'NOT sent'}")
        return 0 if sent else 1
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
