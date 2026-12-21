"""
Does any real money follow the 4H channel's picks right now? A read-only check
(written Dec 20 2026 after picks_4h_vs_random found no direction skill).

From the code, the 4H picks can reach an exchange ONLY through Hyperliquid
auto-execute (hl_autoexec), which places orders only when ALL of:
  * HL_AUTO_EXECUTE is on (its own switch, default off),
  * the arm gate is on (LIVE_TRADING_ENABLED on, kill switch off, account +
    agent key present),
  * and, if the deployment's HYPERLIQUID_ENV is mainnet, HL_ALLOW_MAINNET.
It takes Confirmed-tier picks (strength >= HL_AUTO_MIN_STRENGTH, default 69)
from the latest slot. The paper account is a simulation over closed signals
(no orders); the 1D books and the 15m scalp book trade their own signals.

This reads the deployment's switch states from two admin read-only endpoints
(/api/hl/auto-status, /api/hl/arm-status, CRON_SECRET auth). Neither places,
cancels or changes anything. The answer goes to the private Telegram only;
the log shows HTTP codes.

    APP_URL=... CRON_SECRET=... python -m exposure_4h_check --telegram
"""
from __future__ import annotations

import argparse
import os
import sys
from typing import Dict, Optional, Tuple


def _get(s, url: str, secret: str) -> Tuple[int, Optional[Dict]]:
    try:
        r = s.get(url, headers={"x-cron-secret": secret}, timeout=30)
    except Exception:                                    # noqa: BLE001
        return 0, None
    try:
        return r.status_code, (r.json() if r.ok else None)
    except ValueError:
        return r.status_code, None


def assess(auto: Optional[Dict], arm: Optional[Dict]) -> Dict:
    """-> {"state": "LIVE_MAINNET"|"LIVE_TESTNET"|"OFF"|"UNKNOWN", ...}"""
    if auto is None or arm is None:
        return {"state": "UNKNOWN"}
    env = str(arm.get("env") or "").lower() or "unknown"
    ready = bool(auto.get("ready"))
    if not ready:
        state = "OFF"
    elif env == "mainnet":
        # hl_exchange.open_position still refuses mainnet without HL_ALLOW_MAINNET,
        # which neither endpoint reports - so this is "can reach mainnet".
        state = "LIVE_MAINNET"
    else:
        state = "LIVE_TESTNET"
    return {"state": state, "env": env, "ready": ready,
            "armed": bool(auto.get("armed")), "auto_enabled": bool(auto.get("auto_enabled")),
            "min_strength": auto.get("min_strength"),
            "reasons": list(auto.get("reasons") or []),
            "notional": arm.get("notional_usd"), "leverage": arm.get("leverage"),
            "pending": len(auto.get("confirmed_pending") or [])
            if isinstance(auto.get("confirmed_pending"), list) else None}


HEAD = {
    "OFF": "✅ No: 4H auto-execute is OFF - no orders follow the 4H picks.",
    "LIVE_TESTNET": "🟡 Yes, on TESTNET only (play money): 4H auto-execute is on.",
    "LIVE_MAINNET": "🔴 Possibly REAL money: 4H auto-execute is on and the deployment is mainnet "
                    "(orders still need HL_ALLOW_MAINNET).",
    "UNKNOWN": "❔ Could not read the switch states.",
}


def render_telegram(a: Dict, codes: Tuple[int, int]) -> str:
    lines = ["💰 4H channel money exposure (read-only check)", "", HEAD[a["state"]]]
    if a["state"] == "UNKNOWN":
        lines.append(f"auto-status HTTP {codes[0]} · arm-status HTTP {codes[1]}")
    else:
        lines += [f"network (HYPERLIQUID_ENV): {a['env']}",
                  f"HL_AUTO_EXECUTE: {'on' if a['auto_enabled'] else 'off'} · armed: "
                  f"{'yes' if a['armed'] else 'no'} · ready: {'yes' if a['ready'] else 'no'}",
                  f"scope: Confirmed tier, strength >= {a['min_strength']} · "
                  f"${a['notional']} notional · {a['leverage']}x"]
        if a["pending"] is not None:
            lines.append(f"Confirmed picks in the latest slot: {a['pending']}")
        if a["reasons"]:
            lines.append("not running because: " + "; ".join(a["reasons"]))
    lines += ["", "From the code: the paper account is a simulation (no orders); the 1D books "
                  "and the 15m scalp book trade their own signals, not the 4H picks.",
              "Nothing was changed."]
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="exposure_4h_check", description=__doc__.split("\n\n")[0])
    ap.add_argument("--telegram", action="store_true")
    args = ap.parse_args(argv)
    app_url, secret = os.getenv("APP_URL", "").rstrip("/"), os.getenv("CRON_SECRET", "")
    if not app_url or not secret:
        print("error: APP_URL and CRON_SECRET are needed", file=sys.stderr)
        return 2
    import requests
    s = requests.Session()
    c1, auto = _get(s, f"{app_url}/api/hl/auto-status", secret)
    c2, arm = _get(s, f"{app_url}/api/hl/arm-status", secret)
    text = render_telegram(assess(auto, arm), (c1, c2))
    if args.telegram:
        # Public repo, public Actions log: the answer goes to the private chat only.
        import weekly_report
        try:
            sent = bool(weekly_report.send_private(text))
        except Exception as exc:                         # noqa: BLE001
            sent = False          # never print it: the URL carries the bot token
            print(f"telegram error: {type(exc).__name__}")
        print(f"auto-status HTTP {c1}; arm-status HTTP {c2}; telegram: {'sent' if sent else 'NOT sent'}")
        return 0 if sent else 1
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
