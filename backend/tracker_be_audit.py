"""
Which tracker closes were the "moved stop re-read the fill candle" bug? A
read-only audit (Dec 11 2026; fixed in signal_monitor the same day).

The bug: once a target moved a signal's stop to its entry, the next tracker
run re-read the candles from the publish on with that moved stop, and the fill
candle (which traded at the entry) booked a "stop hit at entry" dated BEFORE
the target. So a close is the bug's when its stop is dated at or before the
signal's last target hit.

For every such signal (all timeframes) it shows what Hyperliquid's hourly
candles did after the last target: the next event between price back at the
entry (the break-even stop) and the next target (a touch of both in one hour
counts as the entry - pessimistic), or still running / no candles. And the
1D mainnet book's trades that were closed to match one of them, with their
P&L. Nothing is changed. Private Telegram only; the public log prints counts.

    python -m tracker_be_audit --telegram
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from typing import Dict, List, Optional

HL_INFO = "https://api.hyperliquid.xyz/info"
HOUR_MS = 3_600_000
PAGE = 100
MAX_LINES = 45


def _ms(v) -> Optional[int]:
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return int(v)
    try:
        return int(datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp() * 1000)
    except ValueError:
        return None


def _f(v) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _d(ms: Optional[int]) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%m-%d %H:%M") if ms else "-"


def bug_close(sig: Dict) -> Optional[Dict]:
    """{"last_hit", "hits", "next_tp"} when this SL_HIT is the bug's (stop dated
    at or before the last target hit), else None."""
    if str(sig.get("status") or "").upper() != "SL_HIT":
        return None
    hit = [t for t in sig.get("targets") or [] if t.get("hit_at")]
    if not hit:
        return None
    last = max(_ms(t["hit_at"]) or 0 for t in hit)
    closed = _ms(sig.get("closed_at"))
    if closed is None or closed > last:
        return None
    rest = sorted((t for t in sig.get("targets") or [] if not t.get("hit_at")),
                  key=lambda t: int(t.get("target_number") or 0))
    return {"last_hit": last, "hits": len(hit),
            "next_tp": _f(rest[0]["target_price"]) if rest else None,
            "next_n": int(rest[0]["target_number"]) if rest else None}


def after(sig: Dict, info: Dict, candles: List[Dict], now_ms: int) -> Dict:
    """What came next on the candles after the last target hit."""
    short = str(sig.get("direction") or "").upper() == "SHORT"
    entry, nxt = _f(sig.get("entry_price")), info["next_tp"]
    rows = [c for c in candles if int(c["t"]) > info["last_hit"]]
    if not rows:
        return {"outcome": "no candles"}
    for c in rows:
        hi, lo = float(c["h"]), float(c["l"])
        back = entry is not None and ((hi >= entry) if short else (lo <= entry))
        tp = nxt is not None and ((lo <= nxt) if short else (hi >= nxt))
        if back:
            return {"outcome": "back to entry", "at": int(c["t"])}
        if tp:
            return {"outcome": f"TP{info['next_n']} reached", "at": int(c["t"])}
    return {"outcome": "still running (neither yet)", "at": now_ms}


def render(rows: List[Dict], scanned: int, book: List[Dict]) -> str:
    L = ["🧾 Tracker audit: break-even closes caused by the moved-stop bug (read-only)",
         f"SL_HIT signals scanned: {scanned} · closed by the bug (stop dated at/before the last target): {len(rows)}"]
    if rows:
        tally: Dict[str, int] = {}
        for r in rows:
            k = r["next"]["outcome"].split(" (")[0]
            k = "TP reached" if k.startswith("TP") else k
            tally[k] = tally.get(k, 0) + 1
        L.append("What Hyperliquid's price did next: " + " · ".join(f"{k} {v}" for k, v in sorted(tally.items())))
        tfs: Dict[str, int] = {}
        for r in rows:
            tfs[r["tf"]] = tfs.get(r["tf"], 0) + 1
        L.append("By timeframe: " + " · ".join(f"{k} {v}" for k, v in sorted(tfs.items())))
        L.append("")
        for r in rows[:MAX_LINES]:
            n = r["next"]
            L.append(f"• {r['symbol']} {r['tf']} {r['direction']} · TP{r['hits']} {_d(r['last_hit'])} · "
                     f"booked stop {_d(r['closed'])} · next: {n['outcome']}"
                     + (f" {_d(n.get('at'))}" if n.get("at") and not n["outcome"].startswith("still") else ""))
        if len(rows) > MAX_LINES:
            L.append(f"… and {len(rows) - MAX_LINES} more")
    L += ["", f"1D MAINNET trades closed to match one of them: {len(book)}"]
    for t in book:
        L.append(f"• {t['coin']} {t['direction']} closed {_d(_ms(t.get('closed_ms')))} · P&L "
                 + (f"${t['pnl_usd']:+.2f}" if t.get("pnl_usd") is not None else "-")
                 + (f" ({t['r_mult']:+.2f}R)" if t.get("r_mult") is not None else ""))
    L += ["", "Nothing was changed. The bug is fixed from Dec 11 (signal_monitor); correcting these records is a "
          "separate step that needs the owner's OK."]
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    import requests
    ap = argparse.ArgumentParser(prog="tracker_be_audit", description=__doc__.split("\n\n")[0])
    ap.add_argument("--telegram", action="store_true")
    ap.add_argument("--max-pages", type=int, default=30)
    args = ap.parse_args(argv)
    app_url, secret = os.getenv("APP_URL", ""), os.getenv("CRON_SECRET", "")
    if not app_url or not secret:
        print("error: APP_URL and CRON_SECRET are needed", file=sys.stderr)
        return 2
    h = {"x-cron-secret": secret}
    base = app_url.rstrip("/")
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    sigs: List[Dict] = []
    try:
        for p in range(args.max_pages):
            page = requests.get(f"{base}/api/signals/history", headers=h, timeout=60, params={
                "status": "SL_HIT", "include_targets": "1", "limit": PAGE, "offset": p * PAGE}).json()
            items = page.get("items") or []
            sigs += items
            if len(items) < PAGE:
                break
        rows = []
        for s in sigs:
            info = bug_close(s)
            if not info:
                continue
            coin = str(s.get("symbol") or "").upper().replace("USDT", "")
            try:
                candles = requests.post(HL_INFO, timeout=30, json={"type": "candleSnapshot", "req": {
                    "coin": coin, "interval": "1h", "startTime": info["last_hit"], "endTime": now_ms}}).json()
                candles = candles if isinstance(candles, list) else []
            except Exception:                            # noqa: BLE001
                candles = []
            rows.append({"symbol": coin, "tf": s.get("timeframe"), "direction": s.get("direction"),
                         "id": str(s.get("id")), "hits": info["hits"], "last_hit": info["last_hit"],
                         "closed": _ms(s.get("closed_at")), "next": after(s, info, candles, now_ms)})
        rows.sort(key=lambda r: -r["last_hit"])
        bug_ids = {r["id"] for r in rows}
        book = requests.get(f"{base}/api/hl/1d", params={"net": "mainnet"}, headers=h, timeout=60).json()
        hit = [t for t in book.get("trades") or [] if str(t.get("signal_id")) in bug_ids
               and t.get("state") == "closed" and "published pick" in str(t.get("reason") or "")]
    except Exception as exc:                             # noqa: BLE001
        print(f"error: {type(exc).__name__}", file=sys.stderr)
        return 2
    text = render(rows, len(sigs), hit)
    if args.telegram:
        import entry_exit_compare as ee
        import weekly_report
        try:
            sent = ee.send_parts(ee.split_message(text), weekly_report.send_private)
        except Exception as exc:                         # noqa: BLE001
            sent = False          # never print it: the URL carries the bot token
            print(f"telegram error: {type(exc).__name__}")
        print(f"scanned: {len(sigs)}; flagged: {len(rows)}; telegram: {'sent' if sent else 'NOT sent'}")
        return 0 if sent else 1
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
