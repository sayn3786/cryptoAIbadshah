"""
Market regime — what kind of crypto market are we in?

- BTC dominance (CoinGecko /global): rising dominance = BTC-led market where
  alt longs fight the tide; falling = rotation into alts.
- Stablecoin liquidity (USDT market-cap 30d change via CoinGecko market_chart):
  growing supply = dry powder entering crypto (structural bid); shrinking =
  liquidity leaving.
- Alt-vs-BTC rotation: median 7d return of the alt basket minus BTC's 7d
  return, computed from klines the app already fetches.

Output feeds a regime badge on the dashboard and a per-token tilt in
Signal Confluence (alt signals damped in BTC-led regimes, boosted in
altseason).
"""
import json
import os
import time
from datetime import datetime, timezone
import requests
from typing import Optional, Dict, List

TIMEOUT = 8
_cache: Dict[str, tuple] = {}
_TTL      = 1800   # 30 min
_FAIL_TTL = 300

_s = requests.Session()
_s.headers.update({"User-Agent": "CryptoBadshah/2.0", "Accept": "application/json"})


def _cg_global() -> Optional[Dict]:
    try:
        r = _s.get("https://api.coingecko.com/api/v3/global", timeout=TIMEOUT)
        r.raise_for_status()
        return (r.json() or {}).get("data") or None
    except Exception:
        return None


def _usdt_mcap_30d() -> Optional[float]:
    """USDT market-cap % change over ~30d — proxy for crypto liquidity flow."""
    try:
        # days=365 → auto-daily granularity (interval param is Enterprise-only
        # on CoinGecko's free tier and errors the request)
        r = _s.get("https://api.coingecko.com/api/v3/coins/tether/market_chart",
                   params={"vs_currency": "usd", "days": 365},
                   timeout=TIMEOUT)
        r.raise_for_status()
        caps = ((r.json() or {}).get("market_caps") or [])[-31:]
        if len(caps) < 2 or not caps[0][1]:
            return None
        return (caps[-1][1] / caps[0][1] - 1) * 100
    except Exception:
        return None


