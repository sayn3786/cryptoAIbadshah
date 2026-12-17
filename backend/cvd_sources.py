"""CVD data fetchers for multiple exchange sources."""
import os
import requests
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from indicators import cvd_trend
from typing import Optional, Dict, List

from indicators import calculate_cvd

TIMEOUT = 15
_s = requests.Session()
_s.headers.update({"User-Agent": "Mozilla/5.0 CryptoBadshah/2.0"})


def _get(url: str, params: dict = None, headers: dict = None) -> dict | list:
    r = _s.get(url, params=params or {}, headers=headers or {}, timeout=TIMEOUT)
    r.raise_for_status()
    return r.json()


def _closed_series(series):
    """Drop the still-forming last bar so CVD DIRECTION is read from completed
    bars only (Phase-1 repaint elimination, extended to the flow feed). The
    bar interval is inferred from the series' own median gap, so no interval
    argument is needed and month-length variance doesn't matter. The forming
    bar (open_time + interval > now) is removed; the cumulative `current`
    value shown to the user can still include it."""
    if not series or len(series) < 3:
        return series
    ts = [int(s.get("timestamp", 0)) for s in series]
    gaps = sorted(ts[i] - ts[i - 1] for i in range(1, len(ts)))
    iv = gaps[len(gaps) // 2] or 0
    if iv <= 0:
        return series
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    if ts[-1] + iv > now_ms:                 # last bar's close is in the future
        return series[:-1] or series
    return series


# ── Symbol maps ───────────────────────────────────────────────────────────────

_OKX_CCY = {
    "BTCUSDT":    "BTC",    "ETHUSDT":    "ETH",    "LINKUSDT":   "LINK",
    "SUIUSDT":    "SUI",    "TAOUSDT":    "TAO",    "HYPEUSDT":   "HYPE",
    "KASUSDT":    "KAS",    "ALGOUSDT":   "ALGO",   "XRPUSDT":    "XRP",
    "GRAMUSDT":    "GRAM",    "SOLUSDT":    "SOL",    "ONDOUSDT":   "ONDO",
    "AAVEUSDT":   "AAVE",   "RENDERUSDT": "RENDER", "BNBUSDT":    "BNB",
    "BLURUSDT":   "BLUR",
    # OKX also lists these — a missing/unlisted ccy returns no data and falls
    # back gracefully, so it's safe to include every token OKX plausibly carries.
    "XMRUSDT":    "XMR",    "ZECUSDT":    "ZEC",    "TRXUSDT":    "TRX",
    "ADAUSDT":    "ADA",    "XLMUSDT":    "XLM",    "AVAXUSDT":   "AVAX",
    "HBARUSDT":   "HBAR",   "INJUSDT":    "INJ",    "FETUSDT":    "FET",
    "QNTUSDT":    "QNT",
}
_KUCOIN = {
    "BTCUSDT":    "BTC-USDT",    "ETHUSDT":    "ETH-USDT",    "LINKUSDT":   "LINK-USDT",
    "SUIUSDT":    "SUI-USDT",    "TAOUSDT":    "TAO-USDT",    "HYPEUSDT":   "HYPE-USDT",
    "KASUSDT":    "KAS-USDT",    "ALGOUSDT":   "ALGO-USDT",   "XMRUSDT":    "XMR-USDT",
    "XRPUSDT":    "XRP-USDT",    "GRAMUSDT":    "GRAM-USDT",    "SOLUSDT":    "SOL-USDT",
    "ONDOUSDT":   "ONDO-USDT",   "AAVEUSDT":   "AAVE-USDT",   "RENDERUSDT": "RENDER-USDT",
    "BNBUSDT":    "BNB-USDT",    "BLURUSDT":   "BLUR-USDT",
}
_GATE = {
    "BTCUSDT":    "BTC_USDT",    "ETHUSDT":    "ETH_USDT",    "LINKUSDT":   "LINK_USDT",
    "SUIUSDT":    "SUI_USDT",    "TAOUSDT":    "TAO_USDT",    "HYPEUSDT":   "HYPE_USDT",
    "KASUSDT":    "KAS_USDT",    "ALGOUSDT":   "ALGO_USDT",   "XMRUSDT":    "XMR_USDT",
    "XRPUSDT":    "XRP_USDT",    "GRAMUSDT":    "GRAM_USDT",    "SOLUSDT":    "SOL_USDT",
    "ONDOUSDT":   "ONDO_USDT",   "AAVEUSDT":   "AAVE_USDT",   "RENDERUSDT": "RENDER_USDT",
    "BNBUSDT":    "BNB_USDT",    "BLURUSDT":   "BLUR_USDT",
}
_LBANK = {
    "BTCUSDT":    "btc_usdt",    "ETHUSDT":    "eth_usdt",    "LINKUSDT":   "link_usdt",
    "SUIUSDT":    "sui_usdt",    "TAOUSDT":    "tao_usdt",    "HYPEUSDT":   "hype_usdt",
    "KASUSDT":    "kas_usdt",    "ALGOUSDT":   "algo_usdt",   "XRPUSDT":    "xrp_usdt",
    "SOLUSDT":    "sol_usdt",    "ONDOUSDT":   "ondo_usdt",   "AAVEUSDT":   "aave_usdt",
    "BNBUSDT":    "bnb_usdt",    "BLURUSDT":   "blur_usdt",
}
_CG_IDS = {
    "BTCUSDT":    "bitcoin",       "ETHUSDT":    "ethereum",      "LINKUSDT":   "chainlink",
    "SUIUSDT":    "sui",           "TAOUSDT":    "bittensor",     "HYPEUSDT":   "hyperliquid",
    "KASUSDT":    "kaspa",         "ALGOUSDT":   "algorand",      "XMRUSDT":    "monero",
    "XRPUSDT":    "ripple",        "GRAMUSDT":    "the-open-network", "SOLUSDT":  "solana",
    "ONDOUSDT":   "ondo-finance",  "AAVEUSDT":   "aave",          "RENDERUSDT": "render-token",
    "BNBUSDT":    "binancecoin",   "BLURUSDT":   "blur",
}
_CMC_IDS = {
    "BTCUSDT": 1,      "ETHUSDT": 1027,   "LINKUSDT": 1975,
    "SUIUSDT": 20947,  "TAOUSDT": 22974,  "HYPEUSDT": 32196,
    "KASUSDT": 20396,  "ALGOUSDT": 4030,  "XMRUSDT":  328,
    "XRPUSDT": 52,     "GRAMUSDT":  11419, "SOLUSDT":  5426,
    "ONDOUSDT": 21159, "AAVEUSDT": 7278,  "RENDERUSDT": 22118,
    "BNBUSDT":  1839,  "BLURUSDT": 23121,
}

# ── Interval translation tables ───────────────────────────────────────────────

# OKX taker-volume endpoint supports: 5m 1H 4H 1D 1W 1M
_OKX_PERIOD = {
    "15m": "5m",  "30m": "1H", "1h": "1H", "2h": "4H",
    "4h":  "4H",  "8h": "1D",  "12h": "1D", "1d": "1D",
    "1w":  "1W",  "1W": "1W",  "1M": "1M",
}

# MEXC futures contract kline intervals
_MEXC_FUT_IV = {
    "15m": "Min15", "30m": "Min30", "1h":  "Hour1", "2h":  "Hour2",
    "4h":  "Hour4", "8h":  "Hour8", "12h": "Hour12","1d":  "Day1",
    "1w":  "Week1", "1W":  "Week1", "1M":  "Month1",
}

# KuCoin spot candle types
_KUCOIN_IV = {
    "15m": "15min", "30m": "30min", "1h": "1hour",  "2h": "2hour",
    "4h":  "4hour", "8h":  "8hour", "12h": "12hour","1d": "1day",
    "1w":  "1week", "1W":  "1week", "1M":  "1month",
}

# Gate.io spot candlestick intervals
_GATE_IV = {
    "15m": "15m", "30m": "30m", "1h": "1h",  "2h": "2h",
    "4h":  "4h",  "8h":  "8h",  "12h": "12h","1d": "1d",
    "1w":  "7d",  "1W":  "7d",  "1M":  "30d",
}

# LBank kline types
_LBANK_IV = {
    "15m": "15min", "30m": "30min", "1h": "1hr",  "2h": "2hr",
    "4h":  "4hr",   "8h":  "8hr",   "12h": "12hr","1d": "day1",
    "1w":  "week1", "1W":  "week1", "1M":  "month1",
}


# ── Helpers ───────────────────────────────────────────────────────────────────

def _parse_binance_kline(k: list) -> Dict:
    return {
        "timestamp":        int(k[0]),
        "open":             float(k[1]),
        "high":             float(k[2]),
        "low":              float(k[3]),
        "close":            float(k[4]),
        "volume":           float(k[5]),
        "taker_buy_volume": float(k[9]),   # real taker buy volume ✓
    }


# ── Binance ───────────────────────────────────────────────────────────────────
# Real taker_buy_volume available on both spot and futures endpoints.
# NOTE: taker_buy_volume from klines is in BASE currency (e.g. TAO coins).
# _cvd_usd() normalises to USD by multiplying each candle delta by close price.

def _cvd_usd_from_klines(candles: list, label: str) -> Optional[Dict]:
    """Build a USD-denominated CVD series from kline candles with real taker split."""
    try:
        cvd, series = 0.0, []
        for c in candles:
            buy  = (c.get("taker_buy_volume") or 0) * c["close"]
            sell = ((c.get("volume") or 0) - (c.get("taker_buy_volume") or 0)) * c["close"]
            delta = buy - sell
            cvd += delta
            series.append({"timestamp": c["timestamp"], "cvd": round(cvd, 2),
                           "delta": round(delta, 2)})
        if not series:
            return None
        trend = cvd_trend(_closed_series(series))
        return {"current": round(cvd, 2), "trend": trend,
                "series": series[-30:], "label": label, "usd": True, "unit": "usd"}
    except Exception:
        return None


def fetch_binance_spot_cvd(symbol: str, interval: str, limit: int) -> Optional[Dict]:
    try:
        data = _get("https://api.binance.com/api/v3/klines",
                    {"symbol": symbol, "interval": interval, "limit": limit})
        return calculate_cvd([_parse_binance_kline(k) for k in data], "spot")
    except Exception:
        return None


def _fetch_binance_spot_cvd_usd(symbol: str, interval: str, limit: int) -> Optional[Dict]:
    try:
        data = _get("https://api.binance.com/api/v3/klines",
                    {"symbol": symbol, "interval": interval, "limit": limit})
        return _cvd_usd_from_klines([_parse_binance_kline(k) for k in data], "binance_spot_usd")
    except Exception:
        return None


def fetch_binance_futures_cvd(symbol: str, interval: str, limit: int) -> Optional[Dict]:
    try:
        data = _get("https://fapi.binance.com/fapi/v1/klines",
                    {"symbol": symbol, "interval": interval, "limit": limit})
        return calculate_cvd([_parse_binance_kline(k) for k in data], "futures")
    except Exception:
        return None


def _fetch_binance_futures_cvd_usd(symbol: str, interval: str, limit: int) -> Optional[Dict]:
    try:
        data = _get("https://fapi.binance.com/fapi/v1/klines",
                    {"symbol": symbol, "interval": interval, "limit": limit})
        return _cvd_usd_from_klines([_parse_binance_kline(k) for k in data], "binance_fut_usd")
    except Exception:
        return None


# ── MEXC ──────────────────────────────────────────────────────────────────────
# Spot: Binance-compatible, index 9 = real taker_buy_base_asset_volume.
# Futures: dedicated contract endpoint with buyVol field.

def fetch_mexc_spot_cvd(symbol: str, interval: str, limit: int) -> Optional[Dict]:
    try:
        data = _get("https://api.mexc.com/api/v3/klines",
                    {"symbol": symbol, "interval": interval, "limit": limit})
        return calculate_cvd([_parse_binance_kline(k) for k in data], "spot")
    except Exception:
        return None


def _fetch_mexc_spot_cvd_usd(symbol: str, interval: str, limit: int) -> Optional[Dict]:
    try:
        data = _get("https://api.mexc.com/api/v3/klines",
                    {"symbol": symbol, "interval": interval, "limit": limit})
        return _cvd_usd_from_klines([_parse_binance_kline(k) for k in data], "mexc_spot_usd")
    except Exception:
        return None


def fetch_mexc_futures_cvd(symbol: str, interval: str, limit: int) -> Optional[Dict]:
    mexc_sym = symbol.replace("USDT", "_USDT")
    iv = _MEXC_FUT_IV.get(interval, "Day1")
    try:
        data = _get(f"https://futures.mexc.com/api/v1/contract/kline/{mexc_sym}",
                    {"interval": iv, "limit": limit})
        d = data.get("data", {})
        times    = d.get("time",   [])
        opens    = d.get("open",   [])
        highs    = d.get("high",   [])
        lows     = d.get("low",    [])
        closes   = d.get("close",  [])
        vols     = d.get("vol",    [])
        buy_vols = d.get("buyVol", [])
        if not times:
            return None
        candles = []
        for i, ts in enumerate(times):
            total = float(vols[i])     if i < len(vols)     else 0.0
            buy   = float(buy_vols[i]) if i < len(buy_vols) else None
            candles.append({
                "timestamp":        int(ts) * 1000,
                "open":             float(opens[i])  if i < len(opens)  else 0,
                "high":             float(highs[i])  if i < len(highs)  else 0,
                "low":              float(lows[i])   if i < len(lows)   else 0,
                "close":            float(closes[i]) if i < len(closes) else 0,
                "volume":           total,
                "taker_buy_volume": buy,
            })
        return calculate_cvd(candles, "futures") if candles else None
    except Exception:
        return None


# ── OKX ───────────────────────────────────────────────────────────────────────
# Uses taker-volume endpoint which provides real buy/sell taker volumes for
# both SPOT and CONTRACTS (futures/perpetuals).

def _okx_taker_cvd(symbol: str, inst_type: str, interval: str, label: str) -> Optional[Dict]:
    ccy = _OKX_CCY.get(symbol)
    if not ccy:
        return None
    period = _OKX_PERIOD.get(interval, "1D")
    try:
        data = _get("https://www.okx.com/api/v5/rubik/stat/taker-volume",
                    {"ccy": ccy, "instType": inst_type, "period": period, "limit": "100"})
        rows = data.get("data", []) if isinstance(data, dict) else []
        if not rows:
            return None
        rows = list(reversed(rows))   # oldest → newest
        cvd, series = 0.0, []
        for row in rows:
            ts    = int(row[0])
            sell  = float(row[1])
            buy   = float(row[2])
            delta = buy - sell
            cvd  += delta
            series.append({"timestamp": ts, "cvd": round(cvd, 4), "delta": round(delta, 4)})
        trend = cvd_trend(_closed_series(series))
        # OKX rubik/stat/taker-volume unit differs by instrument type:
        #   SPOT      → BASE COIN volume   (e.g. BTC ~3.6k)
        #   CONTRACTS → USD notional       (e.g. BTC ~3.7B)
        # Tag truthfully so the aggregator can convert base→USD (via candle price)
        # before summing, instead of mixing base-coin flow into a USD total.
        unit = "base" if inst_type == "SPOT" else "usd"
        return {"current": round(cvd, 2), "trend": trend,
                "series": series[-30:], "label": label, "unit": unit}
    except Exception:
        return None


def fetch_okx_spot_cvd(symbol: str, interval: str, limit: int) -> Optional[Dict]:
    return _okx_taker_cvd(symbol, "SPOT", interval, "spot")


def fetch_okx_futures_cvd(symbol: str, interval: str, limit: int) -> Optional[Dict]:
    return _okx_taker_cvd(symbol, "CONTRACTS", interval, "futures")


# ── KuCoin ────────────────────────────────────────────────────────────────────
# Spot only — no real futures taker volume available.
# Returns None for futures requests so the caller can fall back gracefully.

def fetch_kucoin_spot_cvd(symbol: str, interval: str, limit: int) -> Optional[Dict]:
    pair = _KUCOIN.get(symbol)
    if not pair:
        return None
    iv = _KUCOIN_IV.get(interval, "1week")
    try:
        data = _get("https://api.kucoin.com/api/v1/market/candles",
                    {"type": iv, "symbol": pair})
        raw = (data.get("data") or []) if isinstance(data, dict) else []
        if not raw:
            return None
        candles = []
        for k in reversed(raw[-limit:]):
            candles.append({
                "timestamp":        int(k[0]) * 1000,
                "open":             float(k[1]),
                "high":             float(k[3]),
                "low":              float(k[4]),
                "close":            float(k[2]),
                "volume":           float(k[5]),
                "taker_buy_volume": None,   # not available; price-estimate used
            })
        return calculate_cvd(candles, "spot") if candles else None
    except Exception:
        return None


def fetch_kucoin_futures_cvd(symbol: str, interval: str, limit: int) -> Optional[Dict]:
    # KuCoin futures API requires auth for taker volume; return None so caller
    # falls back to another source rather than returning misleading spot data.
    return None


# ── Gate.io ───────────────────────────────────────────────────────────────────
# Spot only — Gate futures taker volume requires separate authenticated endpoint.

def fetch_gate_spot_cvd(symbol: str, interval: str, limit: int) -> Optional[Dict]:
    pair = _GATE.get(symbol)
    if not pair:
        return None
    iv = _GATE_IV.get(interval, "7d")
    try:
        data = _get("https://api.gateio.ws/api/v4/spot/candlesticks",
                    {"currency_pair": pair, "interval": iv, "limit": limit})
        if not data:
            return None
        candles = []
        for k in data:
            candles.append({
                "timestamp":        int(k[0]) * 1000,
                "open":             float(k[5]),
                "high":             float(k[3]),
                "low":              float(k[4]),
                "close":            float(k[2]),
                "volume":           float(k[1]),
                "taker_buy_volume": None,
            })
        return calculate_cvd(candles, "spot") if candles else None
    except Exception:
        return None


def fetch_gate_futures_cvd(symbol: str, interval: str, limit: int) -> Optional[Dict]:
    return None   # no unauthenticated futures taker volume on Gate.io


# ── LBank ─────────────────────────────────────────────────────────────────────
# Spot only — no futures taker volume available without auth.

def fetch_lbank_spot_cvd(symbol: str, interval: str, limit: int) -> Optional[Dict]:
    pair = _LBANK.get(symbol)
    if not pair:
        return None
    iv = _LBANK_IV.get(interval, "week1")
    try:
        data = _get("https://api.lbank.com/v2/kline.do",
                    {"symbol": pair, "size": min(limit, 100), "type": iv})
        rows = data.get("data", []) if isinstance(data, dict) else []
        if not rows:
            return None
        candles = []
        for k in rows:
            candles.append({
                "timestamp":        int(k[0]),
                "open":             float(k[1]),
                "high":             float(k[2]),
                "low":              float(k[3]),
                "close":            float(k[4]),
                "volume":           float(k[5]),
                "taker_buy_volume": None,
            })
        return calculate_cvd(candles, "spot") if candles else None
    except Exception:
        return None


def fetch_lbank_futures_cvd(symbol: str, interval: str, limit: int) -> Optional[Dict]:
    return None   # no futures taker volume on LBank


# ── CoinGecko ─────────────────────────────────────────────────────────────────
# Market chart data only — no taker volume, no futures data.
# Spot price-estimate CVD only.

def fetch_coingecko_cvd(symbol: str, interval: str, limit: int) -> Optional[Dict]:
    cg_id = _CG_IDS.get(symbol)
    if not cg_id:
        return None
    try:
        days = min(limit * 7 + 60, 730)
        data = _get(f"https://api.coingecko.com/api/v3/coins/{cg_id}/market_chart",
                    {"vs_currency": "usd", "days": str(days), "interval": "daily"})
        prices  = data.get("prices",        [])
        volumes = data.get("total_volumes", [])
        if not prices:
            return None

        vol_map: Dict[str, float] = {}
        for ts, vol in volumes:
            dt  = datetime.fromtimestamp(ts / 1000, tz=timezone.utc)
            key = f"{dt.isocalendar()[0]}-{dt.isocalendar()[1]:02d}"
            vol_map[key] = vol_map.get(key, 0.0) + vol

        weeks: Dict[str, dict] = {}
        week_order: List[str] = []
        for ts, price in prices:
            dt  = datetime.fromtimestamp(ts / 1000, tz=timezone.utc)
            iso = dt.isocalendar()
            key = f"{iso[0]}-{iso[1]:02d}"
            if key not in weeks:
                monday = (dt - timedelta(days=dt.weekday())).replace(
                    hour=0, minute=0, second=0, microsecond=0)
                weeks[key] = {"timestamp": int(monday.timestamp() * 1000),
                              "open": price, "high": price, "low": price, "close": price}
                week_order.append(key)
            else:
                weeks[key]["high"]  = max(weeks[key]["high"],  price)
                weeks[key]["low"]   = min(weeks[key]["low"],   price)
                weeks[key]["close"] = price

        candles = []
        for key in week_order[-limit:]:
            w   = weeks[key]
            vol = vol_map.get(key, w["close"] * 500)
            candles.append({
                "timestamp": w["timestamp"], "open": round(w["open"], 8),
                "high": round(w["high"], 8), "low": round(w["low"], 8),
                "close": round(w["close"], 8), "volume": round(vol, 2),
                "taker_buy_volume": None,
            })
        return calculate_cvd(candles, "spot") if candles else None
    except Exception:
        return None


# ── CoinMarketCap ─────────────────────────────────────────────────────────────
# OHLCV historical, no taker buy volume, spot only.

def fetch_coinmarketcap_cvd(symbol: str, interval: str, limit: int) -> Optional[Dict]:
    cmc_id  = _CMC_IDS.get(symbol)
    api_key = os.getenv("CMC_API_KEY", "")
    if not cmc_id or not api_key:
        return None
    try:
        end   = datetime.now(timezone.utc)
        start = end - timedelta(weeks=limit)
        data  = _get(
            "https://pro-api.coinmarketcap.com/v2/cryptocurrency/ohlcv/historical",
            {"id": cmc_id, "time_start": start.strftime("%Y-%m-%d"),
             "time_end": end.strftime("%Y-%m-%d"), "interval": "weekly", "count": limit},
            headers={"X-CMC_PRO_API_KEY": api_key},
        )
        quotes = (data.get("data", {}).get("quotes", [])
                  if isinstance(data, dict) else [])
        if not quotes:
            return None
        candles = []
        for q in quotes:
            ohlcv  = q.get("quote", {}).get("USD", {})
            ts_str = q.get("time_open", "")
            ts = int(datetime.fromisoformat(
                ts_str.replace("Z", "+00:00")).timestamp() * 1000) if ts_str else 0
            candles.append({
                "timestamp":        ts,
                "open":             float(ohlcv.get("open",   0)),
                "high":             float(ohlcv.get("high",   0)),
                "low":              float(ohlcv.get("low",    0)),
                "close":            float(ohlcv.get("close",  0)),
                "volume":           float(ohlcv.get("volume", 0)),
                "taker_buy_volume": None,
            })
        return calculate_cvd(candles, "spot") if candles else None
    except Exception:
        return None


# ── CoinGlass ─────────────────────────────────────────────────────────────────

def fetch_coinglass_cvd(symbol: str, cg_client, interval: str = "4h") -> Optional[Dict]:
    if not cg_client or not cg_client.enabled:
        return None
    return cg_client.get_aggregated_cvd(symbol, interval)


# ── Dispatcher ────────────────────────────────────────────────────────────────
# Sources with real taker buy volume (marked ✓):
#   Binance spot ✓, Binance futures ✓
#   MEXC spot ✓, MEXC futures ✓ (buyVol field)
#   OKX spot ✓, OKX futures ✓ (taker-volume endpoint)
#   CoinGlass ✓ (aggregated)
#
# Sources with price-estimate CVD only (spot data, no futures):
#   KuCoin, Gate.io, LBank, CoinGecko, CoinMarketCap
#   → futures requests from these return None

def _aggregate_usd_series(results: list, limit: int, price_map=None) -> list:
    """Sum per-source delta series into ONE USD-denominated series.

    Each source declares its unit ('usd' or 'base'). USD deltas are summed as-is;
    base-coin deltas are converted to USD via price_map[timestamp] BEFORE summing
    (this is what keeps OKX spot's base-coin flow from polluting a USD total). A
    base delta with no matching price is skipped rather than mixed in."""
    delta_map: Dict[int, float] = {}
    for r in results:
        unit = r.get("unit", "usd")
        for pt in r.get("series", []):
            ts = int(pt["timestamp"])
            d = float(pt.get("delta") or 0.0)
            if unit == "usd":
                delta_map[ts] = delta_map.get(ts, 0.0) + d
            elif unit == "base" and price_map and ts in price_map:
                delta_map[ts] = delta_map.get(ts, 0.0) + d * price_map[ts]
            # base delta without a price → cannot convert → skip (never mix units)
    cumulative, series = 0.0, []
    for ts in sorted(delta_map):
        cumulative += delta_map[ts]
        series.append({"timestamp": ts, "cvd": round(cumulative, 2),
                       "delta": round(delta_map[ts], 2)})
    return series[-limit:]


def _finish_aggregate(results, limit, label, price_map):
    """Build a USD aggregate; fall back to the deepest raw source (keeping its own
    declared unit) if nothing could be USD-normalised, so CVD trend/current still
    display and dominance can convert downstream via candle prices."""
    if not results:
        return None
    agg_series = _aggregate_usd_series(results, limit, price_map)
    if agg_series:
        return {
            "current":   agg_series[-1]["cvd"],
            "trend":     cvd_trend(_closed_series(agg_series)),
            "series":    agg_series,
            "label":     label,
            "source":    "aggregated",
            "n_sources": len(results),
            "sources":   [r.get("label") for r in results],
            "unit":      "usd",
        }
    # nothing convertible to USD (e.g. only a base source and no price map)
    best = max(results, key=lambda r: len(r.get("series") or []))
    best = dict(best)
    best["sources"] = [best.get("label")]
    best["label"], best["source"], best["n_sources"] = label, "aggregated", 1
    best.setdefault("unit", "base")
    return best


def has_binance(cvd) -> bool:
    """True when an aggregate CVD includes Binance's own taker flow."""
    return any(str(x or "").startswith("binance") for x in ((cvd or {}).get("sources") or []))


def fetch_aggregated_spot_cvd(symbol: str, interval: str, limit: int,
                              price_map=None) -> Optional[Dict]:
    """
    Aggregate spot CVD across Binance, OKX, and MEXC in USD terms.
    Binance/MEXC klines give taker volume in base coins already multiplied by
    close price (USD). OKX SPOT taker-volume is BASE COIN and is converted to USD
    via price_map before summing (see _aggregate_usd_series). Fetched in parallel;
    deltas aligned by timestamp.
    """
    real_taker_fns = [_fetch_binance_spot_cvd_usd, fetch_okx_spot_cvd, _fetch_mexc_spot_cvd_usd]

    results = []
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = {pool.submit(fn, symbol, interval, limit): fn for fn in real_taker_fns}
        for fut in as_completed(futures, timeout=14):
            try:
                r = fut.result()
                if r and r.get("series"):
                    results.append(r)
            except Exception:
                pass

    return _finish_aggregate(results, limit, "spot_aggregated", price_map)


def fetch_aggregated_futures_cvd(symbol: str, interval: str, limit: int,
                                 price_map=None) -> Optional[Dict]:
    """
    Aggregate perpetual/futures CVD across Binance and OKX in USD terms.
    Binance futures klines give USD taker volume; OKX CONTRACTS taker-volume is
    USD notional. MEXC futures is excluded (contracts, not coins). Any base-unit
    source would be converted via price_map, but both futures sources are already
    USD so no conversion is needed. Fetched in parallel; aligned by timestamp.
    """
    real_taker_fns = [_fetch_binance_futures_cvd_usd, fetch_okx_futures_cvd]

    results = []
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = {pool.submit(fn, symbol, interval, limit): fn for fn in real_taker_fns}
        for fut in as_completed(futures, timeout=14):
            try:
                r = fut.result()
                if r and r.get("series"):
                    results.append(r)
            except Exception:
                pass

    return _finish_aggregate(results, limit, "futures_aggregated", price_map)


_SPOT_DISPATCH = {
    "aggregated":    fetch_aggregated_spot_cvd,
    "binance":       fetch_binance_spot_cvd,
    "mexc":          fetch_mexc_spot_cvd,
    "okx":           fetch_okx_spot_cvd,
    "kucoin":        fetch_kucoin_spot_cvd,
    "gateio":        fetch_gate_spot_cvd,
    "lbank":         fetch_lbank_spot_cvd,
    "coingecko":     fetch_coingecko_cvd,
    "coinmarketcap": fetch_coinmarketcap_cvd,
}

_FUTURES_DISPATCH = {
    "aggregated": fetch_aggregated_futures_cvd,
    "binance":   fetch_binance_futures_cvd,
    "mexc":      fetch_mexc_futures_cvd,
    "okx":       fetch_okx_futures_cvd,
    "kucoin":    fetch_kucoin_futures_cvd,    # returns None
    "gateio":    fetch_gate_futures_cvd,      # returns None
    "lbank":     fetch_lbank_futures_cvd,     # returns None
    "coinglass": None,  # handled separately
}


def fetch_cvd_from_source(
    symbol: str,
    source: str,
    cvd_type: str,
    interval: str,
    limit: int,
    cg_client=None,
) -> Optional[Dict]:

    if source == "coinglass":
        result = fetch_coinglass_cvd(symbol, cg_client, interval)
        if result:
            result["source"] = "coinglass"
        return result

    if cvd_type == "futures":
        fn = _FUTURES_DISPATCH.get(source)
    else:
        fn = _SPOT_DISPATCH.get(source)

    if fn is None:
        return None

    result = fn(symbol, interval, limit)
    if result:
        result["source"] = source
    return result
