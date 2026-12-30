"""
Everything a 1D book knows about one coin - a read-only trace (written Dec 30
2026 after a mainnet GRAM short closed a minute after filling, at about its
entry, "by its stop or a target (which one could not be read)").

Reads, with CRON_SECRET (a server token reads the Vercel book):
  /api/hl/1d?net=...            the book's records for the coin (placed /
                                filled / closed times, levels, sizes, state)
  /api/hl/1d/live?net=...       Hyperliquid's closed round trips for the coin
  /api/hl/1d/reconcile?net=...  fills, reductions, stops and orphans for it
Nothing is placed, cancelled or written. The trace goes to the private
Telegram only; the log shows HTTP codes and counts.

    APP_URL=... CRON_SECRET=... python -m trade_trace --coin GRAM --net mainnet --telegram
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

DAYS = 30


def _get(s, url: str, secret: str, params: Dict) -> Tuple[int, Optional[Any]]:
    try:
        r = s.get(url, params=params, headers={"x-cron-secret": secret}, timeout=60)
    except Exception:                                    # noqa: BLE001
        return 0, None
    try:
        return r.status_code, (r.json() if r.ok else None)
    except ValueError:
        return r.status_code, None


def _mentions(obj: Any, coin: str) -> bool:
    c = coin.upper()
    if isinstance(obj, dict):
        for k in ("coin", "symbol", "name"):
            v = obj.get(k)
            if isinstance(v, str) and v.upper().split("/")[0].replace("USDT", "") == c:
                return True
        return False
    return False


def pick(obj: Any, coin: str, depth: int = 0) -> List[Any]:
    """Every dict in `obj` (any nesting) that names the coin, plus dict values
    keyed by the coin (e.g. {"GRAM": {...}})."""
    out: List[Any] = []
    if depth > 6:
        return out
    if isinstance(obj, dict):
        if _mentions(obj, coin):
            return [obj]
        for k, v in obj.items():
            if isinstance(k, str) and k.upper() == coin.upper():
                out.append({"_key": k, "value": v})
            else:
                out += pick(v, coin, depth + 1)
    elif isinstance(obj, list):
        for v in obj:
            out += pick(v, coin, depth + 1)
    return out


def _ts(v: Any) -> Any:
    """Epoch ms -> 'YYYY-MM-DD HH:MM:SS UTC' for readability."""
    if isinstance(v, (int, float)) and 1_500_000_000_000 < v < 4_000_000_000_000:
        return datetime.fromtimestamp(v / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    return v


def readable(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: (readable(v) if isinstance(v, (dict, list)) else _ts(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [readable(v) for v in obj]
    return _ts(obj)


def render(coin: str, net: str, parts: Dict[str, Tuple[int, List[Any]]]) -> str:
    lines = [f"🔬 Trade trace · {coin} · {net} (read-only)"]
    for name, (code, rows) in parts.items():
        lines += ["", f"━━ {name} (HTTP {code}) · {len(rows)} item(s)"]
        for r in rows:
            lines.append(json.dumps(readable(r), sort_keys=True, default=str))
    lines += ["", "Nothing was changed."]
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="trade_trace", description=__doc__.split("\n\n")[0])
    ap.add_argument("--coin", required=True)
    ap.add_argument("--net", default="mainnet", choices=("mainnet", "testnet"))
    ap.add_argument("--days", type=int, default=DAYS)
    ap.add_argument("--telegram", action="store_true")
    args = ap.parse_args(argv)
    app_url, secret = os.getenv("APP_URL", "").rstrip("/"), os.getenv("CRON_SECRET", "")
    if not app_url or not secret:
        print("error: APP_URL and CRON_SECRET are needed", file=sys.stderr)
        return 2
    import requests
    s = requests.Session()
    coin = args.coin.upper()
    parts = {}
    for name, path, extra in (("book records", "/api/hl/1d", {}),
                              ("Hyperliquid round trips", "/api/hl/1d/live", {"days": args.days}),
                              ("reconcile", "/api/hl/1d/reconcile", {"days": min(args.days, 60)})):
        code, body = _get(s, app_url + path, secret, {"net": args.net, **extra})
        parts[name] = (code, pick(body, coin) if body is not None else [])
    text = render(coin, args.net, parts)
    if args.telegram:
        # Public repo, public Actions log: the trace goes to the private chat only.
        import entry_exit_compare as ee
        import weekly_report
        try:
            sent = ee.send_parts(ee.split_message(text), weekly_report.send_private)
        except Exception as exc:                         # noqa: BLE001
            sent = False          # never print it: the URL carries the bot token
            print(f"telegram error: {type(exc).__name__}")
        print("; ".join(f"{n}: HTTP {c}, {len(r)} items" for n, (c, r) in parts.items())
              + f"; telegram: {'sent' if sent else 'NOT sent'}")
        return 0 if sent else 1
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
