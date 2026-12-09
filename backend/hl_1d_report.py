"""
How is the 1D testnet book doing? A read-only report (Dec 5 2026).

Reads the book from the app (/api/hl/1d, CRON_SECRET, never printed): the
traded-only record (fills only - picks that never filled are not trades),
every closed trade with its P&L and R, what is open now, and the picks that
never filled. Private Telegram only; the public log prints counts.

    python -m hl_1d_report --telegram
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from typing import Dict, List


def fetch(app_url: str, secret: str, net: str = "testnet") -> Dict:
    import requests
    r = requests.get(f"{app_url.rstrip('/')}/api/hl/1d", params={"net": net}, headers={"x-cron-secret": secret},
                     timeout=60)
    r.raise_for_status()
    d = r.json()
    try:                                                  # the account on Hyperliquid now (best effort)
        lv = requests.get(f"{app_url.rstrip('/')}/api/hl/1d/live", params={"net": net, "days": 30},
                          headers={"x-cron-secret": secret}, timeout=60)
        d["live"] = lv.json() if lv.ok else {"error": f"HTTP {lv.status_code}"}
    except Exception as exc:                              # noqa: BLE001
        d["live"] = {"error": type(exc).__name__}
    return d


def _d(ms) -> str:
    return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc).strftime("%m-%d") if ms else "--"


def _pf(rows: List[Dict]) -> str:
    w = sum(float(r["pnl_usd"]) for r in rows if float(r["pnl_usd"]) > 0)
    l = -sum(float(r["pnl_usd"]) for r in rows if float(r["pnl_usd"]) < 0)
    return f"{w / l:.2f}" if l > 0 else ("∞" if w > 0 else "-")


def _tp_note(r: Dict) -> str:
    """How the targets were split, and the last target error Hyperliquid gave (if any)."""
    split = {3: "thirds", 2: "half at TP1", 1: "final target only"}.get(r.get("tp_split"))
    errs = r.get("tp_errors") or []
    out = f" · targets: {split}" if split else ""
    if errs:
        e = errs[-1]
        out += f" · TP error ({e.get('step')}): {e.get('error')}"
    return out


def render_telegram(d: Dict) -> str:
    rows = d.get("trades") or []
    rec, s = d.get("record") or {}, d.get("summary") or {}
    closed = sorted((r for r in rows if r.get("pnl_usd") is not None), key=lambda r: r.get("filled_ms") or 0)
    opened = [r for r in rows if r.get("state") == "open"]
    pending = [r for r in rows if r.get("state") == "pending"]
    unfilled = [r for r in rows if r.get("state") == "cancelled" and not r.get("filled_ms")]
    first = min((r.get("placed_ms") or 0 for r in rows), default=0)
    g, c = d.get("gate") or {}, d.get("config") or {}
    L = [f"📒 1D book ({d.get('network')}) since {_d(first)}: gate {'on' if g.get('ok') else 'OFF: ' + '; '.join(g.get('reasons') or [])}",
         f"Switch: {g.get('mode')} · account {d.get('account') or 'not set'} · trading "
         f"{'OFF (dashboard)' if d.get('paused') else 'ON'}"
         + (f" · new trades blocked: {d['blocked']}" if d.get("blocked") else ""),
         f"Settings: risk ${c.get('risk_usd')} · {c.get('leverage')}x · max exposure ${c.get('max_exposure_usd')}"
         + (f" · daily loss stop ${c['daily_loss_usd']} (lost ${d.get('loss_24h_usd')} in 24h)"
            if c.get("daily_loss_usd") is not None else ""),
         f"Traded record: {rec.get('traded')} filled · {rec.get('closed')} closed · win {rec.get('win_pct')}% · "
         f"P&L ${float(rec.get('pnl_usd') or 0):+,.2f}"
         + (f" · avg {rec['avg_r']:+.2f}R" if rec.get("avg_r") is not None else "")
         + (f" · PF {_pf(closed)}" if closed else ""),
         f"Now: {s.get('open')} open · {s.get('pending')} pending entries · exposure ${s.get('exposure_usd')} · "
         f"{rec.get('not_filled')} picks never filled (not trades)"]
    lv = d.get("live")
    if isinstance(lv, dict):
        if lv.get("configured") is False:
            L.append("Account on Hyperliquid: not set")
        elif lv.get("error"):
            L.append(f"Account on Hyperliquid: could not read ({lv['error']})")
        else:
            b = lv.get("balance") or {}
            if b:
                L.append(f"Account on Hyperliquid: total ${float(b.get('total_usd') or 0):,.2f} · in orders / positions "
                         f"${float(b.get('in_use_usd') or 0):,.2f} · free ${float(b.get('free_usd') or 0):,.2f}"
                         f"{' (unified)' if b.get('unified') else ''} · open P&L "
                         f"${float(lv.get('unrealized_pnl_usd') or 0):+,.2f} · {len(lv.get('positions') or [])} positions")
            else:
                L.append(f"Account on Hyperliquid: value ${float(lv.get('account_value_usd') or 0):,.2f} · withdrawable "
                         f"${float(lv.get('withdrawable_usd') or 0):,.2f} · open P&L "
                         f"${float(lv.get('unrealized_pnl_usd') or 0):+,.2f} · {len(lv.get('positions') or [])} positions"
                         + (f" · spot USDC ${float(lv['spot_usdc']):,.2f}" if lv.get("spot_usdc") is not None else ""))
    fe = lv.get("fees") if isinstance(lv, dict) else None
    if fe and fe.get("fills"):
        m, t = fe["maker"], fe["taker"]
        L.append(f"Fees ({lv.get('closed_days', 30):g} days): ${fe['fees_usd']:.2f} on ${fe['notional_usd']:,.0f} traded "
                 f"({fe['fee_pct']}%) · maker {m['fills']} fills ${m['fees_usd']:.2f} · taker {t['fills']} fills "
                 f"${t['fees_usd']:.2f} · entries crossing the book {fe['opens']['taker']}/{fe['opens']['fills']} · "
                 f"exits at market / stop {fe['closes']['taker']}/{fe['closes']['fills']}")
    if closed:
        wins = [float(r["pnl_usd"]) for r in closed if float(r["pnl_usd"]) > 0]
        loss = [float(r["pnl_usd"]) for r in closed if float(r["pnl_usd"]) <= 0]
        L.append(f"Avg win ${sum(wins) / len(wins):+.2f} · avg loss ${sum(loss) / len(loss):+.2f}" if wins and loss
                 else "")
        L += ["", "Closed trades (fill date · coin · side · P&L · R):"]
        for r in closed[-25:]:
            rm = f"{float(r['r_mult']):+.2f}R" if r.get("r_mult") is not None else "-"
            L.append(f"  {_d(r.get('filled_ms'))} {r.get('coin')} {str(r.get('direction', ''))[:1]} "
                     f"${float(r['pnl_usd']):+.2f} {rm}")
        nonpnl = [r for r in rows if r.get("state") == "closed" and r.get("pnl_usd") is None and r.get("filled_ms")]
        if nonpnl:
            L.append(f"  (+{len(nonpnl)} closed with no matched P&L yet: {', '.join(r['coin'] for r in nonpnl)})")
    if opened:
        L += ["", "Open:"] + [f"  {r.get('coin')} {r.get('direction')} from {_d(r.get('filled_ms'))} · entry "
                              f"{r.get('fill_px') or r.get('entry')} · stop {r.get('sl')} · ${r.get('notional_usd')} "
                              f"notional, risk ${r.get('risk_usd')}" + _tp_note(r) for r in opened]
    if pending:
        L += ["", "Waiting to fill: " + ", ".join(f"{r.get('coin')} {r.get('direction')}" for r in pending)]
    if unfilled:
        L += ["", f"Never filled (last {min(12, len(unfilled))}): "
              + ", ".join(f"{r.get('coin')} {_d(r.get('placed_ms'))}" for r in unfilled[-12:])]
    return "\n".join(x for x in L if x is not None)


def render_check(c: Dict) -> str:
    """The pre-flight (/api/hl/1d/check) for Telegram."""
    mark = {True: "✅", False: "❌", None: "❔"}
    L = [f"🛫 1D {c.get('network')} pre-flight: {'READY ✅' if c.get('ready') else 'NOT READY ❌'} (read-only, nothing sent)"]
    for x in c.get("checks") or []:
        L.append(f"{mark.get(x.get('ok'), '❔')} {x.get('name')}" + (f" - {x['detail']}" if x.get("detail") else ""))
    dr = c.get("dry_run")
    if dr:
        L += ["", "Dry run of today's picks, as if trading were ON:",
              "  picks: " + (", ".join(dr.get("picks") or []) or "none today")]
        if dr.get("test_mode_cap") == 1:
            L.append("  (test mode: only the strongest one is placed)")
        elif dr.get("test_mode_cap") == 0:
            L.append("  test mode: the one test trade is used - nothing new is placed "
                     "(set the switch to 1 to trade every pick)")
        if dr.get("blocked"):
            L.append(f"  new trades blocked: {dr['blocked']}")
        for w in dr.get("would_place") or []:
            L.append(f"  WOULD PLACE {w['coin']} {w['direction']}: limit {w['entry']} · stop {w['sl']} · "
                     f"${w['notional_usd']:,.2f} at {w['leverage']}x = ${w['margin_usd']:,.2f} margin · "
                     f"${w['risk_usd']} at the stop")
        if not dr.get("would_place"):
            L.append("  would place nothing")
        for sym, why in (dr.get("skipped") or {}).items():
            L.append(f"  skip {sym}: {why}")
        for e in dr.get("errors") or []:
            L.append(f"  ⚠ {e.get('coin', '')} {e.get('step', '')}: {e.get('error', '')}")
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="hl_1d_report", description=__doc__.split("\n\n")[0])
    ap.add_argument("--telegram", action="store_true")
    ap.add_argument("--net", default="testnet", choices=("testnet", "mainnet"))
    ap.add_argument("--check", action="store_true", help="the read-only pre-flight instead of the record")
    args = ap.parse_args(argv)
    app_url, secret = os.getenv("APP_URL", ""), os.getenv("CRON_SECRET", "")
    if not app_url or not secret:
        print("error: APP_URL and CRON_SECRET are needed", file=sys.stderr)
        return 2
    try:
        if args.check:
            import requests
            r = requests.get(f"{app_url.rstrip('/')}/api/hl/1d/check", params={"net": args.net},
                             headers={"x-cron-secret": secret}, timeout=120)
            r.raise_for_status()
            d = r.json()
        else:
            d = fetch(app_url, secret, args.net)
    except Exception as exc:                             # noqa: BLE001
        print(f"error reading the 1D book: {type(exc).__name__}", file=sys.stderr)
        return 2
    text = render_check(d) if args.check else render_telegram(d)
    if args.telegram:
        import entry_exit_compare as ee
        import weekly_report
        try:
            sent = ee.send_parts(ee.split_message(text), weekly_report.send_private)
        except Exception as exc:                         # noqa: BLE001
            sent = False          # never print it: the URL carries the bot token
            print(f"telegram error: {type(exc).__name__}")
        print(f"rows: {len(d.get('trades') or [])}; telegram: {'sent' if sent else 'NOT sent'}")
        return 0 if sent else 1
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
