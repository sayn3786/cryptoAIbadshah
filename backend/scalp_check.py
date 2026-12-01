"""
Why has the 15m scalp not traded? A read-only diagnostic (Dec 1 2026).

Reads the scalp book's own record (/api/hl/scalp, CRON_SECRET): its 14-day
history (placed / filled / cancelled / closed per day), what is open, and the
last ~12 hours of runs - per run the setups found, why they were rejected
(outside the session, the lean filter), which coins were skipped as
untradeable, and what the Hyperliquid book did with the rest (its reason /
notes / errors). Tallied so the blocking step stands out. Private Telegram
only; the public log prints counts.

    python -m scalp_check --telegram
"""
from __future__ import annotations

import os
import re
import sys
from collections import Counter
from typing import Dict


def fetch(app_url: str, secret: str) -> Dict:
    import requests
    r = requests.get(f"{app_url.rstrip('/')}/api/hl/scalp", headers={"x-cron-secret": secret}, timeout=60)
    r.raise_for_status()
    return r.json()


def _norm(text: str) -> str:
    """A reason with its numbers and coin names folded, so runs tally."""
    t = re.sub(r"[-+]?\d[\d,.]*", "#", str(text))
    return t[:110]


def analyse(d: Dict) -> Dict:
    runs = d.get("runs") or []
    found = sum(len(r.get("setups") or []) for r in runs)
    rejected, skipped, hl_reason, notes, results = Counter(), Counter(), Counter(), Counter(), Counter()
    for r in runs:
        for x in r.get("rejected") or []:
            rejected[_norm(x)] += 1
        for sym, why in (r.get("skipped") or {}).items():
            skipped[f"{sym}: {_norm(why)}"] += 1
        if r.get("reason"):
            hl_reason[_norm(r["reason"])] += 1
        for n in r.get("notes") or []:
            notes[_norm(n)] += 1
        for x in r.get("results") or []:
            if isinstance(x, dict):
                results[_norm(f"{x.get('ok')} {x.get('reason') or x.get('state') or ''}")] += 1
            else:
                results[_norm(x)] += 1
        if r.get("error"):
            hl_reason["ERROR " + _norm(r["error"])] += 1
    hist = d.get("history") or []
    by_day = Counter()
    for h in hist:
        by_day[str(h.get("setup_close_time") or h.get("placed_at") or "")[:10]] += 1
    return {"runs": len(runs), "first": (runs[0].get("at") if runs else None), "last": (runs[-1].get("at") if runs else None),
            "found": found, "rejected": rejected.most_common(8), "skipped": skipped.most_common(10),
            "hl_reason": hl_reason.most_common(8), "notes": notes.most_common(8), "results": results.most_common(8),
            "summary_14d": d.get("summary_14d") or {}, "by_day": sorted(by_day.items()),
            "open": len(d.get("open") or {}), "mode": d.get("mode"), "auto": d.get("auto_execute"),
            "max_open": d.get("max_open"), "enabled": d.get("enabled")}


def render_telegram(a: Dict) -> str:
    s = a["summary_14d"]
    L = ["🩺 Why no 15m scalp trades? (read-only check)",
         f"14 days: placed {s.get('placed')} · filled {s.get('filled')} · cancelled {s.get('cancelled')} · "
         f"closed {s.get('closed')} · open {s.get('open')} · P&L ${s.get('pnl_usd')}",
         "by day (placed): " + (" · ".join(f"{d[5:]} {n}" for d, n in a["by_day"]) or "none"),
         f"open now: {a['open']} · enabled {a['enabled']} · auto {a['auto']} · mode {a['mode']} · max open {a['max_open']}",
         "", f"Last {a['runs']} runs ({a['first']} → {a['last']}): {a['found']} setups found"]
    for title, key in (("rejected (before the book)", "rejected"), ("coins skipped as untradeable", "skipped"),
                       ("book reason", "hl_reason"), ("book notes", "notes"), ("book results", "results")):
        if a[key]:
            L.append(f"• {title}:")
            L += [f"   {n}× {k}" for k, n in a[key]]
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="scalp_check", description=__doc__.split("\n\n")[0])
    ap.add_argument("--telegram", action="store_true")
    args = ap.parse_args(argv)
    app_url, secret = os.getenv("APP_URL", ""), os.getenv("CRON_SECRET", "")
    if not app_url or not secret:
        print("error: APP_URL and CRON_SECRET are needed", file=sys.stderr)
        return 2
    try:
        d = fetch(app_url, secret)
    except Exception as exc:                             # noqa: BLE001
        print(f"error reading the scalp book: {type(exc).__name__}", file=sys.stderr)
        return 2
    a = analyse(d)
    text = render_telegram(a)
    if args.telegram:
        import entry_exit_compare as ee
        import weekly_report
        try:
            sent = ee.send_parts(ee.split_message(text), weekly_report.send_private)
        except Exception as exc:                         # noqa: BLE001
            sent = False          # never print it: the URL carries the bot token
            print(f"telegram error: {type(exc).__name__}")
        print(f"runs read: {a['runs']}; telegram: {'sent' if sent else 'NOT sent'}")
        return 0 if sent else 1
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
