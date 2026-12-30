"""
Which 1D trades the "oversized" rule leaves out of the record (hl_1d.oversized:
the book had to cut them back to size), on the mainnet and testnet books, and
the record with and without them. READ-ONLY (/api/hl/1d, CRON_SECRET); the
report goes to the private Telegram, the log shows counts only.

    APP_URL=... CRON_SECRET=... python -m oversized_check --telegram
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timezone
from typing import Dict, List

import hl_1d as h


def _d(ms) -> str:
    return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc).strftime("%Y-%m-%d") if ms else "-"


def section(net: str, trades: List[Dict]) -> List[str]:
    book = {str(i): r for i, r in enumerate(t for t in trades if isinstance(t, dict))}
    out = [x for x in book.values() if x.get("filled_ms") and x.get("pnl_usd") is not None and h.oversized(x)]
    before = h.record({k: {**v, "reduced_to_record": None} for k, v in book.items()})
    after = h.record(book)
    L = [f"━━ {net}: {len(out)} oversized trade(s) left out"]
    for x in out:
        rt = x.get("reduced_to_record") or {}
        L.append(f"  {_d(x.get('closed_ms'))} {x.get('coin')} {x.get('direction') or ''} · "
                 f"${float(x['pnl_usd']):+.2f} · {x.get('r_mult')}R · cut {rt.get('excess')} ({rt.get('outcome')})")
    for name, r in (("before", before), ("after", after)):
        L.append(f"  {name}: {r['closed']} closed · win {r['win_pct']}% · ${r['pnl_usd']:+,.2f} · avg "
                 + ("-" if r["avg_r"] is None else f"{r['avg_r']:+.2f}R"))
    return L


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="oversized_check")
    ap.add_argument("--telegram", action="store_true")
    args = ap.parse_args(argv)
    app_url, secret = os.getenv("APP_URL", "").rstrip("/"), os.getenv("CRON_SECRET", "")
    if not app_url or not secret:
        print("error: APP_URL and CRON_SECRET are needed", file=sys.stderr)
        return 2
    import requests
    L, log = ["🧮 1D record: trades cut back to size (oversized), left out (read-only)",
              "(the book's last 120 records per network)"], []
    for net in ("mainnet", "testnet"):
        try:
            r = requests.get(app_url + "/api/hl/1d", params={"net": net},
                             headers={"x-cron-secret": secret}, timeout=60)
            body = r.json() if r.ok else None
        except Exception as exc:                         # noqa: BLE001
            log.append(f"{net}: {type(exc).__name__}")
            continue
        trades = (body or {}).get("trades") or []
        L += [""] + section(net, trades)
        log.append(f"{net}: HTTP {r.status_code}, {len(trades)} records")
    L += ["", "Nothing was changed."]
    text = "\n".join(L)
    if not args.telegram:
        print(text)
        return 0
    import entry_exit_compare as ee
    import weekly_report
    try:
        sent = ee.send_parts(ee.split_message(text), weekly_report.send_private)
    except Exception as exc:                             # noqa: BLE001
        sent = False
        print(f"telegram error: {type(exc).__name__}")
    print("; ".join(log) + f"; telegram: {'sent' if sent else 'NOT sent'}")
    return 0 if sent else 1


if __name__ == "__main__":
    sys.exit(main())
