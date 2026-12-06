"""
Record Hyperliquid order flow for the pre-registered test in orderflow.py.
Run by .github/workflows/orderflow.yml: back-to-back sessions of ~5h45m.

Streams Hyperliquid's public order book + trades (wss://api.hyperliquid.xyz/ws)
for the live scalp coins, folds them into one row per coin per minute, then
posts the session (compressed) to the app's log (POST /api/orderflow/log,
CRON_SECRET). The public log prints counts only.

    python -m orderflow_record --minutes 345
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from datetime import datetime, timezone

import iceberg_record as ir
import orderflow as of
import scalp_live

WS = ir.WS
COINS = scalp_live.SYMBOLS


def handle(mins, msg: dict) -> None:
    ch, data = msg.get("channel"), msg.get("data")
    if ch == "l2Book" and isinstance(data, dict):
        m = mins.get(data.get("coin"))
        lv = data.get("levels") or [[], []]
        if m is not None and len(lv) == 2:
            m.on_book(int(data.get("time") or time.time() * 1000), ir._levels(lv[0]), ir._levels(lv[1]))
    elif ch == "trades" and isinstance(data, list):
        for tr in data:
            m = mins.get(tr.get("coin"))
            if m is None:
                continue
            try:
                m.on_trade(int(tr["time"]), str(tr["side"]), float(tr["px"]), float(tr["sz"]))
            except (KeyError, TypeError, ValueError):
                continue


def record(minutes: float, coins=COINS, *, log=print) -> dict:
    import websocket
    mins = {c: of.Minutes(c) for c in coins}
    start = int(time.time() * 1000)
    end_s = time.time() + minutes * 60
    lock = threading.Lock()
    stats = {"msgs": 0, "reconnects": 0}

    def on_open(ws):
        for c in coins:
            ws.send(json.dumps({"method": "subscribe", "subscription": {"type": "l2Book", "coin": c}}))
            ws.send(json.dumps({"method": "subscribe", "subscription": {"type": "trades", "coin": c}}))

    def on_message(ws, raw):
        try:
            msg = json.loads(raw)
        except ValueError:
            return
        with lock:
            stats["msgs"] += 1
            handle(mins, msg)

    while time.time() < end_s:
        ws = websocket.WebSocketApp(WS, on_open=on_open, on_message=on_message)
        th = threading.Thread(target=lambda: ws.run_forever(ping_interval=30, ping_timeout=10), daemon=True)
        th.start()
        while th.is_alive() and time.time() < end_s:
            time.sleep(20)
            try:
                ws.send(json.dumps({"method": "ping"}))
            except Exception:                            # noqa: BLE001 - reconnects below
                pass
        try:
            ws.close()
        except Exception:                                # noqa: BLE001
            pass
        if time.time() < end_s:
            stats["reconnects"] += 1
            time.sleep(3)
    end = int(time.time() * 1000)
    with lock:
        rows = {c: m.finish(end) for c, m in mins.items()}
    log(f"messages {stats['msgs']}; reconnects {stats['reconnects']}; "
        f"coin-minutes {sum(len(r) for r in rows.values())}")                 # counts only
    return {"date": datetime.fromtimestamp(start / 1000, tz=timezone.utc).strftime("%Y-%m-%d"),
            "start": start, "end": end, "data": of.pack(rows)}


def post(app_url: str, secret: str, payload: dict) -> bool:
    import requests
    r = requests.post(f"{app_url.rstrip('/')}/api/orderflow/log", json=payload,
                      headers={"x-cron-secret": secret}, timeout=60)
    return r.status_code == 200


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="orderflow_record", description=__doc__.split("\n\n")[0])
    ap.add_argument("--minutes", type=float, default=345)
    args = ap.parse_args(argv)
    app_url, secret = os.getenv("APP_URL", ""), os.getenv("CRON_SECRET", "")
    if not app_url or not secret:
        print("error: APP_URL and CRON_SECRET are needed", file=sys.stderr)
        return 2
    payload = record(args.minutes)
    try:
        ok = post(app_url, secret, payload)
    except Exception as exc:                             # noqa: BLE001
        print(f"post error: {type(exc).__name__}")
        return 1
    print(f"saved: {'yes' if ok else 'NO'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
