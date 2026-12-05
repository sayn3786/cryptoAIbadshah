"""
Record icebergs on Hyperliquid for the pre-registered test (iceberg.py has the
rules; iceberg_test.py judges them). Run by .github/workflows/iceberg.yml: a
4-hour session twice a day.

Streams Hyperliquid's public trades + order book (wss://api.hyperliquid.xyz/ws)
for BTC, ETH and SOL, runs the detector for the first 3 hours (the last hour
only settles outcomes), then posts each coin's session summary (events with
their outcome, and the session's baseline) to the app's log
(POST /api/iceberg/log, CRON_SECRET). The public log prints counts only.

    python -m iceberg_record --minutes 240
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from datetime import datetime, timezone

import iceberg

WS = "wss://api.hyperliquid.xyz/ws"
COINS = ("BTC", "ETH", "SOL")


def _levels(side) -> list:
    out = []
    for lv in side or []:
        try:
            out.append((float(lv["px"]), float(lv["sz"])))
        except (KeyError, TypeError, ValueError):
            continue
    return out


def handle(dets, msg: dict) -> None:
    ch, data = msg.get("channel"), msg.get("data")
    if ch == "l2Book" and isinstance(data, dict):
        d = dets.get(data.get("coin"))
        lv = data.get("levels") or [[], []]
        if d is not None and len(lv) == 2:
            d.on_book(int(data.get("time") or time.time() * 1000), _levels(lv[0]), _levels(lv[1]))
    elif ch == "trades" and isinstance(data, list):
        for tr in data:
            d = dets.get(tr.get("coin"))
            if d is None:
                continue
            try:
                d.on_trade(int(tr["time"]), str(tr["side"]), float(tr["px"]), float(tr["sz"]))
            except (KeyError, TypeError, ValueError):
                continue


def record(minutes: float, coins=COINS, *, settle_min: float = 60, log=print) -> dict:
    import websocket
    dets = {c: iceberg.Detector(c) for c in coins}
    start = int(time.time() * 1000)
    end_s = time.time() + minutes * 60
    stop_detect_s = end_s - settle_min * 60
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
            if time.time() >= stop_detect_s:
                for d in dets.values():
                    d.detect = False
            handle(dets, msg)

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
        sessions = [d.summary(start, end) for d in dets.values()]
    log(f"messages {stats['msgs']}; reconnects {stats['reconnects']}; "
        f"events {sum(len(s['events']) for s in sessions)}")                # counts only
    return {"date": datetime.fromtimestamp(start / 1000, tz=timezone.utc).strftime("%Y-%m-%d"),
            "sessions": sessions}


def post(app_url: str, secret: str, payload: dict) -> bool:
    import requests
    r = requests.post(f"{app_url.rstrip('/')}/api/iceberg/log", json=payload,
                      headers={"x-cron-secret": secret}, timeout=60)
    return r.status_code == 200


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="iceberg_record", description=__doc__.split("\n\n")[0])
    ap.add_argument("--minutes", type=float, default=240)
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
