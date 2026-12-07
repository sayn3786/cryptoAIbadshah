"""
Which top-market-cap coins trade on Hyperliquid but are not in our scan list?
A read-only check (Dec 7 2026). Public market data only: CoinGecko's top coins
by market cap (stablecoins and wrapped / staked copies left out) vs
Hyperliquid's perp list (with its 24h volume and open interest) vs
app.SCAN_SYMBOLS. Private Telegram; the public log prints counts only.

    python -m hl_universe_check --telegram --top 30
"""
from __future__ import annotations

import sys
from typing import Dict, List

SKIP_WORDS = ("wrapped", "staked", "bridged", "liquid staking", "restaked", "tether gold")
STABLE = {"USDT", "USDC", "USDE", "DAI", "USDS", "FDUSD", "PYUSD", "USD1", "TUSD", "USDD", "BUIDL", "USDTB",
          "USDF", "RLUSD", "USD0", "SUSDS", "SUSDE", "BSC-USD", "USDX", "GHO", "FRAX", "USDG", "USYC"}


def top_coins(n: int) -> List[Dict]:
    import requests
    r = requests.get("https://api.coingecko.com/api/v3/coins/markets",
                     params={"vs_currency": "usd", "order": "market_cap_desc", "per_page": 100, "page": 1},
                     timeout=30)
    r.raise_for_status()
    out = []
    for c in r.json():
        sym, name = str(c.get("symbol") or "").upper(), str(c.get("name") or "").lower()
        if sym in STABLE or any(w in name for w in SKIP_WORDS) or "usd" in name:
            continue
        out.append({"symbol": sym, "name": c.get("name"), "rank": c.get("market_cap_rank"),
                    "mcap": c.get("market_cap") or 0})
        if len(out) >= n:
            break
    return out


def hl_perps() -> Dict[str, Dict]:
    import requests
    r = requests.post("https://api.hyperliquid.xyz/info", json={"type": "metaAndAssetCtxs"}, timeout=30)
    r.raise_for_status()
    meta, ctxs = r.json()
    out = {}
    for a, cx in zip(meta.get("universe") or [], ctxs or []):
        if a.get("isDelisted"):
            continue
        name = str(a.get("name") or "")
        base = name[1:] if name.startswith("k") and name[1:].isupper() else name
        px = float(cx.get("markPx") or 0)
        out[base.upper()] = {"hl": name, "vol_usd": float(cx.get("dayNtlVlm") or 0),
                             "oi_usd": float(cx.get("openInterest") or 0) * px, "max_lev": a.get("maxLeverage")}
    return out


def compare(top: List[Dict], hl: Dict[str, Dict], ours) -> Dict:
    ours = {s.upper() for s in ours}
    missing = [dict(c, **hl[c["symbol"]]) for c in top if c["symbol"] in hl and c["symbol"] not in ours]
    not_hl = [c for c in top if c["symbol"] not in hl]
    ours_not_hl = sorted(s for s in ours if s not in hl)
    return {"missing": missing, "top_not_on_hl": not_hl, "ours_not_on_hl": ours_not_hl,
            "have": [c["symbol"] for c in top if c["symbol"] in ours]}


def _m(v: float) -> str:
    return f"${v / 1e9:.1f}B" if v >= 1e9 else f"${v / 1e6:.0f}M"


def render(res: Dict, n: int) -> str:
    L = [f"🪙 Top {n} coins (market cap, no stablecoins / wrapped) vs Hyperliquid vs our scan list"]
    L.append(f"Already in our list: {len(res['have'])} · " + ", ".join(res["have"]))
    L += ["", f"On Hyperliquid but NOT in our list ({len(res['missing'])}):"]
    for c in res["missing"]:
        L.append(f"  #{c['rank']} {c['symbol']} ({c['name']}) · mcap {_m(c['mcap'])} · HL 24h volume {_m(c['vol_usd'])} "
                 f"· OI {_m(c['oi_usd'])} · max {c['max_lev']}x")
    if res["top_not_on_hl"]:
        L += ["", "Top coins NOT on Hyperliquid: " + ", ".join(f"{c['symbol']} (#{c['rank']})" for c in res["top_not_on_hl"])]
    if res["ours_not_on_hl"]:
        L += ["", "In our list but NOT on Hyperliquid (picks skipped there): " + ", ".join(res["ours_not_on_hl"])]
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="hl_universe_check")
    ap.add_argument("--top", type=int, default=30)
    ap.add_argument("--telegram", action="store_true")
    ap.add_argument("--candles", default="", help="comma list: print each symbol's 1D / 1H candle counts")
    args = ap.parse_args(argv)
    import app as appmod
    if args.candles:
        for sym in [s.strip().upper() for s in args.candles.split(",") if s.strip()]:
            for tf in ("1D", "1H"):
                try:
                    c, why = appmod._fetch_alert_candles(sym, tf, limit=300)
                    print(f"{sym} {tf}: {len(c)} closed candles{'' if not why else ' - ' + why}")
                except Exception as exc:                 # noqa: BLE001
                    print(f"{sym} {tf}: error {type(exc).__name__}")
        return 0
    res = compare(top_coins(args.top), hl_perps(), appmod.SCAN_SYMBOLS)
    text = render(res, args.top)
    if args.telegram:
        import entry_exit_compare as ee
        import weekly_report
        try:
            sent = ee.send_parts(ee.split_message(text), weekly_report.send_private)
        except Exception as exc:                         # noqa: BLE001
            sent = False
            print(f"telegram error: {type(exc).__name__}")
        print(f"missing: {len(res['missing'])}; telegram: {'sent' if sent else 'NOT sent'}")
        return 0 if sent else 1
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
