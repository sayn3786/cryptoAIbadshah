"""
A readable 1D book <-> Hyperliquid reconciliation for the private Telegram
(written Dec 30 2026 after a GRAM leftover was found). READ-ONLY: it reads
/api/hl/1d/reconcile (CRON_SECRET) and formats it. Nothing is placed,
cancelled or written. The log shows the HTTP code and counts only.

    APP_URL=... CRON_SECRET=... python -m reconcile_report --net mainnet --telegram
"""
from __future__ import annotations

import argparse
import os
import sys
from typing import Any, Dict, List

FLAGS = {"CRITICAL": "🚨", "HIGH": "⚠️", "UNKNOWN": "❔", "MEDIUM": "🟡", "OK": "✅"}


def _f(x: Any) -> str:
    return "-" if x is None else f"{x:g}" if isinstance(x, (int, float)) else str(x)


def shown_rows(rows: List[Dict]) -> List[Dict]:
    """Every coin that has a problem or a live position; quiet history stays out."""
    return [r for r in rows if r.get("severity") != "OK" or (r.get("actual_size") or 0)]


def render(d: Dict) -> str:
    a = d.get("account") or {}
    L = [f"🧾 1D book vs Hyperliquid · {d.get('network')} (read-only)",
         f"overall: {FLAGS.get(d.get('severity'), '')} {d.get('severity')} · "
         f"verified: {'yes' if d.get('verified') else 'NO'}"]
    if d.get("unavailable"):
        L.append("could not read: " + ", ".join(map(str, d["unavailable"])))
    c = d.get("counts") or {}
    L.append("coins: " + " · ".join(f"{k} {c[k]}" for k in ("CRITICAL", "HIGH", "UNKNOWN", "MEDIUM", "OK") if c.get(k)))
    L.append(f"account: ${_f(a.get('balance_usd'))} · in use ${_f(a.get('in_use_usd'))} · "
             f"positions {_f(a.get('positions'))} · uPnL ${_f(a.get('upnl_usd'))}")
    rows = shown_rows(d.get("rows") or [])
    for r in rows:
        L += ["", f"{FLAGS.get(r.get('severity'), '')} {r.get('coin')} {r.get('direction') or ''} · {r.get('severity')}"]
        L.append(f"  exchange {_f(r.get('actual_size'))} · book open {_f(r.get('recorded_size'))} · "
                 f"expected {_f(r.get('expected_size'))} · unexplained {_f(r.get('unexplained_diff'))}")
        if r.get("entry_fills") is not None:
            L.append(f"  entry fills {_f(r.get('entry_fills'))} · reductions {_f(r.get('reductions'))}")
        st = r.get("stops")
        if isinstance(st, dict):
            cov = st.get("cover")
            L.append(f"  stops {st.get('valid_n')}/{st.get('n')} valid · cover "
                     + ("-" if cov is None else f"{cov * 100:.0f}%"))
        opens = [x for x in r.get("records") or [] if x.get("state") in ("open", "pending")]
        L.append(f"  book records: {len(r.get('records') or [])} ({len(opens)} open/pending)")
        for i in r.get("issues") or []:
            L.append(f"  • {i}")
    if not rows:
        L += ["", "no coin with a problem or a live position"]
    for o in d.get("orphan_orders") or []:
        L.append(f"🟡 orphan reduce-only orders on {o.get('coin')}: {len(o.get('oids') or [])}")
    L += ["", "Nothing was changed."]
    return "\n".join(L)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="reconcile_report")
    ap.add_argument("--net", default="mainnet", choices=("mainnet", "testnet"))
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--telegram", action="store_true")
    args = ap.parse_args(argv)
    app_url, secret = os.getenv("APP_URL", "").rstrip("/"), os.getenv("CRON_SECRET", "")
    if not app_url or not secret:
        print("error: APP_URL and CRON_SECRET are needed", file=sys.stderr)
        return 2
    import requests
    try:
        r = requests.get(app_url + "/api/hl/1d/reconcile", params={"net": args.net, "days": args.days},
                         headers={"x-cron-secret": secret}, timeout=90)
        code, d = r.status_code, (r.json() if r.ok else None)
    except Exception as exc:                             # noqa: BLE001
        print(f"read error: {type(exc).__name__}")
        return 1
    if not isinstance(d, dict):
        print(f"reconcile: HTTP {code}, no data")
        return 1
    text = render(d)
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
    print(f"reconcile: HTTP {code}, {len(d.get('rows') or [])} coins, "
          f"{len(shown_rows(d.get('rows') or []))} shown; telegram: {'sent' if sent else 'NOT sent'}")
    return 0 if sent else 1


if __name__ == "__main__":
    sys.exit(main())
