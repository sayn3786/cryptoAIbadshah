"""
Why are only ~48% of the forward log's liquidation reads real? A read-only
diagnostic (Nov 30 2026), before the Jan 5 flow test needs them.

Liquidations come from Binance (geo-blocked from the US servers, always
fails) then OKX's public feed (binance.BinanceClient.get_liquidations); when
both give nothing the analysis falls back to mock data, which flowlog stores
as None. This reports, per scan coin:
  * from the flowlog: how many logged days had a REAL liquidation read
  * OKX now: does the coin have an OKX USDT swap at all (no swap = no data,
    expected), and does the liquidation endpoint answer when called one at a
    time and when called all at once (a burst, like the daily close)
Private Telegram only; the public log prints counts.

    python -m liq_feed_check --telegram
"""
from __future__ import annotations

import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List

OKX = "https://www.okx.com"


def _get(path: str, params: Dict) -> tuple:
    import requests
    try:
        r = requests.get(f"{OKX}{path}", params=params, timeout=12)
        try:
            body = r.json()
        except ValueError:
            body = None
        code = (body or {}).get("code") if isinstance(body, dict) else None
        return r.status_code, code, body
    except Exception as exc:                             # noqa: BLE001
        return None, type(exc).__name__, None


def okx_swaps() -> set:
    st, code, body = _get("/api/v5/public/instruments", {"instType": "SWAP"})
    return {r["instId"] for r in (body or {}).get("data") or [] if isinstance(r, dict) and r.get("instId")}


def probe(base: str) -> Dict:
    st, code, body = _get("/api/v5/public/liquidation-orders",
                          {"instType": "SWAP", "uly": f"{base}-USDT", "state": "filled", "limit": 100})
    ok = st == 200 and str(code) == "0" and isinstance((body or {}).get("data"), list)
    return {"http": st, "code": code, "ok": ok,
            "msg": (str((body or {}).get("msg"))[:60] if isinstance(body, dict) and not ok else None)}


def flowlog_real(days: List[Dict]) -> Dict[str, Dict]:
    out: Dict[str, Dict] = {}
    for d in days:
        for sym, s in (d.get("coins") or {}).items():
            o = out.setdefault(sym, {"days": 0, "real": 0, "sources": {}})
            o["days"] += 1
            if s.get("liq_longs_usd") is not None:
                o["real"] += 1
            src = (s.get("sources") or {}).get("liq")
            o["sources"][src] = o["sources"].get(src, 0) + 1
    return out


def run(days: List[Dict], coins: List[str]) -> Dict:
    swaps = okx_swaps()
    fl = flowlog_real(days)
    one = {}
    for c in coins:
        one[c] = probe(c)
        time.sleep(0.25)
    with ThreadPoolExecutor(max_workers=20) as ex:                 # the daily-close burst
        burst = dict(zip(coins, ex.map(probe, coins)))
    rows = {}
    for c in coins:
        rows[c] = {"swap": f"{c}-USDT-SWAP" in swaps, "one": one[c], "burst": burst[c], "log": fl.get(c)}
    return {"rows": rows, "swaps_listed": len(swaps), "days": len(days)}


def render_telegram(res: Dict) -> str:
    rows = res["rows"]
    no_swap = sorted(c for c, r in rows.items() if not r["swap"])
    swap = [c for c in rows if rows[c]["swap"]]
    one_fail = sorted(c for c in swap if not rows[c]["one"]["ok"])
    burst_fail = sorted(c for c in swap if not rows[c]["burst"]["ok"])
    L = ["🔧 Liquidation feed check (why ~48% real?)", f"{res['days']} logged days · {len(rows)} coins · "
         f"OKX lists {res['swaps_listed']} USDT swaps", ""]
    L.append(f"• No OKX USDT swap (no liquidation data anywhere we read - expected): {len(no_swap)}")
    if no_swap:
        L.append("   " + ", ".join(no_swap))
    L.append(f"• Have a swap but the endpoint FAILED one at a time: {len(one_fail)}")
    for c in one_fail:
        r = rows[c]["one"]
        L.append(f"   {c}: http {r['http']} code {r['code']} {r['msg'] or ''}")
    L.append(f"• Have a swap but FAILED in a burst of all coins at once (the daily close): {len(burst_fail)}")
    for c in burst_fail[:15]:
        r = rows[c]["burst"]
        L.append(f"   {c}: http {r['http']} code {r['code']} {r['msg'] or ''}")
    L += ["", "Logged real share per coin (real days / logged days):"]
    parts = []
    for c in sorted(rows):
        lg = rows[c]["log"]
        if lg:
            parts.append(f"{c} {lg['real']}/{lg['days']}{'' if rows[c]['swap'] else '*'}")
    L.append("   " + " · ".join(parts))
    L.append("   * = no OKX swap")
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="liq_feed_check", description=__doc__.split("\n\n")[0])
    ap.add_argument("--telegram", action="store_true")
    args = ap.parse_args(argv)
    app_url, secret = os.getenv("APP_URL", ""), os.getenv("CRON_SECRET", "")
    if not app_url or not secret:
        print("error: APP_URL and CRON_SECRET are needed", file=sys.stderr)
        return 2
    import flow_forward_test as ff
    try:
        days = ff.fetch_flowlog(app_url, secret)
    except Exception as exc:                             # noqa: BLE001
        print(f"error reading flowlog: {type(exc).__name__}", file=sys.stderr)
        return 2
    import app as appmod
    coins = [s for s in appmod.SCAN_SYMBOLS]
    res = run(days, coins)
    text = render_telegram(res)
    if args.telegram:
        import entry_exit_compare as ee
        import weekly_report
        try:
            sent = ee.send_parts(ee.split_message(text), weekly_report.send_private)
        except Exception as exc:                         # noqa: BLE001
            sent = False          # never print it: the URL carries the bot token
            print(f"telegram error: {type(exc).__name__}")
        nos = sum(1 for r in res["rows"].values() if not r["swap"])
        bf = sum(1 for r in res["rows"].values() if r["swap"] and not r["burst"]["ok"])
        print(f"coins: {len(res['rows'])}; no swap: {nos}; burst failures: {bf}; telegram: {'sent' if sent else 'NOT sent'}")
        return 0 if sent else 1
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
