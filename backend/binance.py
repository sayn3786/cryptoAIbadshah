"""
Market data client — tries Binance → CoinGecko → Kraken → Gate.io → demo.
Pure Python (requests), no compilation required.
"""
import threading
import time
import requests
import os
from datetime import datetime, timezone, timedelta
from typing import List, Dict, Optional

SPOT_BASE    = "https://api.binance.com"
FUTURES_BASE = "https://fapi.binance.com"
CG_BASE      = "https://api.coingecko.com/api/v3"
KRAKEN_BASE  = "https://api.kraken.com/0/public"
GATE_BASE    = "https://api.gateio.ws/api/v4"
KUCOIN_BASE  = "https://api.kucoin.com"
OKX_BASE     = "https://www.okx.com"
BYBIT_BASE   = "https://api.bybit.com"
MEXC_BASE    = "https://api.mexc.com"
HTX_BASE     = "https://api.huobi.pro"
LBANK_BASE   = "https://api.lbkex.com"
TIMEOUT      = 5
BINANCE_RETRIES = int(os.getenv("BINANCE_RETRIES", "1"))

# ── Funding-interval normalization ────────────────────────────────────────────
# Perps run different funding cadences — 8h is the historical standard, but 4h
# (e.g. TAO) and 1h intervals are increasingly common. Our funding thresholds
# are calibrated for 8h, so the raw per-interval rate must be normalized to a
# per-8h basis before comparison, else a genuinely extreme 4h rate reads as only
# half as extreme (under-weighting squeeze fuel on short-interval coins).
FUNDING_STD_HOURS = 8


