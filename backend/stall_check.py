"""
Has the 4H channel stopped recording? A read-only check (written Dec 27 2026:
the weekly report showed v53_4h_avg with exactly the same 297 decided trades
two weeks running).

Reads the newest rows of /api/signals/history (CRON_SECRET auth, archived
included):
  * across ALL strategy versions: the newest rows' versions and timeframes,
    so a rename of the 4H version would show
  * for the 4H version (default v53_4h_avg): the newest signal time, rows
    generated in the last 1 / 3 / 7 / 14 days, and their statuses
Nothing is changed. The answer goes to the private Telegram only; the log
shows HTTP codes and counts.

    APP_URL=... CRON_SECRET=... python -m stall_check --telegram
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from typing import Dict, List, Optional, Sequence

DAY_MS = 86_400_000


def _ms(v) -> Optional[int]:
    if v is None:
        return None
    try:
        return int(datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp() * 1000)
    except ValueError:
        return None


def _t(r: Dict) -> Optional[int]:
    return _ms(r.get("generated_at")) or _ms(r.get("created_at")) or _ms(r.get("candle_close_time"))


def fetch(app_url: str, secret: str, *, version: Optional[str], pages: int,
          session=None) -> tuple:
    import requests
    s = session or requests.Session()
    out, code = [], None
    for i in range(pages):
        params = [("include_archived", "1"), ("limit", "100"), ("offset", str(i * 100))]
        if version:
            params.append(("strategy_version", version))
        r = s.get(f"{app_url}/api/signals/history", params=params,
                  headers={"x-cron-secret": secret}, timeout=60)
        code = r.status_code
        if not r.ok:
            break
        items = (r.json() or {}).get("items") or []
        out += items
        if len(items) < 100:
            break
    return out, code


def summarize(all_rows: Sequence[Dict], v_rows: Sequence[Dict], now_ms: int) -> Dict:
    newest = sorted(all_rows, key=lambda r: _t(r) or 0, reverse=True)
    recent_all = [r for r in all_rows if (_t(r) or 0) >= now_ms - 7 * DAY_MS]
    ts = [t for t in (_t(r) for r in v_rows) if t]
    last = max(ts) if ts else None
    win = {d: [r for r in v_rows if (_t(r) or 0) >= now_ms - d * DAY_MS] for d in (1, 3, 7, 14)}
    return {
        "all_n": len(all_rows),
        "newest_any": [(str(r.get("strategy_version")), str(r.get("strategy_name")),
                        str(r.get("timeframe")), _t(r)) for r in newest[:5]],
        "versions_7d": Counter(f"{r.get('strategy_version')} · {r.get('timeframe')}"
                               for r in recent_all).most_common(8),
        "v_n": len(v_rows), "v_last": last,
        "v_idle_days": round((now_ms - last) / DAY_MS, 1) if last else None,
        "v_windows": {d: len(rs) for d, rs in win.items()},
        "v_status_14d": Counter(str(r.get("status")) for r in win[14]).most_common(),
    }


def _iso(ms: Optional[int]) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if ms else "—"


def render_telegram(s: Dict, version: str) -> str:
    stalled = s["v_idle_days"] is None or s["v_idle_days"] >= 2
    lines = ["🔎 Is the 4H channel still recording? (read-only)", "",
             (f"🔴 {version}: no new signal for {s['v_idle_days']} days" if s["v_idle_days"] is not None
              else f"🔴 {version}: no rows found") if stalled
             else f"✅ {version}: recording (newest {s['v_idle_days']} days ago)",
             f"newest {version} signal: {_iso(s['v_last'])} · rows read {s['v_n']}",
             "generated in the last 1 / 3 / 7 / 14 days: " +
             " / ".join(str(s["v_windows"][d]) for d in (1, 3, 7, 14)),
             "statuses (last 14 days): " + (", ".join(f"{k} {n}" for k, n in s["v_status_14d"]) or "none"),
             "", "All versions - last 7 days (version · timeframe):"]
    lines += [f"  {k}: {n}" for k, n in s["versions_7d"]] or ["  none"]
    lines.append("Newest rows of any version:")
    lines += [f"  {_iso(t)} · {v} · {n} · {tf}" for v, n, tf, t in s["newest_any"]] or ["  none"]
    lines += ["", "Nothing was changed."]
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="stall_check", description=__doc__.split("\n\n")[0])
    ap.add_argument("--version", default="v53_4h_avg")
    ap.add_argument("--telegram", action="store_true")
    args = ap.parse_args(argv)
    app_url, secret = os.getenv("APP_URL", "").rstrip("/"), os.getenv("CRON_SECRET", "")
    if not app_url or not secret:
        print("error: APP_URL and CRON_SECRET are needed", file=sys.stderr)
        return 2
    try:
        all_rows, c1 = fetch(app_url, secret, version=None, pages=3)
        v_rows, c2 = fetch(app_url, secret, version=args.version, pages=5)
    except Exception as exc:                             # noqa: BLE001
        print(f"error: history read failed ({type(exc).__name__})", file=sys.stderr)
        return 1
    s = summarize(all_rows, v_rows, int(time.time() * 1000))
    text = render_telegram(s, args.version)
    if args.telegram:
        # Public repo, public Actions log: the answer goes to the private chat only.
        import weekly_report
        try:
            sent = bool(weekly_report.send_private(text))
        except Exception as exc:                         # noqa: BLE001
            sent = False          # never print it: the URL carries the bot token
            print(f"telegram error: {type(exc).__name__}")
        print(f"history HTTP {c1}/{c2}; rows {len(all_rows)}/{len(v_rows)}; "
              f"telegram: {'sent' if sent else 'NOT sent'}")
        return 0 if sent else 1
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