def _alt_spread_7d() -> Optional[float]:
    """Median 7d return of a major-alt basket minus BTC's 7d return (pp)."""
    try:
        r = _s.get("https://api.coingecko.com/api/v3/coins/markets",
                   params={"vs_currency": "usd",
                           "ids": "bitcoin,ethereum,solana,ripple,cardano,"
                                  "avalanche-2,chainlink,tron,stellar,sui",
                           "price_change_percentage": "7d"},
                   timeout=TIMEOUT)
        r.raise_for_status()
        rows = r.json() or []
        btc, alts = None, []
        for row in rows:
            chg = row.get("price_change_percentage_7d_in_currency")
            if chg is None:
                continue
            if row.get("id") == "bitcoin":
                btc = chg
            else:
                alts.append(chg)
        if btc is None or not alts:
            return None
        alts.sort()
        median = alts[len(alts) // 2] if len(alts) % 2 else \
                 (alts[len(alts) // 2 - 1] + alts[len(alts) // 2]) / 2
        return median - btc
    except Exception:
        return None


def _oi_split() -> Optional[Dict]:
    """
    BTC vs ALT open-interest split — one OKX call covers every USDT perp.
    The rotation heuristic: when total ALT OI exceeds BTC OI, speculative
    leverage has crowded into alts (historically the time to exit/trim alt
    positions); when ALT OI is well below BTC OI, alts have room to run.
    """
    try:
        r = _s.get("https://www.okx.com/api/v5/public/open-interest",
                   params={"instType": "SWAP"}, timeout=TIMEOUT)
        r.raise_for_status()
        rows = (r.json() or {}).get("data") or []
        btc = eth = alt = 0.0
        for row in rows:
            inst = row.get("instId", "")
            if "-USDT-SWAP" not in inst and "-USD-SWAP" not in inst:
                continue
            try:
                usd = float(row.get("oiUsd") or 0)
            except (TypeError, ValueError):
                continue
            if usd <= 0:
                continue
            if inst.startswith("BTC-"):
                btc += usd
            elif inst.startswith("ETH-"):
                eth += usd
            else:
                alt += usd
        if btc <= 0:
            return None
        ratio = alt / btc
        if ratio >= 1.0:
            zone, tilt = "alt-froth", -6
            note = (f"ALT OI ({alt/1e9:.1f}B) exceeds BTC OI ({btc/1e9:.1f}B) — leverage "
                    f"crowded into alts; historically the exit/trim window for alt positions")
        elif ratio >= 0.85:
            zone, tilt = "heating", -3
            note = (f"ALT OI at {ratio:.0%} of BTC OI — alt leverage heating up, "
                    f"late innings of the rotation")
        elif ratio <= 0.60:
            zone, tilt = "room-to-run", 4
            note = (f"ALT OI only {ratio:.0%} of BTC OI — leverage still concentrated "
                    f"in BTC; room for alts to run")
        else:
            zone, tilt = "balanced", 0
            note = f"ALT OI at {ratio:.0%} of BTC OI — no extreme either way"
        return {
            "btc_oi_b":      round(btc / 1e9, 2),
            "eth_oi_b":      round(eth / 1e9, 2),
            "alt_oi_b":      round(alt / 1e9, 2),
            "alt_btc_ratio": round(ratio, 2),
            "zone":          zone,
            "oi_tilt_pts":   tilt,
            "note":          note,
        }
    except Exception:
        return None


def _build(btc_d, usdt_d, total_mcap, mcap_chg_24h, stable_30d, alt_spread_7d, oi,
           stable_note: str = "Stablecoin supply") -> Dict:
    """Labels, tilts and summary from the raw readings - the same thresholds
    for the live (30-min) and the daily-close (anchored) regime."""
    spread = alt_spread_7d if alt_spread_7d is not None else 0.0
    if spread >= 3:
        regime, regime_note = "altseason", "Alts outperforming BTC — rotation favours alt longs"
    elif spread <= -3:
        regime, regime_note = "btc-led", "BTC outperforming alts — alt longs fight the tide"
    else:
        regime, regime_note = "balanced", "No strong BTC/alt rotation either way"

    # Rotation / liquidity tilts: what they WOULD add - kept for research
    # (regime_tilt_test) and display. Signals no longer score them: the
    # pre-registered backtest failed in both eras. Only the OI tilt is scored.
    alt_tilt = 6 if regime == "altseason" else -6 if regime == "btc-led" else 0
    # Liquidity tilt (applies to everything)
    liq_tilt = 0
    liq_note = None
    if stable_30d is not None:
        if stable_30d >= 2:
            liq_tilt, liq_note = 4, f"{stable_note} +{stable_30d:.1f}% in 30d — fresh capital entering crypto"
        elif stable_30d <= -1:
            liq_tilt, liq_note = -4, f"{stable_note} {stable_30d:.1f}% in 30d — liquidity leaving crypto"

    result = {
        "btc_dominance":   round(btc_d, 2) if btc_d is not None else None,
        "usdt_dominance":  round(usdt_d, 2) if usdt_d is not None else None,
        "total_mcap_t":    round(total_mcap / 1e12, 2) if total_mcap else None,
        "mcap_chg_24h":    round(mcap_chg_24h, 2) if mcap_chg_24h is not None else None,
        "stable_30d_pct":  round(stable_30d, 2) if stable_30d is not None else None,
        "alt_spread_7d":   round(spread, 2) if alt_spread_7d is not None else None,
        "regime":          regime,
        "regime_note":     regime_note,
        "alt_tilt_pts":    alt_tilt,
        "liq_tilt_pts":    liq_tilt,
        "liq_note":        liq_note,
    }
    if oi:
        result["oi"] = oi

    # ── Rolled-up summary: what does the whole regime say for alt positions? ──
    oi_tilt = (oi or {}).get("oi_tilt_pts", 0) or 0
    alt_pts = oi_tilt                       # the only regime points signals score
    if alt_pts >= 4:
        bias = "alt-friendly"
    elif alt_pts <= -4:
        bias = "alt-hostile"
    else:
        bias = "neutral"
    parts = [f"rotation {regime}"]
    if oi:
        parts.append(f"leverage {oi['zone']}")
    if stable_30d is not None:
        parts.append(f"liquidity {'expanding' if stable_30d >= 2 else 'contracting' if stable_30d <= -1 else 'flat'}")
    result["summary"] = {
        "bias":     bias,
        "alt_pts":  alt_pts,
        "liq_pts":  0,
        "text":     " · ".join(parts),
    }
    return result


def _live_regime() -> Optional[Dict]:
    cached = _cache.get("regime")
    if cached:
        ttl = _TTL if cached[0] is not None else _FAIL_TTL
        if time.time() - cached[1] < ttl:
            return cached[0]

    g = _cg_global()
    if not g:
        _cache["regime"] = (None, time.time())
        return None
    alt_spread_7d = _alt_spread_7d()
    dom = (g.get("market_cap_percentage") or {})
    result = _build(dom.get("btc"), dom.get("usdt"),
                    (g.get("total_market_cap") or {}).get("usd"),
                    g.get("market_cap_change_percentage_24h_usd"),
                    _usdt_mcap_30d(), alt_spread_7d, _oi_split())
    result["anchored"] = "live"
    _cache["regime"] = (result, time.time())
    return result


# ── Daily-close regime (MARKET_REGIME_DAILY) ─────────────────────────────────
# The live regime above moves every 30 minutes (rolling 7d / 30d windows from
# "now", live dominance and OI), so a signal's score can change mid-candle
# and no backtest can replay it. The daily-close regime fixes every reading
# at the 00:00 UTC close and holds it all day, for every timeframe:
#   rotation  - median 7-day return of the alt basket minus BTC's, from
#               completed daily candles (Binance first, exchange fallbacks)
#   stables   - total stablecoin supply 30-day change, completed days
#               (DefiLlama; the live card used USDT market cap only)
#   BTC.D, OI - no free history, so a snapshot taken once after the close
# Same thresholds and points as the live regime. Off by default.

DAY_MS = 86_400_000
BASKET = ("ETHUSDT", "SOLUSDT", "XRPUSDT", "ADAUSDT", "AVAXUSDT",
          "LINKUSDT", "TRXUSDT", "XLMUSDT", "SUIUSDT")      # the live basket's coins
HISTORY_DAYS = 90
_SNAP_KEY = "regime:daily:snaps"
_SNAP_KEEP = 400


def daily_on() -> bool:
    return (os.getenv("MARKET_REGIME_DAILY") or "").strip().lower() in ("1", "true", "yes", "on")


def _day_str(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%d")


def _median(xs: List[float]) -> float:
    xs = sorted(xs)
    n = len(xs)
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2


def rotation_series(closes: Dict[str, Dict[int, float]], now_ms: int,
                    days: int = HISTORY_DAYS) -> List[Dict]:
    """closes: symbol -> {candle open ms (00:00 UTC): close}. For each completed
    day d (its candle closed by now_ms): median 7-day alt return minus BTC's,
    in pp. Coins missing either end are left out of that day's median."""
    btc = closes.get("BTCUSDT") or {}
    last = now_ms // DAY_MS * DAY_MS - DAY_MS            # last closed candle
    out = []
    for k in range(days - 1, -1, -1):
        d = last - k * DAY_MS
        b0, b1 = btc.get(d - 7 * DAY_MS), btc.get(d)
        if not b0 or not b1:
            continue
        alts = []
        for sym in BASKET:
            c = closes.get(sym) or {}
            a0, a1 = c.get(d - 7 * DAY_MS), c.get(d)
            if a0 and a1:
                alts.append((a1 / a0 - 1) * 100)
        if len(alts) >= 3:
            out.append({"day": _day_str(d), "v": round(_median(alts) - (b1 / b0 - 1) * 100, 2)})
    return out


def stable_series(chart, now_ms: int, days: int = HISTORY_DAYS) -> List[Dict]:
    """DefiLlama stablecoincharts/all rows -> 30-day % change of total supply
    for each completed day (today's partial point is never used)."""
    sup = {}
    for r in chart or []:
        try:
            v = float((r.get("totalCirculatingUSD") or {}).get("peggedUSD"))
            sup[int(r["date"]) * 1000 // DAY_MS * DAY_MS] = v
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
    last = now_ms // DAY_MS * DAY_MS - DAY_MS
    out = []
    for k in range(days - 1, -1, -1):
        d = last - k * DAY_MS
        a, b = sup.get(d - 30 * DAY_MS), sup.get(d)
        if a and b:
            out.append({"day": _day_str(d), "v": round((b / a - 1) * 100, 2)})
    return out


def _daily_closes(limit: int = HISTORY_DAYS + 10) -> Dict[str, Dict[int, float]]:
    import binance as _bn
    cl = _bn.BinanceClient()
    out = {}
    for sym in ("BTCUSDT",) + BASKET:
        try:
            rows = cl.get_spot_klines(sym, "1d", limit)
            if cl.data_source == "demo":
                continue
            out[sym] = {int(r["timestamp"]) // DAY_MS * DAY_MS: float(r["close"])
                        for r in rows or [] if r.get("close")}
        except Exception:
            continue
    return out


def _stable_chart():
    try:
        r = _s.get("https://stablecoins.llama.fi/stablecoincharts/all", timeout=15)
        r.raise_for_status()
        return r.json()
    except Exception:
        return None


def _kv():
    try:
        import kv
        return kv
    except Exception:
        return None


def _snapshots() -> List[Dict]:
    k = _kv()
    try:
        return json.loads((k.get_value(_SNAP_KEY) if k else None) or "[]")
    except Exception:
        return []


def _save_snapshot(snap: Dict) -> None:
    k = _kv()
    if not k:
        return
    rows = [r for r in _snapshots() if r.get("day") != snap["day"]] + [snap]
    rows.sort(key=lambda r: r["day"])
    k.set_value(_SNAP_KEY, json.dumps(rows[-_SNAP_KEEP:]), ttl_seconds=_SNAP_KEEP * 86_400)


def compute_daily(now_ms: int) -> Optional[Dict]:
    """The regime fixed at the last 00:00 UTC close, plus its history series."""
    g = _cg_global()
    rot = rotation_series(_daily_closes(), now_ms)
    stab = stable_series(_stable_chart(), now_ms)
    last_day = _day_str(now_ms // DAY_MS * DAY_MS - DAY_MS)
    spread = rot[-1]["v"] if rot and rot[-1]["day"] == last_day else None
    stable = stab[-1]["v"] if stab and stab[-1]["day"] == last_day else None
    if g is None and spread is None and stable is None:
        return None
    dom = ((g or {}).get("market_cap_percentage") or {})
    oi = _oi_split()
    result = _build(dom.get("btc"), dom.get("usdt"),
                    ((g or {}).get("total_market_cap") or {}).get("usd"),
                    (g or {}).get("market_cap_change_percentage_24h_usd"),
                    stable, spread, oi, stable_note="Total stablecoin supply")
    result.update({"anchored": "daily_close", "as_of": last_day})
    snap = {"day": last_day, "btc_d": result["btc_dominance"],
            "oi_ratio": (oi or {}).get("alt_btc_ratio")}
    result["history"] = {"rotation": rot, "stables": stab}
    if g is not None or oi:
        _save_snapshot(snap)
    return result


def _complete(res) -> bool:
    return bool(res) and res.get("alt_spread_7d") is not None and res.get("stable_30d_pct") is not None


def get_daily_regime(now_ms: Optional[int] = None) -> Optional[Dict]:
    """Daily-close regime, computed once per UTC day and shared through KV."""
    now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    day = _day_str(now_ms // DAY_MS * DAY_MS - DAY_MS)
    cached = _cache.get(("daily", day))
    if cached and time.time() - cached[1] < (_TTL if _complete(cached[0]) else _FAIL_TTL):
        return cached[0]
    k = _kv()
    key = f"regime:daily:{day}"
    try:
        raw = k.get_value(key) if k else None
        if raw:
            res = json.loads(raw)
            _cache[("daily", day)] = (res, time.time())
            return res
    except Exception:
        pass
    res = compute_daily(now_ms)
    if res is not None and k:
        try:
            # a reading with a missing piece is retried in 15 min, not kept all day
            k.set_value(key, json.dumps(res), ttl_seconds=3 * 86_400 if _complete(res) else 900)
        except Exception:
            pass
    _cache[("daily", day)] = (res, time.time())
    return res


def regime_history(now_ms: Optional[int] = None) -> Dict:
    """Series for the dashboard charts: rotation and stables back-filled from
    completed daily candles / DefiLlama; BTC.D and the ALT/BTC OI ratio from
    the daily snapshots (they build up from the day this went live)."""
    d = get_daily_regime(now_ms) or {}
    h = d.get("history") or {}
    snaps = _snapshots()[-HISTORY_DAYS:]
    return {
        "anchored": daily_on(),
        "as_of": d.get("as_of"),
        "rotation": h.get("rotation") or [],
        "stables": h.get("stables") or [],
        "btc_d": [{"day": r["day"], "v": r["btc_d"]} for r in snaps if r.get("btc_d") is not None],
        "oi_ratio": [{"day": r["day"], "v": r["oi_ratio"]} for r in snaps if r.get("oi_ratio") is not None],
        "limits": {"rotation": [-3, 3], "stables": [-1, 2], "oi_ratio": [0.6, 0.85, 1.0]},
    }


def get_market_regime() -> Optional[Dict]:
    """The regime the signals use: fixed at the daily close when
    MARKET_REGIME_DAILY is on (live readings if that fails), else live."""
    if daily_on():
        try:
            d = get_daily_regime()
            if d:
                return {k: v for k, v in d.items() if k != "history"}
        except Exception:
            pass
    return _live_regime()
