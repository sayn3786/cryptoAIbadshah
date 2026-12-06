"""
Snapshot BTC / ETH GEX (gex.py) from Deribit and save it in the app: the
latest for the dashboard card, plus a daily log for the pre-registered tests
(gex_test). Run by .github/workflows/gex.yml every 4 hours. The public log
prints counts only.

    python -m gex_record
"""
from __future__ import annotations

import os
import sys

import gex


def main(argv=None) -> int:
    app_url, secret = os.getenv("APP_URL", ""), os.getenv("CRON_SECRET", "")
    if not app_url or not secret:
        print("error: APP_URL and CRON_SECRET are needed", file=sys.stderr)
        return 2
    snap = gex.snapshot()
    ok_coins = [c for c, v in snap.items() if v.get("ok")]
    import requests
    try:
        r = requests.post(f"{app_url.rstrip('/')}/api/gex/log", json={"snapshot": snap},
                          headers={"x-cron-secret": secret}, timeout=60)
        saved = r.status_code == 200
    except Exception as exc:                             # noqa: BLE001
        print(f"post error: {type(exc).__name__}")
        return 1
    print(f"coins ok: {len(ok_coins)} of {len(snap)}; saved: {'yes' if saved else 'NO'}")   # counts only
    return 0 if saved and ok_coins else 1


if __name__ == "__main__":
    sys.exit(main())