def infer_funding_interval_hours(funding_times_ms) -> int:
    """Infer the funding interval (hours) from the spacing of funding timestamps.

    Uses the MEDIAN gap between consecutive funding events (robust to a missing
    point), snapped to the nearest whole hour and clamped to 1..8. Falls back to
    the 8h standard when there aren't enough timestamps."""
    ts = sorted(int(t) for t in funding_times_ms if t is not None)
    if len(ts) < 2:
        return FUNDING_STD_HOURS
    gaps = [ts[i] - ts[i - 1] for i in range(1, len(ts)) if ts[i] - ts[i - 1] > 0]
    if not gaps:
        return FUNDING_STD_HOURS
    med_ms = sorted(gaps)[len(gaps) // 2]
    hours = med_ms / 3_600_000
    return max(1, min(FUNDING_STD_HOURS, round(hours)))


def normalize_funding_8h(rate_pct: float, interval_hours: int) -> float:
    """Scale a per-interval funding rate to a per-8h-equivalent rate."""
    if not interval_hours:
        return rate_pct
    return round(rate_pct * FUNDING_STD_HOURS / interval_hours, 6)

# Approximate market caps (USD) used as fallback when CoinGecko is unavailable.
# Values are intentionally rounded — only need to be accurate enough for tier bucketing.
# Update periodically; wrong by 2× still gives correct tier in most cases.
MCAP_FALLBACK = {
    "BTCUSDT":    1_400_000_000_000,
    "ETHUSDT":      220_000_000_000,
    "BNBUSDT":       80_000_000_000,
    "XRPUSDT":      120_000_000_000,
    "SOLUSDT":       70_000_000_000,
    "ADAUSDT":       28_000_000_000,
    "TRXUSDT":       20_000_000_000,
    "AVAXUSDT":      15_000_000_000,
    "XLMUSDT":       12_000_000_000,
    "SUIUSDT":       12_000_000_000,
    "GRAMUSDT":       22_000_000_000,
    "LINKUSDT":      10_000_000_000,
    "HBARUSDT":       8_000_000_000,
    "KASUSDT":        4_000_000_000,
    "RENDERUSDT":     4_000_000_000,
    "HYPEUSDT":       5_000_000_000,
    "TAOUSDT":        3_000_000_000,
    "ONDOUSDT":       3_000_000_000,
    "AAVEUSDT":       3_000_000_000,
    "XMRUSDT":        3_000_000_000,
    "INJUSDT":        2_500_000_000,
    "QNTUSDT":        2_000_000_000,
    "ALGOUSDT":       1_800_000_000,
    "FETUSDT":        1_200_000_000,
    "ZECUSDT":          300_000_000,
    "BLURUSDT":         200_000_000,
    "GOMININGUSDT":  100_000_000,   # ~$100M — platform token, small cap
}

# CoinGecko IDs
CG_IDS = {
    "DOGEUSDT": "dogecoin",
    "SHIBUSDT": "shiba-inu",
    "CCUSDT": "canton-network",
    "BTCUSDT":  "bitcoin",
    "ETHUSDT":  "ethereum",
    "LINKUSDT": "chainlink",
    "SUIUSDT":  "sui",
    "TAOUSDT":  "bittensor",
    "HYPEUSDT": "hyperliquid",
    "KASUSDT":  "kaspa",
    "ALGOUSDT": "algorand",
    "XMRUSDT":  "monero",
    "XRPUSDT":  "ripple",
    "GRAMUSDT":  "the-open-network",
    "SOLUSDT":  "solana",
    "ONDOUSDT": "ondo-finance",
    "AAVEUSDT": "aave",
    "RENDERUSDT": "render-token",
    "BNBUSDT":    "binancecoin",
    "BLURUSDT":   "blur",
    "ZECUSDT":    "zcash",
    "TRXUSDT":    "tron",
    "ADAUSDT":    "cardano",
    "XLMUSDT":    "stellar",
    "AVAXUSDT":   "avalanche-2",
    "HBARUSDT":   "hedera-hashgraph",
    "QNTUSDT":    "quant-network",
    "INJUSDT":    "injective-protocol",
    "FETUSDT":    "fetch-ai",
    "ICPUSDT":    "internet-computer",
    "ENJUSDT":    "enjincoin",
    "TNSRUSDT":   "tensor",
    "XAUTUSDT":   "tether-gold",
    "PAXGUSDT":   "pax-gold",
    "GOMININGUSDT": "gomining-2",   # GoMining platform token — CoinGecko primary price
}

# Kraken pairs (weekly interval = 10080 min)
# Note: XMR is delisted from Binance/OKX — Kraken is the primary fallback
KRAKEN_PAIRS = {
    "BTCUSDT":  "XBTUSD",
    "ETHUSDT":  "ETHUSD",
    "LINKUSDT": "LINKUSD",
    "SUIUSDT":  "SUIUSD",
    "TAOUSDT":  "TAOUSD",
    "ALGOUSDT": "ALGOUSD",
    "XMRUSDT":  "XMRUSD",
    "XRPUSDT":  "XRPUSD",
    "SOLUSDT":  "SOLUSD",
    "AAVEUSDT": "AAVEUSD",
    "RENDERUSDT": "RENDERUSD",
    "BNBUSDT":    "BNBUSD",
    "BLURUSDT":   "BLURUSD",
    "ZECUSDT":    "ZECUSD",
    "TRXUSDT":    "TRXUSD",
    "ADAUSDT":    "ADAUSD",
    "XLMUSDT":    "XLMUSD",
    "AVAXUSDT":   "AVAXUSD",
    "HBARUSDT":   "HBARUSD",
    "QNTUSDT":    "QNTUSD",
    "INJUSDT":    "INJUSD",
    "FETUSDT":    "FETUSD",
    "ICPUSDT":    "ICPUSD",
    "TNSRUSDT":   "TNSRUSD",
    "XAUTUSDT":   "XAUTUSD",
    "PAXGUSDT":   "PAXGUSD",
}

# Gate.io currency pairs
GATE_PAIRS = {
    "DOGEUSDT": "DOGE_USDT",   # Dec 7 2026
    "SHIBUSDT": "SHIB_USDT",   # Dec 7 2026
    "CCUSDT": "CC_USDT",   # Dec 7 2026
    "BTCUSDT":  "BTC_USDT",
    "ETHUSDT":  "ETH_USDT",
    "LINKUSDT": "LINK_USDT",
    "SUIUSDT":  "SUI_USDT",
    "TAOUSDT":  "TAO_USDT",
    "HYPEUSDT": "HYPE_USDT",
    "KASUSDT":  "KAS_USDT",
    "ALGOUSDT": "ALGO_USDT",
    "XMRUSDT":  "XMR_USDT",
    "XRPUSDT":  "XRP_USDT",
    "GRAMUSDT":  "GRAM_USDT",
    "SOLUSDT":  "SOL_USDT",
    "ONDOUSDT":   "ONDO_USDT",
    "AAVEUSDT":   "AAVE_USDT",
    "RENDERUSDT": "RENDER_USDT",
    "BNBUSDT":    "BNB_USDT",
    "BLURUSDT":   "BLUR_USDT",
    "ZECUSDT":    "ZEC_USDT",
    "TRXUSDT":    "TRX_USDT",
    "ADAUSDT":    "ADA_USDT",
    "XLMUSDT":    "XLM_USDT",
    "AVAXUSDT":   "AVAX_USDT",
    "HBARUSDT":   "HBAR_USDT",
    "QNTUSDT":    "QNT_USDT",
    "INJUSDT":    "INJ_USDT",
    "FETUSDT":    "FET_USDT",
    "ICPUSDT":    "ICP_USDT",
    "ENJUSDT":    "ENJ_USDT",
    "TNSRUSDT":   "TNSR_USDT",
    "XAUTUSDT":   "XAUT_USDT",
    "PAXGUSDT":   "PAXG_USDT",
}

OKX_PAIRS = {
    "DOGEUSDT": "DOGE-USDT",   # Dec 7 2026
    "SHIBUSDT": "SHIB-USDT",   # Dec 7 2026
    "CCUSDT": "CC-USDT",   # Dec 7 2026
    "BTCUSDT":  "BTC-USDT",
    "ETHUSDT":  "ETH-USDT",
    "LINKUSDT": "LINK-USDT",
    "SUIUSDT":  "SUI-USDT",
    "TAOUSDT":  "TAO-USDT",
    "HYPEUSDT": "HYPE-USDT",
    "KASUSDT":  "KAS-USDT",
    "ALGOUSDT": "ALGO-USDT",
    "XRPUSDT":  "XRP-USDT",
    "GRAMUSDT":  "GRAM-USDT",
    "SOLUSDT":  "SOL-USDT",
    "ONDOUSDT":   "ONDO-USDT",
    "AAVEUSDT":   "AAVE-USDT",
    "RENDERUSDT": "RENDER-USDT",
    "BNBUSDT":    "BNB-USDT",
    "BLURUSDT":   "BLUR-USDT",
    "ZECUSDT":    "ZEC-USDT",
    "TRXUSDT":    "TRX-USDT",
    "ADAUSDT":    "ADA-USDT",
    "XLMUSDT":    "XLM-USDT",
    "AVAXUSDT":   "AVAX-USDT",
    "HBARUSDT":   "HBAR-USDT",
    "QNTUSDT":    "QNT-USDT",
    "INJUSDT":    "INJ-USDT",
    "FETUSDT":    "FET-USDT",
    "ICPUSDT":    "ICP-USDT",
    "ENJUSDT":    "ENJ-USDT",
    "TNSRUSDT":   "TNSR-USDT",
    "XAUTUSDT":   "XAUT-USDT",
    "PAXGUSDT":   "PAXG-USDT",
}

BYBIT_PAIRS = {
    "DOGEUSDT": "DOGEUSDT",   # Dec 7 2026
    "SHIBUSDT": "SHIBUSDT",   # Dec 7 2026
    "CCUSDT": "CCUSDT",   # Dec 7 2026
    "BTCUSDT":  "BTCUSDT",
    "ETHUSDT":  "ETHUSDT",
    "LINKUSDT": "LINKUSDT",
    "SUIUSDT":  "SUIUSDT",
    "TAOUSDT":  "TAOUSDT",
    "HYPEUSDT": "HYPEUSDT",
    "KASUSDT":  "KASUSDT",
    "ALGOUSDT": "ALGOUSDT",
    "XMRUSDT":  "XMRUSDT",
    "XRPUSDT":  "XRPUSDT",
    "GRAMUSDT":  "GRAMUSDT",
    "SOLUSDT":  "SOLUSDT",
    "ONDOUSDT":   "ONDOUSDT",
    "AAVEUSDT":   "AAVEUSDT",
    "RENDERUSDT": "RENDERUSDT",
    "BNBUSDT":    "BNBUSDT",
    "BLURUSDT":   "BLURUSDT",
    "ZECUSDT":    "ZECUSDT",
    "TRXUSDT":    "TRXUSDT",
    "ADAUSDT":    "ADAUSDT",
    "XLMUSDT":    "XLMUSDT",
    "AVAXUSDT":   "AVAXUSDT",
    "HBARUSDT":   "HBARUSDT",
    "QNTUSDT":    "QNTUSDT",
    "INJUSDT":    "INJUSDT",
    "FETUSDT":    "FETUSDT",
    "ICPUSDT":    "ICPUSDT",
    "ENJUSDT":    "ENJUSDT",
    "TNSRUSDT":   "TNSRUSDT",
    "XAUTUSDT":   "XAUTUSDT",
    "PAXGUSDT":   "PAXGUSDT",
}

# KuCoin trading pairs
KUCOIN_PAIRS = {
    "DOGEUSDT": "DOGE-USDT",   # Dec 7 2026
    "SHIBUSDT": "SHIB-USDT",   # Dec 7 2026
    "CCUSDT": "CC-USDT",   # Dec 7 2026
    "BTCUSDT":  "BTC-USDT",
    "ETHUSDT":  "ETH-USDT",
    "LINKUSDT": "LINK-USDT",
    "SUIUSDT":  "SUI-USDT",
    "TAOUSDT":  "TAO-USDT",
    "HYPEUSDT": "HYPE-USDT",
    "KASUSDT":  "KAS-USDT",
    "ALGOUSDT": "ALGO-USDT",
    "XMRUSDT":  "XMR-USDT",
    "XRPUSDT":  "XRP-USDT",
    "GRAMUSDT":  "GRAM-USDT",
    "SOLUSDT":  "SOL-USDT",
    "ONDOUSDT":   "ONDO-USDT",
    "AAVEUSDT":   "AAVE-USDT",
    "RENDERUSDT": "RENDER-USDT",
    "BNBUSDT":    "BNB-USDT",
    "BLURUSDT":   "BLUR-USDT",
    "ICPUSDT":    "ICP-USDT",
    "ENJUSDT":    "ENJ-USDT",
    "TNSRUSDT":   "TNSR-USDT",
    "XAUTUSDT":   "XAUT-USDT",
    "PAXGUSDT":     "PAXG-USDT",
    "GOMININGUSDT": "GOMINING-USDT",
}

# MEXC uses Binance-style symbols (XXXUSDT) — same API format as Binance v3
MEXC_PAIRS = {
    "DOGEUSDT": "DOGEUSDT",   # Dec 7 2026
    "SHIBUSDT": "SHIBUSDT",   # Dec 7 2026
    "CCUSDT": "CCUSDT",   # Dec 7 2026
    "BTCUSDT": "BTCUSDT", "ETHUSDT": "ETHUSDT", "BNBUSDT": "BNBUSDT",
    "XRPUSDT": "XRPUSDT", "SOLUSDT": "SOLUSDT", "TRXUSDT": "TRXUSDT",
    "ADAUSDT": "ADAUSDT", "XLMUSDT": "XLMUSDT", "AVAXUSDT": "AVAXUSDT",
    "SUIUSDT": "SUIUSDT", "GRAMUSDT": "GRAMUSDT", "LINKUSDT": "LINKUSDT",
    "HBARUSDT": "HBARUSDT", "KASUSDT": "KASUSDT", "RENDERUSDT": "RENDERUSDT",
    "HYPEUSDT": "HYPEUSDT", "TAOUSDT": "TAOUSDT", "ONDOUSDT": "ONDOUSDT",
    "AAVEUSDT": "AAVEUSDT", "XMRUSDT": "XMRUSDT", "INJUSDT": "INJUSDT",
    "QNTUSDT": "QNTUSDT", "ALGOUSDT": "ALGOUSDT", "FETUSDT": "FETUSDT",
    "ZECUSDT": "ZECUSDT", "BLURUSDT": "BLURUSDT",
    "ICPUSDT": "ICPUSDT", "ENJUSDT": "ENJUSDT", "TNSRUSDT": "TNSRUSDT",
    "XAUTUSDT": "XAUTUSDT", "PAXGUSDT": "PAXGUSDT",
}

# HTX (Huobi) uses lowercase symbols without separator
HTX_PAIRS = {sym: sym.lower() for sym in MEXC_PAIRS}

# LBank uses lowercase with underscore before usdt: tao_usdt
LBANK_PAIRS = {
    sym: sym.lower().replace("usdt", "_usdt")
    for sym in MEXC_PAIRS
}


class BinanceClient:
    def __init__(self):
        self.data_source = "binance"
        self._s = requests.Session()
        self._s.headers.update({"User-Agent": "Mozilla/5.0 CryptoBadshah/2.0"})
        self._mcap_cache: dict = {}   # symbol -> (value, fetched_at)
        self._mcap_batch_fetched_at: float = 0
        self.last_binance_error = None
        self._mcap_ttl = 3600         # 1-hour cache — batch fetch, not per-token
        self.futures_real = True      # False when futures fell back to spot klines

    def _refresh_mcap_batch(self):
        """Fetch all market caps in one CoinGecko call to avoid rate limits."""
        now = time.time()
        if now - self._mcap_batch_fetched_at < self._mcap_ttl:
            return  # Still fresh
        try:
            all_ids   = list(set(CG_IDS.values()))
            id_to_sym = {v: k for k, v in CG_IDS.items()}
            data = self._get(f"{CG_BASE}/simple/price", {
                "ids":               ",".join(all_ids),
                "vs_currencies":     "usd",
                "include_market_cap": "true",
            })
            for cg_id, info in data.items():
                mcap = info.get("usd_market_cap")
                sym  = id_to_sym.get(cg_id)
                if sym and mcap:
                    self._mcap_cache[sym] = (mcap, now)
            self._mcap_batch_fetched_at = now
        except Exception:
            pass

    # ── Internal ─────────────────────────────────────────────────────────────

    def _get(self, url: str, params: dict = None) -> list | dict:
        r = self._s.get(url, params=params or {}, timeout=TIMEOUT)
        r.raise_for_status()
        return r.json()

    # OKX public endpoints have per-IP rate limits (funding-rate-history: 10
    # requests / 2 s). The close job reads up to 20 coins at once, so about
    # half the funding calls were refused and fell back to a mock estimate
    # (the forward log showed funding real on only 45% of coins, OI - same
    # coins, a 20 / 2 s endpoint - on 90%). OKX calls go through a small
    # semaphore and retry when OKX says "too many requests".
    _okx_slots = threading.BoundedSemaphore(4)
    OKX_RATE_CODES = ("50011", "50061")

    def _okx_get(self, url: str, params: dict = None, tries: int = 3) -> dict:
        last = None
        for k in range(tries):
            with self._okx_slots:
                try:
                    d = self._get(url, params)
                except requests.HTTPError as e:            # HTTP 429 = rate limited
                    if getattr(e.response, "status_code", None) != 429:
                        raise
                    d, last = None, e
            if d is not None and str((d or {}).get("code", "0")) not in self.OKX_RATE_CODES:
                return d
            time.sleep(0.5 * (k + 1))
        if last:
            raise last
        return d or {}

    def _parse_kline(self, k: list) -> Dict:
        return {
            "timestamp":        int(k[0]),
            "open":             float(k[1]),
            "high":             float(k[2]),
            "low":              float(k[3]),
            "close":            float(k[4]),
            "volume":           float(k[5]),
            "taker_buy_volume": float(k[9]),
        }

    # ── Binance ───────────────────────────────────────────────────────────────

    def _binance_klines(self, symbol, interval, limit) -> Optional[List[Dict]]:
        return self._binance_request(f"{SPOT_BASE}/api/v3/klines",
                                     {"symbol": symbol, "interval": interval, "limit": limit})

    def _binance_futures_klines(self, symbol, interval, limit) -> Optional[List[Dict]]:
        return self._binance_request(f"{FUTURES_BASE}/fapi/v1/klines",
                                     {"symbol": symbol, "interval": interval, "limit": limit})

    def _binance_request(self, url: str, params: dict) -> Optional[List[Dict]]:
        self.last_binance_error = None
        for attempt in range(BINANCE_RETRIES):
            try:
                data = self._get(url, params)
                return [self._parse_kline(k) for k in data]
            except Exception as e:
                self.last_binance_error = f"{type(e).__name__}: {e}"
                if attempt < BINANCE_RETRIES - 1:
                    time.sleep(0.4 * (attempt + 1))
        return None

    def binance_ping(self) -> str:
        try:
            self._get(f"{SPOT_BASE}/api/v3/ping")
            return "ok"
        except Exception as e:
            return f"error: {type(e).__name__}: {e}"

    # ── CoinGecko ─────────────────────────────────────────────────────────────

    def _cg_daily_data(self, symbol: str, days: int):
        cg_id = CG_IDS.get(symbol)
        if not cg_id:
            return None, None
        try:
            data = self._get(f"{CG_BASE}/coins/{cg_id}/market_chart",
                             {"vs_currency": "usd", "days": str(days), "interval": "daily"})
            return data.get("prices", []), data.get("total_volumes", [])
        except Exception:
            return None, None

    def _cg_intraday_data(self, symbol: str, days: int):
        """CoinGecko market_chart WITHOUT the daily-interval flag. For a 2-90 day
        window CoinGecko auto-returns HOURLY points, so grouping them yields real
        OHLC candles (a proper high/low range) instead of a flat open==close doji."""
        cg_id = CG_IDS.get(symbol)
        if not cg_id:
            return None, None
        try:
            data = self._get(f"{CG_BASE}/coins/{cg_id}/market_chart",
                             {"vs_currency": "usd", "days": str(min(days, 90))})
            return data.get("prices", []), data.get("total_volumes", [])
        except Exception:
            return None, None

    def _group_by_hours(self, prices, volumes, n_hours: int, limit: int) -> Optional[List[Dict]]:
        """Group intraday CoinGecko price points into n_hours candles with real OHLC."""
        bucket_ms = n_hours * 3600 * 1000
        vol_map: Dict[int, float] = {}
        for ts, vol in (volumes or []):
            vol_map[int(ts // bucket_ms)] = vol_map.get(int(ts // bucket_ms), 0.0) + vol
        buckets: List[dict] = []
        bucket: Optional[dict] = None
        b_idx = None
        for ts, price in sorted(prices, key=lambda x: x[0]):
            idx = int(ts // bucket_ms)
            if bucket is None or idx != b_idx:
                if bucket:
                    buckets.append(bucket)
                bucket = {"timestamp": idx * bucket_ms, "open": price, "high": price,
                          "low": price, "close": price, "volume": vol_map.get(idx, 0.0)}
                b_idx = idx
            else:
                bucket["high"]  = max(bucket["high"], price)
                bucket["low"]   = min(bucket["low"],  price)
                bucket["close"] = price
        if bucket:
            buckets.append(bucket)
        out = []
        for b in buckets[-limit:]:
            vol = round(b["volume"], 2)
            out.append({"timestamp": int(b["timestamp"]), "open": round(b["open"], 8),
                        "high": round(b["high"], 8), "low": round(b["low"], 8),
                        "close": round(b["close"], 8), "volume": vol,
                        "taker_buy_volume": round(vol * 0.5, 2)})
        return out if out else None

    def _cg_weekly_candles(self, symbol: str, limit: int = 100) -> Optional[List[Dict]]:
        prices, volumes = self._cg_daily_data(symbol, min(limit * 7 + 60, 730))
        if not prices:
            return None
        return self._group_by_week(prices, volumes, limit)

    def _cg_monthly_candles(self, symbol: str, limit: int = 24) -> Optional[List[Dict]]:
        prices, volumes = self._cg_daily_data(symbol, min(limit * 31 + 60, 730))
        if not prices:
            return None
        return self._group_by_month(prices, volumes, limit)

    def _cg_daily_as_candles(self, symbol: str, interval: str, limit: int = 100) -> Optional[List[Dict]]:
        """
        For intraday/daily requests that have no CEX candle data: fetch CoinGecko
        daily data and group it by the requested timeframe so price_roc, RSI etc.
        are computed on the correct time resolution.
        Supports: 1h, 2h, 4h, 8h, 12h, 1d (groups per N days where N < 7).
        Returns None for weekly/monthly (use dedicated methods instead).
        """
        _HOURS = {"1h": 1, "2h": 2, "4h": 4, "8h": 8, "12h": 12, "1d": 24}
        hours = _HOURS.get(interval.lower())
        if not hours:
            return None

        # Prefer HOURLY CoinGecko data (2-90 day window) so grouped candles carry
        # a real high/low range — flat open==close candles (from the daily flag)
        # render as invisible dashes and break wick/engulfing/pole detection.
        hprices, hvolumes = self._cg_intraday_data(symbol, 90)
        if hprices:
            if hours >= 24:
                return self._group_by_n_days(hprices, hvolumes, 1, limit)      # real daily OHLC
            return self._group_by_hours(hprices, hvolumes, hours, limit)        # real intraday OHLC

        # Fallback: only if hourly is unavailable, use daily points (flat candles).
        days_per_candle = hours / 24.0
        fetch_days = min(int(limit * days_per_candle) + 10, 730)
        prices, volumes = self._cg_daily_data(symbol, fetch_days)
        if not prices:
            return None
        n = max(1, int(days_per_candle))
        return self._group_by_n_days(prices, volumes, n, limit)

    # ── Kraken ────────────────────────────────────────────────────────────────

    def _kraken_weekly_candles(self, symbol: str, limit: int = 100) -> Optional[List[Dict]]:
        pair = KRAKEN_PAIRS.get(symbol)
        if not pair:
            return None
        try:
            data = self._get(f"{KRAKEN_BASE}/OHLC",
                             {"pair": pair, "interval": 10080})  # 10080 min = 1 week
            result_key = list(data.get("result", {}).keys())
            result_key = [k for k in result_key if k != "last"]
            if not result_key:
                return None
            candles = data["result"][result_key[0]]
            out = []
            for k in candles[-limit:]:
                # Kraken: [time, open, high, low, close, vwap, volume, count]
                out.append({
                    "timestamp":        int(k[0]) * 1000,
                    "open":             float(k[1]),
                    "high":             float(k[2]),
                    "low":              float(k[3]),
                    "close":            float(k[4]),
                    "volume":           float(k[6]),
                    "taker_buy_volume": float(k[6]) * 0.5,
                })
            return out if out else None
        except Exception:
            return None

    # ── Gate.io ───────────────────────────────────────────────────────────────

    def _gate_weekly_candles(self, symbol: str, limit: int = 100) -> Optional[List[Dict]]:
        pair = GATE_PAIRS.get(symbol)
        if not pair:
            return None
        try:
            # Gate.io candlestick: interval 1w = weekly
            data = self._get(f"{GATE_BASE}/spot/candlesticks",
                             {"currency_pair": pair, "interval": "1w", "limit": limit})
            out = []
            for k in data:
                # Gate.io: [timestamp, volume, close, high, low, open, ...]
                out.append({
                    "timestamp":        int(k[0]) * 1000,
                    "open":             float(k[5]),
                    "high":             float(k[3]),
                    "low":              float(k[4]),
                    "close":            float(k[2]),
                    "volume":           float(k[1]),
                    "taker_buy_volume": float(k[1]) * 0.5,
                })
            return out if out else None
        except Exception:
            return None

    # Gate.io intraday/daily candlesticks — real OHLC with deep history for alts
    # (e.g. TAO) that recently-listed CEX spot markets don't carry. Gate has no
    # 2h/12h bars, so those intervals fall through to the other sources.
    _GATE_IV = {"15m": "15m", "1h": "1h", "4h": "4h", "8h": "8h", "1d": "1d",
                "1w": "7d", "1W": "7d", "1M": "30d"}

    def _gate_candles(self, symbol: str, interval: str, limit: int = 100) -> Optional[List[Dict]]:
        pair = GATE_PAIRS.get(symbol)
        giv  = self._GATE_IV.get(interval)
        if not pair or not giv:
            return None
        try:
            data = self._get(f"{GATE_BASE}/spot/candlesticks",
                             {"currency_pair": pair, "interval": giv, "limit": min(limit, 1000)})
            out = []
            for k in data:
                # Gate.io: [timestamp, volume(quote), close, high, low, open, ...]
                out.append({
                    "timestamp":        int(k[0]) * 1000,
                    "open":             float(k[5]),
                    "high":             float(k[3]),
                    "low":              float(k[4]),
                    "close":            float(k[2]),
                    "volume":           float(k[1]),
                    "taker_buy_volume": float(k[1]) * 0.5,
                })
            out.sort(key=lambda c: c["timestamp"])
            return out[-limit:] if out else None
        except Exception:
            return None

    # ── KuCoin ────────────────────────────────────────────────────────────────

    # UTC-aligned bars for 12H+ (…utc suffix) — OKX's default 1D/1W/1M open at
    # Hong Kong 00:00 (UTC+8), which shifts every daily/weekly/monthly candle
    # 8h vs KuCoin/Binance/TradingView. The utc variants match the standard.
    _OKX_BAR_SPOT = {
        "15m": "15m", "1h": "1H", "2h": "2H", "4h": "4H", "8h": "8H",
        "12h": "12Hutc", "1d": "1Dutc", "1w": "1Wutc", "1W": "1Wutc", "1M": "1Mutc",
    }

    def _okx_candles(self, symbol: str, interval: str, limit: int = 100) -> Optional[List[Dict]]:
        inst_id = OKX_PAIRS.get(symbol)
        if not inst_id:
            return None
        bar = self._OKX_BAR_SPOT.get(interval, "1W")

        def _parse(rows):
            out = []
            for k in rows:
                vol = float(k[5])
                out.append({"timestamp": int(k[0]), "open": float(k[1]), "high": float(k[2]),
                            "low": float(k[3]), "close": float(k[4]), "volume": vol,
                            "taker_buy_volume": vol * 0.5})
            return out

        try:
            data = self._get(f"{OKX_BASE}/api/v5/market/candles",
                             {"instId": inst_id, "bar": bar, "limit": 300})
            rows = data.get("data") if isinstance(data, dict) else None
            if not rows:
                return None
            acc = _parse(rows)                       # newest-first
            # Page OLDER history so a short recent window still gets full depth —
            # /history-candles with `after` returns bars older than a timestamp.
            pages = 0
            while len(acc) < limit and pages < 6:
                oldest = min(c["timestamp"] for c in acc)
                hist = self._get(f"{OKX_BASE}/api/v5/market/history-candles",
                                 {"instId": inst_id, "bar": bar, "after": str(oldest), "limit": 100})
                hrows = hist.get("data") if isinstance(hist, dict) else None
                more = _parse(hrows) if hrows else []
                if not more:
                    break
                acc.extend(more)
                pages += 1
            seen, uniq = set(), []
            for c in sorted(acc, key=lambda c: c["timestamp"]):
                if c["timestamp"] in seen:
                    continue
                seen.add(c["timestamp"]); uniq.append(c)
            return uniq[-limit:] if uniq else None
        except Exception:
            return None

    # Bybit interval codes for kline endpoint
    _BYBIT_IV = {
        "15m": "15", "1h": "60",  "2h": "120", "4h": "240",  "8h": "480",
        "12h": "720", "1d": "D",  "1w": "W",    "1W": "W", "1M": "M",
    }

    def _bybit_candles(self, symbol: str, interval: str, limit: int = 100,
                       category: str = "spot") -> Optional[List[Dict]]:
        pair = BYBIT_PAIRS.get(symbol)
        if not pair:
            return None
        bybit_interval = self._BYBIT_IV.get(interval, "W")
        try:
            data = self._get(f"{BYBIT_BASE}/v5/market/kline", {
                "category": category,
                "symbol":   pair,
                "interval": bybit_interval,
                "limit":    min(limit, 1000),
            })
            rows = data.get("result", {}).get("list") if isinstance(data, dict) else None
            if not rows:
                return None
            out = []
            for k in reversed(rows):
                vol = float(k[5])
                out.append({
                    "timestamp":        int(k[0]),
                    "open":             float(k[1]),
                    "high":             float(k[2]),
                    "low":              float(k[3]),
                    "close":            float(k[4]),
                    "volume":           vol,
                    "taker_buy_volume": vol * 0.5,
                })
            return out[-limit:] if out else None
        except Exception:
            return None

    def _okx_futures_candles(self, symbol: str, interval: str, limit: int = 100) -> Optional[List[Dict]]:
        """OKX perpetual swap candles — instId = BTC-USDT-SWAP format."""
        spot_id = OKX_PAIRS.get(symbol)
        if not spot_id:
            return None
        inst_id = spot_id + "-SWAP"   # BTC-USDT → BTC-USDT-SWAP
        # SWAP candles: k[5] = volume in CONTRACTS (BTC: 0.01 BTC each), k[6] =
        # volCcy in the BASE coin. The coin volume is used, as every other
        # source does (Nov 2026: contracts made futures volume ~100x too big
        # for BTC - "futures 5147x spot").
        _OKX_BAR = {
            "15m": "15m", "1h": "1H", "2h": "2H", "4h": "4H",  "8h": "8H",
            "12h": "12Hutc", "1d": "1Dutc", "1w": "1Wutc", "1W": "1Wutc", "1M": "1Mutc",
        }
        bar = _OKX_BAR.get(interval, "1Wutc")
        try:
            data = self._get(f"{OKX_BASE}/api/v5/market/candles",
                             {"instId": inst_id, "bar": bar, "limit": min(limit, 300)})
            rows = data.get("data") if isinstance(data, dict) else None
            if not rows:
                return None
            out = []
            for k in reversed(rows):
                vol = float(k[6]) if len(k) > 6 and k[6] not in (None, "") else float(k[5])
                out.append({
                    "timestamp":        int(k[0]),
                    "open":             float(k[1]),
                    "high":             float(k[2]),
                    "low":              float(k[3]),
                    "close":            float(k[4]),
                    "volume":           vol,
                    "taker_buy_volume": vol * 0.5,
                })
            return out[-limit:] if out else None
        except Exception:
            return None

    # MEXC — Binance-compatible v3 API; missing 2H/8H/12H intervals
    _MEXC_IV = {
        "15m": "15m", "1h": "1h", "4h": "4h", "1d": "1d",
        "1w": "1W", "1W": "1W", "1M": "1M",
    }

    def _mexc_candles(self, symbol: str, interval: str, limit: int = 100) -> Optional[List[Dict]]:
        pair = MEXC_PAIRS.get(symbol)
        if not pair:
            return None
        iv = self._MEXC_IV.get(interval.lower())
        if not iv:
            return None
        try:
            data = self._get(f"{MEXC_BASE}/api/v3/klines",
                             {"symbol": pair, "interval": iv, "limit": min(limit, 1000)})
            if not isinstance(data, list) or not data:
                return None
            return [self._parse_kline(k) for k in data]
        except Exception:
            return None

    # HTX (Huobi) — 60min=1H, 4hour=4H, 1day, 1week; missing 2H/8H/12H
    _HTX_IV = {
        "15m": "15min", "1h": "60min", "4h": "4hour", "1d": "1day",
        "1w": "1week", "1W": "1week", "1M": "1mon",
    }

    def _htx_candles(self, symbol: str, interval: str, limit: int = 100) -> Optional[List[Dict]]:
        pair = HTX_PAIRS.get(symbol)
        if not pair:
            return None
        iv = self._HTX_IV.get(interval.lower())
        if not iv:
            return None
        try:
            data = self._get(f"{HTX_BASE}/market/history/kline",
                             {"symbol": pair, "period": iv, "size": min(limit, 2000)})
            rows = (data.get("data") or []) if isinstance(data, dict) else []
            if not rows:
                return None
            out = []
            for k in reversed(rows):   # HTX returns newest-first
                out.append({
                    "timestamp":        int(k["id"]) * 1000,
                    "open":             float(k["open"]),
                    "high":             float(k["high"]),
                    "low":              float(k["low"]),
                    "close":            float(k["close"]),
                    "volume":           float(k["vol"]),
                    "taker_buy_volume": float(k["vol"]) * 0.5,
                })
            return out[-limit:] if out else None
        except Exception:
            return None

    # LBank — supports 2H/8H/12H which most exchanges miss
    # Response format: [timestamp_ms, open, close, high, low, volume]
    _LBANK_IV = {
        "15m": "minute15", "1h": "hour1", "2h": "hour2", "4h": "hour4", "8h": "hour8",
        "12h": "hour12", "1d": "day1", "1w": "week1", "1W": "week1",
    }

    def _lbank_candles(self, symbol: str, interval: str, limit: int = 100) -> Optional[List[Dict]]:
        pair = LBANK_PAIRS.get(symbol)
        if not pair:
            return None
        iv = self._LBANK_IV.get(interval.lower())
        if not iv:
            return None
        try:
            data = self._get(f"{LBANK_BASE}/v2/kline",
                             {"symbol": pair, "size": min(limit, 2000), "type": iv})
            rows = (data.get("data") or []) if isinstance(data, dict) else []
            if not rows:
                return None
            out = []
            for k in rows:  # LBank returns oldest-first
                # LBank format: [timestamp_ms, open, close, high, low, volume]
                out.append({
                    "timestamp":        int(k[0]),
                    "open":             float(k[1]),
                    "high":             float(k[3]),
                    "low":              float(k[4]),
                    "close":            float(k[2]),
                    "volume":           float(k[5]),
                    "taker_buy_volume": float(k[5]) * 0.5,
                })
            return out[-limit:] if out else None
        except Exception:
            return None

    _KUCOIN_IV = {
        "15m": "15min", "1h": "1hour", "2h": "2hour", "4h": "4hour", "8h": "8hour",
        "12h": "12hour", "1d": "1day", "1w": "1week", "1W": "1week", "1M": "1day",
    }

    def _kucoin_candles(self, symbol: str, interval: str, limit: int = 100) -> Optional[List[Dict]]:
        pair = KUCOIN_PAIRS.get(symbol)
        if not pair:
            return None
        kc_type = self._KUCOIN_IV.get(interval.lower())
        if not kc_type:
            return None
        try:
            # KuCoin returns newest-first: [time, open, close, high, low, volume, turnover]
            data = self._get(f"{KUCOIN_BASE}/api/v1/market/candles",
                             {"type": kc_type, "symbol": pair})
            raw = (data.get("data") or []) if isinstance(data, dict) else []
            # Newest-first, so the newest `limit` candles are raw[:limit]; taking
            # raw[-limit:] would grab the OLDEST limit and drop the current one.
            out = []
            for k in reversed(raw[:limit]):
                out.append({
                    "timestamp":        int(k[0]) * 1000,
                    "open":             float(k[1]),
                    "high":             float(k[3]),
                    "low":              float(k[4]),
                    "close":            float(k[2]),
                    "volume":           float(k[5]),
                    "taker_buy_volume": float(k[5]) * 0.5,
                })
            return out if out else None
        except Exception:
            return None

    def _kucoin_weekly_candles(self, symbol: str, limit: int = 100) -> Optional[List[Dict]]:
        pair = KUCOIN_PAIRS.get(symbol)
        if not pair:
            return None
        try:
            # KuCoin: type=1week, returns newest-first [time, open, close, high, low, volume, turnover]
            data = self._get(f"{KUCOIN_BASE}/api/v1/market/candles",
                             {"type": "1week", "symbol": pair})
            raw = (data.get("data") or []) if isinstance(data, dict) else []
            # raw[:limit] = newest limit (newest-first); raw[-limit:] would drop
            # the current week and show a stale candle as the latest.
            out = []
            for k in reversed(raw[:limit]):
                out.append({
                    "timestamp":        int(k[0]) * 1000,
                    "open":             float(k[1]),
                    "high":             float(k[3]),
                    "low":              float(k[4]),
                    "close":            float(k[2]),
                    "volume":           float(k[5]),
                    "taker_buy_volume": float(k[5]) * 0.5,
                })
            return out if out else None
        except Exception:
            return None

    # ── Aggregation helpers ───────────────────────────────────────────────────

    def _group_by_week(self, prices, volumes, limit) -> List[Dict]:
        vol_map: Dict[str, float] = {}
        for ts, vol in (volumes or []):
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

        result = []
        for key in week_order:
            w   = weeks[key]
            vol = vol_map.get(key, w["close"] * 500)
            result.append({
                "timestamp": w["timestamp"], "open": round(w["open"], 8),
                "high": round(w["high"], 8), "low": round(w["low"], 8),
                "close": round(w["close"], 8), "volume": round(vol, 2),
                "taker_buy_volume": round(vol * 0.5, 2),
            })
        return result[-limit:]

    def _group_by_month(self, prices, volumes, limit) -> List[Dict]:
        vol_map: Dict[str, float] = {}
        for ts, vol in (volumes or []):
            dt  = datetime.fromtimestamp(ts / 1000, tz=timezone.utc)
            key = f"{dt.year}-{dt.month:02d}"
            vol_map[key] = vol_map.get(key, 0.0) + vol

        months: Dict[str, dict] = {}
        month_order: List[str] = []
        for ts, price in prices:
            dt  = datetime.fromtimestamp(ts / 1000, tz=timezone.utc)
            key = f"{dt.year}-{dt.month:02d}"
            if key not in months:
                start = datetime(dt.year, dt.month, 1, tzinfo=timezone.utc)
                months[key] = {"timestamp": int(start.timestamp() * 1000),
                               "open": price, "high": price, "low": price, "close": price}
                month_order.append(key)
            else:
                months[key]["high"]  = max(months[key]["high"],  price)
                months[key]["low"]   = min(months[key]["low"],   price)
                months[key]["close"] = price

        result = []
        for key in month_order:
            m   = months[key]
            vol = vol_map.get(key, m["close"] * 2000)
            result.append({
                "timestamp": m["timestamp"], "open": round(m["open"], 8),
                "high": round(m["high"], 8), "low": round(m["low"], 8),
                "close": round(m["close"], 8), "volume": round(vol, 2),
                "taker_buy_volume": round(vol * 0.5, 2),
            })
        return result[-limit:]

    def _group_by_n_days(self, prices, volumes, n: int, limit: int) -> List[Dict]:
        """Group daily CoinGecko data into n-day candles."""
        vol_map: Dict[int, float] = {}
        for ts, vol in (volumes or []):
            day_idx = int(ts / 1000 / 86400)
            vol_map[day_idx] = vol_map.get(day_idx, 0.0) + vol

        # Sort price points by timestamp
        sorted_prices = sorted(prices, key=lambda x: x[0])
        buckets: List[dict] = []
        bucket: Optional[dict] = None
        bucket_start_idx = 0

        for ts, price in sorted_prices:
            day_idx = int(ts / 1000 / 86400)
            candle_idx = day_idx // n
            if bucket is None or candle_idx != bucket_start_idx:
                if bucket:
                    buckets.append(bucket)
                bucket = {"timestamp": ts, "open": price, "high": price,
                          "low": price, "close": price, "volume": 0.0}
                bucket_start_idx = candle_idx
            else:
                bucket["high"]  = max(bucket["high"], price)
                bucket["low"]   = min(bucket["low"],  price)
                bucket["close"] = price
            bucket["volume"] += vol_map.get(day_idx, 0.0)

        if bucket:
            buckets.append(bucket)

        result = []
        for b in buckets[-limit:]:
            vol = round(b["volume"], 2)
            result.append({
                "timestamp":        int(b["timestamp"]),
                "open":             round(b["open"],  8),
                "high":             round(b["high"],  8),
                "low":              round(b["low"],   8),
                "close":            round(b["close"], 8),
                "volume":           vol,
                "taker_buy_volume": round(vol * 0.5, 2),
            })
        return result if result else None

    # ── Public interface ──────────────────────────────────────────────────────

    def _spot_klines_sourced(self, symbol: str, interval: str, limit: int = 100):
        """Like get_spot_klines but returns (candles, source) so the source is
        captured ATOMICALLY with the fetch — the shared self.data_source attribute
        can be overwritten by another worker between a call and a separate read."""
        is_monthly = (interval == "1M")
        is_weekly  = (interval in ("1w", "1W"))
        # Weekly/monthly fallback sources return weekly candles regardless of the
        # requested interval — only use them when a weekly/monthly view is intended.
        # For intraday/daily intervals, stop at Bybit to avoid silently serving
        # weekly data as if it were 2H/4H/1D data (causes wrong ROC, RSI, etc.)
        use_weekly_fallbacks = is_weekly or is_monthly

        # Reject results with too few candles — some exchanges return only a handful
        # of rows for recently-listed tokens, which breaks every indicator.
        # Ichimoku needs 52 candles; require at least 26 for intraday/daily so
        # SuperTrend/BB/RSI can compute. Use 3 for weekly/monthly (sparse by nature).
        # Cap the minimum by the requested limit — a caller asking for 5 candles
        # can never satisfy ">= 26", which would reject every real source and
        # fall through to the last-resort/demo data.
        _floor = min(3 if use_weekly_fallbacks else 26, max(1, limit))

        # "Rich" = enough history to stop searching immediately. Some exchanges
        # return only a few recent bars for a recently-listed instrument (e.g.
        # OKX's TAO/USDT spot has only ~26 daily candles) while others carry the
        # full multi-year history. Accepting the FIRST source that merely clears
        # the low floor would LOCK us onto that thin window and hide the deeper
        # data — so we keep the RICHEST result across sources and only stop early
        # once a source is genuinely rich. Applies to intraday too (previously it
        # stopped at the first source clearing 26, which pinned young-on-one-
        # exchange tokens like TAO to a thin, "not tradeable" window).
        _rich = min(60, max(1, limit)) if use_weekly_fallbacks else min(200, max(1, limit))

        _best_r: Optional[List[Dict]] = None
        _best_src: Optional[str] = None

        def _blen(r):
            return len(r) if r else 0

        def _consider(r, name):
            """Track the richest result; return True when it's rich enough to stop."""
            nonlocal _best_r, _best_src
            if _blen(r) > _blen(_best_r):
                _best_r, _best_src = r, name
            return _blen(r) >= _rich

        # Always try each source in order — never skip based on shared state
        for _fn, _name in (
            (self._binance_klines, "binance"),
            (self._okx_candles,    "okx"),
            (self._bybit_candles,  "bybit"),
            (self._gate_candles,   "gateio"),
            (self._kucoin_candles, "kucoin"),
            (self._mexc_candles,   "mexc"),
            (self._htx_candles,    "htx"),
            (self._lbank_candles,  "lbank"),
        ):
            try:
                _r = _fn(symbol, interval, limit)
            except Exception:
                _r = None
            if _consider(_r, _name):
                self.data_source = _name
                return _best_r[-limit:], _name

        if use_weekly_fallbacks:
            for _r, _name in (
                (self._kucoin_weekly_candles(symbol, limit), "kucoin"),
                (self._gate_weekly_candles(symbol, limit),   "gateio"),
                ((self._cg_monthly_candles(symbol, limit) if is_monthly
                  else self._cg_weekly_candles(symbol, limit)), "coingecko"),
                (self._kraken_weekly_candles(symbol, limit), "kraken"),
            ):
                if _consider(_r, _name):
                    self.data_source = _name
                    return _best_r[-limit:], _name
        else:
            # For intraday: try the single next-larger interval on each exchange.
            # Stops at one step up (2H→4H, 4H→8H, etc.) to keep latency bounded —
            # chaining through all intervals caused 15s×12 call timeouts on Vercel.
            # Only reach for the WRONG-interval next step when we have NOTHING
            # usable — never serve 2H data as 1D once a real (floor-clearing)
            # result exists. CoinGecko below is the CORRECT interval and may still
            # enrich a thin result.
            _NEXT_IV = {"1h": "2h", "2h": "4h", "4h": "8h", "8h": "12h", "12h": "1d"}
            next_iv  = _NEXT_IV.get(interval.lower())
            if next_iv and _blen(_best_r) < _floor:
                result = self._binance_klines(symbol, next_iv, limit)
                if _consider(result, "binance"):
                    self.data_source = "binance"
                    return _best_r[-limit:], "binance"
                result = self._okx_candles(symbol, next_iv, limit)
                if _consider(result, "okx"):
                    self.data_source = "okx"
                    return _best_r[-limit:], "okx"
                result = self._bybit_candles(symbol, next_iv, limit)
                if _consider(result, "bybit"):
                    self.data_source = "bybit"
                    return _best_r[-limit:], "bybit"

            # CoinGecko intraday is APPROXIMATED — built from periodic price
            # SNAPSHOTS, not true tick OHLC, so its candles have thin bodies and
            # erratic wicks (they don't match a real exchange chart). Use it ONLY
            # when no exchange returned a usable real-OHLC result, so real candles
            # are always preferred even when an exchange has fewer bars than
            # CoinGecko's longer synthetic history.
            if _blen(_best_r) < _floor:
                result = self._cg_daily_as_candles(symbol, interval, limit)
                if _consider(result, "coingecko"):
                    self.data_source = "coingecko"
                    return _best_r[-limit:], "coingecko"

        # Nothing was "rich", but a thin real result still beats synthetic data
        # (e.g. a genuinely young token with only a handful of weekly bars). Return
        # the deepest history we found as long as it clears the absolute floor.
        if _blen(_best_r) >= _floor:
            self.data_source = _best_src
            return _best_r[-limit:], _best_src

        self.data_source = "demo"
        from mock_data import mock_spot_klines
        return mock_spot_klines(symbol, interval, limit), "demo"

    def get_spot_klines(self, symbol: str, interval: str, limit: int = 100) -> List[Dict]:
        res, _src = self._spot_klines_sourced(symbol, interval, limit)
        return res

    def get_spot_klines_sourced(self, symbol: str, interval: str, limit: int = 100):
        """(candles, source) with the source captured atomically — use this when a
        decision must know whether the candles are real or demo/synthetic."""
        return self._spot_klines_sourced(symbol, interval, limit)

    def get_current_price(self, symbol: str) -> Optional[float]:
        """
        Lightweight current price fetch — uses ticker endpoints, never falls back
        to weekly/monthly candles. Used by /api/prices so live rec card prices
        are always accurate regardless of which exchange serves the data.
        """
        # 1. Binance spot ticker (fastest)
        try:
            data = self._get(f"{SPOT_BASE}/api/v3/ticker/price", {"symbol": symbol})
            price = float(data.get("price", 0))
            if price > 0:
                return price
        except Exception:
            pass

        # 2. OKX ticker
        try:
            inst = symbol.replace("USDT", "-USDT")
            data = self._get(f"{OKX_BASE}/api/v5/market/ticker", {"instId": inst})
            price = float((data.get("data") or [{}])[0].get("last", 0))
            if price > 0:
                return price
        except Exception:
            pass

        # 3. Bybit ticker
        try:
            data = self._get(f"{BYBIT_BASE}/v5/market/tickers",
                             {"category": "spot", "symbol": symbol})
            price = float(((data.get("result") or {}).get("list") or [{}])[0].get("lastPrice", 0))
            if price > 0:
                return price
        except Exception:
            pass

        # 4. CoinGecko simple price (last resort — no weekly candle confusion)
        try:
            cg_id = CG_IDS.get(symbol)
            if cg_id:
                data  = self._get(f"{CG_BASE}/simple/price",
                                  {"ids": cg_id, "vs_currencies": "usd"})
                price = float((data.get(cg_id) or {}).get("usd", 0))
                if price > 0:
                    return price
        except Exception:
            pass

        return None

    def get_futures_klines(self, symbol: str, interval: str, limit: int = 100) -> List[Dict]:
        is_weekly  = (interval in ("1w", "1W", "1M"))
        # Capped by requested limit — see get_spot_klines for rationale
        _min_f = min(3 if is_weekly else 26, max(1, limit))

        def _ok(r):
            return bool(r) and len(r) >= _min_f

        # 1. Binance perpetual futures
        result = self._binance_futures_klines(symbol, interval, limit)
        if _ok(result):
            self.futures_real = True
            return result

        # 2. Bybit linear perpetuals (USDT-margined)
        result = self._bybit_candles(symbol, interval, limit, category="linear")
        if _ok(result):
            self.futures_real = True
            return result

        # 3. OKX perpetual swaps (BTC-USDT-SWAP)
        result = self._okx_futures_candles(symbol, interval, limit)
        if _ok(result):
            self.futures_real = True
            return result

        # 4. Fall back to spot candles — flag so callers skip futures-only metrics
        self.futures_real = False
        current_source = self.data_source
        result = self.get_spot_klines(symbol, interval, limit)
        self.data_source = current_source
        return result

    _funding_cache: Dict[str, tuple] = {}
    FUNDING_TTL_S = 600      # one number for every timeframe; changes every few hours

    def get_funding_rate(self, symbol: str, limit: int = 10, try_binance: bool = True) -> Dict:
        hit = self._funding_cache.get((symbol, limit))
        if hit and time.time() - hit[1] < self.FUNDING_TTL_S:
            return dict(hit[0])
        got = self._funding_rate_live(symbol, limit, try_binance)
        if got.get("source") != "mock":
            self._funding_cache[(symbol, limit)] = (dict(got), time.time())
        return got

    def get_binance_funding(self, symbol: str, limit: int = 10) -> Optional[Dict]:
        """Binance futures funding only, or None when Binance is unreachable
        (geo-blocked) or doesn't list the coin. Lets callers put Binance ahead
        of CoinGlass without paying for an OKX read they would throw away."""
        hit = self._funding_cache.get((symbol, limit))
        if hit and time.time() - hit[1] < self.FUNDING_TTL_S:
            return dict(hit[0]) if hit[0].get("source") == "binance" else None
        got = self._binance_funding(symbol, limit)
        if got:
            self._funding_cache[(symbol, limit)] = (dict(got), time.time())
        return got

    def _binance_funding(self, symbol: str, limit: int = 10) -> Optional[Dict]:
        try:
            data = self._get(f"{FUTURES_BASE}/fapi/v1/fundingRate",
                             {"symbol": symbol, "limit": limit})
            if data:
                rates = [float(d["fundingRate"]) * 100 for d in data]
                interval_hours = infer_funding_interval_hours(
                    d["fundingTime"] for d in data)
                cur = round(rates[-1], 4)
                return {
                    "current": cur,                                   # raw per-interval rate
                    "current_8h": normalize_funding_8h(cur, interval_hours),
                    "interval_hours": interval_hours,
                    "average": round(sum(rates) / len(rates), 4),
                    "history": [{"timestamp": int(d["fundingTime"]),
                                 "rate": round(float(d["fundingRate"]) * 100, 4)}
                                for d in data],
                    "source": "binance",
                }
        except Exception:
            pass
        return None

    def _funding_rate_live(self, symbol: str, limit: int = 10, try_binance: bool = True) -> Dict:
        got = self._binance_funding(symbol, limit) if try_binance else None
        if got:
            return got
        # Fallback: OKX perpetual funding history (Binance futures is geo-
        # blocked from some server regions; OKX serves the same perps).
        try:
            got = self._okx_funding(symbol, limit)
            if got:
                return got
        except Exception:
            pass
        from mock_data import mock_funding_rate
        return {**mock_funding_rate(symbol, limit), "source": "mock"}

    def _okx_funding(self, symbol: str, limit: int = 10) -> Optional[Dict]:
        base = symbol[:-4] if symbol.endswith("USDT") else symbol
        d = self._okx_get(f"{OKX_BASE}/api/v5/public/funding-rate-history",
                          {"instId": f"{base}-USDT-SWAP", "limit": limit})
        rows = sorted(((d or {}).get("data") or []), key=lambda r: int(r["fundingTime"]))
        if not rows:
            return None
        rates = [float(r.get("realizedRate") or r["fundingRate"]) * 100 for r in rows]
        interval_hours = infer_funding_interval_hours(int(r["fundingTime"]) for r in rows)
        cur = round(rates[-1], 4)
        return {"current": cur, "current_8h": normalize_funding_8h(cur, interval_hours),
                "interval_hours": interval_hours,
                "average": round(sum(rates) / len(rates), 4),
                "history": [{"timestamp": int(r["fundingTime"]), "rate": round(x, 4)}
                            for r, x in zip(rows, rates)],
                "source": "okx"}

    # OI history granularity per request timeframe: intraday TFs get HOURLY
    # OI bars (so "OI rising while price falls" is visible on the TF you
    # trade), daily+ gets daily bars. (bar period, bars to keep, bars ≈ 5
    # candles of the TF for the change window)
    _OI_TF = {
        "1H":  ("1H", 48, 5),   "2H": ("1H", 60, 10),
        "4H":  ("1H", 96, 20),  "8H": ("1H", 120, 40), "12H": ("1H", 120, 60),
        "1D":  ("1D", 30, 5),   "1W": ("1D", 60, 35),
        "2W":  ("1D", 60, 60),  "3W": ("1D", 60, 60),  "1M":  ("1D", 60, 60),
    }

    def get_binance_open_interest(self, symbol: str, timeframe: str = "1D") -> Optional[Dict]:
        """Binance futures open interest in USD, with history on the same bars
        and change window as the OKX read (hourly for intraday TFs, daily for
        1D+). None when Binance is unreachable (geo-blocked) or doesn't list
        the coin, so callers can fall through to CoinGlass / OKX."""
        period, keep, win = self._OI_TF.get(timeframe, ("1D", 30, 5))
        try:
            cur_coins = float(self._get(f"{FUTURES_BASE}/fapi/v1/openInterest",
                                        {"symbol": symbol})["openInterest"])
            mark = float(self._get(f"{FUTURES_BASE}/fapi/v1/premiumIndex",
                                   {"symbol": symbol})["markPrice"])
            oi_usd = cur_coins * mark
            if oi_usd <= 0:
                return None
            history, chg = [], 0.0
            try:
                hist = self._get(f"{FUTURES_BASE}/futures/data/openInterestHist",
                                 {"symbol": symbol, "period": period.lower(), "limit": keep})
                # sumOpenInterestValue is already USD (sumOpenInterest is coins)
                history = sorted(({"timestamp": int(d["timestamp"]),
                                   "oi": float(d.get("sumOpenInterestValue") or 0)}
                                  for d in (hist or [])), key=lambda r: r["timestamp"])[-keep:]
                ref = history[-(win + 1)] if len(history) > win else (history[0] if history else None)
                if ref and ref["oi"] > 0:
                    chg = (history[-1]["oi"] - ref["oi"]) / ref["oi"] * 100
            except Exception:
                pass
            return {"value": round(oi_usd, 2), "change_pct": round(chg, 2),
                    "history": history, "source": "binance",
                    "period": period, "window_bars": win}
        except Exception:
            return None

    def get_open_interest(self, symbol: str, timeframe: str = "1D",
                          try_binance: bool = True) -> Dict:
        """Open interest in USD with history matched to the request timeframe.
        Binance futures first whenever it answers, then OKX (works where
        Binance is geo-blocked and covers alts like TAO that Binance may not
        list). Only when every live source fails do we return a mock estimate
        (flagged source='mock'). change_pct is measured over ~5 candles of the
        request TF so it lines up with the price move the signal engine
        compares it against. try_binance=False skips Binance when the caller
        already tried it."""
        if try_binance:
            got = self.get_binance_open_interest(symbol, timeframe)
            if got:
                return got
        base = symbol[:-4] if symbol.endswith("USDT") else symbol
        period, keep, win = self._OI_TF.get(timeframe, ("1D", 30, 5))

        # ── OKX perpetual OI in USD ────────────────────────────────
        try:
            d = self._get(f"{OKX_BASE}/api/v5/public/open-interest",
                          {"instId": f"{base}-USDT-SWAP"})
            rows = (d or {}).get("data") or []
            oi_usd = float(rows[0].get("oiUsd") or 0) if rows else 0.0
            if oi_usd > 0:
                history, chg = [], 0.0
                try:
                    h = self._get(f"{OKX_BASE}/api/v5/rubik/stat/contracts/open-interest-volume",
                                  {"ccy": base, "period": period})
                    hrows = sorted(((h or {}).get("data") or []), key=lambda r: int(r[0]))[-keep:]
                    history = [{"timestamp": int(r[0]), "oi": float(r[1])} for r in hrows]
                    ref = history[-(win + 1)] if len(history) > win else (history[0] if history else None)
                    if ref and ref["oi"] > 0:
                        chg = (history[-1]["oi"] - ref["oi"]) / ref["oi"] * 100
                except Exception:
                    pass
                return {"value": round(oi_usd, 2), "change_pct": round(chg, 2),
                        "history": history, "source": "okx",
                        "period": period, "window_bars": win}
        except Exception:
            pass

        # ── Last resort: mock estimate (no live perp data reachable) ────────
        from mock_data import mock_open_interest
        m = mock_open_interest(symbol)
        m["source"] = "mock"
        return m

    def get_liquidations(self, symbol: str) -> Dict:
        try:
            data   = self._get(f"{FUTURES_BASE}/fapi/v1/allForceOrders",
                               {"symbol": symbol, "limit": 100})
            longs  = sum(float(d["origQty"]) * float(d["price"])
                         for d in data if d.get("side") == "SELL")
            shorts = sum(float(d["origQty"]) * float(d["price"])
                         for d in data if d.get("side") == "BUY")
            return {
                "longs_liquidated": round(longs, 2),
                "shorts_liquidated": round(shorts, 2),
                "total": round(longs + shorts, 2),
                "recent": [{"side": "LONG" if d.get("side") == "SELL" else "SHORT",
                            "qty": float(d["origQty"]), "price": float(d["price"]),
                            "timestamp": int(d["time"])} for d in data[:20]],
                "source": "binance",
            }
        except Exception:
            pass
        # Fallback: OKX's public liquidation feed (keyless, reachable where
        # Binance futures is geo-blocked - which is every request from the US
        # servers, so this is the live source in practice).
        try:
            got = self._okx_liquidations(symbol)
            if got:
                return got
        except Exception:
            pass
        from mock_data import mock_liquidations
        return {**mock_liquidations(symbol), "source": "mock"}

    _okx_ctval: Dict[str, float] = {}
    _okx_ctval_at = 0.0

    def _okx_contract_value(self, inst_id: str) -> Optional[float]:
        """Coins per contract of an OKX USDT swap (ctVal), from the instrument
        list - one call for all swaps, refreshed daily."""
        if not self._okx_ctval or time.time() - self._okx_ctval_at > 86_400:
            d = self._okx_get(f"{OKX_BASE}/api/v5/public/instruments", {"instType": "SWAP"})
            vals = {}
            for r in (d or {}).get("data") or []:
                try:
                    vals[r["instId"]] = float(r["ctVal"])
                except (KeyError, TypeError, ValueError):
                    continue
            if vals:
                type(self)._okx_ctval = vals
                type(self)._okx_ctval_at = time.time()
        return self._okx_ctval.get(inst_id)

    def _okx_liquidations(self, symbol: str, hours: int = 24) -> Optional[Dict]:
        """Filled liquidations of the coin's OKX USDT swap over the last
        `hours`, in USD: a long liquidated is a forced SELL (posSide long)."""
        base = symbol[:-4] if symbol.endswith("USDT") else symbol
        inst = f"{base}-USDT-SWAP"
        ct = self._okx_contract_value(inst)
        if not ct:
            return None
        d = self._okx_get(f"{OKX_BASE}/api/v5/public/liquidation-orders",
                          {"instType": "SWAP", "uly": f"{base}-USDT", "state": "filled", "limit": 100})
        rows = (d or {}).get("data")
        if rows is None:
            return None
        since = (time.time() - hours * 3600) * 1000
        longs = shorts = 0.0
        recent = []
        for block in rows or []:
            for x in block.get("details") or []:
                try:
                    ts = int(x["ts"])
                    px, sz = float(x["bkPx"]), float(x["sz"])
                except (KeyError, TypeError, ValueError):
                    continue
                if ts < since:
                    continue
                usd = sz * ct * px
                is_long = (x.get("posSide") == "long") or (x.get("posSide") in (None, "", "net")
                                                          and x.get("side") == "sell")
                if is_long:
                    longs += usd
                else:
                    shorts += usd
                recent.append({"side": "LONG" if is_long else "SHORT", "qty": round(sz * ct, 8),
                               "price": px, "value": round(usd, 2), "timestamp": ts})
        recent.sort(key=lambda r: r["timestamp"], reverse=True)
        return {"longs_liquidated": round(longs, 2), "shorts_liquidated": round(shorts, 2),
                "total": round(longs + shorts, 2), "recent": recent[:20],
                "window_hours": hours, "source": "okx"}

    def get_long_short_ratio(self, symbol: str) -> Dict:
        """Aggregated long/short ratio — fetches Binance, Bybit, OKX in parallel
        and averages long_pct across all exchanges that respond."""
        import concurrent.futures as _cf

        results = []  # list of (long_pct, short_pct, exchange_name)

        def _binance():
            data = self._get(f"{FUTURES_BASE}/futures/data/globalLongShortAccountRatio",
                             {"symbol": symbol, "period": "1h", "limit": 1})
            if data:
                d = data[-1] if isinstance(data, list) else data
                lp = float(d["longAccount"]) * 100
                sp = float(d["shortAccount"]) * 100
                return lp, sp, "binance"
            return None

        def _bybit():
            bybit_sym = BYBIT_PAIRS.get(symbol)
            if not bybit_sym:
                return None
            data = self._get(f"{BYBIT_BASE}/v5/market/account-ratio", {
                "category": "linear", "symbol": bybit_sym, "period": "1h", "limit": 1,
            })
            rows = (data or {}).get("result", {}).get("list", [])
            if rows:
                d = rows[0]
                buy  = float(d.get("buyRatio",  0))
                sell = float(d.get("sellRatio", 0))
                total = buy + sell or 1
                return round(buy / total * 100, 2), round(sell / total * 100, 2), "bybit"
            return None

        def _okx():
            okx_base = symbol.replace("USDT", "")
            data = self._get(f"{OKX_BASE}/api/v5/rubik/stat/contracts/long-short-account-ratio", {
                "ccy": okx_base, "period": "1H",
            })
            rows = (data or {}).get("data", [])
            if rows:
                ratio = float(rows[0][1])
                if ratio > 0:
                    lp = round(ratio / (1 + ratio) * 100, 2)
                    return lp, round(100 - lp, 2), "okx"
            return None

        with _cf.ThreadPoolExecutor(max_workers=3) as ex:
            for fut in _cf.as_completed([ex.submit(f) for f in (_binance, _bybit, _okx)]):
                try:
                    r = fut.result()
                    if r:
                        results.append(r)
                except Exception:
                    pass

        if not results:
            return {}

        avg_long  = round(sum(r[0] for r in results) / len(results), 2)
        avg_short = round(100 - avg_long, 2)
        # ratio None (not 0) when shorts round to 0 — a 0 would read as
        # "crowd heavily short → contrarian long", the exact inverse of a
        # ~100%-long crowd. None makes the L/S block skip instead.
        avg_ratio = round(avg_long / avg_short, 4) if avg_short else None
        return {
            "ratio":     avg_ratio,
            "long_pct":  avg_long,
            "short_pct": avg_short,
            "sources":   [r[2] for r in results],
            "exchange_count": len(results),
        }

    def get_market_cap(self, symbol: str) -> Optional[float]:
        return self._get_market_cap(symbol)

    def _get_market_cap(self, symbol: str) -> Optional[float]:
        # Refresh the whole batch if stale (one call covers all tokens)
        self._refresh_mcap_batch()
        cached = self._mcap_cache.get(symbol)
        if cached:
            return cached[0]
        # CoinGecko unavailable — use hardcoded approximate fallback for tier classification
        return MCAP_FALLBACK.get(symbol)

    def get_order_book_walls(self, symbol: str, market_cap: Optional[float] = None) -> Dict:
        """
        Largest bid/ask walls from the futures order book.
        Clusters price levels into 0.1% buckets, then sizes each wall
        relative to the coin's live market cap so impact is comparable
        across coins (BTC vs ONDO, etc.).
        """
        def build_walls(bids, asks):
            if not bids or not asks:
                return {}

            current     = bids[0][0]
            bucket_pct  = 0.001          # 0.1% buckets for fine clustering
            bucket_size = current * bucket_pct
            zone_size   = current * 0.005  # 0.5% zones for grouping nearby walls

            mcap = market_cap if market_cap is not None else self._get_market_cap(symbol)

            def cluster_side(orders, top_n=5):
                """Cluster into 0.1% buckets, merge into 0.5% zones, return top N by USD."""
                buckets: Dict[float, dict] = {}
                for price, qty in orders:
                    key = round(round(price / bucket_size) * bucket_size, 8)
                    if key not in buckets:
                        buckets[key] = {"price": key, "qty": 0.0, "usd": 0.0}
                    buckets[key]["qty"] += qty
                    buckets[key]["usd"] += price * qty

                # Merge adjacent buckets within 0.5% into zones
                sorted_prices = sorted(buckets.keys())
                zones = []
                for p in sorted_prices:
                    b = buckets[p]
                    if zones and abs(p - zones[-1]["price"]) <= zone_size:
                        zones[-1]["usd"] += b["usd"]
                        zones[-1]["qty"] += b["qty"]
                        # Keep price of heaviest bucket in zone
                        if b["usd"] > zones[-1]["_peak_usd"]:
                            zones[-1]["price"]     = b["price"]
                            zones[-1]["_peak_usd"] = b["usd"]
                    else:
                        zones.append({"price": b["price"], "qty": b["qty"],
                                      "usd": b["usd"], "_peak_usd": b["usd"]})

                zones.sort(key=lambda x: x["usd"], reverse=True)
                return zones[:top_n]

            def air_pocket(zones, side):
                """Largest price gap between consecutive wall zones within 5% of current."""
                limit = current * (0.95 if side == "bid" else 1.05)
                nearby = [z for z in sorted(zones, key=lambda x: x["price"])
                          if (side == "bid" and z["price"] >= limit) or
                             (side == "ask" and z["price"] <= limit)]
                if len(nearby) < 2:
                    return None
                max_gap = 0.0
                gap_info = None
                for i in range(len(nearby) - 1):
                    gap = abs(nearby[i+1]["price"] - nearby[i]["price"])
                    gap_pct = gap / current * 100
                    if gap_pct > max_gap:
                        max_gap = gap_pct
                        gap_info = {
                            "gap_pct":    round(gap_pct, 2),
                            "price_from": round(nearby[i]["price"],   8),
                            "price_to":   round(nearby[i+1]["price"], 8),
                        }
                return gap_info if (gap_info and gap_info["gap_pct"] >= 1.5) else None

            def wall_dict(w):
                dist_pct = (w["price"] - current) / current * 100
                mcap_pct = round(w["usd"] / mcap * 100, 6) if mcap else None
                if mcap_pct is None:          sig = None
                elif mcap_pct >= 0.01:        sig = "high"
                elif mcap_pct >= 0.001:       sig = "medium"
                else:                         sig = "low"
                abs_dist = abs(dist_pct)
                if abs_dist < 1.0:            dist_label = "Immediate"
                elif abs_dist < 3.0:          dist_label = "Near"
                else:                         dist_label = "Far"
                return {
                    "price":        w["price"],
                    "qty":          round(w["qty"], 4),
                    "usd_value":    round(w["usd"], 2),
                    "distance_pct": round(dist_pct, 3),
                    "dist_label":   dist_label,
                    "mcap_pct":     mcap_pct,
                    "significance": sig,
                }

            bid_zones = cluster_side(bids)
            ask_zones = cluster_side(asks)

            # All clustered buckets for air pocket detection
            all_bid_buckets: Dict[float, dict] = {}
            for price, qty in bids:
                key = round(round(price / bucket_size) * bucket_size, 8)
                if key not in all_bid_buckets:
                    all_bid_buckets[key] = {"price": key, "qty": 0.0, "usd": 0.0}
                all_bid_buckets[key]["qty"] += qty
                all_bid_buckets[key]["usd"] += price * qty
            all_ask_buckets: Dict[float, dict] = {}
            for price, qty in asks:
                key = round(round(price / bucket_size) * bucket_size, 8)
                if key not in all_ask_buckets:
                    all_ask_buckets[key] = {"price": key, "qty": 0.0, "usd": 0.0}
                all_ask_buckets[key]["qty"] += qty
                all_ask_buckets[key]["usd"] += price * qty

            near_bids = [(p, q) for p, q in bids if p >= current * 0.98]
            near_asks = [(p, q) for p, q in asks if p <= current * 1.02]
            bid_usd   = sum(p * q for p, q in near_bids)
            ask_usd   = sum(p * q for p, q in near_asks)

            # Imbalance signal
            ratio = bid_usd / (ask_usd + 1e-9)
            if   ratio >= 2.0:  imbalance = "strong_bid"
            elif ratio >= 1.5:  imbalance = "bid_heavy"
            elif ratio <= 0.5:  imbalance = "strong_ask"
            elif ratio <= 0.67: imbalance = "ask_heavy"
            else:               imbalance = "balanced"

            top_bids = [wall_dict(z) for z in bid_zones]
            top_asks = [wall_dict(z) for z in ask_zones]

            return {
                "biggest_bid":      top_bids[0] if top_bids else None,
                "biggest_ask":      top_asks[0] if top_asks else None,
                "top_bids":         top_bids,
                "top_asks":         top_asks,
                "bid_ask_ratio":    round(ratio, 3),
                "imbalance":        imbalance,
                "near_bid_usd":     round(bid_usd, 2),
                "near_ask_usd":     round(ask_usd, 2),
                "air_pocket_below": air_pocket(list(all_bid_buckets.values()), "bid"),
                "air_pocket_above": air_pocket(list(all_ask_buckets.values()), "ask"),
                "current_price":    current,
                "market_cap":       round(mcap, 0) if mcap else None,
            }

        import concurrent.futures as _cf

        def _fetch_binance_futures():
            data = self._get(f"{FUTURES_BASE}/fapi/v1/depth", {"symbol": symbol, "limit": 1000})
            bids = [(float(p), float(q)) for p, q in data.get("bids", [])]
            asks = [(float(p), float(q)) for p, q in data.get("asks", [])]
            return bids, asks, "binance_futures"

        def _fetch_binance_spot():
            data = self._get(f"{SPOT_BASE}/api/v3/depth", {"symbol": symbol, "limit": 1000})
            bids = [(float(p), float(q)) for p, q in data.get("bids", [])]
            asks = [(float(p), float(q)) for p, q in data.get("asks", [])]
            return bids, asks, "binance"

        def _fetch_okx():
            inst_id = OKX_PAIRS.get(symbol)
            if not inst_id:
                return [], [], "okx"
            data = self._get(f"{OKX_BASE}/api/v5/market/books", {"instId": inst_id, "sz": "400"})
            book = (data.get("data") or [{}])[0]
            bids = [(float(p), float(q)) for p, q, *_ in book.get("bids", [])]
            asks = [(float(p), float(q)) for p, q, *_ in book.get("asks", [])]
            return bids, asks, "okx"

        def _fetch_bybit():
            pair = BYBIT_PAIRS.get(symbol)
            if not pair:
                return [], [], "bybit"
            data = self._get(f"{BYBIT_BASE}/v5/market/orderbook",
                             {"category": "linear", "symbol": pair, "limit": 200})
            result = (data.get("result") or {}) if isinstance(data, dict) else {}
            bids = [(float(p), float(q)) for p, q in result.get("b", [])]
            asks = [(float(p), float(q)) for p, q in result.get("a", [])]
            return bids, asks, "bybit"

        def _fetch_kucoin():
            pair = KUCOIN_PAIRS.get(symbol)
            if not pair:
                return [], [], "kucoin"
            data = self._get(f"{KUCOIN_BASE}/api/v1/market/orderbook/level2_100", {"symbol": pair})
            book = (data.get("data") or {}) if isinstance(data, dict) else {}
            bids = [(float(p), float(q)) for p, q in book.get("bids", [])]
            asks = [(float(p), float(q)) for p, q in book.get("asks", [])]
            return bids, asks, "kucoin"

        def _fetch_gate():
            pair = GATE_PAIRS.get(symbol)
            if not pair:
                return [], [], "gateio"
            data = self._get(f"{GATE_BASE}/spot/order_book", {"currency_pair": pair, "limit": 100})
            bids = [(float(p), float(q)) for p, q in data.get("bids", [])]
            asks = [(float(p), float(q)) for p, q in data.get("asks", [])]
            return bids, asks, "gateio"

        # Fetch all exchanges in parallel and aggregate
        fetchers = [_fetch_binance_futures, _fetch_binance_spot, _fetch_okx,
                    _fetch_bybit, _fetch_kucoin, _fetch_gate]
        all_bids, all_asks, sources = [], [], []
        with _cf.ThreadPoolExecutor(max_workers=6) as ex:
            futs = [ex.submit(fn) for fn in fetchers]
            for fut in _cf.as_completed(futs):
                try:
                    b, a, src = fut.result()
                    if b or a:
                        all_bids.extend(b)
                        all_asks.extend(a)
                        sources.append(src)
                except Exception:
                    pass

        if all_bids or all_asks:
            walls = build_walls(all_bids, all_asks)
            if walls:
                walls["source"] = "aggregated:" + "+".join(sorted(sources))
                walls["exchange_count"] = len(sources)
                return walls

        return {}

    @staticmethod
    def aggregate_candles(candles: List[Dict], n: int) -> List[Dict]:
        if not candles or n < 2:
            return candles
        # Weekly input (the 2W / 3W views): group on FIXED calendar periods -
        # weeks counted from Monday 1970-01-05, so a 2W candle always covers
        # the same two weeks. Pairing from the start of a rolling download
        # re-paired every week (Nov 2026: BTC 2W RSI 47.3 -> 40.4 overnight
        # with no real move), so 2W candles, RSI and divergences repainted.
        if len(candles) >= 2 and all(
                int(candles[k + 1]["timestamp"]) - int(candles[k]["timestamp"]) == 7 * 86_400_000
                for k in range(min(len(candles) - 1, 5))):
            return BinanceClient._aggregate_weeks(candles, n)
        result = []
        num_complete = len(candles) // n
        for i in range(num_complete):
            chunk = candles[i * n: (i + 1) * n]
            result.append({
                "timestamp":        chunk[0]["timestamp"],
                "open":             chunk[0]["open"],
                "high":             max(c["high"] for c in chunk),
                "low":              min(c["low"]  for c in chunk),
                "close":            chunk[-1]["close"],
                "volume":           sum(c["volume"] for c in chunk),
                "taker_buy_volume": sum(c.get("taker_buy_volume", 0) for c in chunk),
            })
        # Always include the partial (forming) period at the end so the current
        # price is never dropped due to an odd/misaligned candle count.
        remainder = candles[num_complete * n:]
        if remainder:
            result.append({
                "timestamp":        remainder[0]["timestamp"],
                "open":             remainder[0]["open"],
                "high":             max(c["high"] for c in remainder),
                "low":              min(c["low"]  for c in remainder),
                "close":            remainder[-1]["close"],
                "volume":           sum(c["volume"] for c in remainder),
                "taker_buy_volume": sum(c.get("taker_buy_volume", 0) for c in remainder),
            })
        return result

    @staticmethod
    def _aggregate_weeks(candles: List[Dict], n: int) -> List[Dict]:
        """n-week candles on fixed periods (weeks since Monday 1970-01-05).
        A period missing weeks at the START of the data is dropped (it would
        not be a full candle); the last period is kept even if incomplete -
        it is the forming candle (the closed / live split is done later)."""
        week, monday0 = 7 * 86_400_000, 4 * 86_400_000
        groups: Dict[int, List[Dict]] = {}
        for c in candles:
            groups.setdefault((int(c["timestamp"]) - monday0) // week // n, []).append(c)
        keys = sorted(groups)
        out = []
        for k in keys:
            chunk = sorted(groups[k], key=lambda c: int(c["timestamp"]))
            if len(chunk) < n and k != keys[-1]:
                continue
            out.append({
                "timestamp":        monday0 + k * n * week,
                "open":             chunk[0]["open"],
                "high":             max(c["high"] for c in chunk),
                "low":              min(c["low"] for c in chunk),
                "close":            chunk[-1]["close"],
                "volume":           sum(c["volume"] for c in chunk),
                "taker_buy_volume": sum(c.get("taker_buy_volume", 0) for c in chunk),
            })
        return out
