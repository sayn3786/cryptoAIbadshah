"""CryptoMonk — Flask backend, pure Python, works on Python 3.15+"""
import os
import re
import sys
import json
import time
import math
import requests as _requests
sys.path.insert(0, os.path.dirname(__file__))
from btc_onchain import get_btc_mining_signals, get_gomining_strategy, get_lth_accumulation_proxy
from options import get_options_expiry_data
from typing import Dict, List, Optional
from concurrent.futures import (ThreadPoolExecutor, as_completed,
                                TimeoutError as FuturesTimeout)

sys.path.insert(0, os.path.dirname(__file__))

from flask import Flask, jsonify, redirect, request, send_from_directory, Response
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), "..", ".env"))

from binance import BinanceClient
from coinglass import CoinGlassClient
from etf_flows import ETFFlowClient
from macro import get_macro_events, get_market_backdrop, get_event_expectation
from market_regime import get_market_regime
from calendar_events import get_upcoming_events, get_event_risk
from gomining_token import get_gomining_tokenomics
from bittensor_eco import get_tao_ecosystem, snapshot_daily as _tao_snapshot_daily
from cvd_sources import (fetch_cvd_from_source, fetch_aggregated_spot_cvd,
                         fetch_aggregated_futures_cvd, has_binance)
from indicators import (calculate_rsi_series, calculate_cvd, calculate_obv, detect_fvg,
    find_volume_spikes, detect_engulfing, detect_cvd_divergence,
    calculate_macd, calculate_ema_trend, detect_whale_activity, bull_market_support_band,
    fibonacci_retracement, calculate_supertrend, calculate_ichimoku,
    calculate_bollinger_bands, detect_rsi_divergence,
    calculate_vwap, calculate_stoch_rsi, calculate_volume_signal,
    candle_direction)
from news import fetch_news_sentiment
from holidays import get_upcoming_holidays
from patterns import detect_bos_streak, detect_liquidity_pools, session_ranges, detect_equal_levels, detect_flags, pick_dominant_flags, summarize_flag_diagnostics, detect_reversals, detect_triangles_wedges, build_structure_panel, analyze_elliott_wave, find_pivots, detect_choch, detect_liquidity_grab, detect_acc_eql_fvg_setup, detect_trendline, detect_sr_zones
from signals import generate_signal, _swing_levels
import rec_policy
import close_publish
import anomalies
import portfolio_backtest
import candle_analysis
from journal import generate_journal
from telegram import send_daily_recs as _send_telegram_recs, send_pattern_alerts as _send_pattern_alerts
from kv import (claim as _kv_claim, exists as _kv_exists, kv_enabled as _kv_enabled,
                get_value as _kv_get, set_value as _kv_set)
from twitter import post_daily_signals as _post_twitter_signals
from video import create_talk, get_talk

app = Flask(__name__)


def _json_safe(o):
    """NaN / Infinity -> null, recursively. Python writes them as bare NaN /
    Infinity, which is not JSON: browsers refuse the whole reply (Safari:
    "The string did not match the expected pattern")."""
    if isinstance(o, float):
        return o if math.isfinite(o) else None
    if isinstance(o, dict):
        return {k: _json_safe(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_json_safe(v) for v in o]
    return o


from flask.json.provider import DefaultJSONProvider as _DJP          # noqa: E402


class _SafeJSONProvider(_DJP):
    def dumps(self, obj, **kwargs):
        try:
            return super().dumps(obj, allow_nan=False, **kwargs)
        except ValueError:                               # a NaN / Infinity somewhere
            return super().dumps(_json_safe(obj), **kwargs)


app.json = _SafeJSONProvider(app)
# Treat "/api/x" and "/api/x/" as the same route. A proxy or platform setting
# that appends a trailing slash would otherwise fall through to the catch-all
# and return {"error": "not found"} for every API call.
app.url_map.strict_slashes = False

# ── Session cookie (dashboard login) ─────────────────────────────────────────
# Flask signs the session cookie with this key; without a STABLE key across
# serverless invocations, sessions would not survive a cold start. APP_SECRET_KEY
# must be set for login to work (auth.secret_configured() gates on it); the
# fallback keeps local/dev booting but is NOT trusted for real sessions.
app.secret_key = (os.getenv("APP_SECRET_KEY") or "").strip() or "dev-insecure-key"
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,     # JS cannot read the session cookie
    SESSION_COOKIE_SECURE=True,       # HTTPS only (the app is HTTPS on Vercel)
    SESSION_COOKIE_SAMESITE="Lax",    # sent on top-level navigations, not cross-site POSTs
)
from datetime import timedelta as _timedelta
app.permanent_session_lifetime = _timedelta(days=7)


class _RestoreOriginalPath:
    """Restore the real request path when the platform rewrites it away.

    Vercel's rewrite (`/api/:path*` → `/api/index.py`) replaces the URL, so the
    WSGI app receives `/api/index.py` for EVERY request and no Flask rule
    matches — every /api/* call fell through to the catch-all 404. The rewrite
    now carries the original path in `__vpath`; this middleware puts it back
    into PATH_INFO and strips the marker from the query string.

    No-ops when `__vpath` is absent, so local dev and any platform that
    preserves the path are unaffected.
    """

    def __init__(self, wsgi_app):
        self.wsgi_app = wsgi_app

    def __call__(self, environ, start_response):
        qs = environ.get("QUERY_STRING", "") or ""
        if "__vpath=" in qs:
            from urllib.parse import parse_qsl, urlencode, unquote
            pairs = parse_qsl(qs, keep_blank_values=True)
            vpath = next((v for k, v in pairs if k == "__vpath"), None)
            # Ignore an uninterpolated template (e.g. literal ":path*").
            if vpath and vpath.startswith("/") and ":" not in vpath:
                environ["PATH_INFO"] = unquote(vpath)
            environ["QUERY_STRING"] = urlencode(
                [(k, v) for k, v in pairs if k != "__vpath"])
        return self.wsgi_app(environ, start_response)


app.wsgi_app = _RestoreOriginalPath(app.wsgi_app)
client = BinanceClient()
cg_client  = CoinGlassClient()


def funding_for(bs):
    """Funding for one coin: Binance futures first whenever it answers (the
    exchange the thresholds were tuned on), then CoinGlass's aggregate when a
    key is set, then OKX (and a mock only when everything fails)."""
    got = client.get_binance_funding(bs)
    if got:
        return got
    if cg_client.enabled:
        got = cg_client.get_funding_rate(bs)
        if got:
            return got
    return client.get_funding_rate(bs, try_binance=False)


def open_interest_for(bs, timeframe="1D"):
    """Open interest for one coin, same order as funding: Binance futures first
    whenever it answers, then CoinGlass's aggregate when a key is set, then
    OKX (and a mock only when everything fails)."""
    got = client.get_binance_open_interest(bs, timeframe)
    if got:
        return got
    if cg_client.enabled:
        got = cg_client.get_open_interest(bs)
        if got:
            return got
    return client.get_open_interest(bs, timeframe, try_binance=False)
etf_client = ETFFlowClient()

SYMBOLS = {
    "BTC":  "BTCUSDT",
    "ETH":  "ETHUSDT",
    "LINK": "LINKUSDT",
    "SUI":  "SUIUSDT",
    "TAO":  "TAOUSDT",
    "HYPE": "HYPEUSDT",
    "KAS":  "KASUSDT",
    "ALGO": "ALGOUSDT",
    "XMR":  "XMRUSDT",
    "XRP":  "XRPUSDT",
    "GRAM": "GRAMUSDT",
    "SOL":  "SOLUSDT",
    "ONDO":   "ONDOUSDT",
    "AAVE":   "AAVEUSDT",
    "RENDER": "RENDERUSDT",
    "BNB":    "BNBUSDT",
    "BLUR":   "BLURUSDT",
    "ZEC":    "ZECUSDT",
    "TRX":    "TRXUSDT",
    "ADA":    "ADAUSDT",
    "XLM":    "XLMUSDT",
    "AVAX":   "AVAXUSDT",
    "HBAR":   "HBARUSDT",
    "QNT":    "QNTUSDT",
    "INJ":    "INJUSDT",
    "FET":    "FETUSDT",
    "ICP":    "ICPUSDT",
    "ENJ":    "ENJUSDT",
    "TNSR":   "TNSRUSDT",   # Tensor (Solana NFT marketplace token) — "$TENSOR"
    # Tokenised commodities — low BTC correlation, move on macro/USD/inflation
    "PAXG":   "PAXGUSDT",   # PAX Gold      (1 troy oz)
    "GOMINING": "GOMININGUSDT",  # GoMining platform token — KuCoin platform, CoinGecko fallback

    # ── Added to the scan Nov 11 2026 (Vercel Pro) ──────────────────────────
    # Browsable-only until then: scanning them took the publish path from 62
    # parallel fetches to 100, and it already ran at 52-54s of the old 60s
    # ceiling. Pro raised maxDuration to 300s; the publish duration is logged
    # (timings:publish) and shown on the Scalp Terminal. The 4-hourly forward
    # test keeps trading only the original 30 (htf_forward.UNIVERSE).
    "LTC":  "LTCUSDT",
    "BCH":  "BCHUSDT",
    "ETC":  "ETCUSDT",
    "UNI":  "UNIUSDT",
    "NEAR": "NEARUSDT",
    "FIL":  "FILUSDT",
    "OP":   "OPUSDT",
    "STX":  "STXUSDT",
    "GRT":  "GRTUSDT",
    "CRV":  "CRVUSDT",
    "LDO":  "LDOUSDT",
    "APE":  "APEUSDT",
    "MANA": "MANAUSDT",
    "AXS":  "AXSUSDT",
    "BAT":  "BATUSDT",
    "MINA": "MINAUSDT",
    "HNT":  "HNTUSDT",
    "ZEN":  "ZENUSDT",
    "WLFI": "WLFIUSDT",

    # ── Added Dec 7 2026 (owner): top-30 coins listed on Hyperliquid ────────
    "DOGE": "DOGEUSDT",
    "SHIB": "SHIBUSDT",     # Hyperliquid lists it as kSHIB (1,000 SHIB); only the 1D book converts
    "CC":   "CCUSDT",       # Canton Coin
}

# The symbols a RECOMMENDATION may be published for, and the ones the alert
# scans sweep. A strict subset of SYMBOLS.
#
# SYMBOLS answers "can I look at this coin"; SCAN_SYMBOLS answers "will the app
# go looking at it on a timer". Splitting them is what lets the browsable list
# grow without touching the publish budget: every symbol here costs two
# analyses on the 4H publish path (1H and 2H, plus 4H if it survives the
# gates), and four more on every in-app bell refresh.
#
# Anything added here changes what can be traded, so it is also a strategy
# change — see the freeze note in README.
SCAN_SYMBOLS = (
    "BTC", "ETH", "LINK", "SUI", "TAO", "HYPE", "KAS", "ALGO", "XMR", "XRP",
    "GRAM", "SOL", "ONDO", "AAVE", "RENDER", "BNB", "BLUR", "ZEC", "TRX",
    "ADA", "XLM", "AVAX", "HBAR", "QNT", "INJ", "FET", "ICP", "ENJ", "TNSR",
    "PAXG",
    # Nov 11 2026 (Vercel Pro, 300s functions): the browsable-only 19
    "LTC", "BCH", "ETC", "UNI", "NEAR", "FIL", "OP", "STX", "GRT", "CRV",
    "LDO", "APE", "MANA", "AXS", "BAT", "MINA", "HNT", "ZEN", "WLFI",
    # Dec 7 2026 (owner): top-30 coins on Hyperliquid we did not scan
    "DOGE", "SHIB", "CC",
)
# Removed from trading 2026-08-14: GOMINING went 0-for-6 in the v45 postmortem
# (every closed trade a loss, -4.0% total) with no discriminator explaining it —
# a symbol-selection loss, not a stop-placement one. Dropping it from SCAN_SYMBOLS
# stops it from ever being published as a signal again. It is deliberately KEPT in
# SYMBOLS: the GOMINING tokenomics advisor (burn/mint supply, epoch calendar) still
# feeds the BTC mining reward-payout decision, the view stays browsable, and any
# open GOMINING trade still resolves its exchange pair through SYMBOLS.

# Symbols we no longer analyse or publish, but which still have signals on the
# books. Dropping a symbol from SYMBOLS alone STRANDS its open trades: the
# monitor resolves the exchange pair through SYMBOLS, so the fetch raises, the
# signal is skipped for want of market data, and it sits PENDING forever —
# never filled, never stopped, never expired, in no statistic, erroring on
# every run. Keeping the pair here lets the existing trades finish while
# nothing new is ever generated, because generation iterates SYMBOLS.
#
# An entry can be deleted once no signal references it (see the query in
# DATA_MODEL.md), but there is no cost to leaving one.
RETIRED_SYMBOLS = {
    # Removed 2026-08-02: tokenised gold, and PAXG already covers it. The two
    # track the same troy ounce to within a fraction of a percent, so they were
    # taking two of the three published slots for one bet.
    "XAUT": "XAUTUSDT",
}


def _exchange_pair(sym: str):
    """
    Exchange pair for a symbol, including retired ones. None if unknown.

    Live paths that must not resurrect a retired symbol use SYMBOLS directly;
    this is for the paths that serve trades ALREADY on the books.
    """
    return SYMBOLS.get(sym) or RETIRED_SYMBOLS.get(sym)

# BTC correlation tier — controls how much the BTC consensus penalty/bonus applies.
# HIGH (1.0): standard alts that move in lockstep with BTC (ETH, SOL, AVAX, LINK…)
# MED  (0.5): partial decouplers — own ecosystem/narrative but still BTC-correlated
# LOW  (0.2): near-independent — privacy coins, regulatory narrative, exchange tokens
_BTC_CORR = {
    # Privacy coins: move on regulatory/privacy narratives, not BTC cycles
    "ZEC": 0.2, "XMR": 0.2,
    # Exchange / ecosystem tokens with independent demand drivers
    "BNB": 0.4, "TRX": 0.4,
    # XRP: SEC lawsuit / regulatory narrative decouples it significantly
    "XRP": 0.4,
    # Moderate decouplers — own L1 ecosystems but still react to BTC risk-off
    "SOL": 0.7, "GRAM": 0.6, "HYPE": 0.6, "KAS": 0.5,
    # ICP: own L1 ecosystem/narrative; ENJ: gaming/NFT demand driver
    "ICP": 0.6, "ENJ": 0.7,
    # TNSR: Solana NFT-marketplace token — high beta to SOL/BTC risk
    "TNSR": 0.8,
    # Tokenised gold — moves on macro/USD/inflation, not BTC cycles
    "PAXG": 0.1,
    "GOMINING": 0.5,  # Mining platform token — moderately correlated with BTC mining profitability
}
TF_INTERVAL = {
    "15M": "15m", "1H": "1h", "2H": "2h",
    "4H": "4h", "8H": "8h", "12H": "12h", "1D": "1d",
    "1W": "1w", "2W": "1w", "3W":  "1w",  "1M": "1M",
}
TF_AGG = {"2W": 2, "3W": 3}
# Daily candles read to build the business-week series (~100 weeks).
BUSINESS_WEEK_DAYS = 720

# Nominal candle duration in SECONDS per timeframe — used to decide which
# candle is still forming and to size staleness windows. 1M is the 30.44-day
# average (real months vary 28–31 days, so alignment checks use the median
# observed gap, not this nominal value).
TF_SECONDS = {
    "15M": 900, "1H": 3600, "2H": 7200, "4H": 14400, "8H": 28800, "12H": 43200,
    "1D": 86400, "1W": 604800, "2W": 1209600, "3W": 1814400, "1M": 2629800,
    "BW": 5 * 86400,          # the business week: Monday 00:00 -> Saturday 00:00 UTC
}

# Max |live − signal| price gap before we flag the signal price as stale,
# per timeframe (soft = degraded, hard = invalid). A 1M candle's last close
# can legitimately sit far from the live price; a 1H one cannot.
_TF_PRICE_GAP = {
    "15M": (0.012, 0.040), "1H": (0.020, 0.060), "2H": (0.025, 0.075), "4H": (0.035, 0.10),
    "8H": (0.045, 0.13),  "12H": (0.055, 0.16), "1D": (0.070, 0.20),
    "1W": (0.120, 0.30),  "2W": (0.140, 0.35),  "3W": (0.150, 0.38),
    "1M": (0.180, 0.45),
}


def _split_closed(candles, interval_s):
    """Split a candle list into (closed_candles, live_candle).
    A candle is CLOSED when its open_time + interval ≤ now; the still-forming
    candle (if any) is returned separately. Falls back to dropping the last
    candle if a clock skew would otherwise empty the closed set."""
    if not candles:
        return [], None
    now_ms = int(time.time() * 1000)
    dur_ms = int(interval_s * 1000)
    closed = [c for c in candles if int(c["timestamp"]) + dur_ms <= now_ms]
    last = candles[-1]
    live = last if int(last["timestamp"]) + dur_ms > now_ms else None
    if not closed:                       # never leave the pipeline empty
        closed = candles[:-1] if len(candles) > 1 else candles
        live = candles[-1] if len(candles) > 1 else None
    return closed, live


def _assess_data_quality(timeframe, spot_source, closed_spot, live_price, signal_price):
    """Return (level, reasons, extras) where level ∈ good|degraded|invalid.
    Gates whether a signal is trustworthy enough to publish as a trade.
    extras carries signal_candle_closed_at (ms) and data_age_seconds."""
    reasons, level = [], "good"
    interval_s = TF_SECONDS.get(timeframe, 3600)

    def _worse(lvl):
        nonlocal level
        order = {"good": 0, "degraded": 1, "invalid": 2}
        if order[lvl] > order[level]:
            level = lvl

    # 1) Synthetic / demo data is never tradeable
    if spot_source == "demo" or not closed_spot:
        reasons.append("demo/synthetic data — not tradeable" if spot_source == "demo"
                       else "no closed candles")
        return "invalid", reasons, {"signal_candle_closed_at": None, "data_age_seconds": None}

    # 2) Enough history to compute indicators reliably
    n = len(closed_spot)
    if n < 30:
        _worse("invalid"); reasons.append(f"insufficient history ({n} closed candles)")
    elif n < 60:
        _worse("degraded"); reasons.append(f"thin history ({n} closed candles)")

    # 3) Staleness — how old is the freshest closed candle's CLOSE
    close_ms = int(closed_spot[-1]["timestamp"]) + int(interval_s * 1000)
    age_s = max(0, int(time.time()) - close_ms // 1000)
    if age_s > 3 * interval_s:
        _worse("invalid"); reasons.append(f"stale data — {age_s // 60}m old (>3 candles)")
    elif age_s > int(1.5 * interval_s):
        _worse("degraded"); reasons.append(f"data {age_s // 60}m old (>1.5 candles)")

    # 4) Timestamp alignment — a missing candle in the middle corrupts indicators.
    #    Compare against the MEDIAN observed gap (robust to month-length variance).
    ts = [int(c["timestamp"]) for c in closed_spot[-12:]]
    gaps = [ts[i] - ts[i - 1] for i in range(1, len(ts))]
    if gaps:
        gaps_sorted = sorted(gaps)
        med = gaps_sorted[len(gaps_sorted) // 2] or interval_s * 1000
        anomalies = sum(1 for g in gaps if abs(g - med) / med > 0.15)
        if any(g > med * 1.8 for g in gaps):
            _worse("invalid"); reasons.append("missing candle(s) — irregular timestamps")
        elif anomalies >= 2:
            _worse("degraded"); reasons.append("irregular candle spacing")

    # 5) Live price vs the price the signal was computed on
    if live_price and signal_price and signal_price > 0:
        gap = abs(live_price - signal_price) / signal_price
        soft, hard = _TF_PRICE_GAP.get(timeframe, (0.05, 0.15))
        if gap > hard:
            _worse("invalid"); reasons.append(f"live price {gap*100:.1f}% from signal price")
        elif gap > soft:
            _worse("degraded"); reasons.append(f"live price {gap*100:.1f}% from signal price")

    return level, reasons, {"signal_candle_closed_at": close_ms, "data_age_seconds": age_s}

# Candle limits per timeframe — more candles for shorter bars so the chart
# covers enough history to be useful.
# ≥220 on 1H–1D so the EMA200 (needs 200 closes to seed) is actually computed
# and can drive the trend score, the 200-EMA-retest signal, and the chart line.
# The chart still only renders the last 60 candles; the extra history is used
# for indicator seeding. 1W/1M keep less — 200 weeks/months of history rarely
# exists for crypto, so EMA200 is expected to be unavailable there.
TF_LIMIT = {
    "15M": 320, "1H": 240, "2H": 240,   # 15M: enough for the SMA 200 across the chart
    "4H": 240, "8H": 240, "12H": 240, "1D": 240,
    "1W": 150, "2W": 150, "3W":  150, "1M": 100,
}

# Minimum pole size (%) required for flag detection per TF.
# Shorter bars need smaller thresholds — a 4H candle rarely moves 8%.
# Moved to candle_analysis so production and the replay share one copy.
TF_MIN_POLE_PCT = candle_analysis.TF_MIN_POLE_PCT


_flag_diagnostics_for = candle_analysis.flag_diagnostics_for

# Higher timeframes that each TF must align with for confluence validation.
# Shorter TFs depend on a larger stack of HTFs; longer TFs have fewer above them.
_HTF_DEPS: Dict[str, List[str]] = {
    "1H":  ["2H", "4H", "12H", "1D", "1W", "1M"],
    "2H":  ["4H", "12H", "1D", "1W", "1M"],
    "4H":  ["8H", "1D", "1W", "1M"],
    "8H":  ["12H", "1D", "1W", "1M"],
    "12H": ["1D", "1W", "1M"],
    "1D":  ["1W", "2W", "1M"],
    "1W":  ["2W", "1M"],
    "2W":  ["1M"],
    "3W":  ["1M"],
    "1M":  [],
}

# How many closed candles to use for direction checks per TF.
# Lower TFs are noisier so we require more candles for confidence.
_TF_CANDLE_N = candle_analysis.TF_CANDLE_N


def _ema_val(values: List[float], period: int):
    """Simple EMA over a list of floats. Returns None if not enough data."""
    if len(values) < period:
        return None
    k = 2.0 / (period + 1)
    e = sum(values[:period]) / period
    for v in values[period:]:
        e = v * k + e * (1 - k)
    return e


_ema_series = candle_analysis.ema_series


def _rec_reasons(sig: dict, direction: str, limit: int = 3) -> list:
    """Primary display reasons for a recommendation card.

    generate_signal returns bullish_reasons / bearish_reasons — there is no
    generic "reasons" field (the old sig.get("reasons") read always yielded
    an empty list). A LONG card shows its bullish reasons and a SHORT its
    bearish ones; opposing-side reasons are never shown as primary reasons.
    """
    if direction == "LONG":
        reasons = sig.get("bullish_reasons") or []
    else:
        reasons = sig.get("bearish_reasons") or []
    return reasons[:limit]


def _quick_tf_dir(symbol: str, tf: str) -> str:
    """
    Lightweight direction for HTF confluence check.
    Uses EMA20 slope (price above/below + slope direction) as the primary
    signal — same logic used by generate_signal() — with candle majority
    as fallback when EMA is flat/insufficient.
    """
    try:
        bs       = SYMBOLS.get(symbol)
        if not bs:
            return "NEUTRAL"
        n        = _TF_CANDLE_N.get(tf, 3)
        interval = TF_INTERVAL.get(tf, "1d")
        agg      = TF_AGG.get(tf, 1)
        ema_p    = 20
        # Fetch enough candles for EMA20 after aggregation
        limit    = (ema_p + 8) * agg
        candles  = client.get_spot_klines(bs, interval, limit)
        if agg > 1:
            candles = client.aggregate_candles(candles, agg)
        if not candles or len(candles) < 2:
            return "NEUTRAL"
        closed  = candles[:-1]              # drop live candle
        closes  = [c["close"] for c in closed]

        # Primary: EMA20 slope — price above rising EMA = LONG, below falling = SHORT
        if len(closes) >= ema_p + 2:
            ema_now  = _ema_val(closes,      ema_p)
            ema_prev = _ema_val(closes[:-1], ema_p)
            last     = closes[-1]
            if ema_now and ema_prev:
                if last > ema_now and ema_now >= ema_prev:
                    return "LONG"
                if last < ema_now and ema_now <= ema_prev:
                    return "SHORT"

        # Fallback: candle majority over last N closed candles
        recent    = closed[-n:] if len(closed) >= n else closed
        if not recent:
            return "NEUTRAL"
        # Shared helper: dojis are neutral — they no longer inflate the bear
        # count (old `len(recent) - bull` counted every doji as bearish).
        _dirs     = [candle_direction(c) for c in recent]
        bull      = sum(1 for d in _dirs if d > 0)
        bear      = sum(1 for d in _dirs if d < 0)
        threshold = max(1, round(len(recent) * 0.6))
        if bull >= threshold:
            return "LONG"
        if bear >= threshold:
            return "SHORT"
        return "NEUTRAL"
    except Exception:
        return "NEUTRAL"


# ── CORS ──────────────────────────────────────────────────────────────────────
@app.after_request
def cors(response):
    response.headers["Access-Control-Allow-Origin"]  = "*"
    response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type"
    return response

@app.route("/api/<path:p>", methods=["OPTIONS"])
def options(_p):
    return Response(status=204)


import threading as _threading
from datetime import datetime, timezone, timedelta

_fng_cache: Dict = {"value": None, "label": None, "ts": 0}
_fng_lock = _threading.Lock()

# BTC signal cache — keyed by TF, refreshed every 5 minutes.
# Avoids recomputing full BTC analysis on every altcoin page load while
# keeping BTC direction consistent with what the analysis view shows.
_btc_sig_cache: Dict = {}
_btc_sig_lock  = _threading.Lock()


def _get_btc_direction(tf: str) -> str:
    """Return BTC's indicator-based signal direction for a TF. Cached 5 min."""
    with _btc_sig_lock:
        cached = _btc_sig_cache.get(tf)
        if cached and time.time() - cached["ts"] < 300:
            return cached["direction"]
    try:
        data      = build_analysis("BTC", tf)
        direction = data["signal"].get("direction", "NEUTRAL")
    except Exception:
        direction = "NEUTRAL"
    with _btc_sig_lock:
        _btc_sig_cache[tf] = {"direction": direction, "ts": time.time()}
    return direction


_rec_lock  = _threading.Lock()
_audit_log: list = []   # last 9 slot generations, newest at the end
_REC_CACHE_FILE = os.path.join(os.path.dirname(__file__), ".rec_cache.json")

def _rec_cache_load() -> Dict:
    """Load persisted recommendations cache from disk."""
    try:
        with open(_REC_CACHE_FILE, "r") as f:
            return json.load(f)
    except Exception:
        return {"key": None, "data": None}

def _rec_cache_save(key: str, data: dict) -> None:
    """Persist recommendations cache to disk so server restarts don't retrigger scans."""
    try:
        with open(_REC_CACHE_FILE, "w") as f:
            json.dump({"key": key, "data": data}, f)
    except Exception:
        pass


# ── Chart-pattern confirmation alerts (Telegram) ─────────────────────────────
# Scans tracked symbols for FRESHLY-confirmed flags / reversals / triangles and
# sends one Telegram alert per new confirmation. A confirmation fires ONCE: an
# on-disk id set dedupes across cron runs (best-effort on serverless — a cold
# start may occasionally re-alert, which is harmless). The scan is LIGHTWEIGHT —
# it fetches only candles and runs the detectors, skipping the heavy on-chain /
# funding / CVD work that full build_analysis does, so 32 symbols stay well
# within a single request.
# Telegram: 4H and up. 4H joined when alerts moved to every 4H close; the
# coin-grouped digest ranks it below 1D/1W and delivers 4H-only news silently,
# so it adds fresher reads without intraday spam. 1H stays in-app only.
PATTERN_ALERT_TFS        = ["4H", "1D", "1W"]
# Which alert kinds go to TELEGRAM. Chart patterns (flags, wedges, triangles,
# reversals and their FAILED events) are shown in the dashboard only; the
# channel carries the momentum reads.
TELEGRAM_ALERT_KINDS     = frozenset({"divergence", "divergence_forming", "rsi_swing",
                                      "indicator_flip"})
# An indicator flip alerts when it happened on the latest closed candle, or the
# one before it (in case a scheduled run was missed). Deduped on the flip
# candle, so each flip is announced once.
INDICATOR_FLIP_FRESH_BARS = 1
# Indicator flips are announced on 1D and 1W only: 4H MACD/EMA flips are too
# frequent across the scanned coins and would crowd out the momentum reads.
INDICATOR_FLIP_TFS = frozenset({"1D", "1W"})
# Alert data must be REAL and CURRENT. A coin is skipped when its candles came
# from the synthetic/demo fallback, or when its latest closed candle closed
# more than this many intervals ago (a halted pair or a lagging source whose
# "fresh" bars are really old).
ALERT_MAX_STALENESS_INTERVALS = 2
# A CONFIRMED divergence is "played out" (the turn it flagged already happened)
# once price has closed this far past the pivot candle's close AND RSI is back
# across the midline. Same rule the detector applies to forming divergences
# (indicators.detect_rsi_divergence: PLAYOUT_PCT / PLAYOUT_RSI).
DIVERGENCE_PLAYOUT_PCT = 0.03
DIVERGENCE_PLAYOUT_RSI = 50.0
PATTERN_BELL_TFS         = ["1H", "4H", "1D", "1W"]  # in-app bell: also intraday
PATTERN_ALERT_FRESH_BARS = 3          # break must be within N bars of the last close
# A CONFIRMED RSI divergence's second pivot is already `pivot_window` (3) closed
# candles old the moment it confirms — a pivot needs that many closes on its
# right to exist. So the 3-bar breakout window above can only ever catch a
# divergence on the single scan where its pivot is exactly 3 candles back; miss
# that one day and it never alerts. Observe divergences over a wider window (the
# last 5 closes) so the confirmed-but-slightly-aged one still reaches Telegram.
# The detector already returns only the single most-recent divergence, so this
# alerts whichever is latest, exactly once (dedup is keyed on its pivot ts).
DIVERGENCE_ALERT_FRESH_BARS = 5
# An RSI swing marker (oversold bottom / overbought top) needs `window` closed
# candles on its right to be a confirmed pivot, so — like a divergence — it is
# already a few bars old the moment it confirms. Same 5-close observation window.
RSI_SWING_ALERT_FRESH_BARS = 5
# A FORMING (provisional, not-yet-confirmed) divergence — the EARLY heads-up.
# The confirmed feed above is always ~pivot_window closes behind the second
# pivot (a swing high/low is only knowable once enough later candles close), so
# a real divergence is invisible to Telegram until then. The detector already
# spots the provisional pivot the instant it prints; this sends it as its own
# clearly-provisional ⏳ message so the setup is visible early. The detector only
# returns a forming divergence while its provisional pivot is within the last
# pivot_window closes, so it is structurally fresh; this window is a defensive
# bound. Deduped on the CONFIRMED prior pivot (see the forming block below), not
# the provisional one, so a setup yields ONE heads-up even as the provisional
# second pivot walks forward over the closes before it confirms.
FORMING_DIVERGENCE_ALERT_FRESH_BARS = 3
_PATTERN_ALERT_NS        = "patalert:"  # KV key namespace
_PATTERN_SEEN_NS         = "patseen:"   # KV namespace for FIRST-detection timestamps

# The dedicated structure chart draws a deeper window than the main chart's 60
# bars — past liquidity pools need room to show. Candles AND the SuperTrend
# overlay both use this, so the line and shading span the whole pane.
STRUCTURE_CHART_BARS = candle_analysis.STRUCTURE_CHART_BARS


def _pattern_alert_id(sym: str, tf: str, pat: dict) -> str:
    # `event` separates a confirmation from a later FAILURE of the same pattern,
    # so both alert exactly once instead of the failure being swallowed.
    ev = pat.get("event", "confirmed")
    return f"{_PATTERN_ALERT_NS}{sym}:{tf}:{pat['kind']}:{pat.get('type','')}:{ev}:{pat.get('break_ts')}"


def _alert_first_seen_ms(kv_key: str, seed_ms: int) -> int:
    """Persisted first-detection time (epoch ms) for a bell alert.

    The bell endpoints used to stamp `detected_at` with the SCAN time, so the
    same alert showed a brand-new "Detected" time on every 30-min scan and looked
    re-detected. We persist the first sighting under a stable per-alert key and
    return it thereafter, so the displayed detection time stays fixed. `seed_ms`
    is what to store on the first sighting — pass the confirmation candle's close
    (bounded to now) so an alert that confirmed before we began persisting still
    gets a real timestamp rather than the deploy moment. Never raises; returns
    `seed_ms` when KV is unavailable. Call sequentially (not inside scan threads)
    — the KV file-fallback write is not concurrency-safe.
    """
    try:
        stored = _kv_get(kv_key)
        if stored:
            return int(stored)
        _kv_set(kv_key, str(seed_ms))
    except Exception:                                    # noqa: BLE001
        pass
    return seed_ms


def _confirm_close_ms(open_ts, tf: str, now_ms: int) -> int:
    """The confirmation candle's CLOSE in epoch ms (open + one timeframe span),
    bounded to now. The earliest a candle-based alert could have existed, so it
    seeds a sensible first-detection time. Falls back to now when the timestamp
    is missing/odd."""
    try:
        close_ms = int(open_ts) + int(TF_SECONDS.get(tf, 3600)) * 1000
    except (TypeError, ValueError):
        return now_ms
    return close_ms if 0 < close_ms <= now_ms else now_ms


def _fetch_closed_spot(sym: str, tf: str):
    """
    Just the closed spot candles for a symbol/TF — no heavy analysis.

    Resolves retired symbols too: this is the monitor's fetcher, and a signal
    on the books has to be able to finish even after its symbol is dropped.
    """
    bs = _exchange_pair(sym)
    if not bs:
        raise KeyError(f"no exchange pair for {sym!r} "
                       f"(not in SYMBOLS or RETIRED_SYMBOLS)")
    interval = TF_INTERVAL.get(tf, "1w")
    limit    = TF_LIMIT.get(tf, 120)
    spot = client.get_spot_klines(bs, interval, limit)
    if tf in TF_AGG:
        spot = client.aggregate_candles(spot, TF_AGG[tf])
    closed, _live = _split_closed(spot, TF_SECONDS.get(tf, 3600))
    return closed


def _monitor_candles(sym: str, tf: str):
    """Closed candles for the signal monitor, REFUSING data it must never act
    on: when every live source failed the client falls back to synthetic demo
    candles (mock_data: ADA at 0.72 — 3x the real price), and the monitor read
    them as real, stopping out two ADA shorts that never hit their stop (Oct 2
    and Oct 4). Demo, stale or empty data raises, so the monitor skips the
    symbol this run (an error, not a decision) and the next run retries."""
    closed, why = _fetch_alert_candles(sym, tf)
    if why == "no_pair":
        raise KeyError(f"no exchange pair for {sym!r} (not in SYMBOLS or RETIRED_SYMBOLS)")
    if why:
        raise RuntimeError(f"unusable candles for {sym} {tf}: {why}")
    return closed


def _fetch_alert_candles(sym: str, tf: str, limit=None):
    """(closed candles, skip_reason) for the Telegram alert scan.

    Like _fetch_closed_spot, but refuses data an alert must never be built on:
    skip_reason is "demo" when every live source failed and the client fell back
    to synthetic candles, and "stale" when the latest closed candle closed more
    than ALERT_MAX_STALENESS_INTERVALS intervals ago. The source comes back with
    the candles (get_spot_klines_sourced), never from the shared client
    attribute, which a concurrent request could change."""
    bs = _exchange_pair(sym)
    if not bs:
        return [], "no_pair"
    if tf == "BW":
        # The USA (business) week: Monday-Friday days folded into one candle,
        # closing Saturday 00:00 UTC (close_publish.business_weeks).
        spot, source = client.get_spot_klines_sourced(bs, "1d", limit or BUSINESS_WEEK_DAYS)
        if source == "demo":
            return [], "demo"
        spot = close_publish.business_weeks(spot)
    else:
        interval = TF_INTERVAL.get(tf, "1w")
        limit = limit or TF_LIMIT.get(tf, 120)
        spot, source = client.get_spot_klines_sourced(bs, interval, limit)
        if source == "demo":
            return [], "demo"
        if tf in TF_AGG:
            spot = client.aggregate_candles(spot, TF_AGG[tf])
    tf_s = TF_SECONDS.get(tf, 3600)
    if tf == "1M":
        # Calendar months, not a nominal 30.44 days (which would still call
        # November open on Dec 1 00:15).
        import market_sections as _ms
        now_ms = time.time() * 1000
        closed = [c for c in spot or [] if _ms.month_end_ms(c["timestamp"]) <= now_ms]
    else:
        closed, _live = _split_closed(spot, tf_s)
    if not closed:
        return [], "empty"
    last_close_ms = int(closed[-1].get("timestamp") or 0) + tf_s * 1000
    if tf == "1M":
        import market_sections as _ms
        last_close_ms = _ms.month_end_ms(closed[-1]["timestamp"])
    if time.time() * 1000 - last_close_ms > ALERT_MAX_STALENESS_INTERVALS * tf_s * 1000:
        return [], "stale"
    return closed, None


def _confirmed_divergence_status(closed: list, pivot_ts, bullish: bool) -> str:
    """"played_out" when the turn a CONFIRMED divergence flagged has already
    happened: price has CLOSED more than DIVERGENCE_PLAYOUT_PCT past the pivot
    candle's close in the predicted direction AND RSI is back across
    DIVERGENCE_PLAYOUT_RSI. Otherwise "active". Close-to-close, so a wick alone
    never counts."""
    try:
        ts_list = [c.get("timestamp") for c in closed]
        pivot_close = float(closed[ts_list.index(pivot_ts)]["close"])
        now_close = float(closed[-1]["close"])
        rsi_now = (calculate_rsi_series([c.get("close") for c in closed]) or [None])[-1]
    except (ValueError, KeyError, TypeError, IndexError):
        return "active"
    if rsi_now is None or pivot_close <= 0:
        return "active"
    if bullish:
        played = now_close > pivot_close * (1 + DIVERGENCE_PLAYOUT_PCT) and rsi_now >= DIVERGENCE_PLAYOUT_RSI
    else:
        played = now_close < pivot_close * (1 - DIVERGENCE_PLAYOUT_PCT) and rsi_now <= DIVERGENCE_PLAYOUT_RSI
    return "played_out" if played else "active"


def _confirmed_patterns_for(closed: list, tf: str) -> list:
    """All CONFIRMED + FRESH flags/reversals/triangles in one candle set, as
    normalized alert dicts (symbol added by the caller).

    One deliberate exception: a FORMING (provisional) RSI divergence is also
    emitted, as its own kind ("divergence_forming") so it routes to a separate,
    clearly-provisional message and never mingles with the confirmed feed. Every
    other item here is confirmed."""
    if not closed:
        return []
    ts_list = [c.get("timestamp") for c in closed]
    last_i  = len(ts_list) - 1

    def _fresh(ts, bars=PATTERN_ALERT_FRESH_BARS):
        return ts is not None and ts in ts_list and (last_i - ts_list.index(ts)) <= bars

    out = []

    def _failure(pat, kind, label, direction, level):
        """Record a freshly-FAILED pattern as an alert event."""
        return {"kind": kind, "event": "failed", "type": pat.get("type", kind),
                "label": label, "direction": direction,
                "break_dir": pat.get("breakout_dir"), "level": level,
                "target": None, "break_ts": pat.get("failed_ts"),
                "reason": pat.get("failure_reason"),
                "retest": (pat.get("retest") or {}).get("status")}

    try:
        min_pole = TF_MIN_POLE_PCT.get(tf, 5.0)
        for f in pick_dominant_flags(detect_flags(closed, tf, 1.0, min_pole_pct=min_pole)):
            if f.get("status") == "failed" and _fresh(f.get("failed_ts")):
                slope = f.get("flag_slope", "")
                lbl = f"{(f.get('direction') or '').capitalize()}{(' ' + slope.capitalize()) if slope and slope != 'neutral' else ''} Flag"
                out.append(_failure(f, "flag", lbl, f.get("direction"), f.get("break_level")))
                continue
            if f.get("confirmed") and f.get("is_active") and _fresh(f.get("breakout_ts")):
                slope = f.get("flag_slope", "")
                lbl = f"{f['direction'].capitalize()}{(' ' + slope.capitalize()) if slope and slope != 'neutral' else ''} Flag"
                out.append({"kind": "flag", "type": f.get("flag_slope", "flag"),
                            "label": lbl, "direction": f.get("direction"),
                            "break_dir": f.get("breakout_dir"),
                            "level": f.get("break_level"), "target": f.get("target"),
                            "break_ts": f.get("breakout_ts")})
    except Exception:
        pass
    try:
        for r in detect_reversals(closed, tf):
            if r.get("status") == "failed" and _fresh(r.get("failed_ts")):
                out.append(_failure(r, "reversal", r.get("label") or "Reversal",
                                    r.get("direction"), r.get("neckline")))
                continue
            if r.get("confirmed") and _fresh(r.get("break_ts")):
                out.append({"kind": "reversal", "type": r.get("type"),
                            "label": r.get("label"), "direction": r.get("direction"),
                            "break_dir": "up" if r.get("direction") == "bullish" else "down",
                            "level": r.get("neckline"), "target": r.get("target"),
                            "break_ts": r.get("break_ts")})
    except Exception:
        pass
    # RSI divergence — price and momentum disagreeing. Not a breakout, so it
    # carries no level, direction of break or target; leaving those unset stops
    # every renderer claiming a break that never happened.
    #
    # Gated on the detector's OWN lifecycle (status == "confirmed", so never a
    # provisional second pivot and never an expired one) AND on a divergence
    # observation window (the last DIVERGENCE_ALERT_FRESH_BARS closes). That
    # window is wider than the breakout one on purpose: a confirmed divergence's
    # second pivot is already pivot_window candles old the instant it confirms,
    # so the 3-bar breakout window could only catch it on a single scan.
    try:
        div = detect_rsi_divergence(
            closed, calculate_rsi_series([c.get("close") for c in closed]))
        curr = ((div.get("points") or {}).get("curr") or {})
        curr_ts = curr.get("timestamp")
        # No timestamp means no stable id, and an alert that cannot be deduped
        # would re-fire on every scan. Skip rather than spam.
        if (div.get("status") == "confirmed" and not div.get("forming")
                and curr_ts is not None
                and _fresh(curr_ts, DIVERGENCE_ALERT_FRESH_BARS)):
            kind_s = str(div.get("type") or "")
            bullish = kind_s.endswith("bullish")
            hidden = kind_s.startswith("hidden")
            out.append({
                "kind": "divergence", "type": div.get("type"),
                "label": (f"{'Hidden ' if hidden else ''}"
                          f"{'Bullish' if bullish else 'Bearish'} RSI Divergence"),
                "direction": "bullish" if bullish else "bearish",
                "break_dir": None, "level": None, "target": None,
                "break_ts": curr_ts,
                "rsi_gap": div.get("strength"),
                "age_candles": div.get("age_candles"),
                "status": _confirmed_divergence_status(closed, curr_ts, bullish),
            })
        # FORMING divergence — the early heads-up. Mutually exclusive with the
        # confirmed block above (a forming read has forming=True, a confirmed one
        # does not). Suppress a "played_out" forming read: its predicted turn has
        # already happened, so an early "watch this" alert would be misleading.
        # Dedup on the CONFIRMED PRIOR pivot (prev_ts), not the provisional second
        # pivot: the provisional pivot walks forward over the closes before it
        # confirms, and keying on it would re-fire each time it moves. Keyed on the
        # stable prior pivot, one setup sends exactly one ⏳ heads-up; the later
        # confirmed alert has a different kind + ts, so it still fires on its own.
        elif (div.get("forming") is True and not div.get("played_out")
                and curr_ts is not None
                and _fresh(curr_ts, FORMING_DIVERGENCE_ALERT_FRESH_BARS)):
            prev_ts = (((div.get("points") or {}).get("prev") or {})
                       .get("timestamp"))
            if prev_ts is not None:       # need a stable anchor to dedup on
                kind_s = str(div.get("type") or "")
                bullish = kind_s.endswith("bullish")
                hidden = kind_s.startswith("hidden")
                out.append({
                    "kind": "divergence_forming", "event": "forming",
                    "type": div.get("type"),
                    "label": (f"Forming {'Hidden ' if hidden else ''}"
                              f"{'Bullish' if bullish else 'Bearish'} RSI Divergence"),
                    "direction": "bullish" if bullish else "bearish",
                    "break_dir": None, "level": None, "target": None,
                    "break_ts": prev_ts,
                    "rsi_gap": div.get("strength"),
                    "age_candles": div.get("age_candles"),
                    "closes_to_confirm": div.get("closes_to_confirm"),
                })
    except Exception:
        pass
    # RSI swing markers — an oversold bottom at a price swing low, or an
    # overbought top at a swing high. A momentum turning point (no level broken,
    # no target), so it alerts on the SAME wide observation window a divergence
    # uses (the pivot is a few closes old the moment it confirms) and — like a
    # divergence — goes out as its own dedicated message. Newest marker only.
    try:
        _marks = candle_analysis.rsi_swing_markers(
            closed, calculate_rsi_series([c.get("close") for c in closed]))
        if _marks:
            m = _marks[-1]
            m_ts = m.get("timestamp")
            if m_ts is not None and _fresh(m_ts, RSI_SWING_ALERT_FRESH_BARS):
                _os = m.get("kind") == "oversold_bottom"
                out.append({
                    "kind": "rsi_swing", "type": m.get("kind"),
                    "label": "RSI Oversold Bottom" if _os else "RSI Overbought Top",
                    "direction": "bullish" if _os else "bearish",
                    "break_dir": None, "level": None, "target": None,
                    "break_ts": m_ts,
                    # Closed candles since the swing pivot — the pivot needs a few
                    # closes on its right to confirm, so like a divergence it is a
                    # few bars old the moment it fires. Shown as "N candles ago".
                    "age_candles": last_i - ts_list.index(m_ts),
                    # Live relevance: active / played_out / invalidated — lets the
                    # bell say whether it still matters and lets Telegram skip a
                    # spent or void one.
                    "status": m.get("status", "active"),
                    "rsi": m.get("rsi"), "price": m.get("price"),
                })
    except Exception:
        pass
    try:
        for t in detect_triangles_wedges(closed, tf):
            if t.get("status") == "failed" and _fresh(t.get("failed_ts")):
                out.append(_failure(t, "triangle", t.get("label") or "Triangle/Wedge",
                                    t.get("direction"),
                                    t.get("upper_now") if t.get("breakout_dir") == "up" else t.get("lower_now")))
                continue
            if t.get("confirmed") and _fresh(t.get("break_ts")):
                out.append({"kind": "triangle", "type": t.get("type"),
                            "label": t.get("label"), "direction": t.get("direction"),
                            "break_dir": t.get("breakout_dir"),
                            "level": t.get("upper_now") if t.get("breakout_dir") == "up" else t.get("lower_now"),
                            "target": t.get("target"), "break_ts": t.get("break_ts")})
    except Exception:
        pass
    return out


_FLIP_LABELS = {
    "macd":       ("MACD bullish cross (histogram turned positive)",
                   "MACD bearish cross (histogram turned negative)"),
    "supertrend": ("SuperTrend flipped bullish", "SuperTrend flipped bearish"),
    "ema50":      ("Price crossed above EMA 50", "Price crossed below EMA 50"),
    "ichimoku":   ("Ichimoku bullish TK cross", "Ichimoku bearish TK cross"),
    "ma_cross":   ("Golden cross ✕ (SMA 50 crossed above SMA 200)",
                   "Death cross ✕ (SMA 50 crossed below SMA 200)"),
}


def _indicator_flips_for(closed: list, tf: str, fresh_bars: Optional[int] = None) -> list:
    """Fresh indicator flips on one candle set, as alert dicts (symbol added
    by the caller): MACD (signal-line cross, i.e. the histogram changing sign),
    SuperTrend, price vs EMA 50, and Ichimoku's Tenkan/Kijun cross.

    Only a flip on the latest closed candle (or INDICATOR_FLIP_FRESH_BARS
    before) counts, so an old trend isn't re-announced. `break_ts` is the CLOSE
    time of the candle that confirmed the flip: it dedupes the alert and is the
    date shown. Uses closed candles only, never the forming one."""
    if tf not in INDICATOR_FLIP_TFS or not closed or len(closed) < 60:
        return []
    from indicators import flip_close_ts
    closes = [c["close"] for c in closed]
    found = []

    def _add(key, bars_ago, ts, previous_direction=None, direction=None):
        limit = INDICATOR_FLIP_FRESH_BARS if fresh_bars is None else fresh_bars
        if bars_ago is None or bars_ago > limit or not ts:
            return
        d = direction or ("bullish" if previous_direction == "bearish" else "bearish")
        up, down = _FLIP_LABELS[key]
        found.append({"kind": "indicator_flip", "type": key, "event": "flip",
                      "label": up if d == "bullish" else down, "direction": d,
                      "break_ts": ts, "bars_ago": bars_ago,
                      "level": None, "target": None, "break_dir": None})

    try:
        m = calculate_macd(closes)
        _add("macd", m.get("flipped_bars_ago"),
             flip_close_ts(closed, m.get("flipped_bars_ago")), m.get("previous_direction"))
    except Exception:
        pass
    try:
        e = calculate_ema_trend(closes)
        _add("ema50", e.get("flipped_bars_ago"),
             flip_close_ts(closed, e.get("flipped_bars_ago")), e.get("previous_direction"))
    except Exception:
        pass
    try:
        st = calculate_supertrend(closed)
        _add("supertrend", st.get("flipped_bars_ago"), st.get("flipped_ts"),
             direction=st.get("direction"))
    except Exception:
        pass
    try:
        ich = calculate_ichimoku(closed)
        _add("ichimoku", ich.get("tk_flipped_bars_ago"), ich.get("tk_flipped_ts"),
             ich.get("tk_previous_direction"))
    except Exception:
        pass
    try:                                                 # golden / death cross (needs 200+ closes)
        mc = candle_analysis.ma_cross(closed, candle_analysis.sma_series(closes, 50),
                                      candle_analysis.sma_series(closes, 200))
        last = mc.get("last")
        if last:
            _add("ma_cross", last["bars_ago"], flip_close_ts(closed, last["bars_ago"]),
                 direction="bullish" if last["type"] == "golden" else "bearish")
    except Exception:
        pass
    return found


# ── Daily Telegram list (1D / 1W) ────────────────────────────────────────────
# Once a day after the 1D close, the channel gets a LIST of every 1D/1W read
# from its last DAILY_READ_WINDOW candles (3 + 2 grace) that has neither played
# out nor failed: forming and confirmed RSI divergence, RSI reversal and
# indicator flips. A read that has PLAYED OUT stays listed, marked, for
# DAILY_PLAYED_OUT_KEEP more candles after the candle it played out on, then
# drops off. A divergence that FAILED (closed past its pivot low/high) is shown
# once, marked; an invalidated RSI reversal drops at once.
DAILY_READ_TFS = ("1D", "1W")
DAILY_READ_WINDOW = 5            # 3 candles + 2 more: event age 0–4
DAILY_PLAYED_OUT_KEEP = 2         # telegram_digest.PLAYED_OUT_KEEP (the "drops off" text)
_PIVOT_WINDOW = 3                # detectors confirm a pivot 3 closes after it
_RSI_MARK_PLAYOUT_PCT = 0.03     # candle_analysis.RSI_MARK_PLAYOUT_PCT


def _played_ago(closed, rsi, start, bullish, pct, need_rsi=True):
    """Bars ago of the FIRST close after `start` at which a read played out:
    price closed `pct` past the start candle's close in the called direction
    (and, for divergences, RSI back across 50). None if it hasn't."""
    try:
        base = float(closed[start]["close"])
    except (IndexError, KeyError, TypeError, ValueError):
        return None
    last = len(closed) - 1
    for k in range(start + 1, last + 1):
        c = float(closed[k]["close"])
        moved = c >= base * (1 + pct) if bullish else c <= base * (1 - pct)
        r = rsi[k] if k < len(rsi) else None
        rsi_ok = (not need_rsi) or (r is not None and (r >= DIVERGENCE_PLAYOUT_RSI
                                                       if bullish else r <= DIVERGENCE_PLAYOUT_RSI))
        if moved and rsi_ok:
            return last - k
    return None


def _invalidated_ago(closed, start, bullish):
    """Bars ago of the FIRST close after `start` beyond the pivot candle's
    extreme: below its low for a bullish read, above its high for a bearish
    one. That breaks the idea. None if it hasn't happened."""
    try:
        lvl = float(closed[start]["low"] if bullish else closed[start]["high"])
    except (IndexError, KeyError, TypeError, ValueError):
        return None
    last = len(closed) - 1
    for k in range(start + 1, last + 1):
        c = float(closed[k]["close"])
        if (c < lvl) if bullish else (c > lvl):
            return last - k
    return None


def _div_status(event_age, played_ago, failed_ago, *, confirmed=True):
    """(show, status) for a divergence: whichever of played-out / invalidated
    happened FIRST decides. Invalidated shows once, on the candle it broke
    (marked ✗ failed), then drops."""
    if failed_ago is not None and (played_ago is None or failed_ago > played_ago):
        in_window = event_age is not None and event_age - failed_ago < DAILY_READ_WINDOW
        return in_window and failed_ago == 0, "invalidated"
    return _keep(event_age, played_ago, confirmed=confirmed)


def _keep(event_age, played_ago, *, confirmed=True):
    """(show, status) for a read by the daily-list rules.

    A read whose move played out BEFORE it was confirmed (the play-out candle
    is older than the confirming one), or a forming read that has already
    played out, is never listed ("played_out_early"): by the time it could be
    posted the move it points to had already happened."""
    if played_ago is not None and (not confirmed or event_age is None
                                   or played_ago > event_age):
        return False, "played_out_early"
    if played_ago is None:
        return event_age is not None and 0 <= event_age < DAILY_READ_WINDOW, "active"
    # Played out: keep for DAILY_PLAYED_OUT_KEEP candles after it played out,
    # if it was still inside the window when it did.
    was_in_window = event_age is not None and event_age - played_ago < DAILY_READ_WINDOW
    return (was_in_window and played_ago <= DAILY_PLAYED_OUT_KEEP), "played_out"


def _daily_reads_for(closed: list, tf: str) -> list:
    """All reads for the daily list on one closed-candle series (symbol added
    by the caller). Each carries status active / played_out."""
    if not closed or len(closed) < 40:
        return []
    ts_list = [c.get("timestamp") for c in closed]
    last_i = len(closed) - 1
    rsi = calculate_rsi_series([c.get("close") for c in closed])
    out = []

    # RSI divergence: confirmed, or forming.
    try:
        div = detect_rsi_divergence(closed, rsi)
        curr = ((div.get("points") or {}).get("curr") or {}).get("timestamp")
        kind_s = str(div.get("type") or "")
        if curr in ts_list and kind_s:
            bullish = kind_s.endswith("bullish")
            hidden = kind_s.startswith("hidden")
            ci = ts_list.index(curr)
            pivot_age = last_i - ci
            played = _played_ago(closed, rsi, ci, bullish, DIVERGENCE_PLAYOUT_PCT)
            failed = _invalidated_ago(closed, ci, bullish)
            side = "Bullish" if bullish else "Bearish"
            if div.get("forming"):
                show, status = _div_status(pivot_age, played, failed, confirmed=False)
                if show:
                    out.append({"kind": "divergence_forming", "status": status,
                                "label": f"Forming {side} RSI Divergence",
                                "direction": "bullish" if bullish else "bearish",
                                "rsi_gap": div.get("strength"), "break_ts": curr,
                                "age_candles": pivot_age,
                                "closes_to_confirm": div.get("closes_to_confirm"),
                                "played_ago": played})
            elif div.get("status") != "expired":
                show, status = _div_status(pivot_age - _PIVOT_WINDOW, played, failed)
                if show:
                    out.append({"kind": "divergence", "status": status,
                                "label": f"{'Hidden ' if hidden else ''}{side} RSI Divergence",
                                "direction": "bullish" if bullish else "bearish",
                                "rsi_gap": div.get("strength"), "break_ts": curr,
                                "age_candles": pivot_age, "played_ago": played})
    except Exception:
        pass

    # RSI reversal (oversold bottom / overbought top), newest marker.
    try:
        marks = candle_analysis.rsi_swing_markers(closed, rsi)
        if marks:
            m = marks[-1]
            if m.get("timestamp") in ts_list and m.get("status") != "invalidated":
                mi = ts_list.index(m["timestamp"])
                bottom = m.get("kind") == "oversold_bottom"
                played = _played_ago(closed, rsi, mi, bottom, _RSI_MARK_PLAYOUT_PCT,
                                     need_rsi=False)
                show, status = _keep((last_i - mi) - _PIVOT_WINDOW, played)
                if show:
                    out.append({"kind": "rsi_swing", "status": status,
                                "label": "RSI Oversold Bottom" if bottom else "RSI Overbought Top",
                                "direction": "bullish" if bottom else "bearish",
                                "rsi": m.get("rsi"), "break_ts": m["timestamp"],
                                "age_candles": last_i - mi, "played_ago": played})
    except Exception:
        pass

    # Indicator flips in the last 3 candles (a flip is superseded, not "played
    # out": if it flips back, the new flip is what's listed).
    for f in _indicator_flips_for(closed, tf, fresh_bars=DAILY_READ_WINDOW - 1):
        out.append({**f, "status": "active"})

    # Unusual candles (anomalies): a long same-colour run, a failed breakout /
    # breakdown. Context reads: listed, never scored or stored for the publish.
    if tf in anomalies.MIN_STREAK:
        out.extend(anomalies.reads(closed, tf))
    return out


def _daily_market_reads(symbols=None, tfs=None) -> list:
    """The daily list across coins × timeframes (default 1D, 1W; the morning
    Market Update adds the USA week and the month), in parallel. Coins with
    demo/stale data are skipped (and logged), like the alert scan."""
    symbols = symbols or list(SCAN_SYMBOLS)
    tfs = tuple(tfs or DAILY_READ_TFS)
    skipped: dict = {}

    def _one(pair):
        sym, tf = pair
        try:
            closed, why = _fetch_alert_candles(sym, tf)
        except Exception:
            closed, why = [], "fetch_failed"
        if why:
            skipped[f"{sym}:{tf}"] = why
            return []
        return [{"symbol": sym, "timeframe": tf, **r} for r in _daily_reads_for(closed, tf)]

    pairs = [(sym, tf) for sym in symbols for tf in tfs]
    found: list = []
    with ThreadPoolExecutor(max_workers=12) as ex:
        for res in ex.map(_one, pairs):
            found.extend(res)
    bad = {k: v for k, v in skipped.items() if v in ("demo", "stale")}
    if bad:
        print(f"[daily-list] skipped {len(bad)} coin/timeframe(s) with unusable data: {bad}")
    return found


def _scan_confirmed_patterns(symbols=None, tfs=None) -> list:
    """Scan for freshly-confirmed patterns not yet alerted; atomically CLAIM each
    (exact-once via KV) and return only the newly-claimed ones. The candle fetches
    run in PARALLEL over (symbol, timeframe) pairs so the scan stays well within
    the serverless timeout; KV claims run sequentially afterwards (fast + keeps
    the exact-once writes single-threaded)."""
    symbols = symbols or list(SCAN_SYMBOLS)
    tfs     = tfs or PATTERN_ALERT_TFS

    skipped: dict = {}

    def _scan(pair):
        sym, tf = pair
        try:
            closed, why = _fetch_alert_candles(sym, tf)
        except Exception:
            closed, why = [], "fetch_failed"
        if why:
            skipped[f"{sym}:{tf}"] = why
            return []
        out = []
        for pat in _confirmed_patterns_for(closed, tf):
            if pat.get("kind") not in TELEGRAM_ALERT_KINDS:
                continue                 # chart patterns: dashboard only, not Telegram
            # Telegram is a one-shot notification that can't update, so skip an
            # RSI reversal whose reversal has already played out or been
            # invalidated — don't ping about a spent or void signal. The in-app
            # bell still shows it (labelled with that status). Everything else,
            # and any active reversal, alerts as before.
            if (pat.get("kind") in ("rsi_swing", "divergence")
                    and pat.get("status") not in (None, "active")):
                continue
            out.append({"symbol": sym, "timeframe": tf, **pat})
        for flip in _indicator_flips_for(closed, tf):
            out.append({"symbol": sym, "timeframe": tf, **flip})
        return out

    pairs = [(sym, tf) for sym in symbols for tf in tfs]
    found: list = []
    with ThreadPoolExecutor(max_workers=12) as ex:
        for res in ex.map(_scan, pairs):
            found.extend(res)

    bad = {k: v for k, v in skipped.items() if v in ("demo", "stale")}
    if bad:
        print(f"[alerts] skipped {len(bad)} coin/timeframe(s) with unusable data: {bad}")
    new_alerts = []
    for pat in found:
        # kv.claim is atomic SET-NX: True only for the first caller, so a
        # confirmation alerts exactly once even across cold starts.
        if _kv_claim(_pattern_alert_id(pat["symbol"], pat["timeframe"], pat)):
            new_alerts.append(pat)
    return new_alerts

def _fetch_fear_greed() -> Dict:
    """Fear & Greed Index from Alternative.me (free, updates daily). Cached 1 h."""
    with _fng_lock:
        if time.time() - _fng_cache["ts"] < 3600 and _fng_cache["value"] is not None:
            return dict(_fng_cache)
    try:
        import urllib.request, json as _json
        with urllib.request.urlopen("https://api.alternative.me/fng/?limit=1", timeout=5) as r:
            d = _json.loads(r.read())["data"][0]
            result = {"value": int(d["value"]), "label": d["value_classification"]}
        with _fng_lock:
            _fng_cache.update(result)
            _fng_cache["ts"] = time.time()
        return result
    except Exception:
        with _fng_lock:
            return {"value": _fng_cache.get("value"), "label": _fng_cache.get("label")}


# ── BTC cycle-top signals ─────────────────────────────────────────────────────
# The mirror of the realized-price floor: where is the probable cycle CEILING?
#   - MVRV top band: realized price × 3.5 (every cycle top hit MVRV 3.5-4)
#   - Pi Cycle Top: 111DMA crossing above 2×350DMA (nailed 2013/2017/2021 tops)
#   - Mayer Multiple: price / 200DMA, >2.4 = historically overheated
_top_cache: dict = {}

def _btc_top_signals(realized_price, spot_price=None):
    cached = _top_cache.get("top")
    # Successful results cache 1h; failures retry after 10 min
    if cached and time.time() - cached[1] < (3600 if cached[0] else 600):
        out = cached[0]
    else:
        out = None
        try:
            daily = client.get_spot_klines("BTCUSDT", "1d", 1000) or []
            closes = [c["close"] for c in daily]
            # Binance (1000 daily candles) is geo-blocked on some hosts and the
            # fallback exchanges cap at ~300 — not enough for the 350DMA the Pi
            # Cycle needs. Stitch CoinGecko's 365-day daily history in that case.
            if len(closes) < 350:
                try:
                    # NOTE: no interval param — it's Enterprise-only on CoinGecko;
                    # days>90 auto-returns daily granularity on the free tier.
                    _r = _requests.get(
                        "https://api.coingecko.com/api/v3/coins/bitcoin/market_chart",
                        params={"vs_currency": "usd", "days": 365},
                        timeout=8, headers={"User-Agent": "CryptoBadshah/2.0"})
                    _prices = (_r.json() or {}).get("prices") or []
                    if len(_prices) >= 350:
                        closes = [p[1] for p in _prices]
                except Exception:
                    pass
            n = len(closes)
            # Degrade gracefully: Binance (1000 daily) may be geo-blocked on the
            # host and fallback exchanges return ~300 candles — compute whatever
            # the available history allows. Mayer needs 200d; Pi Cycle needs 350d.
            if n >= 30:
                price  = closes[-1]
                dma200 = sum(closes[-200:]) / 200 if n >= 200 else None
                dma111 = sum(closes[-111:]) / 111 if n >= 111 else None
                dma350 = sum(closes[-350:]) / 350 if n >= 350 else None
                pi_ratio = dma111 / (2 * dma350) if (dma111 and dma350) else None
                mayer    = price / dma200 if dma200 else None
                out = {
                    "price":        round(price, 0),
                    "n_days":       n,
                    "pi_ratio":     round(pi_ratio, 3) if pi_ratio else None,
                    "pi_crossed":   bool(pi_ratio and pi_ratio >= 1.0),
                    "pi_dma111":    round(dma111, 0) if dma111 else None,
                    "pi_target":    round(2 * dma350, 0) if dma350 else None,
                    "mayer":        round(mayer, 2) if mayer else None,
                    "mayer_band":   round(dma200 * 2.4, 0) if dma200 else None,
                }
        except Exception:
            out = None
        _top_cache["top"] = (out, time.time())

    # Even with zero candle history, the MVRV top band needs only the realized
    # price — never show nothing when we can show the ceiling.
    if out is None:
        if not realized_price:
            return None
        out = {"price": round(spot_price, 0) if spot_price else None, "n_days": 0,
               "pi_ratio": None, "pi_crossed": False, "pi_dma111": None,
               "pi_target": None, "mayer": None, "mayer_band": None}
    out = dict(out)
    if not out.get("price") and spot_price:
        out["price"] = round(spot_price, 0)
    if realized_price:
        out["top_band"] = round(realized_price * 3.5, 0)   # MVRV 3.5 ceiling
        if out.get("price"):
            out["top_band_dist_pct"] = round((out["top_band"] / out["price"] - 1) * 100, 1)
    # Zone summary for scoring/UI
    heat = 0
    if out.get("pi_crossed"):                                heat += 2
    elif out.get("pi_ratio") and out["pi_ratio"] >= 0.92:    heat += 1
    if out.get("mayer") and out["mayer"] >= 2.4:             heat += 2
    elif out.get("mayer") and out["mayer"] >= 2.0:           heat += 1
    if out.get("top_band_dist_pct") is not None and out["top_band_dist_pct"] <= 10:
        heat += 2
    out["heat"] = heat   # 0-6: 0-1 cool, 2-3 warming, 4+ top-zone
    out["zone"] = "top-zone" if heat >= 4 else "warming" if heat >= 2 else "cool"
    return out


# ── Volatility regime ─────────────────────────────────────────────────────────
_vol_regime = candle_analysis.vol_regime


# ── Higher-timeframe swing levels ─────────────────────────────────────────────
# Traders read a low-timeframe chart against the structure set by the higher
# timeframes: the 1D / 1W / 1M swing highs and lows are the levels that actually
# turn price. We project each strictly-higher anchor TF's swing high & low onto
# the current chart as horizontal reference lines.
#
# All three anchors are derived from ONE deep DAILY series (not three separate
# weekly/monthly fetches). This matters: separate fetches can land on different
# sources (e.g. 1W from OKX, 1M from CoinGecko) whose prices don't line up, which
# produced impossible readings like a monthly low ABOVE the weekly low. Windowing
# a single daily series over calendar-nested lookbacks guarantees both source
# consistency AND correct nesting (1M range ⊇ 1W range ⊇ 1D range), because the
# min/max over a longer window can only widen the range.
_HTF_ANCHORS   = ["1D", "1W", "1M"]
_TF_ORDER      = ["1H", "2H", "4H", "8H", "12H", "1D", "1W", "2W", "3W", "1M"]
# Lookback in DAILY candles per anchor — nested calendar spans (~1mo / ~5mo / ~1yr)
_HTF_LOOKBACK  = {"1D": 30, "1W": 140, "1M": 365}
_htf_cache: dict = {}
_htf_cache_lock  = _threading.Lock()


def _htf_anchor_tfs(timeframe: str) -> list:
    """Which anchor TFs (1D/1W/1M) sit strictly above `timeframe`.
    2H/4H/8H/12H → 1D,1W,1M · 1D → 1W,1M · 1W/2W/3W → 1M · 1M → none."""
    try:
        cur = _TF_ORDER.index(timeframe)
    except ValueError:
        return []
    return [a for a in _HTF_ANCHORS if _TF_ORDER.index(a) > cur]


def _daily_history(symbol: str) -> Optional[list]:
    """Deep CLOSED daily candles for a symbol, cached 30 min. Shared by every
    timeframe's HTF-level computation. Returns None on demo/synthetic data so we
    never project fake levels onto a real chart."""
    now  = datetime.now(timezone.utc)
    half = (now.minute // 30) * 30
    key  = f"htfd1_{symbol}_{now.strftime('%Y%m%d%H')}{half:02d}"
    with _htf_cache_lock:
        e = _htf_cache.get(("_daily", symbol))
        if e and e.get("key") == key:
            return e["data"]

    data = None
    _saved_src = client.data_source          # don't let this fetch clobber the
    try:                                     # caller's captured data_source
        bs = SYMBOLS[symbol]
        raw = client.get_spot_klines(bs, "1d", 365)
        src = client.data_source
        closed, _live = _split_closed(raw, 86400)
        if src != "demo" and closed and len(closed) >= 20:
            data = closed
    except Exception:
        data = None
    finally:
        client.data_source = _saved_src

    with _htf_cache_lock:
        _htf_cache[("_daily", symbol)] = {"key": key, "data": data}
    return data


def _weekly_history(symbol: str) -> Optional[list]:
    """About 8 years of CLOSED weekly candles, cached 30 min (major_levels).
    None on demo data, so no fake levels are drawn."""
    now = datetime.now(timezone.utc)
    key = f"wk_{symbol}_{now.strftime('%Y%m%d%H')}{(now.minute // 30) * 30:02d}"
    with _htf_cache_lock:
        e = _htf_cache.get(("_weekly", symbol))
        if e and e.get("key") == key:
            return e["data"]
    data = None
    _saved_src = client.data_source
    try:
        raw = client.get_spot_klines(SYMBOLS[symbol], "1w", 450)
        src = client.data_source
        closed, _live = _split_closed(raw, 7 * 86400)
        if src != "demo" and closed and len(closed) >= 20:
            data = closed
    except Exception:
        data = None
    finally:
        client.data_source = _saved_src
    with _htf_cache_lock:
        _htf_cache[("_weekly", symbol)] = {"key": key, "data": data}
    return data


def _major_levels_for(symbol: str, timeframe: str, closed: list) -> tuple:
    """(major_levels, megaphone) for 1D and higher timeframes; display only."""
    if timeframe not in ("1D", "1W", "2W", "3W", "1M") or not closed:
        return None, None
    try:
        import major_levels as _ml
        wk = _weekly_history(symbol)
        lv = _ml.levels(wk, float(closed[-1]["close"])) if wk else None
        return lv, _ml.megaphone(closed[-60:])
    except Exception:
        return None, None


def _weekly_sfp_for(symbol: str, timeframe: str, closed: list):
    """The newest bullish weekly SFP of the last 4 closed weeks (1D+); display only."""
    if timeframe not in ("1D", "1W", "2W", "3W", "1M") or not closed:
        return None
    try:
        import weekly_sfp as _ws
        return _ws.latest(_weekly_history(symbol), float(closed[-1]["close"]))
    except Exception:
        return None


def _collect_htf_levels(symbol: str, timeframe: str) -> list:
    """Swing high/low of every anchor TF above `timeframe`, derived from one
    daily series so the levels are source-consistent and correctly nested."""
    tfs = _htf_anchor_tfs(timeframe)
    if not tfs:
        return []
    daily = _daily_history(symbol)
    if not daily:
        return []
    out = []
    for tf in tfs:
        lb  = min(_HTF_LOOKBACK.get(tf, 140), len(daily))
        win = daily[-lb:]
        if not win:
            continue
        hi_c = max(win, key=lambda c: c["high"])
        lo_c = min(win, key=lambda c: c["low"])
        out.append({
            "tf":      tf,
            "high":    round(hi_c["high"], 8),
            "low":     round(lo_c["low"], 8),
            "high_ts": hi_c["timestamp"],
            "low_ts":  lo_c["timestamp"],
        })
    return out


def _mark_oi_scored(oi) -> None:
    """Mark the OI dict scored (True / False, with a reason). Only an OI change
    over ~5 candles of THIS timeframe is scored - the quadrant, the squeeze
    read and signals' OI points all assume that window. OKX is the one source
    that measures it; CoinGlass (14 x 8h bars) and the Binance fallback (14
    daily bars) measure something else, and a mock estimate is not data."""
    if not oi:
        return
    src = oi.get("source")
    oi["scored"] = src == "okx" and bool(oi.get("window_bars"))
    if not oi["scored"]:
        oi["not_scored"] = ("estimate only - no live open-interest source" if src == "mock"
                            else f"{src or 'this source'} does not measure ~5 candles of "
                                 "this timeframe")


def _liq_for_bias(liq: dict) -> dict:
    """A mock liquidation estimate never leans the max-pain bias (the OI
    squeeze half still counts when the OI itself is scored)."""
    return {} if (liq or {}).get("source") == "mock" else (liq or {})


def _liquidation_bias(liq: dict, oi: dict) -> dict:
    """
    The "max pain" DIRECTION from realized liquidations + the OI squeeze read.

    This is NOT the Coinglass resting-leverage liquidation map (that needs a paid
    tier). It answers a narrower question from what we already have: which way
    does forced-position pain currently lean?

      * Forward-looking (weighted strongest): who is crowding in RIGHT NOW, from
        the OI squeeze quadrant — shorts piling in on a drop is short-squeeze
        fuel (pain to the UPSIDE); crowded longs on hot funding is long-squeeze
        risk (pain to the DOWNSIDE).
      * Corroborating: which side has been getting liquidated more recently — the
        already-over-leveraged side.

    Returns {direction: upside|downside|balanced, strength: strong|lean|None,
    reason, up_score, down_score}. Direction is the side price would move to
    inflict the most pain.
    """
    longs   = float(liq.get("longs_liquidated") or 0.0)
    shorts  = float(liq.get("shorts_liquidated") or 0.0)
    squeeze = (oi or {}).get("squeeze")
    up, down, reasons = 0, 0, []

    if squeeze == "short_squeeze_fuel":
        up += 2
        reasons.append("shorts piling in as price falls — short-squeeze fuel")
    elif squeeze == "long_squeeze_risk":
        down += 2
        reasons.append("crowded longs on hot funding — long-squeeze risk")

    total = longs + shorts
    if total > 0:
        skew = (shorts - longs) / total          # + → shorts hit harder
        if skew >= 0.2:
            up += 1
            reasons.append("shorts taking the bulk of recent liquidations")
        elif skew <= -0.2:
            down += 1
            reasons.append("longs taking the bulk of recent liquidations")

    if up == down:
        return {"direction": "balanced", "strength": None, "up_score": up,
                "down_score": down,
                "reason": "leverage roughly balanced — no clear max-pain direction"}
    direction = "upside" if up > down else "downside"
    strength  = "strong" if abs(up - down) >= 2 else "lean"
    return {"direction": direction, "strength": strength,
            "up_score": up, "down_score": down, "reason": "; ".join(reasons)}


# ── Core analysis ─────────────────────────────────────────────────────────────
def _rsi_forming_watch(closed, timeframe):
    try:
        import live_divergence as _ld
        return _ld.forming(closed, 2 if timeframe in candle_analysis.WEEKLY_TFS else 3)
    except Exception:
        return None


def _rsi_live_watch(closed, live):
    try:
        import live_divergence as _ld
        return _ld.watch(closed, live)
    except Exception:
        return None


def _money_leans_live() -> dict:
    """{"premium": side|None, "stable": side|None} from the latest stored
    reading if it is fresh (<= 2 days); {} otherwise. Never raises."""
    try:
        s = _hlliq_get("moneylean", None) or {}
        if not s.get("day") or int(time.time() * 1000) - int(s["day"]) > 2 * 86_400_000 + 3_600_000:
            return {}
        return {"premium": s.get("premium"), "stable": s.get("stable")}
    except Exception:
        return {}


def _prev_tp1_reached(closed: list, symbol: str, *, signal_fn=None):
    """{"direction", "tp1"} when the signal on the closed weeks BEFORE the last
    one was LONG / SHORT at 62+ and the last closed week reached its TP1 (as
    tp_reached_test: the candle-only signal); else None. Never raises."""
    try:
        if len(closed) < 61:
            return None
        import tp_reached_test as _tt
        fn = signal_fn or (lambda w: generate_signal(
            candle_analysis.build_candle_analysis(list(w), "1W", symbol)))
        prev = fn(closed[-151:-1]) or {}
        hit = _tt.reached(prev, closed[-1])
        if hit["tp1"]:
            return {"direction": prev["direction"], "tp1": (prev.get("tp_targets") or [None])[0]}
    except Exception:
        return None
    return None


def build_analysis(symbol: str, timeframe: str) -> dict:
    bs       = SYMBOLS[symbol]
    # The business week (Mon-Fri, closing Saturday 00:00 UTC) is built from
    # daily candles and then analysed with the weekly parameters: it is a week
    # of trading, minus the weekend. Everything downstream sees "1W"; only the
    # candles, the closed/live split and the close time are its own.
    business = timeframe == close_publish.BUSINESS
    if business:
        timeframe = "1W"
    interval = TF_INTERVAL.get(timeframe, "1w")
    limit    = TF_LIMIT.get(timeframe, 120)

    if business:
        spot    = close_publish.business_weeks(
            client.get_spot_klines(bs, "1d", BUSINESS_WEEK_DAYS))
        spot_source = client.data_source
        futures = close_publish.business_weeks(
            client.get_futures_klines(bs, "1d", BUSINESS_WEEK_DAYS))
        futures_real = client.futures_real
    else:
        spot    = client.get_spot_klines(bs, interval, limit)
        spot_source = client.data_source
        futures = client.get_futures_klines(bs, interval, limit)
        futures_real = client.futures_real   # False → perp market unavailable for this token

    if timeframe in TF_AGG:
        n       = TF_AGG[timeframe]
        spot    = client.aggregate_candles(spot, n)
        futures = client.aggregate_candles(futures, n)

    # ── Closed-candle separation (repaint elimination) ────────────────────────
    # ALL signal-producing features are computed from CLOSED candles only. The
    # still-forming candle repaints (its high/low/close change every tick), so
    # feeding it to indicators makes signals flicker and back-tests lie. We keep
    # the live candle aside purely for display and freshness checks.
    _interval_s   = TF_SECONDS["BW"] if business else TF_SECONDS.get(timeframe, 3600)
    _spot_full    = spot
    spot, live_candle = _split_closed(spot, _interval_s)
    futures, _live_fut = _split_closed(futures, _interval_s)
    live_price  = (live_candle or (_spot_full[-1] if _spot_full else None) or {}).get("close")
    signal_price = spot[-1]["close"] if spot else None

    # Use CoinGlass for richer derivatives data when API key is configured
    if cg_client.enabled:
        funding = funding_for(bs)
        oi      = open_interest_for(bs, timeframe)
        liq     = cg_client.get_liquidations(bs)  or client.get_liquidations(bs)
    else:
        funding = funding_for(bs)
        oi      = open_interest_for(bs, timeframe)
        liq     = client.get_liquidations(bs)

    # ── OI-price quadrant + squeeze-fuel classification ───────────────────────
    # OI change (measured over ~5 candles of THIS timeframe) × price direction
    # tells who is entering the market. Two quadrants are squeeze setups:
    #   price ↓ + OI ↑  → new SHORTS piling in → short-squeeze fuel (bullish
    #                     reversal potential, esp. when funding isn't positive)
    #   price ↑ + OI ↑ + hot funding → crowded LONGS → long-squeeze risk
    # Only an OI change measured over ~5 candles of THIS timeframe is scored
    # (the quadrant, the squeeze read and signals' OI points all assume it).
    # OKX is the one source that measures that window; CoinGlass (14 x 8h
    # bars) and the Binance fallback (14 daily bars) measure something else,
    # and a mock estimate is not data at all - those are shown, not scored.
    _mark_oi_scored(oi)
    if oi and oi.get("scored") and len(spot) >= 6:
        _px0 = spot[-6]["close"]
        _px_chg = (spot[-1]["close"] - _px0) / _px0 * 100 if _px0 else 0.0
        _oic = oi.get("change_pct", 0.0) or 0.0
        _fr  = 0.0 if (funding or {}).get("source") == "mock" else \
            ((funding or {}).get("current", 0.0) or 0.0)
        # Thresholds scale with the timeframe — the OI change is measured over
        # ~5 candles of THIS TF, so ±5% (a fine bar for a multi-day window) is
        # nearly unreachable in 5 hours. (quad_min, strong_min) in %:
        _OI_THR = {
            "1H": (0.8, 2.5), "2H": (1.0, 3.0), "4H": (1.5, 4.0),
            "8H": (2.0, 5.0), "12H": (2.5, 5.5), "1D": (3.0, 6.0),
            "1W": (5.0, 10.0), "2W": (5.0, 10.0), "3W": (5.0, 10.0), "1M": (5.0, 10.0),
        }
        _qmin, _smin = _OI_THR.get(timeframe, (2.0, 5.0))
        _px_q, _px_s = 0.4, 1.2
        quad = sq = None
        if _oic >= _qmin and _px_chg <= -_px_q:
            quad = "shorts_building"
            if _oic >= _smin and _px_chg <= -_px_s and _fr <= 0.01:
                sq = "short_squeeze_fuel"
        elif _oic >= _qmin and _px_chg >= _px_q:
            quad = "longs_building"
            if _oic >= _smin and _fr >= 0.02:
                sq = "long_squeeze_risk"
        elif _oic <= -_qmin and _px_chg >= _px_q:
            quad = "short_covering"
        elif _oic <= -_qmin and _px_chg <= -_px_q:
            quad = "long_liquidation"
        oi["quadrant"]      = quad
        oi["squeeze"]       = sq
        oi["px_change_pct"] = round(_px_chg, 2)
        oi["thr_strong"]    = _smin
        oi["thr_quad"]      = _qmin

    # Liquidation / squeeze "max pain" direction from realized liquidations + the
    # OI squeeze read (not a resting-leverage map — that needs a paid tier).
    if liq:
        # A mock liquidation estimate never leans the bias; the OI squeeze half
        # still counts when the OI is real (scored).
        liq["bias"] = _liquidation_bias(_liq_for_bias(liq), oi or {})

    # ── External fetches — the half that cannot be replayed ──────────────────
    long_short   = client.get_long_short_ratio(bs)
    fear_greed   = _fetch_fear_greed()
    news         = fetch_news_sentiment(bs)

    # Aggregated spot CVD: real taker buy/sell deltas from Binance+OKX+MEXC in
    # parallel. price_map converts base-coin sources (OKX spot) to USD by
    # timestamp before summing, so the total stays in one unit. When every
    # source fails, the shared builder's candle estimate stands in.
    _cvd_price_map = {int(c["timestamp"]): c["close"] for c in spot if c.get("close")}
    spot_cvd = fetch_aggregated_spot_cvd(bs, interval, limit,
                                         price_map=_cvd_price_map) or None
    # Only compute futures CVD when we have real perp candles — if
    # get_futures_klines fell back to spot data, futures CVD would be identical
    # to spot CVD (misleading).
    # Futures CVD: REAL taker flow first (Binance + OKX perps, USD), the same
    # kind as the aggregated spot CVD it is compared with. The candle estimate
    # (buy share guessed from the close's place in the range) only when no real
    # source answers. (Nov 2026: the estimate on OKX contract volume was the
    # default and read "futures 5147x spot".)
    fut_cvd = fetch_aggregated_futures_cvd(bs, interval, limit, price_map=_cvd_price_map)
    if fut_cvd:
        futures_real = True       # genuine perp taker data
    elif futures_real:
        fut_cvd = calculate_cvd(futures, "futures")

    # CoinGlass aggregated CVD: real taker buy/sell volume across
    # Binance+Bybit+OKX+others. Used when a CoinGlass key is configured and
    # Binance futures didn't answer (geo-blocked or unlisted): with Binance in
    # the Binance+OKX aggregate, that stays - the same exchanges as spot CVD.
    agg_cvd = (cg_client.get_aggregated_cvd(bs, interval)
               if cg_client.enabled and not has_binance(fut_cvd) else None)
    if agg_cvd:
        fut_cvd = agg_cvd  # real taker data beats candle close/open estimation
        agg_cvd = None      # avoid double-counting in CVD divergence calc

    market_cap    = client.get_market_cap(bs)
    order_book    = client.get_order_book_walls(bs, market_cap=market_cap)

    # ── Everything derived from candles — the half that CAN be replayed ──────
    # One builder, called by production here and by portfolio_backtest over
    # history. Calling the same generate_signal proves nothing if the two hand
    # it different dictionaries, and for a long time they did: the replay had no
    # liquidity-pool ladder, no equal levels, no BOS streak, no reversal or
    # triangle patterns, no deep swing levels and no volatility regime.
    _cd = candle_analysis.build_candle_analysis(
        spot, timeframe, symbol,
        market_cap=market_cap, spot_cvd=spot_cvd, futures_cvd=fut_cvd)
    spot_cvd = _cd["spot_cvd"]          # the candle estimate, if the fetch failed

    # Exchange netflow: coins flowing into exchanges (sell pressure) vs out (HODLing).
    # Only available for BTC/ETH via CoinGlass. Panel stays hidden for other tokens.
    whale_sells = cg_client.get_exchange_netflow(bs) if cg_client.enabled else None

    # BTC/ETH: smart-money positioning from tracked Hyperliquid whale wallets
    # (reporting only, cached, watchlist-driven). Guarded — None when the
    # watchlist is empty or the fetch fails, never breaks the analysis.
    try:
        import hl_whales as _hl
        smart_money = _hl.get_smart_money_for(symbol)
    except Exception:
        smart_money = None

    # BTC-only: mining / on-chain signals (cached 1h, fetched from free APIs).
    # This is an ancillary enrichment — a failure in any free on-chain source must
    # NEVER 500 the core price/signal analysis, so it degrades to None.
    try:
        btc_mining = get_btc_mining_signals() if symbol == "BTC" else None
    except Exception:
        btc_mining = None
    if btc_mining:
        try:
            _spot_px = spot[-1]["close"] if spot else None
            btc_mining["top_signals"] = _btc_top_signals(
                btc_mining.get("realized_price"), _spot_px)
        except Exception:
            btc_mining["top_signals"] = None

    # Long-Term Holder supply trend (BTC only): try a real CoinGlass figure
    # first; most plan tiers don't include this on-chain endpoint, so fall
    # back to a proxy computed from data we already have (netflow + SOPR/MVRV).
    lth_supply = None
    if symbol == "BTC":
        if cg_client.enabled:
            lth_supply = cg_client.get_lth_supply("BTC")
        if not lth_supply and btc_mining:
            lth_supply = get_lth_accumulation_proxy(
                netflow=whale_sells,
                sopr_zone=(btc_mining.get("sopr") or {}).get("zone"),
                mvrv_zone=(btc_mining.get("mvrv") or {}).get("zone"),
            )

    # ETF flows: daily net inflow/outflow for US spot ETFs. Assets with live
    # ETFs are defined in etf_flows.ETF_ASSETS (BTC/ETH/SOL/XRP as of mid-2026).
    from etf_flows import ETF_ASSETS as _ETF_ASSETS
    etf_flows = None
    if symbol in _ETF_ASSETS:
        try:
            etf_flows = etf_client.get_etf_flows(symbol)
        except Exception:
            etf_flows = None

    # Macro backdrop: high-impact US releases (CPI, Fed, jobs…). Global to all
    # crypto — cached 6h in macro.py so this call is essentially free per token.
    # Never let a macro fetch failure break the whole analysis response.
    try:
        macro = get_macro_events()
    except Exception:
        macro = None

    # Traditional-market backdrop (DXY / SPX / 10Y), market regime (BTC
    # dominance / stablecoin liquidity / alt rotation) and event-risk window.
    # All cached in their modules; all guarded — never break the analysis.
    try:
        markets = get_market_backdrop()
    except Exception:
        markets = None
    try:
        regime = get_market_regime()
    except Exception:
        regime = None
    try:
        event_risk = get_event_risk()
        if event_risk:
            event_risk["expectation"] = get_event_expectation(event_risk["name"])
    except Exception:
        event_risk = None

    # GOMINING tokenomics: supply trend (burn vs mint), epoch calendar, and
    # on-chain burns once ETHERSCAN_API_KEY is configured.
    gomining_tokenomics = None
    if symbol == "GOMINING":
        try:
            gomining_tokenomics = get_gomining_tokenomics()
        except Exception:
            gomining_tokenomics = None

    # TAO / Bittensor ecosystem: staking, subnet Alpha prices, net TAO flow
    # into subnet pools (Taostats API, cached 30 min; needs TAOSTATS_API_KEY).
    tao_ecosystem = None
    if symbol == "TAO":
        try:
            tao_ecosystem = get_tao_ecosystem()
        except Exception:
            tao_ecosystem = None

    # GoMining advisor: lightweight GOMINING price direction (BTC view only).
    # Uses a simple EMA20 slope on 1D candles — avoids full build_analysis overhead.
    gomining_token_signal = None
    if symbol == "BTC" and "GOMINING" in SYMBOLS:
        try:
            # Fetch WITH the source captured atomically (get_spot_klines_sourced),
            # so a concurrent worker can't relabel demo candles as real between the
            # call and a separate self.data_source read.
            _gm_candles, _gm_src = client.get_spot_klines_sourced("GOMININGUSDT", "1d", 35)
            _gm_candles = _gm_candles or []
            if _gm_candles and len(_gm_candles) >= 5:
                _closes = [c["close"] for c in _gm_candles]
                _price_now = _closes[-1]
                # EMA20 direction
                _ema_dir = _quick_tf_dir("GOMINING", "1D")
                # RSI-like strength proxy: % above/below 20-candle mean
                _mean = sum(_closes[-20:]) / min(20, len(_closes))
                _strength = round(abs(_price_now - _mean) / _mean * 100, 1) if _mean else 0

                # 30-day % change over a MATCHED window from CLOSED daily candles
                # only (drop today's still-forming bar, like every other signal),
                # index -31 for the close 30 spans back, requiring >=31 real closes.
                # Synthetic/demo candles must NOT drive the divergence — a random
                # return could steer a real-funds recommendation — so demo → None.
                def _chg_30d(candles, src):
                    if src == "demo":
                        return None
                    closed, _live = _split_closed(candles, 86400)
                    cl = [c["close"] for c in closed]
                    if len(cl) < 31:
                        return None
                    base = cl[-31]
                    return round((cl[-1] - base) / base * 100, 1) if base and base > 0 else None

                _gm_30d_pct = _chg_30d(_gm_candles, _gm_src)
                # BTC's own 30d change over the same window, for the divergence.
                _btc_30d_pct = None
                try:
                    _btc_c, _btc_src = client.get_spot_klines_sourced("BTCUSDT", "1d", 35)
                    _btc_30d_pct = _chg_30d(_btc_c or [], _btc_src)
                    # Divergence needs BOTH series from real, matched data; if the
                    # GOMINING side was demo, void the BTC side too so the strategy
                    # falls back to the token-trend gate instead of comparing noise.
                    if _gm_src == "demo":
                        _btc_30d_pct = None
                except Exception:
                    _btc_30d_pct = None

                gomining_token_signal = {
                    "direction":      _ema_dir,
                    "strength":       _strength,
                    "price":          _price_now,
                    "change_30d_pct": _gm_30d_pct,
                    "btc_change_30d_pct": _btc_30d_pct,
                }
        except Exception:
            pass
    _gm_tk = None
    if btc_mining:
        try:
            _gm_tk = get_gomining_tokenomics()   # cached 1h — cheap here
        except Exception:
            _gm_tk = None
    gomining_strategy = get_gomining_strategy(btc_mining, gomining_token_signal, _gm_tk) if btc_mining else None

    # Options expiry: use 28 daily candles for 4-week range context (all symbols)
    _daily_candles = spot[-28:] if len(spot) >= 28 else spot
    _btc_price_for_opts = (spot[-1]["close"] if spot else 0) if symbol == "BTC" else 0
    # Only compute full bias for BTC; for ALTs we reuse BTC options data from the
    # recommendations engine so we don't refetch here
    options_expiry = get_options_expiry_data(
        current_price=_btc_price_for_opts,
        candles_4w=_daily_candles,
    ) if symbol == "BTC" else get_options_expiry_data()  # calendar-only for ALTs

    # ── The analysis dict: candle-derived first, external merged on top ──────
    # The order is the contract. Everything replayable comes from the shared
    # builder; everything added below is fetched, live, or clock-bound — which
    # is exactly the set a historical replay has to declare it is missing.
    analysis = dict(_cd)
    analysis.update({
        "live_candle":  live_candle,          # forming candle — display only
        # Live RSI divergence WATCH on the forming candle (live_divergence):
        # display only, unconfirmed, never scored.
        "rsi_live_watch": _rsi_live_watch(spot, live_candle),
        "rsi_forming_watch": _rsi_forming_watch(spot, timeframe),
        "live_price":   live_price,           # latest (possibly unfinished) price
        "signal_price": signal_price,         # last CLOSED close
        "spot_cvd":     spot_cvd,
        "futures_cvd":  fut_cvd,
        "agg_cvd":      agg_cvd,
        "cvd_divergence": detect_cvd_divergence(spot_cvd, fut_cvd, spot),
        "funding_rate": funding,
        "open_interest": oi,
        "liquidations": liq,
        "htf_levels":   _collect_htf_levels(symbol, timeframe),
        "order_book":        order_book,
        "upcoming_holidays": get_upcoming_holidays(),
        "data_source":       spot_source,
        "demo_mode":         spot_source == "demo",
        "futures_available": futures_real,
        "coinglass_enabled": cg_client.enabled,
        "long_short":    long_short,
        "fear_greed":    fear_greed,
        "news":          news,
        "btc_mining":             btc_mining,
        "gomining_strategy":      gomining_strategy,
        "gomining_token_signal":  gomining_token_signal,
        "options_expiry":         options_expiry,
        "whale_sells":            whale_sells,
        "smart_money":            smart_money,
        "lth_supply":             lth_supply,
        "etf_flows":              etf_flows,
        "macro":                  macro,
        "markets":                markets,
        "regime":                 regime,
        "event_risk":             event_risk,
        "gomining_tokenomics":    gomining_tokenomics,
        "tao_ecosystem":          tao_ecosystem,
        "generated_at":           int(time.time() * 1000),
    })
    # Fibonacci golden pocket is produced by build_candle_analysis (so the
    # backtest replays the same input v50 scores as a brake); it is already on
    # `analysis` here. Falls back to a fresh compute only if the builder omitted
    # it (older cached analysis shape).
    if analysis.get("fib") is None:
        try:
            analysis["fib"] = fibonacci_retracement(spot)
        except Exception:
            analysis["fib"] = None

    # Weekly only (calendar 1W, not the business week): did LAST week's 62+
    # signal see its TP1 reached in the week that just closed? Then the
    # same-way signal now takes -10 (tp_reached_test, passed on 1W).
    if timeframe == "1W" and not business:
        analysis["prev_tp1_reached"] = _prev_tp1_reached(spot, symbol)
    # A played-out confirmed RSI divergence scores 0 on the 1D signal
    # (divergence_playout_test, passed both eras, Nov 23 2026).
    if timeframe == "1D" and not business:
        analysis["div_zero_played_out"] = True
    # Money leans (Coinbase premium, stablecoin supply), live on ALT 1D
    # signals at +/-5 (owner, Nov 22 2026). Computed daily at 00:40 UTC by
    # the paper-book run; only a reading at most 2 days old is used.
    if timeframe == "1D" and not business and symbol != "BTC":
        analysis["money_leans"] = _money_leans_live()
    # The 1D money-lean FILTER (lean_filter_1d_test): display of what the
    # publish step does - a 1D pick against a lean is not published.
    if timeframe == "1D" and not business:
        analysis["money_lean_filter"] = _money_leans_live()
    # Multi-year major levels + the megaphone shape (major_levels): display
    # only, never scored. Not for the business week (its own candle set).
    if not business:
        analysis["major_levels"], analysis["megaphone"] = _major_levels_for(symbol, timeframe, spot)
        # The weekly bullish swing failure (weekly_sfp; passed weekly_sfp_test
        # in both eras, Nov 23 2026): display only, never scored.
        analysis["weekly_sfp"] = _weekly_sfp_for(symbol, timeframe, spot)
    analysis["signal"] = generate_signal(analysis)

    # Bull Market Support Band (20W SMA + 21W EMA) — a WEEKLY macro read, so it
    # is computed only on the weekly view where `spot` closes are weekly. Free:
    # reuses candles already fetched, and stays off the scan/publish (2H) path.
    # Read-only in scoring: it is None on the 2H publish path, so it can only
    # ever inform the weekly browse view, never a published signal.
    try:
        analysis["bmsb"] = (
            bull_market_support_band([c["close"] for c in spot], live_price=live_price)
            if timeframe == "1W" else None)
    except Exception:
        analysis["bmsb"] = None

    # Dense market-structure status panel (trend / structure / liquidity),
    # built from data already in `analysis` — no extra fetches.
    try:
        analysis["structure_panel"] = build_structure_panel(analysis)
    except Exception:
        analysis["structure_panel"] = None

    # ── Data-integrity assessment (gates whether this is tradeable) ───────────
    _dq_level, _dq_reasons, _dq_extra = _assess_data_quality(
        timeframe, spot_source, spot, live_price, signal_price)
    analysis["signal_candle_closed_at"] = _dq_extra["signal_candle_closed_at"]
    analysis["data_age_seconds"]        = _dq_extra["data_age_seconds"]
    if business and spot:
        # The business week closes five days after its Monday, not seven.
        _bw_close = int(spot[-1]["timestamp"]) + TF_SECONDS["BW"] * 1000
        analysis["signal_candle_closed_at"] = _bw_close
        analysis["data_age_seconds"] = max(0, int(time.time()) - _bw_close // 1000)
        analysis["timeframe"] = close_publish.BUSINESS
    analysis["data_quality"]            = _dq_level
    analysis["data_quality_reasons"]    = _dq_reasons
    # Tradeable only when data is clean enough to trust as an execution signal.
    analysis["tradeable"] = _dq_level != "invalid"

    # BTC market context for altcoins — same TF direction check so the analysis
    # view shows the same BTC bias that the recommendation engine uses for scoring.
    if symbol != "BTC" and "BTC" in SYMBOLS:
        try:
            # Use BTC's full indicator-based signal (same as viewing BTC analysis),
            # cached 5 min so we don't double the API load on every altcoin request.
            btc_dir  = _get_btc_direction(timeframe)
            sig_dir  = analysis["signal"].get("direction", "NEUTRAL")
            corr     = _BTC_CORR.get(symbol, 1.0)
            aligned  = btc_dir != "NEUTRAL" and btc_dir == sig_dir
            conflict = btc_dir != "NEUTRAL" and btc_dir != sig_dir
            analysis["btc_context"] = {
                "direction":   btc_dir,
                "aligned":     aligned,
                "conflict":    conflict,
                "corr_factor": corr,
            }
        except Exception:
            analysis["btc_context"] = None
    else:
        analysis["btc_context"] = None

    # HTF confluence: fetch direction for each higher TF in parallel
    htf_list = _HTF_DEPS.get(timeframe, [])
    if htf_list:
        with ThreadPoolExecutor(max_workers=min(len(htf_list), 6)) as ex:
            futs     = {tf: ex.submit(_quick_tf_dir, symbol, tf) for tf in htf_list}
            htf_dirs = {tf: fut.result() for tf, fut in futs.items()}
        main_dir = analysis["signal"].get("direction", "NEUTRAL")
        aligned  = [tf for tf, d in htf_dirs.items() if d == main_dir]
        against  = [tf for tf, d in htf_dirs.items() if d != main_dir and d != "NEUTRAL"]
        analysis["htf_confluence"] = {
            "deps":      htf_dirs,
            "main_dir":  main_dir,
            "aligned":   aligned,
            "against":   against,
            "confirmed": len(aligned) >= max(1, len(htf_list) // 2 + 1),
            "warning":   len(against) >= 2,
        }
    else:
        analysis["htf_confluence"] = None

    return analysis


# ── API routes ────────────────────────────────────────────────────────────────
@app.get("/api/connectivity")
def api_connectivity():
    """
    Test all external APIs from inside Vercel.
    Open https://your-app.vercel.app/api/connectivity to see what's live vs blocked.
    """
    import urllib.request as _ur
    import concurrent.futures

    TESTS = [
        # Exact URLs used in production code (not generic pings)
        ("Binance",        "https://api.binance.com/api/v3/klines?symbol=BTCUSDT&interval=1d&limit=1",    "prices/candles (geo-blocked → falls back to OKX)"),
        ("OKX ✦primary",  "https://www.okx.com/api/v5/market/candles?instId=BTC-USDT&bar=1D&limit=1",    "prices/candles — PRIMARY when Binance blocked"),
        ("Bybit",          "https://api.bybit.com/v5/market/kline?symbol=BTCUSDT&interval=D&limit=1",     "prices/candles fallback"),
        ("KuCoin",         "https://api.kucoin.com/api/v1/market/candles?type=1day&symbol=BTC-USDT&startAt=1&endAt=9999999999", "prices/candles fallback"),
        ("Gate.io",        "https://api.gateio.ws/api/v4/spot/candlesticks?currency_pair=BTC_USDT&interval=1d&limit=1", "prices/candles fallback"),
        ("MEXC",           "https://api.mexc.com/api/v3/klines?symbol=BTCUSDT&interval=1d&limit=1",       "prices/candles fallback"),
        ("Kraken",         "https://api.kraken.com/0/public/OHLC?pair=XBTUSD&interval=1440",              "prices fallback"),
        ("LBank",          "https://api.lbkex.com/v2/kline.do?symbol=btc_usdt&size=1&type=day1",          "prices fallback"),
        ("CoinGecko",      "https://api.coingecko.com/api/v3/ping",                                       "market caps / fallback prices"),
        ("Deribit",        "https://www.deribit.com/api/v2/public/get_index_price?index_name=btc_usd",    "options expiry / max pain ✅"),
        ("mempool.space",  "https://mempool.space/api/v1/difficulty-adjustment",                           "BTC mining / difficulty"),
        ("blockchain.info","https://blockchain.info/stats?format=json",                                    "BTC miner revenue"),
        ("CoinMetrics",    "https://community-api.coinmetrics.io/v4/timeseries/asset-metrics?assets=btc&metrics=CapMVRVCur&frequency=1d&page_size=1", "MVRV score"),
        ("Fear & Greed",   "https://api.alternative.me/fng/?limit=1",                                     "market sentiment"),
        # LunarCrush omitted — free tier rate-limits aggressively; key status shown in notes below
        ("CoinGlass",      "https://open-api.coinglass.com/public/v2/funding_usd_history?symbol=BTC&time_type=h8&limit=1", "funding / OI / liquidations"),
    ]

    def _test(name, url, purpose):
        hdrs = {"User-Agent": "CryptoMonk/1.0"}
        lc_key = os.getenv("LUNARCRUSH_API_KEY", "")
        if name == "LunarCrush" and lc_key:
            hdrs["Authorization"] = f"Bearer {lc_key}"
        try:
            req = _ur.Request(url, headers=hdrs)
            with _ur.urlopen(req, timeout=5) as r:
                status = r.status
            return {"name": name, "ok": True,  "purpose": purpose, "status": status}
        except Exception as e:
            msg = str(e)
            rate_limited = "429" in msg
            blocked = "allowlist" in msg or ("403" in msg and "allowlist" in msg)
            needs_key = "401" in msg or ("403" in msg and "allowlist" not in msg)
            if rate_limited:
                return {"name": name, "ok": True, "purpose": purpose,
                        "status": 429, "note": "Rate limited — key is valid, reduce call frequency"}
            return {"name": name, "ok": False, "purpose": purpose,
                    "blocked": blocked, "needs_key": needs_key, "error": msg[:120]}

    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(_test, n, u, p): n for n, u, p in TESTS}
        for fut in concurrent.futures.as_completed(futs):
            results.append(fut.result())

    results.sort(key=lambda r: (not r["ok"], r["name"]))
    live    = [r for r in results if r["ok"]]
    blocked = [r for r in results if not r["ok"] and r.get("blocked")]
    key_req = [r for r in results if not r["ok"] and r.get("needs_key")]
    other   = [r for r in results if not r["ok"] and not r.get("blocked") and not r.get("needs_key")]

    cg_key  = bool(os.getenv("COINGLASS_API_KEY", ""))
    return jsonify({
        "summary": {
            "live":          len(live),
            "blocked":       len(blocked),
            "needs_api_key": len(key_req),
            "other_error":   len(other),
        },
        "notes": {
            "Binance":    "HTTP 451 = geo-blocked (Singapore/US). App auto-falls-back to OKX. Not a problem.",
            "CoinGlass":  f"API key configured: {cg_key}. Without key, funding/OI/liquidations use Binance only.",
            "Bybit":      "403 on time endpoint is normal — candle endpoint works without key.",
            "LunarCrush":  f"Key configured: {bool(os.getenv('LUNARCRUSH_API_KEY'))}. Not tested here (rate-limited). Check /api/news?symbol=BTCUSDT for 'lc_error' field.",
        },
        "live":      live,
        "blocked":   blocked,
        "needs_key": key_req,
        "errors":    other,
    })


@app.get("/api/symbols")
def api_symbols():
    return jsonify(list(SYMBOLS.keys()))


@app.get("/api/news")
def api_news():
    symbol = request.args.get("symbol", "BTCUSDT").upper()
    result = fetch_news_sentiment(symbol)
    if request.args.get("debug"):
        from news import _ssv_pool
        return jsonify({"data": result, "debug": {
            "sosovalue_pool": {"n": len(_ssv_pool.get("articles") or []),
                               "age_s": round(time.time() - _ssv_pool.get("ts", 0)),
                               "status": _ssv_pool.get("status", "")}}})
    return jsonify(result)


@app.get("/api/etf")
def api_etf():
    """ETF flows for one symbol; ?debug=1 shows every source attempt."""
    symbol = request.args.get("symbol", "BTC").upper()
    from etf_flows import ETF_ASSETS as _EA
    data = etf_client.get_etf_flows(symbol) if symbol in _EA else None
    if request.args.get("debug"):
        from etf_flows import get_etf_debug
        return jsonify({"data": data, "debug": get_etf_debug()})
    if not data:
        return jsonify({"error": f"No ETF flow data for {symbol}"}), 503
    return jsonify(data)


@app.get("/api/etf/history")
def api_etf_history():
    """
    The DURABLE recorded ETF-flow history for one symbol (from etf_flow_daily),
    with 1m / 3m / 6m / 1y windowed totals — net flow, total bought (inflow) and
    total sold (outflow). This reads our own accumulated record, not the live
    provider window, so 6-month / 1-year buying survives the provider rolling
    past it. Reporting only.

    Query params: `symbol` (BTC/ETH), `environment`, `limit` (recent days
    returned, default 400), `days` (inclusive lookback for the series).
    """
    guard = _db_guard()
    if guard:
        return guard
    symbol = request.args.get("symbol", "BTC").upper()
    import etf_store
    try:
        since = None
        days = request.args.get("days")
        if days and str(days).isdigit():
            from datetime import datetime, timezone, timedelta
            since = (datetime.now(timezone.utc) - timedelta(days=int(days))).strftime("%Y-%m-%d")
        daily = etf_store.list_daily(
            symbol, since=since,
            environment=request.args.get("environment"),
            limit=_int_arg("limit", 400, 1, 5000))
        summary = etf_store.summarize(daily)
        return jsonify({"symbol": symbol, "summary": summary,
                        "recent": daily[:60]})
    except Exception as exc:
        return _db_error_response(exc)


@app.get("/api/market-regime/history")
def api_market_regime_history():
    """Daily-close series behind the Crypto Market Regime card: alt rotation and
    stablecoin supply (back-filled, completed days), BTC dominance and the
    ALT/BTC OI ratio (daily snapshots). Computed once per UTC day."""
    try:
        import market_regime as _mr
        return jsonify(_mr.regime_history())
    except Exception as exc:                          # noqa: BLE001
        return jsonify({"error": type(exc).__name__}), 503


@app.get("/api/market-metrics")
def api_market_metrics():
    """
    The durable daily market-state record (from market_metric_daily): the latest
    value of every metric, and — when `scope`+`metric` are given — that metric's
    time series for charting. Metrics: funding_rate, open_interest, fear_greed,
    mvrv, sopr, realized_price. Scopes: BTC / ETH / GLOBAL. Reporting only.

    Query params: `scope`, `metric`, `days` (series lookback), `environment`,
    `limit`.
    """
    guard = _db_guard()
    if guard:
        return guard
    import market_metrics_store as _mm
    env = request.args.get("environment")
    scope = request.args.get("scope")
    metric = request.args.get("metric")
    try:
        out = {"latest": _mm.latest_snapshot(environment=env)}
        if scope and metric:
            since = None
            days = request.args.get("days")
            if days and str(days).isdigit():
                from datetime import datetime, timezone, timedelta
                since = (datetime.now(timezone.utc) - timedelta(days=int(days))).strftime("%Y-%m-%d")
            out["series"] = {"scope": scope.upper(), "metric": metric,
                             "points": _mm.series(scope, metric, since=since,
                                                  environment=env,
                                                  limit=_int_arg("limit", 400, 1, 5000))}
        return jsonify(out)
    except Exception as exc:
        return _db_error_response(exc)


@app.get("/api/btc-top")
def api_btc_top():
    """BTC cycle-top signals; ?debug=1 shows candle-history availability."""
    mining = get_btc_mining_signals()
    rp = (mining or {}).get("realized_price")
    _px = None
    try:
        _d = client.get_spot_klines("BTCUSDT", "1d", 30) or []
        _px = _d[-1]["close"] if _d else None
    except Exception:
        pass
    data = _btc_top_signals(rp, _px)
    if request.args.get("debug"):
        return jsonify({"data": data, "debug": {
            "realized_price": rp,
            "spot_price": _px,
            "n_days_history": (data or {}).get("n_days"),
            "cache_age_s": round(time.time() - _top_cache["top"][1]) if _top_cache.get("top") else None,
        }})
    if not data:
        return jsonify({"error": "top signals unavailable"}), 503
    return jsonify(data)


@app.get("/api/tao-ecosystem")
def api_tao_ecosystem():
    """Bittensor ecosystem aggregates; ?debug=1 shows per-endpoint attempts."""
    data = get_tao_ecosystem()
    if request.args.get("debug"):
        from bittensor_eco import get_tao_debug
        return jsonify({"data": data, "debug": get_tao_debug()})
    if not data:
        return jsonify({"error": "TAO ecosystem data unavailable — set TAOSTATS_API_KEY"}), 503
    return jsonify(data)


_TAO_RELAY_PATHS = ("/v1/subnets/pools", "/v1/subnets/pools/history")
_TAO_RELAY_PARAMS = ("netuid", "frequency", "timestamp_start", "timestamp_end", "page", "limit", "order_by",
                     "order_dir")


@app.get("/api/tao/relay")
def api_tao_relay():
    """One read-only Taostats call for subnet_inflow_test (the key stays here,
    never in GitHub): ?ep= one of the subnet pool paths, plus its params
    (not ?path=: Vercel's /api/:path* rewrite puts its own `path` in the query).
    Taostats' status is passed through (429 = slow down). CRON_SECRET only -
    and it must be SET (an unset secret would open the key to anyone)."""
    if not (os.getenv("CRON_SECRET") and _cron_authorized()):
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    import bittensor_eco as _be
    path = request.args.get("ep", "")
    if path not in _TAO_RELAY_PATHS:
        return jsonify({"ok": False, "error": "path not allowed"}), 400
    if not _be.TAOSTATS_KEY:
        return jsonify({"ok": False, "error": "no TAOSTATS_API_KEY"}), 503
    params = {k: request.args[k] for k in _TAO_RELAY_PARAMS if k in request.args}
    try:
        r = _be._s.get(f"{_be.TAOSTATS_BASE}{path}", params=params, timeout=25)
    except Exception as exc:                             # noqa: BLE001
        return jsonify({"ok": False, "error": type(exc).__name__}), 502
    if r.status_code != 200:
        return jsonify({"ok": False, "error": f"taostats HTTP {r.status_code}"}), r.status_code
    return jsonify(r.json())


@app.get("/api/gomining-tokenomics")
def api_gomining_tokenomics():
    """GOMINING supply/burn data; ?debug=1 shows key status and a live probe."""
    data = get_gomining_tokenomics()
    if request.args.get("debug"):
        import gomining_token as _gtk
        probe = None
        if _gtk.ETHERSCAN_KEY:
            try:
                r = _gtk._s.get(_gtk.ETHERSCAN_V2, params={
                    "chainid": 56, "module": "account", "action": "tokentx",
                    "contractaddress": _gtk.GOMINING_CONTRACT,
                    "address": _gtk.DEAD_ADDRESSES[0],
                    "page": 1, "offset": 3, "sort": "desc",
                    "apikey": _gtk.ETHERSCAN_KEY,
                }, timeout=8)
                j = r.json()
                res = j.get("result")
                probe = {"http": r.status_code, "status": j.get("status"),
                         "message": j.get("message"),
                         "n_rows": len(res) if isinstance(res, list) else str(res)[:120]}
            except Exception as e:
                probe = {"error": f"{type(e).__name__}: {e}"[:150]}
        return jsonify({"data": data,
                        "debug": {"etherscan_key": bool(_gtk.ETHERSCAN_KEY),
                                  "burn_probe_bsc": probe}})
    if not data:
        return jsonify({"error": "GOMINING tokenomics unavailable"}), 503
    return jsonify(data)


def _btc_daily_closes() -> dict:
    """BTC daily closes keyed by UTC day start (the last ~300 days)."""
    rows = client.get_spot_klines("BTCUSDT", "1d", 300)
    return {int(c["timestamp"]) // 86_400_000 * 86_400_000: float(c["close"]) for c in rows or []}


def _mega_ipo() -> dict:
    """Mega-IPOs (>= 50% of BTC's market cap): upcoming and recent, cached."""
    import mega_ipo
    return mega_ipo.current(lambda: client.get_current_price("BTCUSDT"), _btc_daily_closes)


def _mega_ipo_notes() -> list:
    try:
        import mega_ipo
        return mega_ipo.notes(_mega_ipo())
    except Exception as exc:                             # noqa: BLE001
        print(f"[mega-ipo] skipped: {type(exc).__name__}")
        return []


@app.get("/api/calendar")
def api_calendar():
    """Upcoming high-impact economic events (FOMC / CPI / NFP) and mega-IPOs."""
    risk = get_event_risk()
    if risk:
        try:
            risk["expectation"] = get_event_expectation(risk["name"])
        except Exception:
            pass
    try:
        mega = _mega_ipo()
    except Exception:                                    # noqa: BLE001
        mega = None
    return jsonify({"events": get_upcoming_events(21), "risk": risk, "mega_ipos": mega})


@app.get("/api/macro")
def api_macro():
    """High-impact US macro releases with MoM/WoW comparison and crypto impact."""
    data = get_macro_events()
    if request.args.get("debug"):
        from macro import get_macro_debug
        return jsonify({"data": data, "debug": get_macro_debug()})
    if not data:
        return jsonify({"error": "Macro data unavailable"}), 503
    return jsonify(data)


@app.get("/api/exchange-netflow")
def api_exchange_netflow():
    symbol = request.args.get("symbol", "BTCUSDT").upper()
    if not cg_client.enabled:
        return jsonify({"error": "CoinGlass key not configured"}), 503
    data = cg_client.get_exchange_netflow(symbol)
    if data is None:
        return jsonify({"error": f"No netflow data for {symbol}"}), 404
    return jsonify(data)


@app.get("/api/scores")
def api_scores():
    """
    Live signal strength/direction for a comma-separated list of symbols at
    a given timeframe.  Used by rec cards to refresh the displayed score
    after initial render without blocking the page load.
    e.g. /api/scores?symbols=HYPE,ETH,SUI&tf=2H
    """
    raw_syms = request.args.get("symbols", "")
    tf       = request.args.get("tf", "2H").upper()
    valid    = [s.strip().upper() for s in raw_syms.split(",")
                if s.strip().upper() in SYMBOLS]
    if not valid:
        return jsonify({})
    results: Dict = {}
    with ThreadPoolExecutor(max_workers=len(valid)) as ex:
        futs = {sym: ex.submit(build_analysis, sym, tf) for sym in valid}
        for sym, fut in futs.items():
            try:
                sig = fut.result().get("signal", {})
                results[sym] = {
                    "strength":  sig.get("strength", 0),
                    "direction": sig.get("direction", "NEUTRAL"),
                }
            except Exception:
                pass
    return jsonify(results)


@app.get("/api/market-caps")
def api_market_caps():
    """Return all symbols with their market caps, sorted largest first.
    Cached for 1 hour via the batch CoinGecko fetch in binance.py.
    """
    client.get_market_cap("BTCUSDT")  # trigger batch refresh if stale
    result = []
    for sym, bs in SYMBOLS.items():
        mcap = client.get_market_cap(bs)
        result.append({"symbol": sym, "market_cap": mcap or 0})
    result.sort(key=lambda x: x["market_cap"], reverse=True)
    return jsonify(result)


@app.get("/api/diagnostics")
def api_diagnostics():
    """Test each data source and return which ones are reachable."""
    import requests as req
    tests = {
        "coingecko": "https://api.coingecko.com/api/v3/ping",
        "okx":       "https://www.okx.com/api/v5/public/time",
        "bybit":     "https://api.bybit.com/v5/market/time",
        "kraken":    "https://api.kraken.com/0/public/Time",
        "gateio":    "https://api.gateio.ws/api/v4/spot/tickers?currency_pair=BTC_USDT",
    }
    results = {"binance": client.binance_ping()}
    for name, url in tests.items():
        try:
            r = req.get(url, timeout=8)
            results[name] = "ok" if r.status_code == 200 else f"http_{r.status_code}"
        except Exception as e:
            results[name] = f"error: {type(e).__name__}"
    results["current_source"] = client.data_source
    results["binance_last_error"] = client.last_binance_error

    # Quick L/S ratio check for BTC to confirm which exchange is serving data
    ls = client.get_long_short_ratio("BTCUSDT")
    results["ls_ratio_btc"] = ls if ls else "empty — all exchanges failed"

    # Raw OKX L/S probe so we can see exactly what the endpoint returns
    try:
        r = req.get("https://www.okx.com/api/v5/rubik/stat/contracts/long-short-account-ratio",
                    params={"ccy": "BTC", "period": "1H"}, timeout=8)
        results["okx_ls_raw"] = {"status": r.status_code, "body": r.text[:300]}
    except Exception as e:
        results["okx_ls_raw"] = f"error: {e}"

    return jsonify(results)


@app.get("/api/cvd/<symbol>")
def api_cvd(symbol):
    symbol    = symbol.upper()
    source    = request.args.get("source", "auto").lower()
    cvd_type  = request.args.get("type", "spot").lower()
    timeframe = request.args.get("timeframe", "1W").upper()
    if symbol not in SYMBOLS:
        return jsonify({"error": f"Symbol {symbol} not supported"}), 404
    bs       = SYMBOLS[symbol]
    interval = TF_INTERVAL.get(timeframe, "1w")
    limit    = 120
    result   = fetch_cvd_from_source(bs, source, cvd_type, interval, limit, cg_client)
    if result is None:
        return jsonify({"error": f"Source '{source}' unavailable for {symbol}"}), 503
    return jsonify(result)


@app.get("/api/analysis/<symbol>")
def api_analysis(symbol):
    symbol    = symbol.upper()
    timeframe = request.args.get("timeframe", "1W").upper()
    if symbol not in SYMBOLS:
        return jsonify({"error": f"Symbol {symbol} not supported"}), 404
    try:
        data = get_analysis(symbol, timeframe)
        # Keep a confirmed chart pattern on the card until it resolves, even
        # after the stateless detector re-fits it away. Done HERE, on the
        # interactive path only, so the KV read/write never touches the 60s
        # publish scan (which calls get_analysis directly). Display-only —
        # re-surfaced patterns are tagged so scoring skips them.
        data = _with_tracked_patterns(symbol, timeframe, data)
        return jsonify(data)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.get("/api/pattern-align/<symbol>")
def api_pattern_align(symbol):
    """Confirmed / forming chart patterns on 1D, 4H and 1H and whether the
    confirmed ones point the same way (pattern_align). Display only."""
    symbol = symbol.upper()
    if symbol not in SYMBOLS:
        return jsonify({"error": f"Symbol {symbol} not supported"}), 404
    import pattern_align as _pa
    by_tf = {}
    for tf in _pa.TFS:
        try:
            by_tf[tf] = _with_tracked_patterns(symbol, tf, get_analysis(symbol, tf))
        except Exception:
            by_tf[tf] = None
    return jsonify({"symbol": symbol, **_pa.summarize(by_tf)})


def _with_tracked_patterns(symbol: str, tf: str, data: dict) -> dict:
    """
    Merge persisted-but-still-live triangle/wedge patterns into the analysis for
    display. Never mutates the shared cached dict, never raises — a KV hiccup
    must not break the analysis view.
    """
    try:
        import pattern_persist as _pp
    except Exception:
        return data
    try:
        fresh = data.get("triangle_patterns") or []
        candles = data.get("structure_candles") or data.get("candles") or []
        if not candles:
            return data
        price = data.get("signal_price") or candles[-1].get("close")
        now_ts = int(candles[-1].get("timestamp"))
        env = _deploy_env()
        records = _pp.load(symbol, tf, env)
        # reconcile returns the FULL list to show — every frozen confirmed
        # structure held until it resolves, plus any fresh detection that is not
        # a re-fit of one already tracked. Copy, never mutate the cached object
        # the recommendation scan also reads (scoring already ran on the fresh
        # list inside build_analysis, so this display swap cannot change it).
        display, updated = _pp.reconcile(fresh, records, candles, price,
                                         symbol, tf, now_ts)
        _pp.save(symbol, tf, env, updated)
        data = {**data, "triangle_patterns": display[:_pp.MAX_TRACKED + 3]}
    except Exception:
        return data
    return data


# ── Shared analysis cache — used by both API endpoint and rec engine ───────────
# Prevents the rec engine from re-fetching data the analysis view already has.
# 30-minute TTL matches the rec slot window.
_analysis_cache: dict = {}
_analysis_cache_lock  = _threading.Lock()

def _analysis_cache_key(symbol: str, tf: str) -> str:
    now  = datetime.now(timezone.utc)
    step = 15 if tf == "15M" else 30       # a 15m chart refreshes every candle
    half = (now.minute // step) * step
    return f"av1_{symbol}_{tf}_{now.strftime('%Y%m%d%H')}{half:02d}"

def get_analysis(symbol: str, tf: str) -> dict:
    """Cached wrapper around build_analysis — 30-min TTL per symbol+TF."""
    key = _analysis_cache_key(symbol, tf)
    with _analysis_cache_lock:
        entry = _analysis_cache.get((symbol, tf))
        if entry and entry.get("key") == key:
            return entry["data"]
    data = build_analysis(symbol, tf)
    with _analysis_cache_lock:
        _analysis_cache[(symbol, tf)] = {"key": key, "data": data}
    return data


# ── Exhaustion check across all intraday TFs ───────────────────────────────────
_exh_cache: dict = {}
_exh_cache_lock = _threading.Lock()

def _exh_cache_key(symbol: str) -> str:
    now  = datetime.now(timezone.utc)
    half = (now.minute // 30) * 30
    return f"exhv1_{symbol}_{now.strftime('%Y%m%d%H')}{half:02d}"

@app.get("/api/exhaustion/<symbol>")
def api_exhaustion(symbol):
    """
    Returns pump/dump exhaustion state for a symbol across all intraday TFs.
    Used by the analysis view to show the multi-TF exhaustion grid for any token,
    not just those that appear in the recommendations list.
    Cached 30 minutes (same window as rec cache).
    """
    symbol = symbol.upper()
    if symbol not in SYMBOLS:
        return jsonify({"error": f"Symbol {symbol} not supported"}), 404

    cache_key = _exh_cache_key(symbol)
    with _exh_cache_lock:
        cached = _exh_cache.get(symbol)
        if cached and cached.get("key") == cache_key:
            return jsonify(cached["data"])

    TFS = ["1H", "2H", "4H", "8H", "12H", "1D"]

    def _fetch_exh(tf):
        try:
            a   = get_analysis(symbol, tf)
            sig = a.get("signal") or {}
            exh = sig.get("exhaustion_alert")
            if exh is None:
                return None
            return {
                "tf":        tf,
                "signals":   exh["signals"],
                "type":      exh["type"],
                "active":    exh.get("active", exh["signals"] >= 2),
                "price_roc": round(exh.get("price_roc", 0), 1),
                "detail":    exh.get("detail", ""),
            }
        except Exception:
            return None

    with ThreadPoolExecutor(max_workers=6) as ex:
        results = list(ex.map(_fetch_exh, TFS))

    by_tf = [r for r in results if r is not None]
    data  = {"symbol": symbol, "exhaustion_by_tf": by_tf}

    with _exh_cache_lock:
        _exh_cache[symbol] = {"key": cache_key, "data": data}

    return jsonify(data)


@app.get("/api/backtest/<symbol>")
def api_backtest(symbol):
    """DEPRECATED — single-symbol, single-timeframe indicator study.

    Kept because it is the only thing that runs a per-group ablation, which is a
    genuinely useful question about the INDICATORS. It is not, and never was,
    a test of the published strategy: it takes one timeframe with no 1H/2H
    agreement, no BTC adjustment, no R/R gate, no ranking, no top-three, enters
    at market on the next bar's open instead of resting a limit order, and
    treats TP1 as a full exit. Nine of the rules that decide what actually gets
    traded are absent here.

    Use /api/backtest/portfolio to ask whether the PUBLISHED strategy has
    positive expectancy. This endpoint answers "do these indicators contain
    price/structure edge", which is a different and weaker claim — and the
    response says so in `result_kind: legacy_price_only`.

    Replays the price/structure signal over real candle history and returns
    expectancy, win-rate, profit-factor, drawdown and (optionally) a per-group
    ablation study.

    Query params:
      tf            timeframe (default 2H — the primary trading TF)
      limit         candles to pull for the backtest (default 500, max 1000)
      min_strength  signal-strength gate to take a trade (default 35)
      max_hold      bars held before a time-stop (default 24)
      warmup        leading bars skipped for indicator seeding (default 60)
      fee_bps       round-trip fee+slippage in bps deducted per trade (default 6)
      stride        evaluate every Nth bar (default 1; use 2–3 with ablation)
      ablation      1 = also run the group-suppression study (slower)
      trades        1 = include the full per-trade ledger in the response

    NOTE: only price/structure groups (trend/momentum/pattern) are replayable —
    flow and sentiment/cycle inputs have no historical series (see scope_note).
    """
    symbol = symbol.upper()
    if symbol not in SYMBOLS:
        return jsonify({"error": f"Symbol {symbol} not supported"}), 404

    args = request.args
    tf = args.get("tf", "2H").upper()
    if tf not in TF_INTERVAL:
        return jsonify({"error": f"Unsupported timeframe {tf}"}), 400
    try:
        limit        = min(1000, max(120, int(args.get("limit", 500))))
        min_strength = int(args.get("min_strength", 35))
        max_hold     = max(1, int(args.get("max_hold", 24)))
        warmup       = max(30, int(args.get("warmup", 60)))
        fee_bps      = float(args.get("fee_bps", 6.0))
        stride       = max(1, int(args.get("stride", 1)))
    except (TypeError, ValueError):
        return jsonify({"error": "invalid numeric parameter"}), 400
    ablation     = args.get("ablation") in ("1", "true", "yes")
    want_trades  = args.get("trades") in ("1", "true", "yes")

    # Fetch a long history, aggregate for synthetic TFs, then keep CLOSED candles
    # only (drop the still-forming bar) — the same repaint-free view the live
    # engine trades on.
    bs       = SYMBOLS[symbol]
    interval = TF_INTERVAL.get(tf, "2h")
    raw = client.get_spot_klines(bs, interval, limit)
    src = client.data_source
    if tf in TF_AGG:
        raw = client.aggregate_candles(raw, TF_AGG[tf])
    closed, _live = _split_closed(raw, TF_SECONDS.get(tf, 7200))

    if src == "demo" or not closed or len(closed) < warmup + 10:
        return jsonify({
            "symbol": symbol, "timeframe": tf,
            "error": "insufficient real candle history for a backtest",
            "data_source": src, "candles_available": len(closed),
        }), 200

    from backtest import run_full_report
    report = run_full_report(
        closed, tf, symbol, ablation=ablation, keep_trades=want_trades,
        min_strength=min_strength, max_hold=max_hold, warmup=warmup,
        fee_bps=fee_bps, stride=stride,
    )
    report["data_source"] = src
    # Versioned so a reader — or a future caller parsing this — cannot mistake
    # it for the production-parity result. The shape is unchanged for existing
    # callers; only the labelling is new.
    report["result_kind"] = "legacy_price_only"
    report["deprecated"] = True
    report["superseded_by"] = "/api/backtest/portfolio"
    report["not_a_strategy_test"] = (
        "Single timeframe, no 1H/2H agreement, no BTC adjustment, no R/R gate, "
        "no ranking or top-three, market entry at the next open instead of a "
        "resting limit, TP1 treated as a full exit. This measures indicator "
        "edge, NOT the published strategy.")
    return jsonify(report)


def _strategy_version_for_reports():
    """The rule-set a replay was run against, for the report header."""
    try:
        import signal_publish
        return signal_publish.STRATEGY_VERSION
    except Exception:
        return None


@app.get("/api/backtest/portfolio")
def api_backtest_portfolio():
    """Walk-forward replay of the strategy that actually publishes.

    Every historical 4H slot, closed candles only, the real gates from
    rec_policy, ranking and correlation-aware top-three across the universe,
    resting limit entries with the 24-hour cancellation, and the 50/30/20
    scale-out with the stop to breakeven — all through the same functions
    production and the monitor call.

    Query params:
      symbols   comma-separated (default: the scan universe, capped by `cap`)
      cap       max symbols to replay (default 6) — each one costs a full
                1H/2H/4H analysis at every slot, and this runs inside the same
                60s function ceiling as everything else
      slots     max publication slots, most recent first (default 20)
      limit     candles pulled per timeframe (default 700, max 1000)
      fee_bps / slippage_bps   execution cost assumptions
      trades    1 = include the per-trade ledger

    Modes: price_only only. `historical_full` needs timestamped external
    snapshots, which no endpoint can supply today — asking for it returns 400
    rather than silently substituting current values for historical ones.
    """
    args = request.args
    mode = args.get("parity_mode", "price_only")
    if mode != "price_only":
        return jsonify({
            "error": "historical_full requires timestamped external snapshots, "
                     "which this endpoint cannot supply. Substituting current "
                     "values would produce a confident number built on data the "
                     "strategy never had.",
            "supported": ["price_only"],
        }), 400
    try:
        cap    = min(12, max(2, int(args.get("cap", 6))))
        slots  = min(60, max(1, int(args.get("slots", 20))))
        limit  = min(1000, max(200, int(args.get("limit", 700))))
        fee    = float(args.get("fee_bps", portfolio_backtest.DEFAULT_FEE_BPS))
        slip   = float(args.get("slippage_bps", portfolio_backtest.DEFAULT_SLIPPAGE_BPS))
    except (TypeError, ValueError):
        return jsonify({"error": "invalid numeric parameter"}), 400
    want_trades = args.get("trades") in ("1", "true", "yes")

    requested = [s.strip().upper() for s in (args.get("symbols") or "").split(",")
                 if s.strip()]
    universe = [s for s in (requested or list(SCAN_SYMBOLS)) if s in SYMBOLS]
    if requested:
        unknown = [s for s in requested if s not in SYMBOLS]
        if unknown:
            return jsonify({"error": f"unknown symbols: {unknown}"}), 400
    # BTC is always replayed: every candidate's strength is adjusted against it,
    # so a run without it would be measuring a different policy.
    universe = [s for s in universe if s != "BTC"][:cap - 1]
    universe = ["BTC"] + universe

    market: Dict[str, Dict[str, list]] = {}
    for sym in universe:
        bs = SYMBOLS[sym]
        tfs = {}
        for tf in ("1H", "2H", "4H"):
            raw = client.get_spot_klines(bs, TF_INTERVAL.get(tf, "2h"), limit)
            if tf in TF_AGG:
                raw = client.aggregate_candles(raw, TF_AGG[tf])
            closed, _live = _split_closed(raw, TF_SECONDS.get(tf, 7200))
            tfs[tf] = closed
        market[sym] = tfs

    if client.data_source == "demo":
        return jsonify({"error": "demo data cannot validate a strategy",
                        "data_source": "demo"}), 200

    report = portfolio_backtest.replay(
        market, correlations=_BTC_CORR, parity_mode="price_only",
        production_universe=list(SCAN_SYMBOLS),
        strategy_version=_strategy_version_for_reports(),
        fee_bps=fee, slippage_bps=slip, max_slots=slots,
        keep_trades=want_trades)
    report["data_source"] = client.data_source
    # result_kind is decided by the replay from the evidence, not asserted here.
    # A capped run can only ever be subset_price_only: the endpoint fetches at
    # most `cap` symbols and production ranks against SCAN_SYMBOLS, so the top
    # three came out of a different field.
    if not report["parity"]["universe"]["universe_complete"]:
        report["subset_warning"] = (
            "This is a SUBSET replay. The top three was selected from "
            f"{len(universe)} symbols; production ranks across "
            f"{len(SCAN_SYMBOLS)}. Gates, fills and exits are validated; "
            "top-three SELECTION is not. Run portfolio_backtest_cli for the "
            "full universe — it cannot run here because a complete replay "
            "exceeds the 60s function ceiling.")
    return jsonify(report)


@app.get("/api/dashboard")
def api_dashboard():
    results = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        futures = {ex.submit(build_analysis, sym, "1D"): sym for sym in SCAN_SYMBOLS}
        for future in as_completed(futures):
            sym = futures[future]
            try:
                data  = future.result()
                c     = data["candles"]
                # Header ticker shows the LIVE price (the forming candle / latest
                # spot), not the last CLOSED daily close, with today's change
                # measured against that last close. Falls back to the closed
                # close when no live price is available.
                last_closed = c[-1]["close"] if c else None
                live  = data.get("live_price") or last_closed
                chg   = ((live - last_closed) / last_closed * 100) if (last_closed and live) else 0
                results[sym] = {
                    "price":        live,
                    "change_pct":   round(chg, 2),
                    "ref_close":    last_closed,   # baseline for the fast live-price poll

                    "rsi":          data["rsi"],
                    "signal":       data["signal"],
                    "funding_rate": (data["funding_rate"] or {}).get("current"),
                    "open_interest":(data["open_interest"] or {}).get("value"),
                }
            except Exception as e:
                results[sym] = {"error": str(e)}
    return jsonify(results)


# The recommendation policy lives in rec_policy so the backtest can replay the
# same rules. These names are kept because the rest of app.py, the tests and the
# card builders all use them — they are the same functions, not copies.
_rec_quality = rec_policy.rec_quality
_targets_behind_live = rec_policy.targets_behind_live


class _SkipPersistence(Exception):
    """Between publication bars — serve the set, record nothing."""


PUBLICATION_INTERVAL_HOURS = 4

def _is_publication_bar(close_t) -> bool:
    """
    Is this closed candle a PUBLICATION bar?

    Signals publish on the 4H close and nowhere else: six sets a day, three
    trades each, so at most 18 published trades in a day. Every 2H close used to
    be a publication point, which is why sixty-odd working signals accumulated —
    the same setups republished bar after bar.

    4H boundaries fall at the same instants in UTC and SGT (the offset is a whole
    multiple of four hours), so this needs no timezone argument.
    """
    if close_t is None:
        return False
    return int(close_t.timestamp()) % (PUBLICATION_INTERVAL_HOURS * 3600) == 0


def _slot_start(t):
    """Start of the 4H publication slot containing ``t``, in t's own timezone."""
    bucket = (t.hour // PUBLICATION_INTERVAL_HOURS) * PUBLICATION_INTERVAL_HOURS
    return t.replace(hour=bucket, minute=0, second=0, microsecond=0)


def _rec_from_row(row: dict) -> dict:
    """
    Rebuild one recommendation card from a stored signal row.

    Prices, direction and the ladder come from the COLUMNS — they are the record
    of the decision. Everything cosmetic (strengths, reasons, BTC and MTF
    context) comes from the ``published_card`` stored on the snapshot. A row
    published before cards were stored simply renders without them rather than
    having them invented.
    """
    card = dict(row.get("published_card") or {})
    targets = sorted(row.get("targets") or [],
                     key=lambda t: t.get("target_number") or 0)

    # Prices stay exactly as the store returns them — plain-notation strings off
    # a numeric column, never floats. The dashboard's fmtPrice takes Number(v),
    # so nothing downstream needs the lossy conversion, and this is the same
    # convention the tracker already serves prices under.
    rec = {
        "symbol":     row.get("symbol"),
        "direction":  row.get("direction"),
        "timeframe":  row.get("timeframe"),
        "entry":      row.get("entry_price"),
        "sl":         row.get("stop_loss"),
        "tp_targets": [t.get("target_price") for t in targets],
        "signal_id":  str(row["id"]) if row.get("id") else None,
        # This row exists because it was written. Saying otherwise here would
        # contradict the database it just came out of.
        "persisted":  True,
        "actionable": True,
        "published_at": row.get("generated_at"),
        "candle_close_time": row.get("candle_close_time"),
        "status":     row.get("status"),
    }
    # The card carries the display scalars as plain JSON numbers, which is what
    # the renderer wants. It never carries prices — those are columns.
    rec.update(card)
    # Stored on market_context, not duplicated into the card.
    ctx = row.get("market_context") or {}
    if ctx.get("quality_score") is not None:
        rec["quality_score"] = ctx["quality_score"]
    if rec.get("display_strength") is None and row.get("confidence_score") is not None:
        try:
            rec["display_strength"] = float(row["confidence_score"])
        except (TypeError, ValueError):
            pass
    return rec


def _published_slot(now_sgt=None) -> dict:
    """
    The set RECORDED for the current 4H slot, read back from the database.

    ``/api/recommendations`` serves this rather than a cached recomputation, so
    the cards and the tracker can never disagree about what was published.
    Returns ``{"recommendations", "published", "reason", "slot", ...}``;
    ``published`` is false when the slot holds nothing, and ``reason`` says why
    as far as it can be known.
    """
    import db as _db
    now_sgt = now_sgt or datetime.now(_SGT)
    start = _slot_start(now_sgt)
    end = start + timedelta(hours=PUBLICATION_INTERVAL_HOURS)

    def _empty(reason):
        return {"recommendations": [], "published": False, "reason": reason,
                "slot_start": start.isoformat(), "slot_end": end.isoformat()}

    if not _db.db_enabled():
        return _empty("DB_NOT_CONFIGURED")
    try:
        import signal_publish as _sp
        # The published set only; HL-only extras share the slot but are not it.
        rows = _signal_store().list_published_between(
            start, end, strategy_version=_sp.STRATEGY_VERSION,
            strategy_name=_sp.STRATEGY_NAME, limit=20)
    except Exception as exc:
        print(f"[recs] slot read failed — {_db.sanitize_db_error(exc)}")
        return _empty("DB_READ_FAILED")

    recs = [_rec_from_row(r) for r in rows]
    return {
        "recommendations": recs,
        "published": bool(recs),
        "reason": None if recs else "NOT_PUBLISHED_YET",
        "slot_start": start.isoformat(),
        "slot_end": end.isoformat(),
    }


# ── Channel: Confirmed-tier only (option 1) ──────────────────────────────────
def _channel_min_strength() -> float:
    """The strength a top-three pick needs to be a channel trade signal
    (CHANNEL_MIN_STRENGTH; default the Confirmed floor, 69; 0 = every pick)."""
    try:
        v = float(os.getenv("CHANNEL_MIN_STRENGTH", "") or rec_policy.CONFIRMED_TIER_FLOOR)
    except ValueError:
        return float(rec_policy.CONFIRMED_TIER_FLOOR)
    return v if 0 <= v <= 100 else float(rec_policy.CONFIRMED_TIER_FLOOR)


def _split_channel(top):
    """(trade signals, watchlist) from the slot's top picks. Pure apart from
    the setting. The watchlist keeps only what the post needs."""
    floor = _channel_min_strength()
    signals, watch = [], []
    for r in top or []:
        s_ = r.get("display_strength") or r.get("strength") or 0
        if s_ >= floor:
            signals.append(r)
        else:
            watch.append({"symbol": r.get("symbol"), "direction": r.get("direction"),
                          "strength": round(float(s_), 1)})
    return signals, watch


def _slot_decided_key(now_sgt=None):
    return f"slot_decided:{_deploy_env()}:{_slot_start(now_sgt or datetime.now(_SGT)).isoformat()}"


def _mark_slot_decided(now_sgt, watchlist) -> None:
    """Record that this slot's publish has run (with its watchlist), so later
    runs in the slot publish nothing new even when no pick reached the floor.
    Never raises."""
    try:
        import kv as _kv
        _kv.set_value(_slot_decided_key(now_sgt), json.dumps({"watchlist": watchlist or []}),
                      ttl_seconds=2 * 86_400)
    except Exception:
        pass


def _slot_decided(now_sgt=None) -> bool:
    try:
        import db as _db
        if _db.db_enabled():
            import publication_batch
            batch = publication_batch.load(_slot_start(now_sgt or datetime.now(_SGT)))
            if batch is not None:
                return batch["completed_at"] is not None
        import kv as _kv
        return _kv.get_value(_slot_decided_key(now_sgt)) is not None
    except Exception:
        return False


def _slot_watchlist(now_sgt=None) -> list:
    """The watchlist recorded at this slot's publish ([] when none). Never raises."""
    try:
        import kv as _kv
        raw = _kv.get_value(_slot_decided_key(now_sgt))
        w = (json.loads(raw) or {}).get("watchlist") if raw else []
        return w if isinstance(w, list) else []
    except Exception:
        return []


def _slot_already_published(now_sgt=None) -> bool:
    """
    Has the current 4H slot already recorded a set?

    This is the publication gate. Asking the DATABASE rather than inspecting the
    latest candle is what makes a late cron harmless: the run publishes the slot
    it belongs to whenever it manages to fire, instead of silently skipping
    because the newest candle is no longer sitting exactly on a boundary.

    On any doubt — no database, an unreadable slot — this returns False so the
    run attempts to publish. Publication is idempotent on the candle, so a
    needless attempt costs a duplicate check; the opposite mistake loses a slot.
    """
    try:
        return bool(_published_slot(now_sgt).get("published"))
    except Exception:
        return False


def _slot_envelope(slot: dict) -> dict:
    """
    Wrap a slot read in the payload shape the dashboard expects.

    Pure date arithmetic over the slot window — no network and no analysis, so
    serving a slot costs the database read and nothing else.
    """
    start = datetime.fromisoformat(slot["slot_start"])
    end = datetime.fromisoformat(slot["slot_end"])
    recs = slot["recommendations"]
    label = start.strftime("%-I:%M %p")
    return {
        "generated_at":    start.isoformat(),
        "generated_fmt":   start.strftime(f"%-I:%M %p SGT, %b %d, %Y  [{label} slot]"),
        "valid_until":     end.isoformat(),
        "valid_until_fmt": end.strftime("%-I:%M %p SGT, %b %d") + " (next signal)",
        "date_label":      start.strftime("%b %d, %Y (SGT)"),
        "slot":            label,
        "recommendations": recs,
        # True only when this slot's set is in the database. The dashboard shows
        # "no set published for this slot" rather than anything computed.
        "published":       slot["published"],
        "reason":          slot["reason"],
        # Everything here came out of the database, so it is by definition
        # recorded — the old `actionable` gate has nothing left to guard.
        "actionable":      True,
        "source":          "database",
        "publication_interval_hours": PUBLICATION_INTERVAL_HOURS,
    }


def _pattern_target_hit(pat: dict, candles: list):
    """The timestamp of the first candle AFTER the break that reached a
    confirmed pattern's target (None if not reached / unknown). Uses the
    detector's own target_reached when it has one (reversals)."""
    if pat.get("target_reached"):
        return pat.get("target_hit_ts") or pat.get("break_ts")
    target = pat.get("target")
    brk = pat.get("break_ts") or pat.get("breakout_ts")
    if not pat.get("confirmed") or target is None or brk is None:
        return None
    up = (pat.get("breakout_dir") == "up") if pat.get("breakout_dir") in ("up", "down") \
        else pat.get("direction") == "bullish"
    try:
        target = float(target)
        for c in candles or []:
            if int(c["timestamp"]) <= int(brk):
                continue
            if (up and float(c["high"]) >= target) or (not up and float(c["low"]) <= target):
                return c["timestamp"]
    except (KeyError, TypeError, ValueError):
        return None
    return None


def _observed_patterns(analysis: dict) -> list:
    """
    The lifecycle-bearing patterns in one analysis, ready to log.

    Reads only what the detectors already produced — it runs no detection of its
    own, so it cannot disagree with what the dashboard showed. Each entry
    carries the `kind` the store and lifecycle module agree on.
    """
    out = []
    if not analysis:
        return out

    div = analysis.get("rsi_divergence") or {}
    if div.get("type") and div.get("status"):
        out.append({**div, "kind": "rsi_divergence",
                    "direction": ("LONG" if "bullish" in div["type"] else "SHORT")})

    for key, kind in (("choch", "choch"), ("liquidity_grab", "liquidity_grab")):
        d = analysis.get(key) or {}
        if d.get("signal") and d["signal"] != "none" and d.get("status"):
            out.append({**d, "kind": kind,
                        "direction": ("LONG" if d["signal"] == "bullish" else "SHORT")})

    # Flags and triangles already carry forming/confirmed/invalidated of their
    # own; they are logged under the status the detector itself assigned.
    # Each carries its outcome: "target_hit" once price reached the target.
    candles = analysis.get("candles") or []
    for key, kind in (("flags", "flag"), ("triangle_patterns", "triangle"),
                      ("reversal_patterns", "reversal")):
        for pat in (analysis.get(key) or [])[:3]:
            if pat.get("status"):
                hit = _pattern_target_hit(pat, candles)
                out.append({**pat, "kind": kind,
                            **({"outcome": "target_hit", "target_hit_ts": hit} if hit else {})})
    return out


_passes_tf_gates = rec_policy.passes_tf_gates


HTF_FWD_TTL = 120 * 86_400


def _htf_fwd_key() -> str:
    return f"htf_fwd:{_deploy_env()}"


def _htf_fwd_load() -> list:
    try:
        import kv as _kv
        v = json.loads(_kv.get_value(_htf_fwd_key()) or "[]")
        return v if isinstance(v, list) else []
    except Exception:
        return []


def _htf_fwd_save(trades) -> None:
    try:
        import kv as _kv
        import htf_forward as _hf
        _kv.set_value(_htf_fwd_key(), json.dumps(list(trades)[-_hf.KEEP:]),
                      ttl_seconds=HTF_FWD_TTL)
    except Exception:
        pass


def _htf_fwd_locked(fn):
    """Run fn() under a short KV lock (the publish and the 15m pass both
    read-modify-write the book). Waits up to ~3s; skips rather than racing."""
    import kv as _kv
    key = f"htf_fwd:lock:{_deploy_env()}"
    for _ in range(6):
        try:
            got = _kv.claim(key, ttl_seconds=30)
        except Exception:
            got = False
        if got:
            try:
                return fn()
            finally:
                try:
                    _kv.release(key)
                except Exception:
                    pass
        time.sleep(0.5)
    return {"ran": False, "reason": "BUSY"}


def _htf_fwd_record(candidates, raw, now) -> dict:
    """Paper-open every screened candidate at strength >= 62 for this 4H slot
    (one position per coin; the same slot twice records nothing new). Never
    raises, never places an order."""
    try:
        import htf_forward as _hf
        if not _hf.enabled():
            return {"ran": False, "reason": "HTF_FORWARD_OFF"}
        slot = int(now.timestamp() * 1000) // (4 * 3_600_000) * (4 * 3_600_000)

        def work():
            book = _htf_fwd_load()
            ids = {t.get("id") for t in book}
            busy = {t.get("symbol") for t in book if t.get("state") == "open"}
            new = []
            for c in candidates or []:
                sym = c.get("symbol")
                if sym not in _hf.UNIVERSE:          # frozen: the coins it started on
                    continue
                if sym in busy or f"{sym}:{slot}" in ids:
                    continue
                an = ((raw.get(sym) or {}).get("2H") or {}).get("analysis") or {}
                atr = _hf.atr_4h(an.get("candles") or [])
                entry = c.get("live_price") or c.get("signal_price") or c.get("current_price")
                t = _hf.open_trade(c, slot_ms=slot, entry=entry, atr=atr) if atr else None
                if t:
                    new.append(t)
                    busy.add(sym)
            if new:
                _htf_fwd_save(book + new)
                try:
                    _scalp_private(_hf.opened_note(new))
                except Exception:
                    pass
            return {"ran": True, "opened": len(new)}
        return _htf_fwd_locked(work)
    except Exception as exc:
        return {"ran": False, "error": type(exc).__name__}


def _htf_fwd_run(now_ms=None, *, fetch_fn=None) -> dict:
    """Settle the open paper trades of the 4-hourly forward book on closed 1H
    candles (every 15m pass; cheap when nothing is open). Never raises."""
    try:
        import htf_forward as _hf
        if not _hf.enabled():
            return {"ran": False, "reason": "HTF_FORWARD_OFF"}
        import scalp_live as _sl
        now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
        fetch_fn = fetch_fn or (lambda sym: _sl.fetch_closed(SYMBOLS[sym], now_ms,
                                                             interval="1h", count=60))

        def work():
            book = _htf_fwd_load()
            open_syms = sorted({t["symbol"] for t in book if t.get("state") == "open"})
            if not open_syms:
                return {"ran": True, "closed": 0, "open": 0}
            bars = {}
            for sym in open_syms:
                try:
                    bars[sym] = fetch_fn(sym) or []
                except Exception:
                    bars[sym] = []
            closed, out = [], []
            for t in book:
                if t.get("state") == "open" and bars.get(t["symbol"]):
                    done = _hf.settle(t, bars[t["symbol"]])
                    if done:
                        closed.append(done)
                        out.append(done)
                        continue
                out.append(t)
            if closed:
                _htf_fwd_save(out)
                tally = _hf.summary(out)
                for t in closed:
                    try:
                        _scalp_private(_hf.closed_note(t, tally))
                    except Exception:
                        pass
            return {"ran": True, "closed": len(closed),
                    "open": sum(1 for t in out if t.get("state") == "open")}
        return _htf_fwd_locked(work)
    except Exception as exc:
        return {"ran": False, "error": type(exc).__name__}


# ── the 1D reversal-pattern FORWARD paper book (rev_forward) ────────────────
REV_FWD_TTL = 200 * 86_400


def _rev_fwd_key() -> str:
    return f"rev_fwd:{_deploy_env()}"


def _rev_fwd_load() -> list:
    try:
        import kv as _kv
        v = json.loads(_kv.get_value(_rev_fwd_key()) or "[]")
        return v if isinstance(v, list) else []
    except Exception:
        return []


def _rev_fwd_save(trades) -> None:
    try:
        import kv as _kv
        import rev_forward as _rf
        _kv.set_value(_rev_fwd_key(), json.dumps(list(trades)[-_rf.KEEP:]), ttl_seconds=REV_FWD_TTL)
    except Exception:
        pass


def _rev_fwd_daily(*, fetch_fn=None, detect_fn=None, notify=True) -> dict:
    """Once a day after the 1D close: settle the open paper trades on closed
    1D candles, then open one for every reversal pattern that confirmed on the
    latest closed day (rev_forward rules). Never raises, never orders."""
    try:
        import rev_forward as _rf
        if not _rf.enabled():
            return {"ran": False, "reason": "REV_FORWARD_OFF"}
        fetch_fn = fetch_fn or (lambda sym: _monitor_candles(sym, "1D"))
        detect_fn = detect_fn or (lambda candles: detect_reversals(candles, "1D"))
        import kv as _kv
        lock = f"rev_fwd:lock:{_deploy_env()}"
        try:
            if not _kv.claim(lock, ttl_seconds=280):
                return {"ran": False, "reason": "BUSY"}
        except Exception:
            pass
        try:
            book = _rev_fwd_load()
            closed, opened, voided, errors = [], [], [], 0
            for sym in sorted(_rf.UNIVERSE):
                try:
                    candles = fetch_fn(sym) or []
                except Exception:
                    candles, errors = [], errors + 1
                if not candles:
                    continue
                for k, t in enumerate(book):
                    if t.get("symbol") == sym and t.get("state") == "open":
                        bad = _rf.void_if_bad_entry(t, candles)
                        if bad:
                            book[k] = bad
                            voided.append(bad)
                            continue
                        done = _rf.settle(t, candles)
                        if done:
                            book[k] = done
                            closed.append(done)
                last_ts = int(candles[-1]["timestamp"])
                if not _rf.can_open(book, sym, last_ts):
                    continue
                try:
                    pat = _rf.confirmed_today(detect_fn(candles), last_ts)
                except Exception:
                    pat = None
                t = _rf.open_trade(sym, pat, candles) if pat else None
                if t:
                    book.append(t)
                    opened.append(t)
            if closed or opened or voided:
                _rev_fwd_save(book)
            tally = _rf.summary(book)
            if notify:
                try:
                    if opened:
                        _scalp_private(_rf.opened_note(opened))
                    for t in voided:
                        _scalp_private(f"⚠️ Paper trade voided: {t['symbol']} {t['direction']} — "
                                       f"{t['void_reason']}. It does not count in the book.")
                    for t in closed:
                        _scalp_private(_rf.closed_note(t, tally))
                except Exception:
                    pass
            return {"ran": True, "opened": len(opened), "closed": len(closed), "voided": len(voided),
                    "fetch_errors": errors, "verdict": tally.get("verdict")}
        finally:
            try:
                _kv.release(lock)
            except Exception:
                pass
    except Exception as exc:
        return {"ran": False, "error": type(exc).__name__}


def _rev_fwd_view() -> dict:
    import rev_forward as _rf
    book = _rev_fwd_load()
    return {"enabled": _rf.enabled(), "paper_only": True,
            "rule": (f"every confirmed 1D reversal pattern (double / triple top and bottom, head & "
                     f"shoulders) on {len(_rf.UNIVERSE)} coins; stop and target {_rf.ATR_MULT:g} x 1D "
                     f"ATR each, max {_rf.HOLD_DAYS} days, ${_rf.RISK_USD:g} risk, 0.13% costs, one per "
                     f"coin per {_rf.COOLDOWN_DAYS} days; verdict after {_rf.VERDICT_TRADES} trades: a "
                     f"profit and >= {_rf.MIN_WIN_PCT:g}% wins"),
            "summary": _rf.summary(book), "recent": book[-40:]}


# ── the 1D engine-signal FORWARD paper book (sig1d_forward) ─────────────────
def _sig1d_key() -> str:
    return f"sig1d_fwd:{_deploy_env()}"


def _sig1d_load() -> list:
    try:
        import kv as _kv
        v = json.loads(_kv.get_value(_sig1d_key()) or "[]")
        return v if isinstance(v, list) else []
    except Exception:
        return []


def _sig1d_save(trades) -> None:
    try:
        import kv as _kv
        import sig1d_forward as _sf
        _kv.set_value(_sig1d_key(), json.dumps(list(trades)[-_sf.KEEP:]), ttl_seconds=REV_FWD_TTL)
    except Exception:
        pass


def _liqsh_key() -> str:
    return f"sig1d_liqlean:{_deploy_env()}"


def _liqsh_load() -> list:
    try:
        import kv as _kv
        v = json.loads(_kv.get_value(_liqsh_key()) or "[]")
        return v if isinstance(v, list) else []
    except Exception:
        return []


def _liqsh_save(trades) -> None:
    try:
        import kv as _kv
        import sig1d_forward as _sf
        _kv.set_value(_liqsh_key(), json.dumps(list(trades)[-_sf.KEEP:]), ttl_seconds=REV_FWD_TTL)
    except Exception:
        pass


def _liq_leans() -> dict:
    """Every coin's shadow liquidation lean (liq_lean_shadow) from a fresh
    Hyperliquid cluster summary; {} when stale or missing."""
    try:
        import time as _time
        import liq_lean_shadow as _ll
        return _ll.leans(_hlliq_get("summary", None), int(_time.time()))
    except Exception:
        return {}


def _moneysh_key(lean: str) -> str:
    return f"sig1d_money_{lean}:{_deploy_env()}"


def _moneysh_load(lean: str) -> list:
    try:
        import kv as _kv
        v = json.loads(_kv.get_value(_moneysh_key(lean)) or "[]")
        return v if isinstance(v, list) else []
    except Exception:
        return []


def _moneysh_save(lean: str, trades) -> None:
    try:
        import kv as _kv
        import sig1d_forward as _sf
        _kv.set_value(_moneysh_key(lean), json.dumps(list(trades)[-_sf.KEEP:]), ttl_seconds=REV_FWD_TTL)
    except Exception:
        pass


def _money_notes() -> list:
    try:
        import money_lean_shadow as _ms
        s = _hlliq_get("moneylean", None)
        if not s or int(time.time() * 1000) - int(s.get("day") or 0) > 3 * 86_400_000:
            return []
        return _ms.note_lines(s)
    except Exception:
        return []


def _sig1d_daily(*, fetch_fn=None, signal_fn=None, notify=True, leans=None, money=None) -> dict:
    """Once a day after the 1D close: settle the open paper trades, then open
    one for every coin whose tested 1D signal (price + Fear & Greed) is LONG /
    SHORT at 62+ on the latest closed day. Never raises, never orders."""
    try:
        import sig1d_forward as _sf
        if not _sf.enabled():
            return {"ran": False, "reason": "SIG1D_FORWARD_OFF"}
        fetch_fn = fetch_fn or (lambda sym: _monitor_candles(sym, "1D"))
        if signal_fn is None:
            fg = _fetch_fear_greed()
            signal_fn = lambda candles, sym: _sf.signal(candles, sym, fg)   # noqa: E731
        import kv as _kv
        lock = f"sig1d_fwd:lock:{_deploy_env()}"
        try:
            if not _kv.claim(lock, ttl_seconds=280):
                return {"ran": False, "reason": "BUSY"}
        except Exception:
            pass
        try:
            import liq_lean_shadow as _ll
            book = _sig1d_load()
            # SHADOW book: the same signal with the liquidation lean applied
            # (liq_lean_shadow, pre-registered). Never changes the real book.
            shadow = _liqsh_load()
            leans = _liq_leans() if leans is None else leans
            sh_opened, sh_changed = [], False
            # Money leans (money_lean_shadow, pre-registered): one shadow book
            # each, market-wide (the same lean for every coin).
            import money_lean_shadow as _ms
            money = money or {}
            msh = {k: _moneysh_load(k) for k in _ms.LEANS}
            msh_changed = {k: False for k in _ms.LEANS}
            msh_opened = {k: 0 for k in _ms.LEANS}
            closed, opened, voided, errors = [], [], [], 0
            for sym in sorted(_sf.UNIVERSE):
                try:
                    candles = fetch_fn(sym) or []
                except Exception:
                    candles, errors = [], errors + 1
                if not candles:
                    continue
                for k, t in enumerate(book):
                    if t.get("symbol") == sym and t.get("state") == "open":
                        bad = _sf.void_if_bad_entry(t, candles)
                        if bad:
                            book[k] = bad
                            voided.append(bad)
                            continue
                        done = _sf.settle(t, candles)
                        if done:
                            book[k] = done
                            closed.append(done)
                for k, t in enumerate(shadow):
                    if t.get("symbol") == sym and t.get("state") == "open":
                        upd = _sf.void_if_bad_entry(t, candles) or _sf.settle(t, candles)
                        if upd:
                            shadow[k], sh_changed = upd, True
                for _lk, _book in msh.items():
                    for k, t in enumerate(_book):
                        if t.get("symbol") == sym and t.get("state") == "open":
                            upd = _sf.void_if_bad_entry(t, candles) or _sf.settle(t, candles)
                            if upd:
                                _book[k], msh_changed[_lk] = upd, True
                try:
                    sig = signal_fn(candles, sym) or {}
                except Exception:
                    sig = {}
                d = sig.get("direction")
                last_ts = int(candles[-1]["timestamp"])
                ln = leans.get(sym)
                if d in ("LONG", "SHORT") and _sf.can_open(shadow, sym, d, last_ts):
                    s2 = _ll.adjusted(d, float(sig.get("strength") or 0), ln)
                    t2 = _sf.open_trade(sym, {**sig, "strength": s2}, candles)
                    if t2:
                        t2 = _ll.tag({**t2, "raw_strength": float(sig.get("strength") or 0)}, ln)
                        shadow.append(t2)
                        sh_opened.append(t2)
                        sh_changed = True
                for _lk, _book in msh.items():
                    _side = money.get(_lk)
                    if d in ("LONG", "SHORT") and _sf.can_open(_book, sym, d, last_ts):
                        _s3 = _ll.adjusted(d, float(sig.get("strength") or 0), {"lean": _side})
                        _t3 = _sf.open_trade(sym, {**sig, "strength": _s3}, candles)
                        if _t3:
                            _book.append({**_t3, "raw_strength": float(sig.get("strength") or 0),
                                          f"{_lk}_lean": _side})
                            msh_changed[_lk], msh_opened[_lk] = True, msh_opened[_lk] + 1
                if d not in ("LONG", "SHORT") or not _sf.can_open(book, sym, d, last_ts):
                    continue
                t = _sf.open_trade(sym, sig, candles)
                if t:
                    import size_cap as _szc
                    t = _szc.tag_paper(_ms.tag(_ll.tag(t, ln), money), book)
                    book.append(t)
                    opened.append(t)
            if closed or opened or voided:
                _sig1d_save(book)
            if sh_changed:
                _liqsh_save(shadow)
            for _lk, _ch in msh_changed.items():
                if _ch:
                    _moneysh_save(_lk, msh[_lk])
            tally = _sf.summary(book)
            if notify:
                try:
                    if opened:
                        _scalp_private(_sf.opened_note(opened))
                    for t in voided:
                        _scalp_private(f"⚠️ Paper trade voided: {t['symbol']} {t['direction']} — "
                                       f"{t['void_reason']}. It does not count in the book.")
                    _cmp = None
                    if closed:
                        import size_cap as _szc
                        _cmp = _szc.paper_compare(book)
                    for t in closed:
                        _scalp_private(_sf.closed_note(t, tally)
                                       + (f" · size-capped record: {_cmp['pnl_capped_usd']:+.2f}$ (max DD "
                                          f"{_cmp['dd_capped_usd']:.2f}$) vs {_cmp['pnl_full_usd']:+.2f}$ (max DD "
                                          f"{_cmp['dd_full_usd']:.2f}$) on {_cmp['trades']} trades"
                                          if _cmp and _cmp["trades"] else ""))
                except Exception:
                    pass
            return {"ran": True, "opened": len(opened), "closed": len(closed), "voided": len(voided),
                    "fetch_errors": errors, "verdict": tally.get("verdict"),
                    "liq_shadow_opened": len(sh_opened), "leans": len(leans),
                    "money_shadow_opened": msh_opened,
                    "money_leans": {k: money.get(k) for k in _ms.LEANS}}
        finally:
            try:
                _kv.release(lock)
            except Exception:
                pass
    except Exception as exc:
        return {"ran": False, "error": type(exc).__name__}


def _money_views(book) -> dict:
    try:
        import money_lean_shadow as _ms
        import sig1d_forward as _sf
        now = int(time.time() * 1000)
        out = {}
        for k in _ms.LEANS:
            sh = _moneysh_load(k)
            out[k] = {**_ms.verdict(book, sh, k, now), "summary": _sf.summary(sh), "recent": sh[-20:]}
        return {"latest": _hlliq_get("moneylean", None), **out}
    except Exception as exc:
        return {"error": type(exc).__name__}


def _size_cap_view(book) -> dict:
    try:
        import size_cap as _szc
        return {**_szc.paper_compare(book), "rule": _szc.NOTE}
    except Exception as exc:
        return {"error": type(exc).__name__}


def _sig1d_view() -> dict:
    import sig1d_forward as _sf
    import liq_lean_shadow as _ll
    book = _sig1d_load()
    shadow = _liqsh_load()
    return {"enabled": _sf.enabled(), "paper_only": True,
            "liq_lean_shadow": {**_ll.verdict(book, shadow, int(time.time() * 1000)),
                                "summary": _sf.summary(shadow), "recent": shadow[-20:]},
            "money_lean_shadow": _money_views(book),
            "size_cap": _size_cap_view(book),
            "rule": (f"each coin's 1D signal (price + Fear & Greed, as tested) at strength >= "
                     f"{_sf.FLOOR:g} on the latest closed day, {len(_sf.UNIVERSE)} coins; stop and "
                     f"target {_sf.ATR_MULT:g} x 1D ATR each, max {_sf.HOLD_DAYS} days, "
                     f"${_sf.RISK_USD:g} risk, 0.13% costs, one per coin per direction per "
                     f"{_sf.COOLDOWN_DAYS} days; verdict after {_sf.VERDICT_TRADES} trades: a profit "
                     f"and >= {_sf.MIN_WIN_PCT:g}% wins"),
            "summary": _sf.summary(book), "recent": book[-40:]}


# ── Hyperliquid liquidation clusters (hl_liq_levels) ────────────────────────
HLLIQ_TTL = 3 * 86_400
HLLIQ_LEADER_EVERY_S = 20 * 3600
HLLIQ_BUDGET_S = 190.0


def _hlliq_key(part: str) -> str:
    return f"hlliq:{_deploy_env()}:{part}"


def _hlliq_get(part: str, default):
    try:
        import kv as _kv
        raw = _kv.get_value(_hlliq_key(part))
        return json.loads(raw) if raw else default
    except Exception:
        return default


def _hlliq_set(part: str, obj, ttl: int = HLLIQ_TTL) -> None:
    try:
        import kv as _kv
        import hl_liq_levels as _hq
        _kv.set_value(_hlliq_key(part), _hq.dumps(obj), ttl_seconds=ttl)
    except Exception:
        pass


def _hlliq_run(*, post=None, leaderboard=None, budget_s: float = HLLIQ_BUDGET_S) -> dict:
    """One pass: refresh the wallet list, read a rotation of wallets' positions,
    rebuild the clusters. Information only; never raises, never orders."""
    try:
        import time as _time
        import hl_liq_levels as _hq
        post = post or _hq._post
        known = list(SYMBOLS)
        now = int(_time.time())
        st = _hlliq_get("wallets", {}) or {}
        wallets, cursor = list(st.get("wallets") or []), int(st.get("cursor") or 0)
        lb_ts = int(st.get("leader_ts") or 0)
        lb_err = None
        if now - lb_ts >= HLLIQ_LEADER_EVERY_S or not wallets:
            try:
                lb = leaderboard() if leaderboard else _hq.fetch_leaderboard()
                if lb:
                    wallets, lb_ts = _hq.merge_wallets(wallets, lb), now
            except Exception as exc:
                lb_err = type(exc).__name__
        fresh = []
        majors = ["BTC", "ETH", "SOL"]
        for coin in majors + [s for s in SCAN_SYMBOLS if s not in majors][:12]:
            try:
                fresh += _hq.trade_wallets(post({"type": "recentTrades", "coin": coin}))
            except Exception:
                continue
        wallets = _hq.merge_wallets(wallets, fresh)
        if fresh:
            cursor = 0                 # the newest big traders are read first
        got, cursor, checked, errors = _hq.scan(
            wallets, cursor, known, budget_s=budget_s,
            fetch=lambda a: post({"type": "clearinghouseState", "user": a}))
        book = _hq.merge_positions(_hlliq_get("positions", {}) or {}, got, now)
        mids = {}
        try:
            for coin, px in (post({"type": "allMids"}) or {}).items():
                m = _hq.hl_symbol(coin, known)
                if m:
                    mids[m[0]] = float(px) * m[1]
        except Exception:
            pass
        summary = {"ts": now, "wallets_tracked": len(wallets), "wallets_with_positions": len(book),
                   "coins": _hq.clusters(book, mids),
                   "whales": _hq.whales(book, mids, min_usd=_hq.ALERT_MIN_USD),    # shown: $20M+
                   "whales_all": _hq.whales(book, mids)}                          # recorded: $10M+
        _hlliq_set("wallets", {"wallets": wallets, "cursor": cursor, "leader_ts": lb_ts})
        _hlliq_set("positions", book)
        if mids:
            _hlliq_set("summary", summary)
        whale_alerts = _hlliq_whale_alerts(summary.get("whales_all") or {}) if mids else 0
        return {"ran": True, "whale_alerts": whale_alerts, "wallets": len(wallets),
                "checked": checked,
                "errors": errors,
                "with_positions": len(book), "coins": len(summary["coins"]),
                "new_traders": len(fresh), "leaderboard_error": lb_err}
    except Exception as exc:
        return {"ran": False, "error": type(exc).__name__}


def _hlliq_whale_alerts(whale_map: dict, *, send=None) -> int:
    """Private Telegram: each $20M+ position (ALERT_MIN_USD) newly within 3%
    of liquidation, once per wallet / coin / side a day. Every $10M+ one is
    still logged for liq_forward_test. The first run after deploy only
    records what is already there (no burst of old positions). Never raises."""
    try:
        import hl_liq_levels as _hq
        import kv as _kv
        env = _deploy_env()
        claim = lambda k: _kv.claim(f"hlliq:whale:{env}:{k}", ttl_seconds=_hq.WHALE_ALERT_TTL_S)  # noqa: E731
        seeded = _kv.claim(f"hlliq:whale_seeded:{env}", ttl_seconds=400 * 86_400)
        fresh = _hq.new_whales(whale_map, claim)
        if seeded:                      # True = this is the FIRST run: record only
            return 0
        # The whale-hunting test's record (liq_forward_test): every NEW event
        # with the price when it was seen. Kept ~400 days. Never raises.
        if fresh:
            try:
                import time as _time
                log = _hlliq_get("whale_events", []) or []
                now_s = int(_time.time())
                for sym, w in fresh:
                    d = float(w["dist_pct"]) / 100
                    px_now = w["liq"] / (1 - d) if w["side"] == "long" else w["liq"] / (1 + d)
                    log.append({"ts": now_s, "sym": sym, "side": w["side"], "usd": w["usd"],
                                "lev": w.get("leverage"), "entry": w["entry"], "liq": w["liq"],
                                "dist_pct": w["dist_pct"], "price": round(px_now, 8), "wallet": w["wallet"]})
                _hlliq_set("whale_events", log[-2000:], ttl=400 * 86_400)
            except Exception:
                pass
        send = send or _scalp_private
        big = [(sym, w) for sym, w in fresh if float(w.get("usd") or 0) >= _hq.ALERT_MIN_USD]
        for sym, w in big[:_hq.WHALE_ALERT_MAX]:
            send(_hq.whale_note(sym, w))
        if len(big) > _hq.WHALE_ALERT_MAX:
            send(f"🐋 … and {len(big) - _hq.WHALE_ALERT_MAX} more $20M+ whale positions near liquidation "
                 "(see Whale watch on each coin's page)")
        return len(big)
    except Exception:
        return 0


def _hlliq_whale_follow(whale_map: dict, mids: dict, post, known, *, send=None) -> dict:
    """Follow every wallet that has been in whale watch: read its $10M+
    positions each pass, alert privately when one is OPENED, CLOSED or FLIPPED,
    and log the move (whale_follow_events, ~400 days) for a later test. A
    wallet's first read is silent. Never raises."""
    try:
        import time as _time
        import hl_liq_levels as _hq
        now = int(_time.time())
        fol = _hlliq_get("whale_follow", {}) or {}            # {wallet: last seen in whale watch (s)}
        for a in _hq.FOLLOW_SEED:
            fol.setdefault(a, now)
        for e in _hlliq_get("whale_events", []) or []:       # anything whale watch has alerted on
            if e.get("wallet"):
                fol.setdefault(e["wallet"], int(e.get("ts") or now))
        for ws in (whale_map or {}).values():
            for w in ws:
                fol[w["wallet"]] = now
        fol = dict(sorted(fol.items(), key=lambda kv: -kv[1])[:_hq.FOLLOW_MAX])
        state = _hlliq_get("whale_follow_state", {}) or {}   # {wallet: {sym: position}}
        send = send or _scalp_private
        events, errors = [], 0

        def _read(a):                       # parallel: 40 wallets in a few seconds
            try:
                return a, _hq.big_positions(post({"type": "clearinghouseState", "user": a}), known)
            except Exception:
                return a, None
        with ThreadPoolExecutor(max_workers=6) as ex:
            reads = list(ex.map(_read, list(fol)))
        for a, cur in reads:
            if cur is None:
                errors += 1
                continue
            if a in state:
                for e in _hq.follow_diff(state[a], cur, mids):
                    if _hq.follow_usd(e) >= _hq.ALERT_MIN_USD:     # $10M+ logged, $20M+ alerted
                        send(_hq.follow_note(a, e))
                    events.append({"ts": now, "wallet": a, **{k: v for k, v in e.items()}})
            state[a] = cur
        state = {a: v for a, v in state.items() if a in fol}
        _hlliq_set("whale_follow", fol, ttl=400 * 86_400)
        _hlliq_set("whale_follow_state", state, ttl=400 * 86_400)
        if events:
            log = (_hlliq_get("whale_follow_events", []) or []) + events
            _hlliq_set("whale_follow_events", log[-2000:], ttl=400 * 86_400)
        return {"followed": len(fol), "moves": len(events), "errors": errors}
    except Exception as exc:
        return {"error": type(exc).__name__}


WHALE_FOLLOW_EVERY_S = 120


def _whale_follow_tick(now_s=None, *, post=None) -> dict:
    """The whale-follow pass every 2 minutes (owner, Nov 30 2026), riding the
    every-minute /api/hl/manage call so no scheduler change is needed. A KV
    claim per 2-minute slot makes it run once per slot even if calls overlap
    (no double alerts). Mainnet reads only; never raises."""
    try:
        import time as _time
        import kv as _kv
        import hl_liq_levels as _hq
        now_s = int(now_s if now_s is not None else _time.time())
        if not _kv.claim(f"hlliq:follow_slot:{_deploy_env()}:{now_s // WHALE_FOLLOW_EVERY_S}",
                         ttl_seconds=WHALE_FOLLOW_EVERY_S * 3):
            return {"ran": False, "reason": "SLOT_TAKEN"}
        post = post or _hq._post
        known = list(SYMBOLS)
        mids = {}
        for coin, px in (post({"type": "allMids"}) or {}).items():
            m = _hq.hl_symbol(coin, known)
            if m:
                mids[m[0]] = float(px) * m[1]
        _sm = _hlliq_get("summary", None) or {}
        whales = _sm.get("whales_all") or _sm.get("whales") or {}
        return {"ran": True, **_hlliq_whale_follow(whales, mids, post, known)}
    except Exception as exc:
        return {"ran": False, "error": type(exc).__name__}


def _hlliq_log_close(day: str) -> None:
    """The day's cluster snapshot (and Swiftedge's), kept 400 days for the
    pre-registered tests."""
    s = _hlliq_get("summary", None)
    if s and s.get("coins"):
        _hlliq_set(f"log:{day}", s, ttl=400 * 86_400)
    w = _hlliq_get("swift", None)
    if w and w.get("coins"):
        _hlliq_set(f"swiftlog:{day}", w, ttl=400 * 86_400)
    pm = _hlliq_get("poly", None)
    if pm and (pm.get("macro") or pm.get("crypto")):
        _hlliq_set(f"polylog:{day}", pm, ttl=400 * 86_400)


def _hlliq_notes() -> list:
    try:
        import time as _time
        import hl_liq_levels as _hq
        s = _hlliq_get("summary", None)
        if not s or int(_time.time()) - int(s.get("ts") or 0) > 6 * 3600:
            return []
        return _hq.note_lines(s)
    except Exception:
        return []


def _liq_lean_notes() -> list:
    try:
        import time as _time
        import liq_lean_shadow as _ll
        return _ll.notes(_hlliq_get("summary", None), int(_time.time()))
    except Exception:
        return []


# ── Swiftedge order-flow snapshots (swiftedge; third-party, information) ────
def _swift_run(*, get=None) -> dict:
    """Hourly: BTC / ETH / SOL / XRP snapshots from Swiftedge's free API.
    Never raises; keeps the last good summary when the source is down."""
    try:
        import swiftedge as _sw
        coins = _sw.fetch_all(get)
        if coins:
            _hlliq_set("swift", {"ts": int(time.time()), "coins": coins})
        return {"ran": True, "coins": len(coins)}
    except Exception as exc:
        return {"ran": False, "error": type(exc).__name__}


def _swift_notes() -> list:
    try:
        import swiftedge as _sw
        s = _hlliq_get("swift", None)
        if not s or int(time.time()) - int(s.get("ts") or 0) > 6 * 3600:
            return []
        return _sw.note_lines(s)
    except Exception:
        return []


def _poly_run(*, get=None) -> dict:
    """Polymarket macro / crypto odds (polymarket). Never raises; keeps the
    last good summary when the source is down."""
    try:
        import polymarket as _pm
        got = _pm.fetch(get)
        n = len(got.get("macro") or []) + len(got.get("crypto") or [])
        if n:
            _hlliq_set("poly", {"ts": int(time.time()), **got})
        return {"ran": True, "markets": n}
    except Exception as exc:
        return {"ran": False, "error": type(exc).__name__}


def _poly_notes() -> list:
    try:
        import polymarket as _pm
        s = _hlliq_get("poly", None)
        if not s or int(time.time()) - int(s.get("ts") or 0) > 12 * 3600:
            return []
        return _pm.note_lines(s)
    except Exception:
        return []


@app.post("/api/cron/polymarket")
def api_cron_polymarket():
    if not (_cron_authorized() or _scheduler_token_ok()):
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    res = _poly_run()
    print(f"[cron/polymarket] {res}")
    return jsonify({"ok": True, "result": res})


@app.get("/api/polymarket")
def api_polymarket():
    s = _hlliq_get("poly", None) or {}
    return jsonify({"ts": s.get("ts"), "macro": s.get("macro") or [], "crypto": s.get("crypto") or [],
                    "source": "Polymarket (gamma-api.polymarket.com)",
                    "note": "Real-money prediction-market odds. Information, not yet tested."})


@app.post("/api/cron/swiftedge")
def api_cron_swiftedge():
    if not (_cron_authorized() or _scheduler_token_ok()):
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    res = _swift_run()
    print(f"[cron/swiftedge] {res}")
    # A third-party source being down is not an app failure: 200 either way.
    return jsonify({"ok": True, "result": res})


@app.get("/api/swiftedge")
def api_swiftedge():
    s = _hlliq_get("swift", None) or {}
    sym = (request.args.get("symbol") or "").upper()
    coins = s.get("coins") or {}
    return jsonify({"ts": s.get("ts"), "source": "swiftedge.uk (free API)",
                    "coins": ({sym: coins[sym]} if sym in coins else {}) if sym else coins,
                    "whales": ({sym: (s.get("whales") or {}).get(sym, [])} if sym else (s.get("whales") or {})),
                    "note": "Third-party order flow; liquidation levels off Hyperliquid are "
                            "estimates. Information, not yet tested."})


@app.post("/api/cron/hl-liq")
def api_cron_hl_liq():
    if not (_cron_authorized() or _scheduler_token_ok()):
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    res = _hlliq_run()
    print(f"[cron/hl-liq] {res}")
    return jsonify({"ok": bool(res.get("ran")), "result": res}), (200 if res.get("ran") else 503)


@app.get("/api/hl-liq")
def api_hl_liq():
    """The latest Hyperliquid liquidation clusters ({} until the first pass)."""
    s = _hlliq_get("summary", None) or {}
    sym = (request.args.get("symbol") or "").upper()
    coins = s.get("coins") or {}
    return jsonify({"ts": s.get("ts"), "wallets_tracked": s.get("wallets_tracked"),
                    "wallets_with_positions": s.get("wallets_with_positions"),
                    "coins": ({sym: coins[sym]} if sym in coins else {}) if sym else coins,
                    "whales": ({sym: (s.get("whales") or {}).get(sym, [])} if sym else (s.get("whales") or {})),
                    "note": "Hyperliquid only: exact liquidation prices of its larger wallets' "
                            "positions. Information, not yet tested."})


# ── GEX: BTC / ETH options dealers' gamma (gex.py; Dec 5 2026) ─────────────
GEX_TTL = 400 * 86_400


@app.post("/api/gex/log")
def api_gex_log_add():
    """gex_record posts a snapshot ({"snapshot": {coin: analysis}}): kept as the
    latest (the dashboard card) and appended to the day's log (gex_test).
    Server token only (fails closed)."""
    if not _internal_auth_ok():
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    snap = (request.get_json(silent=True) or {}).get("snapshot")
    if not isinstance(snap, dict):
        return jsonify({"ok": False, "error": "bad payload"}), 400
    import kv as _kv
    env = _deploy_env()
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    try:
        for coin, v in snap.items():
            if coin in ("BTC", "ETH") and isinstance(v, dict) and v.get("ok"):
                _kv.set_value(f"gex:latest:{env}:{coin}", json.dumps(v), ttl_seconds=3 * 86_400)
        key = f"gex:log:{env}:{day}"
        log = json.loads(_kv.get_value(key) or "[]")
        log = log if isinstance(log, list) else []
        # the log keeps the levels, not the per-strike table
        log.append({c: {k: x for k, x in v.items() if k != "strikes"} for c, v in snap.items()
                    if isinstance(v, dict) and v.get("ok")})
        if not _kv.set_value(key, json.dumps(log), ttl_seconds=GEX_TTL):
            return jsonify({"ok": False, "error": "KV"}), 503
    except Exception:
        return jsonify({"ok": False, "error": "KV"}), 503
    return jsonify({"ok": True, "day": day, "snapshots": len(log)})


@app.get("/api/gex")
def api_gex():
    """The latest GEX snapshot for ?coin=BTC|ETH (the dashboard card)."""
    coin = (request.args.get("coin") or "BTC").upper()
    if coin not in ("BTC", "ETH"):
        return jsonify({"ok": False, "reason": "GEX exists for BTC and ETH only"}), 404
    import kv as _kv
    try:
        v = json.loads(_kv.get_value(f"gex:latest:{_deploy_env()}:{coin}") or "null")
    except Exception:
        v = None
    if not v:
        return jsonify({"ok": False, "reason": "no snapshot yet"}), 404
    return jsonify({"coin": coin, **v})


@app.get("/api/gex/log")
def api_gex_log():
    """The daily GEX log (?days=N, 1-400, default 200) for gex_test. Server token only."""
    if not _internal_auth_ok():
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    days = _int_arg("days", 200, 1, 400)
    import kv as _kv
    end = datetime.now(timezone.utc).date()
    out = []
    for k in range(days):
        day = (end - timedelta(days=k)).strftime("%Y-%m-%d")
        try:
            v = json.loads(_kv.get_value(f"gex:log:{_deploy_env()}:{day}") or "null")
        except Exception:
            v = None
        if v:
            out.append({"date": day, "snapshots": v})
    return jsonify({"ok": True, "days": sorted(out, key=lambda d: d["date"])})


# ── Iceberg recording (iceberg.py; rules fixed Dec 5 2026) ──────────────────
ICEBERG_TTL = 400 * 86_400


@app.post("/api/iceberg/log")
def api_iceberg_log_add():
    """iceberg_record posts a session's per-coin summaries ({date, sessions}):
    appended to that day's log. Server token only (fails closed)."""
    if not _internal_auth_ok():
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    body = request.get_json(silent=True) or {}
    date, sessions = str(body.get("date") or ""), body.get("sessions")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date) or not isinstance(sessions, list):
        return jsonify({"ok": False, "error": "bad payload"}), 400
    import kv as _kv
    key = f"iceberg:log:{_deploy_env()}:{date}"
    try:
        day = json.loads(_kv.get_value(key) or "[]")
        day = day if isinstance(day, list) else []
        day.extend(x for x in sessions if isinstance(x, dict))
        if not _kv.set_value(key, json.dumps(day), ttl_seconds=ICEBERG_TTL):
            return jsonify({"ok": False, "error": "KV"}), 503
    except Exception:
        return jsonify({"ok": False, "error": "KV"}), 503
    return jsonify({"ok": True, "date": date, "sessions": len(day)})


@app.get("/api/iceberg/log")
def api_iceberg_log():
    """The recorded iceberg sessions (?days=N, 1-400, default 120), for
    iceberg_test. Server token only."""
    if not _internal_auth_ok():
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    days = _int_arg("days", 120, 1, 400)
    import kv as _kv
    end = datetime.now(timezone.utc).date()
    out = []
    for k in range(days):
        day = (end - timedelta(days=k)).strftime("%Y-%m-%d")
        try:
            v = json.loads(_kv.get_value(f"iceberg:log:{_deploy_env()}:{day}") or "null")
        except Exception:
            v = None
        if v:
            out.append({"date": day, "sessions": v})
    return jsonify({"ok": True, "days": sorted(out, key=lambda d: d["date"])})


ORDERFLOW_TTL = 150 * 86_400


@app.post("/api/orderflow/log")
def api_orderflow_log_add():
    """orderflow_record posts one recording session ({date, start, end, data}:
    data = orderflow.pack({coin: minute rows})). Stored under its own key and
    listed in the day's index. Server token only (fails closed)."""
    if not _internal_auth_ok():
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    body = request.get_json(silent=True) or {}
    date, data = str(body.get("date") or ""), body.get("data")
    try:
        start, end = int(body.get("start")), int(body.get("end"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "bad payload"}), 400
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date) or not isinstance(data, str) or end <= start:
        return jsonify({"ok": False, "error": "bad payload"}), 400
    import kv as _kv
    env = _deploy_env()
    try:
        if not _kv.set_value(f"orderflow:log:{env}:{date}:{start}",
                             json.dumps({"start": start, "end": end, "data": data}), ttl_seconds=ORDERFLOW_TTL):
            return jsonify({"ok": False, "error": "KV"}), 503
        ik = f"orderflow:idx:{env}:{date}"
        idx = json.loads(_kv.get_value(ik) or "[]")
        idx = sorted({int(x) for x in (idx if isinstance(idx, list) else [])} | {start})
        if not _kv.set_value(ik, json.dumps(idx), ttl_seconds=ORDERFLOW_TTL):
            return jsonify({"ok": False, "error": "KV"}), 503
    except Exception:
        return jsonify({"ok": False, "error": "KV"}), 503
    return jsonify({"ok": True, "date": date, "sessions": len(idx)})


@app.get("/api/orderflow/log")
def api_orderflow_log():
    """One day's recorded order-flow sessions (?date=YYYY-MM-DD; without it,
    the list of days that have any in the last ?days=N, default 120). Server
    token only. A day is a few hundred KB, so the test reads day by day."""
    if not _internal_auth_ok():
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    import kv as _kv
    env = _deploy_env()
    date = request.args.get("date")
    if date:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
            return jsonify({"ok": False, "error": "bad date"}), 400
        try:
            idx = json.loads(_kv.get_value(f"orderflow:idx:{env}:{date}") or "[]")
            out = [json.loads(_kv.get_value(f"orderflow:log:{env}:{date}:{int(st)}") or "null") for st in idx]
        except Exception:
            return jsonify({"ok": False, "error": "KV"}), 503
        return jsonify({"ok": True, "date": date, "sessions": [x for x in out if x]})
    days = _int_arg("days", 120, 1, 150)
    end = datetime.now(timezone.utc).date()
    have = []
    for k in range(days):
        day = (end - timedelta(days=k)).strftime("%Y-%m-%d")
        try:
            n = len(json.loads(_kv.get_value(f"orderflow:idx:{env}:{day}") or "[]"))
        except Exception:
            n = 0
        if n:
            have.append({"date": day, "sessions": n})
    return jsonify({"ok": True, "days": sorted(have, key=lambda d: d["date"])})


@app.get("/api/hl-liq/log")
def api_hl_liq_log():
    """The pre-registered liquidation tests' data (liq_forward_test): the daily
    cluster snapshots (?days=N, 1-200, default 120) and the whale events.
    CRON_SECRET or the HL admin token."""
    if not (_cron_authorized() or _hl_admin_ok()):
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    days = _int_arg("days", 120, 1, 200)
    end = datetime.now(timezone.utc).date()
    snaps = []
    for k in range(days):
        day = (end - timedelta(days=k)).strftime("%Y-%m-%d")
        s = _hlliq_get(f"log:{day}", None)
        if s and s.get("coins"):
            snaps.append({"date": day, "ts": s.get("ts"), "coins": s["coins"]})
    snaps.sort(key=lambda x: x["date"])
    return jsonify({"ok": True, "snapshots": snaps, "whale_events": _hlliq_get("whale_events", []) or []})


@app.get("/api/cron/rev-forward")
@app.post("/api/cron/rev-forward")
def api_cron_rev_forward():
    """The two 1D paper books (reversal patterns, the 1D signal), once a day
    after the 1D close. Each coin's daily candles are fetched once and shared."""
    if not (_cron_authorized() or _scheduler_token_ok()):
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    cache = {}

    def fetch(sym):
        if sym not in cache:
            # _monitor_candles REFUSES demo / stale data (raises): when every
            # live source failed, the client falls back to synthetic candles
            # (LTC at ~100 while it traded near 40, Nov 2026). A refused coin
            # is skipped this run (a fetch error), never traded on.
            try:
                cache[sym] = _monitor_candles(sym, "1D")
            except Exception as exc:
                cache[sym] = exc
        if isinstance(cache[sym], Exception):
            raise cache[sym]
        return cache[sym]
    # Money leans (money_lean_shadow) of the latest closed day, from BTC's
    # candles + Coinbase + DefiLlama; stored for the Market Update line.
    money = {}
    try:
        import money_lean_shadow as _ms
        money = _ms.compute(fetch("BTC"))
        if money.get("day"):
            _hlliq_set("moneylean", money, ttl=7 * 86_400)
    except Exception:
        money = {}
    res = {"reversal_patterns": _rev_fwd_daily(fetch_fn=fetch),
           "signal_1d": _sig1d_daily(fetch_fn=fetch, money=money),
           "rsi3": _rsi3_daily(fetch_fn=fetch)}
    print(f"[cron/rev-forward] {res}")
    okv = lambda r, off: bool(r.get("ran")) or r.get("reason") in (off, "BUSY")   # noqa: E731
    # the Triple RSI record is new: its failure is reported, never fails the job
    ok = okv(res["reversal_patterns"], "REV_FORWARD_OFF") and okv(res["signal_1d"], "SIG1D_FORWARD_OFF")
    return jsonify({"ok": ok, "result": res}), (200 if ok else 503)


# ── "Triple RSI" 1D forward paper record (rsi3_forward): alerts only ──────────
def _rsi3_key() -> str:
    return f"rsi3:paper:{_deploy_env()}"


def _rsi3_load() -> list:
    try:
        import kv as _kv
        v = json.loads(_kv.get_value(_rsi3_key()) or "[]")
        return v if isinstance(v, list) else []
    except Exception:
        return []


def _rsi3_daily(*, fetch_fn=None, notify=True) -> dict:
    """Once a day after the 1D close: settle and open the Triple RSI paper
    trades on every scan coin. Never raises, never orders."""
    try:
        import rsi3_forward as _r3
        import sig1d_forward as _sf
        if not _r3.enabled():
            return {"ran": False, "reason": "RSI3_FORWARD_OFF"}
        import kv as _kv
        try:
            if not _kv.claim(f"rsi3:lock:{_deploy_env()}", ttl_seconds=280):
                return {"ran": False, "reason": "BUSY"}
        except Exception:
            pass
        fetch_fn = fetch_fn or (lambda sym: _monitor_candles(sym, "1D"))
        book = _rsi3_load()
        opened, closed, errors = [], [], 0
        for sym in _sf.UNIVERSE:
            try:
                got = _r3.step(book, sym, fetch_fn(sym))
            except Exception:
                errors += 1
                continue
            opened += got["opened"]
            closed += got["closed"]
        if opened or closed:
            _kv.set_value(_rsi3_key(), json.dumps(book[-_r3.KEEP:]), ttl_seconds=REV_FWD_TTL)
        tally = _r3.summary(book)
        if notify:
            for t in opened:
                _scalp_private(_r3.note("opened", t, tally))
            for t in closed:
                _scalp_private(_r3.note("closed", t, tally))
        return {"ran": True, "opened": len(opened), "closed": len(closed), "errors": errors, **tally}
    except Exception as exc:
        return {"ran": False, "error": type(exc).__name__}


def _rsi3_view() -> dict:
    import rsi3_forward as _r3
    book = _rsi3_load()
    return {"enabled": _r3.enabled(), "paper_only": True, "summary": _r3.summary(book), "recent": book[-40:],
            "check": f"after {_r3.VERDICT_N} closed trades: avg return > 0 and beating any uptrend day "
                     "(same coin, same hold) by z >= 1.65"}


FUNCTION_LIMIT_S = 300      # = vercel.json maxDuration (tested to match)


def _timings_view(runs) -> dict:
    """How long the scalp passes and the 4H publish take, against the
    function limit (vercel.json maxDuration). Read only."""
    def stats(xs):
        xs = [int(x) for x in xs if isinstance(x, (int, float))]
        if not xs:
            return None
        return {"last_ms": xs[-1], "avg_ms": int(sum(xs) / len(xs)), "max_ms": max(xs), "n": len(xs)}
    pub = [r for r in _kv_json_list(f"timings:publish:{_deploy_env()}") if isinstance(r, dict)]
    return {"limit_s": FUNCTION_LIMIT_S,
            "scalp": stats(r.get("ms") for r in runs or [] if isinstance(r, dict)),
            "publish": stats(r.get("ms") for r in pub),
            "publish_last": pub[-1] if pub else None,
            "publish_recent": pub[-12:]}


def _htf_fwd_view() -> dict:
    import htf_forward as _hf
    book = _htf_fwd_load()
    return {"enabled": _hf.enabled(), "paper_only": True,
            "rule": (f"live 4-hourly signal at strength >= {_hf.FLOOR:g}; stop and target "
                     f"{_hf.ATR_STOP:g} x 4H ATR each, max {_hf.HOLD_H}h, ${_hf.RISK_USD:g} risk, "
                     f"costs as live; verdict after {_hf.VERDICT_TRADES} trades: profit and "
                     f"PF >= {_hf.MIN_PF:g}"),
            "summary": _hf.summary(book), "recent": book[-40:]}


def _timed_publish(fn):
    """The 4H publish compute, timed: every real (non dry-run) pass logs how
    long it took and how many coins it scanned (KV timings:publish:{env}, last
    48), so the Scalp Terminal shows it against the function limit."""
    import functools

    @functools.wraps(fn)
    def run(dry_run: bool = False, *a, **kw):
        t0 = time.time()
        try:
            return fn(dry_run, *a, **kw)
        finally:
            if not dry_run:
                try:
                    _kv_append_json(f"timings:publish:{_deploy_env()}", {
                        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        "ms": int((time.time() - t0) * 1000), "coins": len(SCAN_SYMBOLS)},
                        cap=48)
                except Exception:
                    pass
    return run


@_timed_publish
def _compute_recommendations(dry_run: bool = False) -> dict:
    """
    ``dry_run=True`` runs the same scan but WRITES NOTHING — no signal rows, no
    HL extras, no pattern log, no decision-audit rows (callers must not cache
    it either). It returns the full strength diagnostic and the HL extras that
    would be recorded; /api/hl/strength-diag uses it.

    Best-signal engine (Phase 3 — composite quality ranking):
    - Analyze all tokens at 1H, 2H and 4H
    - Pick tokens where 1H and 2H agree on direction (= confirmed momentum)
    - Use BTC 2H signal directly for correlation adjustment (not a multi-TF consensus)
    - Rank by a composite trade-quality score (adjusted strength + R/R + 4H
      agreement − reversal-against − exhaustion − degraded-data), not raw
      strength alone — see _rec_quality
    - Drop trades with R/R < 1.3 (downside too large for the upside)
    - Drop trades whose first target price has ALREADY traded through — the
      setup expired inside the slot (see _targets_behind_live)
    - Diversify the top-3 by BTC correlation so we don't publish three
      high-correlation same-direction bets that all lose together
    - Entry/SL/TP come from the 2H signal (primary trading timeframe)
    """
    now = datetime.now(timezone.utc)
    SGT = timezone(timedelta(hours=8))
    now_sgt = now.astimezone(SGT)

    all_syms = list(SCAN_SYMBOLS)      # publish candidates only — see SCAN_SYMBOLS
    raw: dict = {}

    def _fetch_tfs(pairs):
        """Fill `raw` for each (symbol, timeframe). Uses the cached get_analysis
        so the engine sees exactly what the analysis view does."""
        if not pairs:
            return
        with ThreadPoolExecutor(max_workers=20) as ex:
            fmap = {ex.submit(get_analysis, sym, tf): (sym, tf) for sym, tf in pairs}
            for future in as_completed(fmap):
                sym, tf = fmap[future]
                try:
                    data = future.result()
                    sig  = data.get("signal", {})
                    raw.setdefault(sym, {})[tf] = {
                        "direction":     sig.get("direction", "NEUTRAL"),
                        "strength":      sig.get("strength", 0) or 0,
                        "sig":           sig,
                        "rsi":           data.get("rsi"),
                        "current_price": sig.get("current_price"),
                        "live_price":    data.get("live_price"),
                        "signal_price":  data.get("signal_price"),
                        "data_quality":  data.get("data_quality", "good"),
                        "dq_reasons":    data.get("data_quality_reasons", []),
                        "tradeable":     data.get("tradeable", True),
                        # Reversal Radar is returned INSIDE the signal dict
                        # (generate_signal -> "reversal_radar"), not at the analysis
                        # root. Reading data.get("reversal_radar") always yielded {},
                        # so the reversal-against penalty in _rec_quality never fired.
                        "reversal_radar": sig.get("reversal_radar") or {},
                        # Full analysis kept for the 2H view (the decision
                        # snapshot: entry/SL/TP come from the 2H signal) AND for
                        # 1D, which the pattern log reads to record daily
                        # wedge/flag lifecycle. 1H/4H are not retained — nothing
                        # reads their full analysis.
                        "analysis":      data if tf in ("2H", "1D") else None,
                    }
                except Exception:
                    pass

    # ── Two-phase fetch: 1H/2H for everything, 4H only where it is read ──────
    # The 4H analysis contributes exactly two fields — `direction` and
    # `tradeable` — and both are consumed AFTER the 1H/2H gates, purely to feed
    # htf_4h_dir into the quality tiebreak. A symbol that fails those gates
    # never reads its 4H data at all, yet a full build_analysis (candles,
    # funding, open interest, CVD, on-chain) was being run for every symbol on
    # a third timeframe regardless.
    #
    # This matters because the whole compute has to fit inside Vercel's 60s
    # maxDuration, which is a hard ceiling on this plan — /api/cron/daily has
    # already been killed at 61s. Skipping the 4H work for symbols that were
    # never going to use it is the one cut available that changes NOTHING about
    # the output: every candidate still gets the same 4H reading it had before.
    _fetch_tfs([(sym, tf) for sym in all_syms for tf in ("1H", "2H")])

    _needs_4h = [sym for sym in all_syms
                 if sym != "BTC" and _passes_tf_gates(raw.get(sym, {}).get("1H"),
                                                      raw.get(sym, {}).get("2H"))]
    _fetch_tfs([(sym, "4H") for sym in _needs_4h])
    print(f"[recs] 4H fetched for {len(_needs_4h)}/{len(all_syms)} symbols "
          f"({len(all_syms) - len(_needs_4h)} skipped — failed the 1H/2H gates)")

    # BTC 2H direction — applied at 2H (same TF as the signal)
    btc_2h    = raw.get("BTC", {}).get("2H", {})
    btc_dir   = btc_2h.get("direction", "NEUTRAL")
    btc_str   = btc_2h.get("strength", 0) or 0

    # On-chain score shifts the BTC bonus/penalty by up to ±20%. The whole BTC
    # context is one object computed once per slot — the backtest builds the
    # same object from historical readings and passes it to the same functions.
    _oc = get_btc_mining_signals()
    _oc_score = (_oc.get("onchain_score") or {}).get("score", 50)
    _btc_influence = rec_policy.btc_influence(btc_dir, btc_str,
                                              onchain_score=_oc_score)
    btc_scale   = _btc_influence["scale"]
    BTC_BONUS   = _btc_influence["bonus"]
    BTC_PENALTY = _btc_influence["penalty"]

    # Options expiry: BTC options pinning pressure cascades to all ALTs
    # — in the expiry window, bearish pin on BTC → increase ALT bearish bias
    #                         bullish pin on BTC → increase ALT bullish bias
    _opts = get_options_expiry_data(
        current_price=raw.get("BTC", {}).get("2H", {}).get("current_price", 0) or 0,
        candles_4w=[],   # conservative — use calendar-only when no candle context
    )
    _opts_bias   = (_opts.get("bias") or {}).get("bias", "neutral")
    _opts_pts    = (_opts.get("signal_pts") or 0)       # -20 to +20
    _opts_in_win = (_opts.get("bias") or {}).get("in_window", False)
    _opts_summary = _opts.get("summary", "")

    candidates = []
    strength_diag = []      # why candidates did / didn't reach the auto-exec floor
    decision_records = []
    expired: list = []      # setups dropped because price already took TP1
    for sym, tfs in raw.items():
        if sym == "BTC":
            continue

        h1 = tfs.get("1H")
        h2 = tfs.get("2H")
        h4 = tfs.get("4H") or {}

        # ── Every deterministic gate, in one call ────────────────────────────
        # 1H/2H presence and agreement, data quality, the BTC adjustment, the
        # live-price divergence check, minimum strength, R/R and the expired-
        # setup check — in this exact order, from rec_policy.
        #
        # The screen is shared with the backtest replay, which is the point:
        # the previous backtest scored a single timeframe with none of these
        # gates and reported the result as evidence about the published
        # strategy. Two copies of a policy do not stay equal.
        corr_factor = _BTC_CORR.get(sym, 1.0)
        _screen = rec_policy.screen_candidate(h1, h2, h4, corr_factor=corr_factor,
                                              influence=_btc_influence)
        try:
            from decision_audit import candidate_record
            decision_records.append(candidate_record(sym, h1, h2, _screen))
        except Exception:
            # Audit-only: malformed evidence must not change live selection.
            print(f"[decision-audit] SNAPSHOT_FAILED symbol={sym}")
        htf_4h_dir = _screen.get("htf_4h_dir", "NEUTRAL")
        _d = _strength_diag(sym, h1, h2, _screen)
        if _d:
            strength_diag.append(_d)
        if not _screen["ok"] and _screen["reason"] != "TP1_BEHIND_LIVE":
            continue

        direction    = _screen["direction"]
        strength     = _screen["strength"]
        btc_adj      = _screen["btc_adj"]
        btc_aligned  = _screen["aligned"]
        btc_conflict = _screen["conflict"]

        # Options-expiry pressure is applied EXACTLY ONCE — inside generate_signal
        # (options_application_stage == "signal"), so h2["strength"] already
        # includes it. The rec engine previously re-applied it here, double-
        # counting the adjustment. Now we only surface the signal's recorded value
        # as metadata and do NOT touch strength.
        _sig_opts    = h2["sig"]
        opts_adj     = _sig_opts.get("options_adjustment", 0)
        opts_applied = _sig_opts.get("options_applied", False)
        opts_stage   = _sig_opts.get("options_application_stage", "signal")

        h1_exh = h1["sig"].get("exhaustion_flag", False)
        h2_exh = h2["sig"].get("exhaustion_flag", False)
        h1_rev = h1["sig"].get("reversal_count", 0)
        h2_rev = h2["sig"].get("reversal_count", 0)

        # Reversal radar fighting the trade: a 'top' radar opposes a LONG, a
        # 'bottom' radar opposes a SHORT. Take the strongest read across 2H/4H.
        _rev_against = None
        _lvl_rank = {"low": 0, "building": 1, "elevated": 2, "high": 3}
        for _rr_src in (h2.get("reversal_radar") or {}, h4.get("reversal_radar") or {}):
            _mode = _rr_src.get("mode")
            _lvl  = _rr_src.get("level")
            _opposes = (direction == "LONG" and _mode == "top") or \
                       (direction == "SHORT" and _mode == "bottom")
            if _opposes and _lvl in _lvl_rank:
                if _rev_against is None or _lvl_rank[_lvl] > _lvl_rank[_rev_against]:
                    _rev_against = _lvl

        # Entry/SL/TP from the 2H signal
        sig = h2["sig"]
        _sig_p  = _screen["signal_price"]
        _live_p = _screen["live_price"]

        # ── Expired setup — TP1 already taken ────────────────────────────
        # The R/R gate inside the screen is computed against the ladder's own
        # entry, off the closed candle. If price has since traded through TP1,
        # that published R/R is fiction for anyone entering now: the reward has
        # been collected and only the risk is left. Drop the candidate rather
        # than repricing — a setup the market already ran is not a setup.
        _behind = _screen["targets_behind"]
        if _behind["tp1_behind"]:
            expired.append({
                "symbol":          sym,
                "direction":       direction,
                "reason":          "TP1_BEHIND_LIVE",
                "entry":           sig.get("entry"),
                "live_price":      _live_p,
                "tp_targets":      list(sig.get("tp_targets") or []),
                "targets_behind":  _behind["behind"],
                "all_targets_behind": _behind["all_behind"],
                "rr_ratio":        sig.get("rr_ratio"),
                "strength":        strength,
            })
            continue

        cand = {
            "symbol":           sym,
            "timeframe":        "2H",
            "view_tf":          "2H",
            "aligned_tfs":      "1H·2H",
            "direction":        direction,
            "strength":         strength,
            "display_strength": round(strength, 1),
            "h1_strength":      round(h1["strength"], 1),
            "h2_strength":      round(h2["strength"], 1),
            "btc_conflict":     btc_conflict,
            "btc_aligned":      btc_aligned,
            "btc_consensus":    btc_dir,
            "btc_adj":          btc_adj,
            "btc_corr":         corr_factor,
            "opts_adj":         opts_adj,
            "opts_in_window":   _opts_in_win,
            "opts_bias":        _opts_bias,
            "opts_summary":     _opts_summary,
            "options_adjustment":        opts_adj,
            "options_applied":           opts_applied,
            "options_application_stage": opts_stage,
            "h1_exhausted":      h1_exh,
            "h2_exhausted":      h2_exh,
            "h1_reversal_count": h1_rev,
            "h2_reversal_count": h2_rev,
            # No complex MTF adjustments — keep it honest
            "mtf_dirs":         {},
            "mtf_aligned":      0,
            "mtf_adj":          0,
            "mtf_counter":      False,
            "mtf_confirm":      False,
            "score":            sig.get("score", 0),
            # Tier LABEL follows the PUBLISHED strength (BTC-adjusted + v53
            # calibration), not the raw 2H sig tier — otherwise a v53-demoted
            # setup (e.g. capped to 68) would still read "Confirmed" while its
            # confidence_score says Strong. Keeps the card and the stored
            # signal_tier consistent with the number the postmortem buckets on.
            "tier":             rec_policy.strength_tier(strength) or sig.get("tier"),
            "entry":            sig.get("entry"),
            "detected_at":      now_sgt.strftime("%b %d · %I:%M %p SGT"),
            "sl":               sig.get("sl"),
            "sl_pct":           sig.get("sl_pct"),
            "tp_targets":       sig.get("tp_targets", []),
            "tp_pcts":          sig.get("tp_pcts", []),
            # TP1 is guaranteed ahead of live here (the gate above dropped it
            # otherwise), but a later rung may already be spent — say so rather
            # than showing a ladder that reads as fully available.
            "targets_behind_live": _behind["behind"],
            "rr_ratio":         sig.get("rr_ratio"),
            "leverage":         sig.get("leverage"),
            "vol_tier_label":   sig.get("vol_tier_label"),
            "rsi":              h2.get("rsi"),
            "current_price":    h2.get("current_price"),
            "live_price":       h2.get("live_price"),
            "signal_price":     h2.get("signal_price"),
            "data_quality":     "degraded" if "degraded" in (h1.get("data_quality"), h2.get("data_quality")) else "good",
            "reasons":          _rec_reasons(sig, direction),
            "exhaustion_alert": None,
            "exhaustion_by_tf": None,
            "htf_4h_dir":       htf_4h_dir,
            "reversal_against": _rev_against,
        }

        # ── Composite trade-quality score ────────────────────────────────
        # Still computed and reported: it folds in R/R, 4H agreement,
        # reversal-against and exhaustion. It is no longer the ranking key, but
        # it is the tiebreak — and it stays visible so the two can be compared.
        _q, _qf = _rec_quality(cand, htf_4h_dir)
        cand["quality_score"]   = _q
        cand["quality_factors"] = _qf
        # The ranking key: the AVERAGE of the two timeframes that had to agree
        # for this to be a candidate at all. Ranking on 2H alone let a strong 2H
        # with a barely-qualifying 1H outrank a setup both timeframes liked.
        cand["avg_tf_strength"] = _screen["avg_tf_strength"]
        candidates.append(cand)

    # ── Rank, then diversify, then publish the top three ────────────────
    # Both timeframes must already agree on direction for a candidate to exist,
    # so their average measures how strongly they agree; quality breaks ties.
    # Then: publishing three high-correlation ALTs in the same direction is one
    # bet in a trench-coat, so a third correlated same-direction pick is
    # deferred and only backfilled if we would otherwise come up short.
    #
    # Both steps live in rec_policy so the replay ranks and selects identically.
    # Ranking is where a backtest is easiest to flatter without noticing: score
    # the same candidates in a different order and you measure a different
    # strategy while every individual trade looks right.
    candidates = rec_policy.rank_candidates(candidates)
    if not dry_run:
        # The 4-hourly FORWARD paper book (htf_forward): every screened
        # candidate at strength >= 62, papered from this slot. No orders.
        _htf_fwd_record(candidates, raw, now)
    top = rec_policy.select_publishable(candidates)

    # Option 1 (channel): only the top three's Confirmed-tier picks (strength
    # >= CHANNEL_MIN_STRENGTH, the HL floor) become recorded, posted trade
    # signals; the rest of the top three is a watchlist, shown in the post but
    # never recorded. The channel backtest (two 125-day periods): the published
    # top three summed -397%, the 69+ picks -16% (Jan-May +27%).
    intraday_recs, watchlist = _split_channel(top[:3])

    # ── Persist before publishing ────────────────────────────────────────
    # Each recommendation is written with its targets, decision snapshot and
    # CREATED event in ONE transaction. Re-evaluating the same closed candle
    # returns the existing row instead of creating a duplicate, so this is
    # safe to run on every slot and on every on-demand recompute.
    #
    # When DB_REQUIRED=true and a write fails, the set is marked
    # not-actionable and api_recommendations returns 503 rather than
    # publishing a signal that was never recorded.
    _persist = {"all_actionable": True, "persisted": 0, "duplicates": 0,
                "failed": [], "error_code": None}
    _close_t = None
    try:
        import signal_publish as _sp

        # One published set per 4H SLOT — not per 4H candle.
        #
        # This used to require the latest CLOSED candle to BE a 4H boundary,
        # which assumed the cron fired within two hours of it. GitHub Actions
        # cron is best-effort and ran one to three hours late; a run delayed
        # past the next 2H close saw a non-boundary candle, published nothing,
        # and reported success. Two of the first four slots were lost that way.
        #
        # The question that actually matters is "has THIS slot published yet?",
        # and the database already knows. A late run publishes the slot it
        # belongs to, using whatever candle is current by then — fresher levels
        # for the same slot, which is strictly better than no signal at all.
        _first = next((raw.get(r["symbol"], {}).get("2H", {}) or {}
                       for r in intraday_recs), {})
        _, _close_t = _sp._candle_window(_first.get("analysis") or {}, "2H")
        if dry_run:
            _persist = {"all_actionable": False, "persisted": 0, "duplicates": 0,
                        "failed": [], "error_code": None, "skipped_reason": "DRY_RUN"}
            raise _SkipPersistence
        if _slot_decided(now_sgt):
            _persist = {"all_actionable": True, "persisted": 0, "duplicates": 0,
                        "failed": [], "error_code": None,
                        "skipped_reason": "SLOT_ALREADY_PUBLISHED"}
            raise _SkipPersistence
        if _slot_already_published(now_sgt):
            _persist = {"all_actionable": False, "persisted": 0, "duplicates": 0,
                        "failed": [], "error_code": "PUBLICATION_RECOVERY_REQUIRED"}
            raise _SkipPersistence
        _analyses = {r["symbol"]: (raw.get(r["symbol"], {}).get("2H", {}) or {}).get("analysis")
                     for r in intraday_recs}
        for _r in intraday_recs:
            _r.setdefault("generated_at_utc", now)
        import db as _db_batch
        if _db_batch.db_enabled():
            import publication_batch
            _extra = _hl_extra_candidates(candidates, intraday_recs, _hl_bottom_reads(),
                                 _hl_daily_momentum())
            _record_hl_boosts(_slot_start(now_sgt), _extra)
            for _r in _extra:
                _r.setdefault("generated_at_utc", now)
            _xa = {r["symbol"]: (raw.get(r["symbol"], {}).get("2H", {}) or {}).get("analysis")
                   for r in _extra}
            publication_batch.freeze(_slot_start(now_sgt), intraday_recs, _analyses, watchlist,
                                     hl_extras=_extra, hl_analyses=_xa)
            _out = publication_batch.resume(_slot_start(now_sgt))
            # A concurrent publisher may have frozen a different scan first.
            # Always retain the winning original decision, including prices.
            intraday_recs = _out["payload"]["recommendations"]
            watchlist = _out["payload"]["watchlist"]
        else:
            _out = _sp.persist_recommendations(intraday_recs, _analyses)
        _persist = {k: v for k, v in _out.items() if k not in ("results", "payload")}
        if _out["all_actionable"]:
            # This slot has decided (even with no 69+ pick): later runs in the
            # slot must not publish a mid-slot signal. The watchlist rides along
            # for the post, which reads the RECORDED set.
            _mark_slot_decided(now_sgt, watchlist)
        for _r, _res in zip(intraday_recs, _out["results"]):
            _r["signal_id"]  = _res.get("signal_id")
            _r["persisted"]  = bool(_res.get("ok"))
            _r["actionable"] = bool(_res.get("actionable"))
        if not _out["all_actionable"]:
            print(f"[recs] NOT actionable — persistence failed for "
                  f"{', '.join(_out['failed'])} ({_out.get('error_code')})")

        # ── HL-only extras: every other Confirmed-tier candidate ────────────
        # Backtests (two non-overlapping 125-day periods, HL caps) found
        # trading EVERY candidate at the auto-exec floor beat trading only the
        # top three in both. They are recorded under their own strategy_name
        # so auto-exec can trade them and the tracker can score them, and are
        # never posted: the channel reads filter on the top three's name.
        # Best-effort — a failure here never affects the published set.
        try:
            # Database-backed extras were frozen and committed with the channel
            # above. Never recompute or separately persist them after recovery.
            _extra = ([] if _db_batch.db_enabled() else
                      _hl_extra_candidates(candidates, intraday_recs, _hl_bottom_reads(),
                                 _hl_daily_momentum()))
            if _extra:
                _record_hl_boosts(_slot_start(now_sgt), _extra)
                for _r in _extra:
                    _r.setdefault("generated_at_utc", now)
                _xa = {r["symbol"]: (raw.get(r["symbol"], {}).get("2H", {}) or {}).get("analysis")
                       for r in _extra}
                _xo = _sp.persist_recommendations(
                    _extra, _xa, strategy_name=_sp.HL_EXTRA_STRATEGY_NAME)
                _persist["hl_extra"] = {"symbols": [r["symbol"] for r in _extra],
                                        "boosted": [f"{r['symbol']} {r.get('display_strength')}"
                                                    for r in _extra if r.get("hl_boost")],
                                        "persisted": _xo["persisted"],
                                        "duplicates": _xo["duplicates"],
                                        "failed": _xo["failed"]}
        except Exception as _xexc:
            import db as _db3
            print(f"[recs] HL extras skipped — {_db3.sanitize_db_error(_xexc)}")

        # ── Log what the detectors saw on this bar ───────────────────────────
        # A LOG, never an input. The detectors read candles and are the only
        # source of truth about pattern state; nothing in the scoring path reads
        # this back. It exists so "was this divergence ever confirmed, and what
        # followed?" can be answered after the candles have aged out of every
        # lookback window, which today is unanswerable.
        #
        # Only the PUBLISHED symbols. Logging all 32 on every 4H bar would be
        # roughly a hundred rows a bar for symbols nobody acted on; these three
        # are the ones a postmortem will actually ask about.
        #
        # Across every timeframe already in hand, though. 1H and 2H are fetched
        # for all symbols and 4H for anything that survived the gates, so a
        # published symbol has all three sitting in `raw` — logging them costs
        # no extra request. It also makes "which timeframe do flags fail on
        # most" answerable, which a single-timeframe log cannot be.
        try:
            import pattern_store as _pstore
            # 1D pattern lifecycle for the published symbols. The scan fetches
            # 1H/2H/4H, never 1D, so it is fetched HERE — after publication has
            # already committed, and for at most three symbols in parallel via
            # the same cached get_analysis, so a slow or timed-out 1D build can
            # only lose a log row, never the published signal. The 1D close time
            # is stable across the day, so the store's bar-keyed idempotency
            # writes at most one row per 1D pattern state per day however many
            # 4H slots log it.
            _fetch_tfs([(_r["symbol"], "1D") for _r in intraday_recs])
            _pat_rows = []
            for _r in intraday_recs:
                for _tf in ("2H", "1D"):
                    # Only 2H and 1D retain a full analysis in `raw` (see
                    # _fetch_tfs); 1H/4H would be None here.
                    _an = (raw.get(_r["symbol"], {}).get(_tf, {}) or {}).get("analysis") or {}
                    if not _an:
                        continue
                    # Each timeframe's events are keyed on ITS OWN candle close,
                    # not the 2H slot's. A 1D pattern's close time is stable all
                    # day, so the bar-keyed idempotency records it once per day
                    # instead of once per 4H slot.
                    if _tf == "2H":
                        _ct = _close_t
                    else:
                        _ms = _an.get("signal_candle_closed_at")
                        _ct = (datetime.fromtimestamp(_ms / 1000, tz=timezone.utc)
                               if _ms else None)
                    if _ct is None:
                        continue
                    _pat_rows += _pstore.build_events(
                        _r["symbol"], _tf, _ct, _observed_patterns(_an))
            if _pat_rows:
                _pat_out = _pstore.record_events(_pat_rows)
                _persist["patterns"] = _pat_out
                print(f"[recs] pattern log: {_pat_out}")
        except Exception as _pexc:
            # Losing a log entry must never stop a signal being published.
            import db as _db2
            print(f"[recs] pattern log skipped — {_db2.sanitize_db_error(_pexc)}")
    except _SkipPersistence:
        pass                       # between publication bars — nothing to record
    except Exception as _exc:
        # A bug in the persistence layer must not take down analysis. It only
        # blocks publication when the database is REQUIRED.
        import db as _db
        _msg = _db.sanitize_db_error(_exc)
        print(f"[recs] persistence layer error: {_msg}")
        _persist = {"all_actionable": False, "persisted": 0,
                    "duplicates": 0, "failed": [r["symbol"] for r in intraday_recs],
                    "error_code": "PERSISTENCE_ERROR"}

    # Audit I/O runs only AFTER signal persistence. A platform hard timeout
    # cannot be caught by Python, so even a successful slow audit must never
    # consume the execution budget needed to commit the live signal set.
    #
    # Skipped when the signal write just failed (the database is likely down, and
    # a second connect timeout could push the run past the platform limit and
    # kill Telegram / auto-execute), and when the set is built on the PREVIOUS
    # bar (the first write per slot is kept, so a stale attempt must not claim
    # the slot before the retry that actually publishes).
    _audit_current = (not intraday_recs) or bool(
        _close_t is not None and _close_t >= _slot_start(now_sgt))
    if dry_run:
        pass                                    # a dry run writes nothing
    elif _persist.get("error_code") == "PERSISTENCE_ERROR":
        print("[decision-audit] SKIPPED_PERSISTENCE_ERROR")
    elif not _audit_current:
        print("[decision-audit] SKIPPED_STALE_SLOT")
    else:
        try:
            import decision_audit
            audit_result = decision_audit.persist(
                decision_records, {r["symbol"] for r in intraday_recs}, now,
                context={
                    "source_candle_close": _close_t.isoformat() if _close_t else None,
                    "persisted": _persist.get("persisted"),
                    "duplicates": _persist.get("duplicates"),
                    "skipped_reason": _persist.get("skipped_reason"),
                    "error_code": _persist.get("error_code"),
                })
            if not audit_result.get("ok"):
                print(f"[decision-audit] {audit_result.get('reason', 'UNAVAILABLE')}")
        except Exception:
            print("[decision-audit] WRITE_FAILED")

    # Next signal slot on the next 4H boundary SGT: 12AM/4AM/8AM/12PM/4PM/8PM.
    # 4H boundaries are the same instants in UTC and SGT, so the published set is
    # valid exactly until the next 4H candle closes.
    _slot_hours = list(range(0, 24, PUBLICATION_INTERVAL_HOURS))
    _slots   = [now_sgt.replace(hour=h, minute=0, second=0, microsecond=0)
                for h in _slot_hours]
    _slots  += [s + timedelta(days=1) for s in _slots]
    valid_until_sgt = next(s for s in sorted(_slots) if s > now_sgt)

    _bucket = (now_sgt.hour // PUBLICATION_INTERVAL_HOURS) * PUBLICATION_INTERVAL_HOURS
    slot_label = now_sgt.replace(hour=_bucket, minute=0).strftime("%-I:%M %p")
    generated_fmt = now_sgt.strftime(f"%-I:%M:%S %p SGT, %b %d, %Y  [{slot_label} slot]")

    result = {
        "generated_at":     now_sgt.isoformat(),
        "generated_fmt":    generated_fmt,
        "valid_until":      valid_until_sgt.isoformat(),
        "valid_until_fmt":  valid_until_sgt.strftime("%-I:%M %p SGT, %b %d") + " (next signal)",
        "date_label":       now_sgt.strftime("%b %d, %Y (SGT)"),
        "slot":             slot_label,
        "btc_consensus":    btc_dir,
        "btc_strength":     btc_str,
        "btc_4h_dir":       btc_dir,   # kept for dashboard compat
        "btc_4h_str":       btc_str,
        "btc_1d_dir":       "NEUTRAL",
        "btc_1d_str":       0,
        "options_expiry":   _opts,
        "recommendations":  intraday_recs,
        # The rest of the slot's top three: below the channel floor, shown as a
        # watchlist in the post, never recorded or traded.
        "watchlist":        watchlist,
        "channel_min_strength": _channel_min_strength(),
        # Candidates that passed every other gate but whose first target price
        # had already traded through by the time the set was built. Surfaced so
        # a missing symbol is explainable instead of silently absent.
        "expired_setups":   expired,
        "strength_diag":    _top_strength_diag(strength_diag),
        # How much the sections a price-only backtest can't see moved strength
        # across this scan — the live-vs-backtest gap.
        "live_data_effect": _live_data_summary(strength_diag),
        **({"strength_diag_full": _top_strength_diag(strength_diag, n=60),
            "hl_extra_preview": [
                f"{c['symbol']} {c.get('direction')} "
                f"{c.get('display_strength') or c.get('strength')}"
                + (f" (+{c['hl_boost']:g} {c.get('hl_boost_reason')})" if c.get("hl_boost")
                   else "")
                for c in _hl_extra_candidates(candidates, intraday_recs, _hl_bottom_reads(),
                                 _hl_daily_momentum())]}
           if dry_run else {}),
        # Publication gate. When false these recommendations were NOT recorded
        # and must be treated as analysis only, never as tradeable output.
        "actionable":       bool(_persist.get("all_actionable", True)),
        "persistence":      _persist,
        "publication_interval_hours": PUBLICATION_INTERVAL_HOURS,
        # The closed candle this set was built on.
        "source_candle_close": _close_t.isoformat() if _close_t else None,
        # Is this set built on the CURRENT 4H slot's data? The scheduler wakes at
        # :02 past the boundary, and exchange data occasionally lags a couple of
        # minutes — in that case the set is still built on the PREVIOUS bar, was
        # not persisted, and must not be cached, or a stale unrecorded set would
        # be served for the whole four hours. No recommendations means there is
        # nothing to be stale about, so that counts as current.
        "slot_current": (not intraday_recs) or bool(
            _close_t is not None and _close_t >= _slot_start(now_sgt)),
    }

    # Audit log — record snapshot of each slot generation (last 9 kept in memory)
    _audit_log.append({
        "generated_at": now_sgt.isoformat(),
        "slot":         slot_label,
        "key":          _rec_cache_key(),
        "recs": [
            {
                "symbol":    r.get("symbol"),
                "direction": r.get("direction"),
                "strength":  r.get("display_strength") or r.get("h2_strength"),
                "entry":     r.get("entry"),
                "sl":        r.get("sl"),
                "tp1":       (r.get("tp_targets") or [None])[0],
            }
            for r in intraday_recs
        ],
    })
    if len(_audit_log) > 9:
        _audit_log.pop(0)

    return result


_SGT = timezone(timedelta(hours=8))

def _rec_cache_key(now_sgt=None) -> str:
    """
    Cache key tied to the six daily signal slots (SGT), one per 4H candle close:

      00:00 → "00"   04:00 → "04"   08:00 → "08"
      12:00 → "12"   16:00 → "16"   20:00 → "20"

    Each key is valid until the next 4H close, so the published set stays
    identical between bars rather than changing every 30 minutes. Six slots of
    three trades is the eighteen-a-day ceiling.
    """
    sgt  = now_sgt or datetime.now(_SGT)
    # Six slots a day, on the 4H boundaries: 00, 04, 08, 12, 16, 20 SGT. The
    # published set changes when a 4H candle closes and not in between, so a day
    # holds at most six sets of three — eighteen trades.
    bucket = (sgt.hour // PUBLICATION_INTERVAL_HOURS) * PUBLICATION_INTERVAL_HOURS
    slot = f"{bucket:02d}"
    date = sgt.strftime("%Y%m%d")
    # Bump the version prefix whenever the scoring or the cadence changes, or the
    # cache would keep serving a set built by the OLD rules for the rest of the
    # slot. History (details in INDICATORS.md):
    #   v36 market-structure confluence  v37 BOS confluence decays with age
    #   v38 stop-run risk reads the full pool ladder
    #   v39 stops moved clear of a pool  v40 pools as TP walls
    #   v41 pool weight decays with recency
    #   v42 a candidate whose TP1 already traded through is dropped
    #   v43 a breakout candle can no longer be refitted into the rail it broke
    #   v44 published on the 4H close only — three per bar, eighteen a day — and
    #       ranked by the average of 1H and 2H strength, with the composite
    #       quality score demoted to the tiebreak.
    #   v45 swept liquidity pools no longer score — stop placement, TP walls and
    #       stop-run risk all skip a pool whose stops have already been taken,
    #       and the sweep boundary is the zone edge rather than the mean.
    #   v46 liquidation max-pain squeeze bias and TAO chain-buy momentum now
    #       nudge strength (small, capped) instead of being reporting-only.
    #   v47 R/R publication floor raised 1.3 → 1.5 — the thin-R/R band was
    #       over-represented in the losers and negative-expectancy.
    #   v48 ATR/RR fallback TP ladder pulled in (TP2 3.5→2.6R, TP3 5.5→3.6R) —
    #       TP2/TP3 were almost never reached, so winners banked only TP1.
    #   v49 min-strength floor raised 32 → 51 — the Moderate tier lost money in
    #       both the v45 and v48 cohorts; only Strong+ now publishes.
    #   v53 strength recalibration — chased entries and wide 1H/2H splits are
    #       capped below the Confirmed floor (they were over-promoted and
    #       anti-predictive in the v52 top tier); demotes them into Strong.
    return f"v53_4h_avg_{date}_{slot}"


def _daily_rec_scheduler():
    """
    Background thread: pre-warms the rec cache shortly after each
    signal slot boundary so the first user request doesn't block.
    Runs at :02 past each 4H slot change — 00:02, 04:02, 08:02, 12:02, 16:02 and
    20:02 SGT — which is also where publication happens, so this is the run that
    records the slot's three trades.
    Notifications are handled exclusively by GitHub Actions cron.
    """
    print("[scheduler] Signal-slot recommendation scheduler started")
    _SLOT_HOURS_SGT = tuple(range(0, 24, PUBLICATION_INTERVAL_HOURS))
    while True:
        sgt  = datetime.now(_SGT)
        # Find the next slot boundary
        nxt_hour = next(
            (h for h in sorted(_SLOT_HOURS_SGT) if h > sgt.hour),
            _SLOT_HOURS_SGT[0] + 24  # wrap to tomorrow's 08:00
        )
        nxt = sgt.replace(hour=nxt_hour % 24, minute=2, second=0, microsecond=0)
        if nxt_hour >= 24:
            nxt += timedelta(days=1)
        if nxt <= sgt:
            nxt += timedelta(days=1)
        wait_s = (nxt - sgt).total_seconds()
        print(f"[scheduler] Next rec pre-warm in {wait_s/60:.1f} min "
              f"(slot {nxt_hour % 24:02d}:02 SGT)")

        # Sleep until the slot boundary — do NOT compute on startup.
        # api_recommendations falls back to on-demand compute if cache is cold.
        time.sleep(max(wait_s, 1))

        key = _rec_cache_key()
        try:
            print(f"[scheduler] Running recommendation scan (key={key})")
            result = _compute_recommendations()
            if result.get("actionable", True) and result.get("slot_current", True):
                with _rec_lock:
                    _rec_cache_save(key, result)
                print(f"[scheduler] Cached {len(result.get('recommendations', []))} recommendations")
            elif not result.get("slot_current", True):
                # Exchange data still lags the boundary, so this set was built on
                # the previous bar and was not recorded. Leaving the cache cold
                # makes the next request recompute against the fresh candle
                # instead of serving an unrecorded set for four hours.
                print("[scheduler] NOT cached — exchange data still behind the "
                      f"{key.rsplit('_', 1)[-1]}:00 boundary; will recompute on demand")
            else:
                # Never warm the cache with an unrecorded set — it would be
                # served for the rest of the slot and never re-attempted.
                print(f"[scheduler] NOT cached — persistence failed "
                      f"({(result.get('persistence') or {}).get('error_code')})")
        except Exception as exc:
            print(f"[scheduler] ERROR computing recommendations: {exc}")


# Start the scheduler in a daemon thread so it dies with the server.
# DISABLE_REC_SCHEDULER=1 skips it for offline tools (the backtests import app
# for its symbol list; a long run would otherwise wake it inside the job).
# The 4H channel publication is retired (close trades replace it), so the
# pre-warm, which records 4H sets, runs only when REC_PREWARM_4H asks for it.
if os.getenv("DISABLE_REC_SCHEDULER", "").strip().lower() not in ("1", "true", "yes") \
        and os.getenv("REC_PREWARM_4H", "").strip().lower() in ("1", "true", "yes"):
    _threading.Thread(target=_daily_rec_scheduler, daemon=True, name="rec-scheduler").start()


@app.get("/api/recommendations")
def api_recommendations():
    """
    Returns the set RECORDED for the current 4H slot, read back from the
    database.

    This route does not publish and does not recompute. Publication happens on
    the 4H close, driven by the cron (`/api/cron/publish`) and the in-process
    pre-warm scheduler; this is a pure read of what they wrote. That is what
    keeps the cards and the Signal Tracker from disagreeing — before, the cards
    were a cached recomputation that could be built on a later candle than the
    one actually stored.

    When the slot holds nothing, the response says so (`published: false` with a
    `reason`) instead of computing a set on the fly: an unrecorded set shown as
    a recommendation is exactly what the publication gate exists to prevent.
    """
    # 200 either way: "nothing published for this slot" is a real and legitimate
    # answer, not an error, and the dashboard renders it as such.
    return jsonify(_slot_envelope(_published_slot()))


def _not_actionable(result):
    """
    Controlled 503 when a signal could not be persisted and DB_REQUIRED=true.

    The analysis is still returned so the dashboard can show context, but it is
    explicitly flagged non-actionable and carries no tradeable output. The
    error code is sanitized — never a driver message, never a DSN.
    """
    codes = {
        "DB_NOT_CONFIGURED": "Signal persistence is required but DATABASE_URL is not set.",
        "DB_WRITE_FAILED":   "Signal persistence failed; refusing to publish an unrecorded signal.",
        "NO_CLOSED_CANDLE":  "No closed-candle timestamp available to identify the signal.",
        "INVALID_SIGNAL":    "Signal failed price-structure validation.",
        "PERSISTENCE_ERROR": "Signal persistence layer error.",
    }
    code = (result.get("persistence") or {}).get("error_code") or "DB_UNAVAILABLE"
    payload = dict(result)
    payload["recommendations"] = []          # nothing tradeable leaves this route
    payload["actionable"] = False
    payload["error_code"] = code
    payload["error"] = codes.get(code, "Signal could not be persisted.")
    return jsonify(payload), 503


@app.get("/api/rec-audit")
def api_rec_audit():
    """
    Returns the last 9 slot generations with snapshot of symbols, directions,
    strengths and entry/SL/TP1 at the exact moment they were computed.
    Use this to verify recs only changed on a 4H boundary (12AM / 4AM / 8AM /
    12PM / 4PM / 8PM SGT).
    """
    with _rec_lock:
        mem = _rec_cache_load()
    current_key = _rec_cache_key()
    return jsonify({
        "current_key":    current_key,
        "current_slot":   (mem.get("data") or {}).get("slot"),
        "current_generated_fmt": (mem.get("data") or {}).get("generated_fmt"),
        "history":        list(reversed(_audit_log)),  # newest first
    })


@app.post("/api/telegram/send")
def api_telegram_send():
    """Manually trigger a Telegram notification with the current recommendations."""
    import os as _os
    token   = _os.getenv("TELEGRAM_BOT_TOKEN", "")
    chat_id = _os.getenv("TELEGRAM_CHAT_ID", "")
    if not token or not chat_id:
        return jsonify({"ok": False, "error": "Bot not configured — set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env"}), 400

    key = _rec_cache_key()
    result = _telegram_persisted_slot()
    if result is None:
        return jsonify({"ok": False, "error": "No valid persisted current slot available",
                        "error_code": "PERSISTED_SLOT_UNAVAILABLE"}), 503

    # A person pressing the button means it, so this is NOT gated on the
    # per-slot dedup — but a successful send does claim the slot, so the cron
    # will not then announce the same set again.
    ok = _send_telegram_recs(result)
    if ok:
        try:
            import kv
            kv.claim(f"tg:recs:{_deploy_env()}:{key}", ttl_seconds=7 * 24 * 3600)
        except Exception:
            pass                      # dedup is a nicety here; the send happened
        return jsonify({"ok": True, "count": len(result.get("recommendations", []))})
    return jsonify({"ok": False, "error": "Telegram send failed — check server logs"}), 500


@app.get("/api/patterns/alert")
@app.post("/api/patterns/alert")
def api_patterns_alert():
    """Send the morning Market Update to Telegram (RSI divergences, forming
    divergences, RSI reversals, indicator flips; see _daily_reads_for), grouped
    by timeframe: 1D, crypto week, USA week, month (market_sections).
    Called once a day after the 1D close; also usable on demand. Optional query
    params: symbols=BTC,ETH  dry=1 (build the list, don't send)."""
    import os as _os
    cron_secret = _os.getenv("CRON_SECRET", "")
    if cron_secret and request.method == "POST":
        auth   = request.headers.get("authorization", "")
        secret = request.headers.get("x-cron-secret", "")
        if auth != f"Bearer {cron_secret}" and secret != cron_secret \
                and not _scheduler_token_ok():
            return jsonify({"ok": False, "error": "Unauthorized"}), 401

    syms = [s.strip().upper() for s in request.args.get("symbols", "").split(",") if s.strip()] or None
    dry  = request.args.get("dry") in ("1", "true", "yes")

    # The DAILY 1D/1W list (see _daily_reads_for): every read from its last 3
    # candles, played-out ones for 2 more candles. Sent at most once per UTC
    # day, so a scheduler retry never double-posts; nothing is sent when empty.
    # Nov 2026: one morning update grouped by timeframe - 1D, the crypto week,
    # the USA week and the month (market_sections), each read on closed
    # candles, so a week / month section stays the same until its close.
    import market_sections as _msec
    reads = _daily_market_reads(syms, tfs=_msec.TFS)
    core = [r for r in reads if r.get("timeframe") in DAILY_READ_TFS   # 1D + 1W, as before
            and not r.get("context")]                                  # (anomalies: shown only)
    if syms is None:
        # The full scan: kept for the 4H publish's HL bottom-read boost (v55)
        # and daily-momentum boost (v59) - 1D / 1W only, exactly as before.
        _store_daily_reads(core)
        if _daily_momentum_boost() > 0 and not dry:
            _store_daily_momentum(_daily_momentum_scan())
    if dry:
        return jsonify({"ok": True, "dry": True, "reads": reads})
    if not reads:
        return jsonify({"ok": True, "reads": 0, "result": "empty"})
    now_sgt = datetime.now(_SGT)
    day_key = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    active = _active_signal_directions()
    now_utc = datetime.now(timezone.utc)
    sections = [(_msec.header(tf, now_utc), [r for r in reads if r.get("timeframe") == tf])
                for tf in _msec.TFS]
    result = _dispatch_once(
        "tg:daily-list", day_key,
        lambda: _send_pattern_alerts(reads, active=active,
                                     date_label=now_sgt.strftime("%b %d"),
                                     coins=len(syms or SCAN_SYMBOLS),
                                     sections=sections, lean_alerts=core,
                                     notes=_mega_ipo_notes() + _flow_anomaly_notes() + _hlliq_notes()
                                     + _liq_lean_notes() + _swift_notes()
                                     + _poly_notes() + _money_notes()))
    return jsonify({"ok": True, "reads": len(reads), "result": result.split(":")[0]})


@app.get("/api/twitter/posts")
def api_twitter_posts():
    """Return pre-formatted X posts for manual copying (BTC+ETH and ALTs)."""
    from twitter import build_btc_eth_post, build_alts_post
    _SYMS = ["BTC", "ETH", "TAO", "LINK", "HYPE", "ZEC", "ONDO"]
    try:
        results: dict = {}
        with ThreadPoolExecutor(max_workers=len(_SYMS)) as ex:
            fmap = {ex.submit(build_analysis, sym, "1D"): sym for sym in _SYMS}
            for future in as_completed(fmap):
                sym = fmap[future]
                try:
                    results[sym] = future.result()
                except Exception as e:
                    print(f"[twitter/posts] {sym} failed: {e}")
                    results[sym] = {}   # empty → shows N/A gracefully

        alts = {sym: results[sym] for sym in ["TAO", "LINK", "HYPE", "ZEC", "ONDO"]}
        return jsonify({
            "ok":    True,
            "post1": build_btc_eth_post(results.get("BTC", {}), results.get("ETH", {})),
            "post2": build_alts_post(alts),
        })
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.post("/api/twitter/send")
def api_twitter_send():
    """Manually post BTC + ETH 1D signal thread to X (Twitter)."""
    import os as _os
    if not all([_os.getenv("TWITTER_API_KEY"), _os.getenv("TWITTER_ACCESS_TOKEN")]):
        return jsonify({"ok": False, "error": "Not configured — set TWITTER_API_KEY/SECRET/ACCESS_TOKEN/SECRET in .env"}), 400
    try:
        btc = build_analysis("BTC", "1D")
        eth = build_analysis("ETH", "1D")
        ok  = _post_twitter_signals(btc, eth)
        if ok:
            return jsonify({"ok": True})
        return jsonify({"ok": False, "error": "Twitter post failed — check server logs"}), 500
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


def _telegram_persisted_slot():
    """Fail closed: Telegram must use the recorded slot, never a recomputation."""
    try:
        slot = _published_slot()
        recs = slot.get("recommendations") or []
        if not slot.get("published") or not recs:
            return None
        if any(not r.get("signal_id") or not r.get("persisted") for r in recs):
            return None
        return _slot_envelope(slot)
    except Exception:
        app.logger.exception("Telegram persisted slot unavailable")
        return None


def _send_recs_with_context(data=None):
    """Send the daily signal post with its status context: which signals are
    new since the last post, still valid or already passed, which closed since
    the last post, and the last 7 days' record. The context is best-effort: a
    failure there sends the plain post rather than nothing. On success, records
    what was posted so the next post can tell new from ongoing."""
    import json as _json
    import kv as _kv
    import telegram_digest as _td
    env = _deploy_env()
    data = data if data is not None else _telegram_persisted_slot()
    if data is None:
        return False
    recs = data.get("recommendations") or []
    now = datetime.now(timezone.utc)
    # Pin context to the original slot, including across a boundary/cold start.
    # A failed durable read must not claim a successful, incomplete send.
    try:
        import db as _watch_db
        slot_time = datetime.fromisoformat(data["generated_at"])
        batch = None
        if _watch_db.db_enabled():
            import publication_batch
            batch = publication_batch.load(_slot_start(slot_time))
        data["watchlist"] = (batch["payload"]["watchlist"] if batch is not None
                             else _slot_watchlist(slot_time))
    except Exception:
        app.logger.exception("Telegram durable watchlist unavailable")
        return False
    try:
        prev_raw = _kv.get_value(f"tg:lastpost:{env}")
        prev = _json.loads(prev_raw) if prev_raw else None
        data["post_status"] = _td.post_status(recs, (prev or {}).get("keys") if prev else None)
        since = None
        if prev and prev.get("at"):
            since = datetime.fromisoformat(prev["at"])
        since = since or (now - timedelta(hours=8))
        data["recent_closed"], data["track_7d"] = _recent_signal_results(since, now)
    except Exception:
        app.logger.exception("telegram post context failed")
    ok = _send_telegram_recs(data)
    if ok:
        try:
            _kv.set_value(f"tg:lastpost:{env}", _json.dumps(
                {"at": now.isoformat(), "keys": [_td.signal_key(r) for r in recs]}),
                ttl_seconds=14 * 24 * 3600)
        except Exception:
            pass
    return ok


HL_EXTRA_MAX = 3        # auto-exec opens at most 3 per run anyway (HL_MAX_ORDERS_PER_RUN)


STRENGTH_DIAG_TOP = 6


# Score sections that read data a price-only backtest does not have (order
# flow, derivatives, sentiment, macro, on-chain). In the replay they are
# silent; live they move the score. CVD is reported on its own: the replay
# estimates it from candles, live reads real order flow.
LIVE_DATA_SECTIONS = frozenset({
    "funding", "open_interest", "oi_squeeze_fuel", "squeeze_priming", "order_book",
    "netflow", "etf_flows", "macro", "tradfi", "market_regime", "gomining", "tao",
    "long_short_ratio", "fear_greed", "news", "btc_onchain", "combo_funding_trend",
    "combo_hash_ribbon", "combo_btc_cycle", "btc_cycle_top", "combo_macro_inflection",
    "combo_etf_reversal"})
SCORE_TO_STRENGTH = 100.0 / 220.0          # signals.MAX_SCORE


def _live_data_split(breakdown, direction):
    """Points the live-data sections (and CVD) moved the 2H score, signed
    toward the trade (+ = helped it), with the strength they are worth and the
    three largest. Pure."""
    sgn = 1 if direction == "LONG" else -1
    rel = {k: v * sgn for k, v in (breakdown or {}).items()
           if k in LIVE_DATA_SECTIONS and v}
    pts = sum(rel.values())
    cvd = (breakdown or {}).get("cvd") or 0
    return {"live_pts": round(pts, 1), "live_strength": round(pts * SCORE_TO_STRENGTH, 1),
            "top": sorted(rel.items(), key=lambda kv: -abs(kv[1]))[:3],
            "cvd_pts": round(cvd * sgn, 1)}


def _live_data_summary(rows):
    """Across a scan's candidates: how much the live-data sections moved
    strength on average, how many they cost 5+ points, and which sections
    did it. Pure."""
    rows = [r for r in rows or [] if r and r.get("live")]
    if not rows:
        return {"candidates": 0}
    eff = [r["live"]["live_strength"] for r in rows]
    by_section = {}
    for r in rows:
        for k, v in r["live"]["top"]:
            by_section[k] = by_section.get(k, 0) + v
    return {"candidates": len(rows),
            "avg_strength_effect": round(sum(eff) / len(eff), 1),
            "cost_5_or_more": sum(1 for e in eff if e <= -5),
            "helped_5_or_more": sum(1 for e in eff if e >= 5),
            "top_sections_pts": [f"{k} {v:+g}" for k, v in
                                 sorted(by_section.items(), key=lambda kv: kv[1])[:5]]}


def _strength_diag(sym, h1, h2, screen):
    """One candidate's strength path, for the publish response (Cloudflare log):
    {"line", "before"}. None for a symbol with no direction (filtered early)."""
    if not screen.get("direction"):
        return None
    sig = (h2 or {}).get("sig") or {}
    before = screen.get("strength_before_calibration")
    final = screen.get("strength")
    parts = [f"{sym} {screen['direction']}",
             f"1H {round((h1 or {}).get('strength') or 0)} 2H {round((h2 or {}).get('strength') or 0)}",
             f"BTC {screen.get('btc_adj', 0):+g}"]
    for key, label in (("structure_adjustment", "struct"),
                       ("liquidation_adjustment", "liq"),
                       ("options_adjustment", "opts")):
        v = sig.get(key)
        if isinstance(v, (int, float)) and v:
            parts.append(f"{label} {v:+g}")
    live = _live_data_split(sig.get("score_breakdown"), screen["direction"])
    if sig.get("score_breakdown") is not None:
        top = ", ".join(f"{k} {v:+g}" for k, v in live["top"])
        parts.append(f"live-data {live['live_pts']:+g}pts ≈{live['live_strength']:+.0f}"
                     + (f" ({top})" if top else ""))
        if live["cvd_pts"]:
            parts.append(f"cvd {live['cvd_pts']:+g}")
    if before is not None and final is not None:
        parts.append(f"{before:g}→{final:g}" if before != final else f"{final:g}")
    notes = screen.get("calibration_notes") or []
    if notes:
        parts.append("/".join(notes))
    if screen.get("chased") and "chase_capped_to_strong" not in notes:
        parts.append("chased")
    if not screen.get("ok") and screen.get("reason"):
        parts.append(f"rejected {screen['reason']}")
    return {"line": " · ".join(parts), "before": before if before is not None else (final or 0),
            "live": live if sig.get("score_breakdown") is not None else None}


def _top_strength_diag(rows, n=STRENGTH_DIAG_TOP):
    """The n candidates that scored highest BEFORE calibration — the ones that
    could have reached the floor — as compact lines."""
    rows = sorted((r for r in rows or [] if r), key=lambda r: -(r.get("before") or 0))
    return [r["line"] for r in rows[:n]]


# v55 (HL only): +HL_BOTTOM_READ_BOOST strength, for auto-exec, when an ACTIVE
# 1D RSI reversal or divergence (confirmed or forming) on the Daily Market
# Update points the trade's way — a long signal while 1D shows an oversold
# bottom / bullish divergence. The trade-outcome factor study and the
# strength-adjustment backtest found +10 lifted the HL book in both periods
# (May-Sep $7.53 -> $15.29, Jan-May $13.27 -> $17.70). The channel's signals and
# their strength are unchanged; only which signals HL trades moves.
DEFAULT_BOTTOM_READ_BOOST = 10.0
BOTTOM_READ_KINDS = ("rsi_swing", "divergence", "divergence_forming")
DAILY_READS_KV_KEY = "daily_reads:v1"
DAILY_READS_MAX_AGE_MS = 30 * 3_600_000      # older (a failed daily job): no boost


def _bottom_read_boost() -> float:
    try:
        v = float(os.getenv("HL_BOTTOM_READ_BOOST", "") or DEFAULT_BOTTOM_READ_BOOST)
    except ValueError:
        return DEFAULT_BOTTOM_READ_BOOST
    return v if 0 <= v <= 20 else DEFAULT_BOTTOM_READ_BOOST


def _store_daily_reads(reads, now_ms=None) -> bool:
    """Save each coin's ACTIVE daily-list reads (the full scan only), so the 4H
    publish can read them without fetching. Never raises."""
    try:
        import kv as _kv
        by: dict = {}
        for r in reads or []:
            if r.get("status") != "active":
                continue
            by.setdefault(str(r.get("symbol") or "").upper(), []).append(
                [r.get("timeframe"), r.get("kind"), r.get("type"), r.get("direction")])
        payload = {"at": int(now_ms if now_ms is not None else time.time() * 1000),
                   "reads": by}
        return _kv.set_value(DAILY_READS_KV_KEY, json.dumps(payload), ttl_seconds=3 * 86_400)
    except Exception:
        return False


def _stored_daily_reads(now_ms=None):
    """The stored daily list ({"at", "reads": {SYMBOL: [[tf, kind, type,
    direction], ...]}}), or None when it is missing, unreadable or older than
    DAILY_READS_MAX_AGE_MS. Never raises."""
    try:
        import kv as _kv
        raw = _kv.get_value(DAILY_READS_KV_KEY)
        data = json.loads(raw) if raw else None
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    if now_ms - int(data.get("at") or 0) > DAILY_READS_MAX_AGE_MS:
        return None
    return data


def _stored_weekly_lean(now_ms=None):
    """Today's 8 AM weekly market lean (market_lean.weekly_lean over every
    coin's stored 1W reads), or None without a fresh stored list."""
    data = _stored_daily_reads(now_ms)
    if data is None:
        return None
    import market_lean as _ml
    reads = [{"symbol": sym, "tf": tf, "kind": kind, "type": typ, "direction": d,
              "status": "active"}
             for sym, rows in (data.get("reads") or {}).items()
             for tf, kind, typ, d in rows]
    return _ml.weekly_lean(reads, len(SCAN_SYMBOLS))


def _hl_bottom_reads(now_ms=None) -> dict:
    """{SYMBOL: {directions}} of active 1D bottom/top reads from the stored
    daily list, or {} when it is missing or older than DAILY_READS_MAX_AGE_MS."""
    data = _stored_daily_reads(now_ms)
    if data is None:
        return {}
    out: dict = {}
    for sym, rows in (data.get("reads") or {}).items():
        for tf, kind, _typ, direction in rows:
            if tf == "1D" and kind in BOTTOM_READ_KINDS and direction in ("bullish", "bearish"):
                out.setdefault(sym, set()).add(direction)
    return out


# v59 (HL only): +HL_DAILY_MOMENTUM_BOOST (default 5) to a LONG on a coin
# whose last daily close (8 AM SGT) was a daily MOMENTUM setup — a wide day
# (1.5x+ the 14-day range) closing in its top quarter, confirmed by the 1D
# engine call 60+, a bullish FVG, volume or trendline (daily_setup) — for the
# 24 hours after that close. The combination study found it called the next
# 3 days (+3.5%, big moves ~2x as likely) in both halves of 3.5 years; on the
# live HL book the +5 for the next day lifted Feb-Jun $9.06 -> $22.33 and
# Jun-Oct $11.70 -> $15.60 (daily_setup_compare; drawdown $5.50 -> $4.25 and
# $4.48 -> $6.24). Breakdown setups never boost SHORTs: that lost in both.
# HL_DAILY_MOMENTUM_BOOST=0 turns it off.
DEFAULT_DAILY_MOMENTUM_BOOST = 5.0
DAILY_MOMENTUM_KV_KEY = "daily_momentum:v1"
DAILY_MOMENTUM_WINDOW_MS = 24 * 3_600_000


def _daily_momentum_boost() -> float:
    raw = os.getenv("HL_DAILY_MOMENTUM_BOOST", "").strip().lower()
    if raw in ("off", "false", "no"):
        return 0.0
    try:
        v = float(raw) if raw else DEFAULT_DAILY_MOMENTUM_BOOST
    except ValueError:
        return DEFAULT_DAILY_MOMENTUM_BOOST
    return v if 0 <= v <= 20 else DEFAULT_DAILY_MOMENTUM_BOOST


def _daily_momentum_scan(symbols=None) -> dict:
    """{SYMBOL: close ms} for the coins whose latest CLOSED daily candle is a
    daily momentum setup (daily_setup.read_close). Demo / stale data or an
    error leaves the coin out. Never raises."""
    import daily_setup as _ds
    symbols = symbols or list(SCAN_SYMBOLS)

    def _one(sym):
        try:
            closed, why = _fetch_alert_candles(sym, "1D", limit=_ds.WINDOW + 1)
            if why or len(closed) < _ds.WINDOW:
                return None
            if _ds.read_close(closed, sym) == 1:
                return sym, int(closed[-1]["timestamp"]) + 86_400_000
        except Exception:
            return None
        return None

    with ThreadPoolExecutor(max_workers=8) as ex:
        return dict(x for x in ex.map(_one, symbols) if x)


def _store_daily_momentum(coins, now_ms=None) -> bool:
    try:
        import kv as _kv
        payload = {"at": int(now_ms if now_ms is not None else time.time() * 1000),
                   "coins": coins or {}}
        return _kv.set_value(DAILY_MOMENTUM_KV_KEY, json.dumps(payload), ttl_seconds=3 * 86_400)
    except Exception:
        return False


def _hl_daily_momentum(now_ms=None) -> set:
    """The coins with a daily momentum setup whose close was in the last 24
    hours, or an empty set (switch off, nothing stored, or unreadable)."""
    if _daily_momentum_boost() <= 0:
        return set()
    try:
        import kv as _kv
        raw = _kv.get_value(DAILY_MOMENTUM_KV_KEY)
        data = json.loads(raw) if raw else {}
    except Exception:
        return set()
    now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    return {str(sym).upper() for sym, close_ms in ((data or {}).get("coins") or {}).items()
            if 0 <= now_ms - int(close_ms or 0) < DAILY_MOMENTUM_WINDOW_MS}


def _hl_extra_candidates(candidates, published, bottoms=None, momentum=None):
    """The candidates auto-exec should trade beyond the published set, at most
    HL_EXTRA_MAX, strongest first. A candidate qualifies when its strength — plus
    the v55 bottom-read boost when `bottoms` ({SYMBOL: {directions}}) has an
    active 1D bottom/top read its way — reaches the auto-exec floor. A boosted
    one is returned as a COPY carrying the boosted strength (display_strength,
    which becomes the stored confidence_score) and `hl_boost`. A published
    signal already at the floor is left to its own row; a published one that
    only the boost lifts is returned too (as an extra row, under its own
    strategy_name). `momentum` ({SYMBOLS}) adds the v59 daily-momentum boost
    to a LONG on those coins the same way. Empty unless auto-exec is enabled
    and HL_EXTRA_SIGNALS isn't "off". Pure apart from reading those switches."""
    import hl_autoexec as _ax
    if not _ax.is_auto_enabled():
        return []
    if os.getenv("HL_EXTRA_SIGNALS", "").strip().lower() in ("0", "off", "false", "no"):
        return []
    floor = _ax.auto_min_strength()
    boost = _bottom_read_boost()
    bottoms = bottoms or {}
    m_boost = _daily_momentum_boost()
    momentum = momentum or set()

    def _strength(c):
        return c.get("display_strength") or c.get("strength") or 0

    taken = {str(r.get("symbol")).upper() for r in published or [] if _strength(r) >= floor}
    picks = []
    for c in candidates or []:
        sym = str(c.get("symbol") or "").upper()
        if sym in taken or not (c.get("entry") and c.get("sl") and c.get("tp_targets")):
            continue
        d = "bullish" if str(c.get("direction")).upper() == "LONG" else "bearish"
        why = []
        add = 0
        if boost and d in bottoms.get(sym, ()):
            add += boost
            why.append("1D bottom/top read with the trade")
        if m_boost and d == "bullish" and sym in momentum:
            add += m_boost
            why.append("daily momentum close")
        s = _strength(c) + add
        if s < floor:
            continue
        if add:
            c = {**c, "display_strength": round(s, 1), "hl_boost": add,
                 "hl_boost_reason": " + ".join(why)}
        picks.append((s, c))
        taken.add(sym)
    picks.sort(key=lambda p: -p[0])
    return [c for _s, c in picks[:HL_EXTRA_MAX]]


def _recent_signal_results(since, now):
    """(signals closed since `since`, {wins, losses, avg_pct} over 7 days) for
    the current strategy version. Cancelled/expired don't count as results."""
    import db as _db
    if not _db.db_configured():
        return [], None
    import signal_publish as _sp
    store = _signal_store()
    # The channel's track record: the published top three only, never the
    # HL-only extras (signal_publish.HL_EXTRA_STRATEGY_NAME).
    page = store.list_signals(statuses=["TP_HIT", "SL_HIT", "CLOSED"],
                              strategy_version=_sp.strategy_version(),
                              strategy_name=_sp.STRATEGY_NAME,
                              limit=100, offset=0, with_total=False)

    def _ts(v):
        if isinstance(v, datetime):
            return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
        try:
            t = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
            return t if t.tzinfo else t.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            return None

    rows = [(r, _ts(r.get("closed_at"))) for r in page.get("items") or []]
    recent = [r for r, t in rows if t and t > since][:8]
    week = [r for r, t in rows if t and t > now - timedelta(days=7)]
    rets = []
    for r in week:
        try:
            rets.append(float(r.get("realized_return_pct")))
        except (TypeError, ValueError):
            pass
    track = {"wins": sum(1 for x in rets if x > 0), "losses": sum(1 for x in rets if x < 0),
             "avg_pct": round(sum(rets) / len(rets), 2) if rets else None}
    return recent, track


def _active_signal_directions() -> Dict[str, str]:
    """{symbol: LONG/SHORT} for signals still working in the current strategy
    version, so the Telegram digest can tag reads that agree with or contradict
    an open signal. Best-effort: {} on any error or with no database."""
    try:
        import db as _db
        if not _db.db_configured():
            return {}
        import signal_publish as _sp
        store = _signal_store()
        page = store.list_signals(statuses=sorted(store.WORKING_STATUSES),
                                  strategy_version=_sp.strategy_version(),
                                  strategy_name=_sp.STRATEGY_NAME,   # channel-facing
                                  limit=50, offset=0, with_total=False)
        return {str(r.get("symbol")).upper(): str(r.get("direction")).upper()
                for r in page.get("items") or [] if r.get("symbol")}
    except Exception:
        return {}


def _dispatch_once(channel: str, slot_key: str, send) -> str:
    """
    Dispatch to an outside audience AT MOST ONCE per publication slot.

    Retrying the notification cron used to be unsafe: `/api/cron/daily` sends
    Telegram AFTER computing, so a run killed by the serverless timeout *after*
    the send would, on retry, announce the same set twice. That is the only
    reason the workflow had no retries while the publish cron got them.

    Claim BEFORE sending, so two concurrent invocations cannot both send — the
    claim is an atomic ``SET NX`` when a KV is configured. Release on failure,
    because a claim left standing after a failed send suppresses that slot's
    alert forever and makes the retry silently do nothing.

    The asymmetry is deliberate: a release that itself fails loses an alert but
    never duplicates one, and for something that goes out to subscribers that is
    the safer direction to fail in.
    """
    import kv
    key = f"{channel}:{_deploy_env()}:{slot_key}"
    if not kv.claim(key, ttl_seconds=7 * 24 * 3600):
        return "skipped (already sent for this slot)"
    try:
        ok = send()
    except Exception as exc:
        kv.release(key)
        return f"error: {exc}"
    if not ok:
        kv.release(key)
        return "failed"
    return "sent"


def _cron_authorized() -> bool:
    """Bearer token (Vercel) or x-cron-secret header (GitHub Actions)."""
    import os as _os
    cron_secret = _os.getenv("CRON_SECRET", "")
    if not cron_secret:
        return True
    return (request.headers.get("authorization", "") == f"Bearer {cron_secret}"
            or request.headers.get("x-cron-secret", "") == cron_secret)


@app.get("/api/cron/publish")
@app.post("/api/cron/publish")
def api_cron_publish():
    """
    THE publication driver. Runs at :05 past every 4H boundary.

    `/api/recommendations` is now a pure read of what was recorded, so something
    has to do the recording — and it has to be all six boundaries. The Telegram
    cron only covers three of them, and firing Telegram six times a day to get
    the other three would be spam. This computes and persists; it sends nothing.

    Off a publication bar it is a no-op by design: the gate inside
    `_compute_recommendations` declines to record, and the response says so.
    """
    if not (_cron_authorized() or _scheduler_token_ok()):
        return jsonify({"ok": False, "error": "Unauthorized"}), 401

    # Check the slot BEFORE computing. The compute is ~50s of upstream fetching,
    # and running it only to discover the slot was already published is the
    # whole cost of the job for nothing. Checking first is what makes it cheap
    # enough to schedule hourly, which is what absorbs the cron delay.
    import db as _batch_db
    if _batch_db.db_enabled():
        try:
            import publication_batch
            slot_start = _slot_start(datetime.now(_SGT))
            recovered = publication_batch.resume(slot_start)
            if recovered is not None:
                _mark_slot_decided(slot_start, recovered["payload"]["watchlist"])
                return jsonify({"ok": True, "computed": 0,
                                "persisted": recovered["persisted"],
                                "duplicates": recovered["duplicates"],
                                "skipped_reason": recovered.get("skipped_reason"),
                                "recovered": True,
                                "hl_auto_execute": _hl_auto_execute_catch_up()})
        except Exception as exc:
            app.logger.warning("publication recovery failed: %s", _batch_db.sanitize_db_error(exc))
            return jsonify({"ok": False, "error_code": "PUBLICATION_RECOVERY_FAILED"}), 503
        if _slot_already_published() and not _slot_decided():
            # Legacy partial rows have no frozen intent. Never invent missing
            # trades or assert completeness from row count alone.
            return jsonify({"ok": False, "error_code": "PUBLICATION_INTENT_MISSING"}), 503
    if _slot_decided() or (_slot_already_published() and not _batch_db.db_enabled()):
        # (_slot_decided: the slot's publish ran but no top pick reached the
        # channel floor, so no channel row exists — HL extras may still have
        # been recorded and must still be traded.)
        # Auto-exec used to run ONLY in the request that persisted the slot. A
        # publish killed by the 60s platform limit after persisting (or any
        # slot published elsewhere) then never traded, because every retry
        # returned here first. Catch it up early in the slot. Safe to repeat:
        # exact-once claims, the position-exists reconcile and the stale-entry
        # guard all live in open_position.
        return jsonify({"ok": True, "skipped_reason": "SLOT_ALREADY_PUBLISHED",
                        "computed": 0, "persisted": 0,
                        "hl_auto_execute": _hl_auto_execute_catch_up()})

    try:
        result = _compute_recommendations()
    except Exception as exc:
        import db as _db
        return jsonify({"ok": False, "error": _db.sanitize_db_error(exc)}), 500

    persistence = result.get("persistence") or {}
    if result.get("actionable", True) and result.get("slot_current", True):
        with _rec_lock:
            _rec_cache_save(_rec_cache_key(), result)

    # ── Phase 4b: auto-execute the Confirmed tier on the publish run ─────────
    # Best-effort and OFF by default (arm gate + HL_AUTO_EXECUTE + testnet-only
    # inside open_position). A Hyperliquid failure must never fail publishing —
    # the signals are already persisted; execution is a downstream side effect.
    hl_auto = None
    # Run whenever this request recorded the slot — channel signals, HL-only
    # extras, or neither (it is a no-op then). Gating on channel rows alone
    # skipped every slot whose only 69+ signals were HL extras.
    if (result.get("actionable", True) and result.get("slot_current", True)
            and not persistence.get("skipped_reason")):
        try:
            hl_auto = _hl_auto_execute_run()
        except Exception:
            app.logger.exception("publish-run auto-execute failed")
            _alert_auto_exec_crash()
            hl_auto = {"ok": False, "error_code": "HL_AUTO_EXECUTE_FAILED"}

    return jsonify({
        "ok": bool(result.get("actionable", True)),
        "slot": result.get("slot"),
        "computed": len(result.get("recommendations", [])),
        "persisted": persistence.get("persisted", 0),
        "duplicates": persistence.get("duplicates", 0),
        "skipped_reason": persistence.get("skipped_reason"),
        "error_code": persistence.get("error_code"),
        "slot_current": result.get("slot_current"),
        "source_candle_close": result.get("source_candle_close"),
        "hl_auto_execute": hl_auto,
        # The slot's highest pre-calibration candidates and what moved their
        # strength (BTC, structure, liquidation, the v53 caps), plus any v55
        # boosted HL extras: why a slot did or didn't reach the floor.
        "strength_diag": result.get("strength_diag"),
        "live_data_effect": result.get("live_data_effect"),
        "hl_extra": persistence.get("hl_extra"),
    })


# How long into a 4H slot a missed auto-exec is still caught up (minutes). The
# publish scheduler retries at :12 and :32, so an hour covers them while keeping
# entries close to the signal. Beyond it, the stale-entry guard would reject
# most entries anyway.
AUTO_EXEC_CATCH_UP_MIN = 60


def _hl_auto_execute_catch_up():
    """Run auto-exec for an ALREADY-published slot, within the first
    AUTO_EXEC_CATCH_UP_MIN minutes of that slot. Returns the run summary, or a
    reason it didn't run. Never raises."""
    now_sgt = datetime.now(_SGT)
    age_min = (now_sgt - _slot_start(now_sgt)).total_seconds() / 60
    if age_min > AUTO_EXEC_CATCH_UP_MIN:
        return {"ok": True, "ran": False, "reason": "PAST_CATCH_UP_WINDOW",
                "slot_age_min": int(age_min)}
    try:
        return _hl_auto_execute_run()
    except Exception:
        app.logger.exception("catch-up auto-execute failed")
        _alert_auto_exec_crash()
        return {"ok": False, "error_code": "HL_AUTO_EXECUTE_FAILED"}


def _alert_auto_exec_crash():
    try:
        import ops_alerts
        ops_alerts.notify_problem(
            "🚨 HL auto-exec crashed during a publish run. Signals are saved, but "
            "no order may have been placed for this slot. Check the dashboard / "
            "run it by hand.", "auto-exec-crash")
    except Exception:
        pass


@app.post("/api/cron/weekly-report")
def api_cron_weekly_report():
    """Weekly performance summary → the owner's PRIVATE Telegram chat
    (TELEGRAM_REPORT_CHAT_ID, never the public signals channel).

    Replaces the old workflow that printed the reports into the public repo's
    Actions log. Sent at most once per ISO week (a retry never double-sends).
    `?dry=1` builds the message without sending and without claiming the week.
    Internal: CRON_SECRET or the scheduler token. The HTTP response carries only
    the outcome, never the report itself (except in dry mode, to the caller).
    """
    if not (_cron_authorized() or _scheduler_token_ok()):
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    import weekly_report as _wr
    now = datetime.now(timezone.utc)
    iso = now.isocalendar()
    week_key = f"{iso[0]}-W{iso[1]:02d}"
    sver = _strategy_version_for_reports()
    parts: Dict = {"analytics": None, "paper": None, "cadence": None,
                   "hl_closed": None, "hl_error": None, "shadow_tp1": None}
    errors = []
    try:
        import db as _db
        if _db.db_configured():
            store = _signal_store()
            rows = store.list_closed_with_snapshots(
                strategy_version=sver, include_archived=True, offset=0, limit=1000)
            try:
                import signal_analytics as _an
                parts["analytics"] = _an.build_analytics(rows, strategy_version=sver)
            except Exception:
                errors.append("analytics")
            try:
                import paper_account as _pa
                import hl_exchange as _hx
                parts["paper"] = _pa.build_paper_account(
                    rows, trade_size_usd=_hx.caps()["notional_usd"],
                    start_balance_usd=1000.0, fee_bps=_pa.DEFAULT_FEE_BPS,
                    leverage=1.0, strategy_version=sver)
            except Exception:
                errors.append("paper")
            try:
                import postmortem_report as _pm
                page = store.list_signals(strategy_version=sver, include_archived=True,
                                          limit=store.MAX_PAGE_SIZE, offset=0,
                                          with_total=False)
                parts["cadence"] = _pm.cadence_report(page.get("items") or [], now=now)
            except Exception:
                errors.append("cadence")
            try:
                # Shadow test only (shadow_tp1_btc, pre-registered): never changes a pick.
                import shadow_tp1_btc as _st
                # The 1D picks are recorded under the close picks' own version
                # (close_publish.STRATEGY_VERSION), not the 4H channel's `sver`:
                # filtering `rows` found none, so the shadow never counted a pick.
                import close_publish as _cp
                d1_rows = store.list_closed_with_snapshots(
                    strategy_version=_cp.STRATEGY_VERSION, include_archived=True,
                    offset=0, limit=1000)
                d1 = store.attach_targets([r for r in d1_rows if str(r.get("timeframe") or "").upper() == "1D"])
                btc, why = _fetch_alert_candles("BTC", "1D", limit=400)
                if not why:
                    alld = {"BTC": btc}
                    try:                                 # relative strength across the scan coins (shadow T)
                        from concurrent.futures import ThreadPoolExecutor

                        def _one(sym):
                            c, w = _fetch_alert_candles(sym, "1D", limit=150)
                            return sym, (None if w else c)
                        with ThreadPoolExecutor(max_workers=8) as pool:
                            for sym, c in pool.map(_one, [x for x in SCAN_SYMBOLS if x != "BTC"]):
                                if c:
                                    alld[sym] = c
                    except Exception:
                        errors.append("shadow_rs")
                    parts["shadow_tp1"] = _st.summary(d1, btc, int(now.timestamp() * 1000),
                                                      alld if len(alld) > 1 else None)
            except Exception:
                errors.append("shadow_tp1")
    except Exception:
        errors.append("signals")
    try:
        import hl_account as _hl
        if _hl.configured():
            now_ms = int(now.timestamp() * 1000)
            fills = _hl._post_info({"type": "userFillsByTime",
                                    "user": _hl.account_address(),
                                    "startTime": now_ms - 14 * 86_400_000}) or []
            parts["hl_closed"] = _hl.closed_trades(fills, now_ms, 7)
    except Exception:
        parts["hl_error"] = "read failed"
    text = _wr.build_message(week_label=week_key, strategy_version=sver, **parts)
    if request.args.get("dry") in ("1", "true", "yes"):
        return jsonify({"ok": True, "dry": True, "week": week_key,
                        "errors": errors, "text": text})
    if not os.getenv("TELEGRAM_REPORT_CHAT_ID", ""):
        return jsonify({"ok": False, "week": week_key,
                        "error_code": "REPORT_CHAT_NOT_CONFIGURED"}), 503
    result = _dispatch_once("tg:weekly-report", week_key, lambda: _wr.send_private(text))
    return jsonify({"ok": result in ("sent",) or result.startswith("skipped"),
                    "week": week_key, "result": result.split(":")[0],
                    "errors": errors})


def _notify_persisted_slot():
    """Notify only the recorded slot; no analysis, trading or external posts."""
    slot = _published_slot()
    if not slot.get("published"):
        if slot.get("reason") in ("DB_NOT_CONFIGURED", "DB_READ_FAILED"):
            return {"ok": False, "reason": slot["reason"]}, 503
        return {"ok": True, "telegram": "skipped", "reason": (
            "NO_QUALIFYING_SIGNALS" if _slot_decided() else "AWAITING_PUBLICATION"),
            "watchlist_count": len(_slot_watchlist())}, 200
    recs = slot.get("recommendations") or []
    if not recs or any(not r.get("signal_id") or not r.get("persisted") for r in recs):
        return {"ok": False, "reason": "INVALID_PERSISTED_SLOT"}, 503
    data = _slot_envelope(slot)
    # Retain the same slot key as manual/daily sends, preventing cross-job duplicates.
    slot_time = datetime.fromisoformat(slot["slot_start"]).astimezone(_SGT)
    # Rows can exist after a partially failed batch. Only the successful
    # publication marker proves the whole slot is ready to notify.
    if not _slot_decided(slot_time):
        return {"ok": False, "reason": "PUBLICATION_INCOMPLETE"}, 503
    result = _dispatch_once("tg:recs", _rec_cache_key(slot_time),
                            lambda: _send_recs_with_context(data))
    ok = result == "sent" or result.startswith("skipped")
    return {"ok": ok, "telegram": result,
            "reason": None if ok else "TELEGRAM_SEND_FAILED"}, 200 if ok else 503


@app.post("/api/cron/telegram")
def api_cron_telegram():
    if not (_scheduler_token_ok() or (os.getenv("CRON_SECRET") and _cron_authorized())):
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    result, status = _notify_persisted_slot()
    return jsonify(result), status


@app.get("/api/cron/daily")
@app.post("/api/cron/daily")
def api_cron_daily():
    """
    Notification cron — Vercel at 12:05 UTC (20:05 SGT) and GitHub Actions at
    00:05 UTC (08:05 SGT) and 08:05 UTC (16:05 SGT).
    Computes fresh recommendations, sends to Telegram, posts BTC+ETH 1D to Twitter.
    Vercel calls this with a GET; GitHub Actions uses POST with x-cron-secret.

    Publication itself is driven by `/api/cron/publish`, which covers all six 4H
    boundaries; this one also persists when it lands on a bar, which is harmless
    — the write is idempotent on the candle.
    """
    if not (_cron_authorized() or _scheduler_token_ok()):
        return jsonify({"ok": False, "error": "Unauthorized"}), 401

    results = {}
    result = None
    try:
        result = _compute_recommendations()
        if result.get("actionable", True):
            if result.get("slot_current", True):
                key = _rec_cache_key()
                with _rec_lock:
                    _rec_cache_save(key, result)
            results["recs"] = len(result.get("recommendations", []))
        else:
            # Do not cache or count an unrecorded set — the next run retries.
            results["recs"] = 0
            results["recs_not_actionable"] = (result.get("persistence") or {}).get("error_code")
    except Exception as e:
        results["recs_error"] = str(e)

    slot_key = _rec_cache_key()

    # Read the recorded current slot independently of the computation above.
    # A retry may recompute different prices or fail after an earlier publish.
    notification, notification_status = _notify_persisted_slot()
    results["telegram"] = notification.get("telegram", "failed")
    results["telegram_reason"] = notification.get("reason")

    # Twitter — BTC + ETH 1D. The two analyses are built INSIDE the closure, so
    # a run that is going to skip does not pay for them. That also makes a retry
    # after a timeout much cheaper than the run that timed out.
    def _twitter():
        btc = build_analysis("BTC", "1D")
        eth = build_analysis("ETH", "1D")
        return _post_twitter_signals(btc, eth)

    results["twitter"] = _dispatch_once("tw:daily", slot_key, _twitter)

    # NOTE: chart-pattern confirmation alerts are intentionally NOT run here — the
    # daily cron is already close to the serverless time budget (recommendations +
    # Twitter). They run in their own workflow via /api/patterns/alert so neither
    # can time the other out.

    print(f"[cron/daily] {results}")
    telegram_ok = notification_status == 200
    response = jsonify({"ok": telegram_ok, "results": results})
    return response if telegram_ok else (response, 503)


# ── Close trades: 1D daily, business week Saturday, crypto week Monday ──────
# Replaces the 4H channel publication (see close_publish). Each call does at
# most ONE timeframe's scan (the scans are ~30 full analyses each and must fit
# the 60 s function limit), keeps the picked set in KV, and once every close
# due today is in, sends one grouped post, exactly once per day.

CLOSE_RUN_WINDOW_H = 3          # after this, a missed close is not published late
CLOSE_MIN_CURRENT = 0.5         # share of coins whose newest candle must be the new close


OPPOSITE_EXIT_FLOOR = 62.0


def _opposite_exit_targets(active: list, reads: dict) -> list:
    """[(signal row, read)] for open 1D picks whose coin's 1D signal now points
    the other way at OPPOSITE_EXIT_FLOOR+. Pending (unfilled) orders are left
    alone - the test measured filled trades. Pure."""
    out = []
    for r in active or []:
        if str(r.get("timeframe") or "") != close_publish.DAILY:
            continue
        if str(r.get("status") or "") not in ("OPEN", "PARTIAL_TP"):
            continue
        rd = reads.get(str(r.get("symbol") or "").upper())
        if not rd:
            continue
        d = rd.get("direction")
        if d in ("LONG", "SHORT") and d != r.get("direction") \
                and float(rd.get("strength") or 0) >= OPPOSITE_EXIT_FLOOR:
            out.append((r, rd))
    return out


def _opposite_signal_exits(reads: dict, close_ms, *, store=None, notify=True,
                           reason: str = "OPPOSITE_SIGNAL", label: str = "1D") -> dict:
    """Close open 1D picks whose coin's `label` signal (reads) points the other
    way at 62+, at that candle's close. Never raises."""
    out = {"closed": 0, "errors": 0}
    try:
        import db as _db
        if store is None:
            if not _db.db_configured():
                return {**out, "skipped": "no database"}
            import signal_store as store
        active = store.list_active_signals(environment=_deploy_env(), limit=500)
        at = (datetime.fromtimestamp(int(close_ms) / 1000, tz=timezone.utc) if close_ms else None)
        notes = []
        for r, rd in _opposite_exit_targets(active, reads):
            px = rd.get("signal_price") or rd.get("current_price")
            if not px:
                continue
            try:
                store.close_signal(r["id"], float(px), closed_at=at, reason=reason,
                                   source_ts=at)
                out["closed"] += 1
                notes.append(f"{r['symbol']} {r['direction']} closed at ~{float(px):,.6g}: its {label} signal "
                             f"is now {rd['direction']} {float(rd.get('strength') or 0):.0f}")
            except Exception:
                out["errors"] += 1
        if notify and notes:
            _scalp_private(f"🚪 Early exits (opposite {label} signal at 62+, tested):\n" + "\n".join(notes))
    except Exception as exc:
        out["error"] = type(exc).__name__
    return out


H8_MS = 8 * 3_600_000


def _exit_8h_run(now_ms=None, *, store=None, build=None, notify=True) -> dict:
    """At an 8H close: each coin with an open 1D pick gets a FRESH 8H analysis;
    picks whose coin's 8H signal now points the other way at 62+ are closed at
    that 8H close (exit_8h_test, pre-registered, adopted Nov 22 2026). Only a
    reading of the 8H candle that just closed counts. Never raises."""
    try:
        import db as _db
        if store is None:
            if not _db.db_configured():
                return {"ran": False, "reason": "no database"}
            import signal_store as store
        now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
        expected = now_ms // H8_MS * H8_MS                 # the 8H close that just happened
        active = store.list_active_signals(environment=_deploy_env(), limit=500)
        syms = sorted({str(r.get("symbol") or "").upper() for r in active
                       if str(r.get("timeframe") or "") == close_publish.DAILY
                       and str(r.get("status") or "") in ("OPEN", "PARTIAL_TP")})
        if not syms:
            return {"ran": True, "checked": 0, "closed": 0}
        build = build or build_analysis

        def _one(sym):
            try:
                return sym, build(sym, "8H")
            except Exception:
                return sym, None
        with ThreadPoolExecutor(max_workers=8) as ex:
            got = dict(ex.map(_one, [s for s in syms if s in SYMBOLS]))
        reads = {}
        for sym, a in got.items():
            if not a:
                continue
            rd = _close_read(a)
            if rd.get("closed_at") == expected:            # only the candle that just closed
                reads[sym] = rd
        res = _opposite_signal_exits(reads, expected, store=store, notify=notify,
                                     reason="OPPOSITE_SIGNAL_8H", label="8H")
        return {"ran": True, "checked": len(reads), "of": len(syms), **res}
    except Exception as exc:
        return {"ran": False, "error": type(exc).__name__}


@app.post("/api/cron/exit-8h")
def api_cron_exit_8h():
    if not (_cron_authorized() or _scheduler_token_ok()):
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    res = _exit_8h_run()
    print(f"[cron/exit-8h] {res}")
    return jsonify({"ok": bool(res.get("ran")), "result": res}), (200 if res.get("ran") else 503)


def _close_read(data: dict, *, strict_daily=False) -> dict:
    sig = data.get("signal") or {}
    return {"direction": sig.get("direction", "NEUTRAL"),
            "strength": sig.get("strength") if strict_daily else (sig.get("strength") or 0), "sig": sig,
            "rsi": data.get("rsi"), "current_price": sig.get("current_price"),
            "live_price": data.get("live_price"), "signal_price": data.get("signal_price"),
            "data_quality": data.get("data_quality", None if strict_daily else "good"),
            "tradeable": data.get("tradeable", False if strict_daily else True),
            "closed_at": data.get("signal_candle_closed_at")}


def _flowlog_key(day: str) -> str:
    return f"flowlog:{_deploy_env()}:{day}"


def _flowlog_record(day: str, close_ms: int, analyses: dict) -> bool:
    """Store the day's non-candle snapshots (flowlog). Never raises."""
    try:
        import flowlog as _fl
        import kv as _kv
        rec = _fl.day_record(day, close_ms, analyses)
        _kv.set_value(_flowlog_key(day), json.dumps(rec), ttl_seconds=_fl.TTL_DAYS * 86_400)
        return True
    except Exception:
        return False


def _pattern_log_close(analyses: dict, *, record=None) -> dict:
    """Log every coin's 1D patterns at the daily close. Never raises."""
    try:
        import pattern_store as _pstore
        rows = []
        for sym, an in (analyses or {}).items():
            ms = (an or {}).get("signal_candle_closed_at")
            if not ms:
                continue
            ct = datetime.fromtimestamp(ms / 1000, tz=timezone.utc)
            rows += _pstore.build_events(sym, "1D", ct, _observed_patterns(an))
        return (record or _pstore.record_events)(rows) if rows else {"recorded": 0}
    except Exception as exc:
        return {"recorded": 0, "error": type(exc).__name__}


def _flowanom_key(day: str) -> str:
    return f"flowanom:{_deploy_env()}:{day}"


def _btc_coinbase_offshore() -> tuple:
    """(Coinbase BTC-USD, OKX BTC-USDT) last prices; (None, None) on failure."""
    cb = ok = None
    try:
        import requests as _rq
        cb = float(_rq.get("https://api.exchange.coinbase.com/products/BTC-USD/ticker",
                           timeout=8).json()["price"])
    except Exception:
        cb = None
    try:
        d = client._get("https://www.okx.com/api/v5/market/ticker", {"instId": "BTC-USDT"})
        ok = float(((d or {}).get("data") or [{}])[0].get("last"))
    except Exception:
        ok = None
    return cb, ok


def _flowanom_record(day: str, analyses: dict, *, history=None, etfs=None, prices=None) -> list:
    """The day's flow anomalies (flow_anomalies), stored for later testing.
    Never raises; [] on failure."""
    try:
        import flow_anomalies as _fa
        import kv as _kv
        from etf_flows import ETF_ASSETS as _EA
        if history is None:
            history = [d for d in _flowlog_days(45) if d.get("date") != day]
        if etfs is None:
            etfs = {}
            for sym in ("BTC", "ETH", "SOL", "XRP"):
                if sym in _EA:
                    try:
                        etfs[sym] = etf_client.get_etf_flows(sym)
                    except Exception:
                        etfs[sym] = None
        cb, ok = prices if prices is not None else _btc_coinbase_offshore()
        reads = _fa.detect(analyses, history, etfs, cb, ok)
        _kv.set_value(_flowanom_key(day), json.dumps({"date": day, "reads": reads,
                                                      "coinbase_btc": cb, "offshore_btc": ok}),
                      ttl_seconds=400 * 86_400)
        return reads
    except Exception:
        return []


def _flow_anomaly_notes() -> list:
    """Market Update lines: today's flow anomalies (else yesterday's, dated)."""
    try:
        import flow_anomalies as _fa
        import kv as _kv
        today = datetime.now(timezone.utc).date()
        for k, label in ((0, ""), (1, "yesterday's close")):
            day = (today - timedelta(days=k)).strftime("%Y-%m-%d")
            raw = _kv.get_value(_flowanom_key(day))
            if raw:
                return _fa.notes(json.loads(raw).get("reads") or [], label)
    except Exception:
        pass
    return []


def _flowlog_days(days: int, until=None) -> list:
    """The logged days, oldest first, from `until` (a date, default today) back."""
    import kv as _kv
    end = until or datetime.now(timezone.utc).date()
    out = []
    for k in range(days):
        day = (end - timedelta(days=k)).strftime("%Y-%m-%d")
        try:
            raw = _kv.get_value(_flowlog_key(day))
            if raw:
                out.append(json.loads(raw))
        except Exception:
            continue
    return sorted(out, key=lambda d: d.get("date") or "")


@app.get("/api/flowlog")
def api_flowlog():
    """The forward log of non-candle data at each 1D close (flowlog).
    CRON_SECRET or the HL admin token. ?days=N (1-200, default 30),
    ?until=YYYY-MM-DD, ?summary=1 for the counts only."""
    if not (_cron_authorized() or _hl_admin_ok()):
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    import flowlog as _fl
    days = _int_arg("days", 30, 1, 200)
    until = None
    if request.args.get("until"):
        try:
            until = datetime.strptime(request.args["until"], "%Y-%m-%d").date()
        except ValueError:
            return jsonify({"ok": False, "error": "until must be YYYY-MM-DD"}), 400
    got = _flowlog_days(days, until)
    body = {"ok": True, "summary": _fl.summary(got)}
    if request.args.get("summary") != "1":
        body["days"] = got
    return jsonify(body)


def _close_set_key(day: str, tf: str) -> str:
    return f"close:set:{_deploy_env()}:{day}:{tf}"


def _close_load(day: str, tf: str):
    try:
        raw = _kv_get(_close_set_key(day, tf))
        return json.loads(raw) if raw else None
    except Exception:
        return None


def _close_compute(tf: str, now: datetime, *, build=None, higher=None) -> dict:
    """Scan every coin on `tf`'s just-closed candle, pick the top five and record
    them. {"ready": False} while the exchanges still serve the previous candle."""
    import signal_publish as _sp
    build = build or build_analysis
    higher = higher or get_analysis
    expected = close_publish.expected_close_ms(tf, now)
    syms = list(SCAN_SYMBOLS)
    analyses: dict = {}

    def _get(fn, sym, t):
        try:
            return sym, fn(sym, t)
        except Exception:
            return sym, None

    with ThreadPoolExecutor(max_workers=20) as ex:
        for sym, data in ex.map(lambda x: _get(build, x, tf), syms):
            if data:
                analyses[sym] = data
    daily = tf == close_publish.DAILY
    reads = {sym: _close_read(a, strict_daily=daily) for sym, a in analyses.items()}
    current = {sym for sym, r in reads.items() if r.get("closed_at") == expected}
    if len(current) < CLOSE_MIN_CURRENT * len(syms):
        return {"ready": False, "current": len(current), "of": len(syms)}
    if tf == close_publish.DAILY:
        # Forward log of the non-candle data at this close (flowlog): the
        # reversal studies had no history of it. Best effort, never blocks.
        _flowlog_record(close_publish.close_key(now), expected,
                        {sym: analyses[sym] for sym in current})
        # Positioning anomalies of this close (flow_anomalies): stored for the
        # Market Update and for testing later. Best effort, never blocks.
        _flowanom_record(close_publish.close_key(now), {sym: analyses[sym] for sym in current})
        # Pattern history (pattern_store): the 1D patterns of EVERY coin at this
        # close. The 2H publishing run that used to write it no longer runs
        # (the log stopped on Oct 11). Best effort, never blocks.
        _pattern_log_close({sym: analyses[sym] for sym in current})
        # Hyperliquid liquidation clusters at this close, for the later test.
        _hlliq_log_close(close_publish.close_key(now))
        # Early exits for open 1D picks now run at every 8H close (the
        # exit-8h job, exit_8h_test) - that check covers this close too.

    htf = close_publish.HIGHER_TF[tf]
    wanted = [sym for sym in current if reads[sym]["direction"] in ("LONG", "SHORT")]
    hreads: dict = {}
    with ThreadPoolExecutor(max_workers=20) as ex:
        for sym, data in ex.map(lambda x: _get(higher, x, htf), wanted):
            if data:
                hreads[sym] = _close_read(data, strict_daily=daily)

    btc = reads.get("BTC") or {}
    if tf == close_publish.DAILY:
        if not close_publish.current_confirmation(btc, expected):
            btc = {}
        # The latest completed crypto week ends Monday 00:00 UTC, even on Sunday.
        weekly_close = expected - close_publish.close_day(now).weekday() * close_publish.DAY_MS
        hreads = {sym: rd for sym, rd in hreads.items()
                  if close_publish.current_confirmation(rd, weekly_close)}
    try:
        _oc_score = ((get_btc_mining_signals() or {}).get("onchain_score") or {}).get("score", 50)
    except Exception:
        _oc_score = 50
    if tf == close_publish.DAILY and not rec_policy.valid_strength(_oc_score):
        _oc_score = 50
    influence = rec_policy.btc_influence(btc.get("direction", "NEUTRAL"),
                                         btc.get("strength", 0), onchain_score=_oc_score)
    no_btc = rec_policy.btc_influence("NEUTRAL", 0)
    detected = now.astimezone(_SGT).strftime("%b %d · %I:%M %p SGT")
    passed, rejected = [], {}
    for sym in syms:
        if sym not in current:
            rejected[sym] = "NOT_CURRENT" if sym in reads else "NO_DATA"
            continue
        corr = 0.0 if sym == "BTC" else _BTC_CORR.get(sym, 1.0)
        s = close_publish.screen(sym, reads[sym], hreads.get(sym), tf=tf,
                                 corr_factor=corr,
                                 influence=no_btc if sym == "BTC" else influence,
                                 money_leans=_money_leans_live() if tf == close_publish.DAILY else None)
        if s["ok"]:
            passed.append(close_publish.to_rec(s, reads[sym], btc_corr=corr,
                                               detected_at=detected))
        else:
            rejected[sym] = f"{s['reason']}" + (f" {s['strength']:.0f}"
                                                 if s.get("strength") is not None else "")
    top = close_publish.select(passed)
    recorded = []
    for rec in top:
        res = _sp.persist_recommendation(rec, analyses.get(rec["symbol"]),
                                         strategy_name=close_publish.STRATEGY_NAME,
                                         strategy_version=close_publish.STRATEGY_VERSION)
        if res.actionable:
            recorded.append({**rec, "signal_id": str(res["signal_id"]) if res.get("signal_id") else None})
        else:
            rejected[rec["symbol"]] = f"NOT_RECORDED {res.get('error_code')}"
    return {"ready": True, "tf": tf, "recs": recorded, "rejected": rejected,
            "candidates": len(passed)}


def _close_size_hints(sets: dict, new_ids, *, store=None) -> dict:
    """{symbol: size hint} for today's 1D picks (size_cap): the 1D picks
    already active the same way, then each new pick in strength order."""
    try:
        import size_cap as _szc
        daily = list(sets.get(close_publish.DAILY) or [])
        if not daily:
            return {}
        if store is None:
            import db as _db
            if not _db.db_configured():
                return {}
            import signal_store as store
        new = {str(x) for x in new_ids if x is not None}
        seen = {"LONG": set(), "SHORT": set()}   # each coin once (republished setups)
        new_syms = {(str(r.get("symbol") or "").upper(), str(r.get("direction") or "").upper()) for r in daily}
        for r in store.list_active_signals(environment=_deploy_env(), limit=500):
            if str(r.get("timeframe") or "") != close_publish.DAILY or str(r.get("id")) in new:
                continue
            if r.get("strategy_name") and r.get("strategy_name") != close_publish.STRATEGY_NAME:
                continue
            d = str(r.get("direction") or "").upper()
            sym = str(r.get("symbol") or "").upper()
            if d in seen and (sym, d) not in new_syms:      # a re-pick of an open coin is the same trade
                seen[d].add(sym)
        counts = {d: len(v) for d, v in seen.items()}
        daily.sort(key=lambda r: -float(r.get("strength") or 0))
        return _szc.batch(counts, [(r.get("symbol"), r.get("direction")) for r in daily])
    except Exception:
        return {}


def _close_send(sets: dict, now: datetime) -> bool:
    """The grouped morning post: the public channel, plus a copy to the
    private chats. True when the channel took it (or, with no channel set,
    the private chat did)."""
    import telegram as _tg
    import weekly_report
    signal_ids = [r.get("signal_id") for tf in close_publish.ORDER for r in sets.get(tf, [])]
    text = close_publish.build_message(sets, day=close_publish.close_day(now),
                                       size_hints=_close_size_hints(sets, signal_ids))
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN", ""), os.getenv("TELEGRAM_CHAT_ID", "")
    sent = False
    if token and chat:
        sent = _tg._post_message(token, chat, text, markdown=False, signal_ids=signal_ids)
    try:
        private = weekly_report.send_private(text, signal_ids=signal_ids)
    except Exception:
        private = False
    return sent or (not chat and private)


def _close_run(now: datetime, *, compute=None, send=None) -> dict:
    compute = compute or _close_compute
    send = send or _close_send
    day_start = close_publish.close_day(now)
    if now - day_start > timedelta(hours=CLOSE_RUN_WINDOW_H):
        return {"ok": True, "ran": False, "reason": "PAST_CLOSE_WINDOW"}
    day = close_publish.close_key(now)
    tfs = close_publish.due(now)
    sets: dict = {}
    computed = None
    for tf in tfs:
        got = _close_load(day, tf)
        if got is None:
            if computed is not None:
                # One scan per call; the next call picks this one up.
                return {"ok": True, "ran": True, "computed": computed, "next": tf,
                        "due": tfs}
            res = compute(tf, now)
            if not res.get("ready"):
                return {"ok": True, "ran": True, "reason": "DATA_NOT_CURRENT", "tf": tf,
                        "current": res.get("current"), "of": res.get("of")}
            got = {"recs": res["recs"], "rejected": res.get("rejected") or {}}
            _kv_set(_close_set_key(day, tf), json.dumps(got, default=str),
                    ttl_seconds=3 * 86_400)
            computed = {"tf": tf, "picks": len(res["recs"]),
                        "candidates": res.get("candidates")}
        sets[tf] = got.get("recs") or []
    result = _dispatch_once("tg:close", day, lambda: send(sets, now))

    def _twitter():
        return _post_twitter_signals(get_analysis("BTC", "1D"), get_analysis("ETH", "1D"))

    tweet = _dispatch_once("tw:daily", day, _twitter) if result == "sent" else "skipped"
    ok = result == "sent" or result.startswith("skipped")
    return {"ok": ok, "ran": True, "due": tfs, "computed": computed,
            "picks": {tf: [r["symbol"] + " " + r["direction"] for r in v] for tf, v in sets.items()},
            "telegram": result, "twitter": tweet,
            "reason": None if ok else "TELEGRAM_SEND_FAILED"}


@app.post("/api/cron/close")
def api_cron_close():
    """The close trades: 1D every day at 00:00 UTC (8 AM SGT), plus the business
    week on Saturday and the crypto week on Monday. Call it every few minutes
    after the close: each call scans one due timeframe, and the call that finds
    them all done sends the post (once per day)."""
    if not (_scheduler_token_ok() or (os.getenv("CRON_SECRET") and _cron_authorized())):
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    out = _close_run(datetime.now(timezone.utc))
    return jsonify(out), 200 if out.get("ok") else 503


@app.get("/api/closes/publication-health")
def api_close_publication_health():
    guard = _require_hl_admin()
    if guard:
        return guard
    headers = {"Cache-Control": "no-store"}
    try:
        import db
        import daily_publication_monitor as monitor
        with db.session_scope() as session:
            result = monitor.report(session, _deploy_env(), datetime.now(timezone.utc))
        return jsonify(result), 200, headers
    except Exception:
        return jsonify({"status": "unavailable"}), 503, headers


@app.get("/api/closes")
def api_closes():
    """Today's close sets as recorded (what the post was built from)."""
    now = datetime.now(timezone.utc)
    day = close_publish.close_key(now)
    return jsonify({"day": day, "due": close_publish.due(now),
                    "sets": {tf: (_close_load(day, tf) or {}).get("recs")
                             for tf in close_publish.due(now)}})


@app.get("/api/cron/tao-snapshot")
@app.post("/api/cron/tao-snapshot")
def api_cron_tao_snapshot():
    """
    Persist today's per-subnet TAO chain-buys / pool-flow snapshot so the 7d/30d
    history accumulates reliably, independent of page traffic. Own cron (isolated
    from the recs/Twitter daily cron's time budget); idempotent per UTC day.
    """
    if not (_cron_authorized() or _scheduler_token_ok()):
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    try:
        res = _tao_snapshot_daily()
    except Exception as e:
        res = {"ok": False, "error": str(e)}
    print(f"[cron/tao-snapshot] {res}")
    return jsonify({"ok": bool(res.get("ok")), "result": res})


@app.get("/api/cron/market-snapshot")
@app.post("/api/cron/market-snapshot")
def api_cron_market_snapshot():
    """
    Persist today's market-state metrics (funding, OI, Fear & Greed, BTC on-chain
    MVRV/SOPR/realized price) into market_metric_daily. Standalone entry for a
    manual run; the scheduled snapshot rides /api/cron/tao-snapshot. Idempotent
    per UTC day.
    """
    if not (_cron_authorized() or _scheduler_token_ok()):
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    try:
        import market_metrics_store
        res = market_metrics_store.snapshot_daily()
    except Exception as e:
        res = {"ok": False, "error": str(e)}
    print(f"[cron/market-snapshot] {res}")
    return jsonify({"ok": bool(res.get("ok")), "result": res}), (200 if res.get("ok") else 503)


def _ml_research_request(kind):
    # Deliberately NOT _cron_authorized(), which allows missing secrets.
    # The scheduler token is fail-closed and path-scoped, so it is safe here.
    guard = None if _scheduler_token_ok() else _require_internal()
    if guard:
        return guard
    if not _feature_enabled("ML_RESEARCH_ENABLED"):
        return _feature_disabled_response("ML_RESEARCH_ENABLED")
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or set(body) - {"symbols", "source", "write", "limit"}:
        return jsonify({"ok": False, "error_code": "INVALID_RESEARCH_REQUEST"}), 400
    symbols = body.get("symbols", ["BTC", "ETH"])
    source, write, limit = body.get("source", "okx"), body.get("write", False), body.get("limit", 10)
    import ml_research_jobs as jobs
    if (not isinstance(symbols, list) or not 1 <= len(symbols) <= 2
            or any(not isinstance(s, str) or s not in jobs.SYMBOLS for s in symbols)
            or len(set(symbols)) != len(symbols) or source not in jobs.SOURCES
            or type(write) is not bool or type(limit) is not int or not 1 <= limit <= 10):
        return jsonify({"ok": False, "error_code": "INVALID_RESEARCH_REQUEST"}), 400
    import deploy_context
    environment = "research" if deploy_context.is_production() else "research_" + deploy_context.environment()
    try:
        import db
        if (write or kind == "label") and not db.db_configured():
            return jsonify({"ok": False, "error_code": "DB_NOT_CONFIGURED"}), 503
        result = (jobs.collect(symbols, source, environment, write) if kind == "collect"
                  else jobs.label(symbols, source, environment, write, limit))
        return jsonify(result), (200 if result["ok"] else 503)
    except Exception as exc:
        # Do not leak DSNs, provider bodies or credentials in responses/logs:
        # log only the exception TYPE, which is enough to tell a missing table
        # (migrations 013/014 not applied) from a network or provider failure.
        print(f"[ml-research] {kind} failed: {type(exc).__name__} "
              "(check DATABASE_URL and that migrations 013/014/015 are applied)")
        return jsonify({"ok": False, "error_code": "RESEARCH_JOB_FAILED",
                        "error_type": type(exc).__name__}), 503


@app.post("/api/research/ml/collect")
def api_ml_research_collect():
    return _ml_research_request("collect")


@app.get("/api/research/ml/status")
def api_ml_research_status():
    # Session-only operator access, even when general auth enforcement is off.
    import auth
    if not auth.is_admin():
        response = jsonify({"ok": False, "error_code": "FORBIDDEN"})
        response.headers["Cache-Control"] = "private, no-store"
        return response, 403
    import ml_research_status
    result = ml_research_status.read_status()
    response = jsonify(result)
    response.headers["Cache-Control"] = "private, no-store"
    return response, (200 if result["ok"] else 503)


@app.post("/api/research/execution-pilot/tick")
def api_execution_pilot_tick():
    def reply(body, status=200):
        response = jsonify(body)
        response.headers['Cache-Control'] = 'no-store'
        return response, status
    if not _execution_pilot_token_ok():
        return reply({'ok': False, 'error_code': 'FORBIDDEN'}, 401)
    if request.get_data():
        return reply({'ok': False, 'error_code': 'BODY_NOT_ALLOWED'}, 400)
    import execution_pilot_cloud
    try:
        result = execution_pilot_cloud.tick()
        return reply(result)
    except ValueError as exc:
        allowed = {'PILOT_DISABLED', 'PRODUCTION_ONLY', 'INVALID_PILOT_ACCOUNT',
                   'INVALID_PILOT_START', 'OUTSIDE_PILOT_WINDOW', 'PILOT_BUSY',
                   'PILOT_REQUIRES_REVIEW'}
        code = str(exc) if str(exc) in allowed else 'PILOT_FAILED'
    except Exception:
        code = 'PILOT_FAILED_OR_COMMIT_UNKNOWN'
    return reply({'ok': False, 'error_code': code}, 503)


@app.post("/api/research/execution-pilot/alert")
def api_execution_pilot_alert():
    """Narrow operational relay using the same sender as private scalp alerts."""
    def reply(body, status=200):
        response = jsonify(body)
        response.headers['Cache-Control'] = 'no-store'
        return response, status
    if not _execution_pilot_token_ok():
        return reply({'ok': False, 'error_code': 'FORBIDDEN'}, 401)
    if os.getenv('VERCEL_ENV') != 'production':
        return reply({'ok': False, 'error_code': 'PRODUCTION_ONLY'}, 403)
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or set(data) != {'test_only', 'category', 'slot'}:
        return reply({'ok': False, 'error_code': 'INVALID_ALERT'}, 400)
    categories = {'INVALID_START', 'MISSED_COLLECTION_WINDOW', 'TOKEN_MISSING',
                  'REQUEST_FAILED_OR_COMMIT_UNKNOWN', 'COLLECTION_FAILED', 'REDIRECT_REJECTED'}
    if (type(data['test_only']) is not bool or not isinstance(data['category'], str)
            or data['category'] not in categories
            or (data['slot'] is not None and (type(data['slot']) is not int
                                             or not 1 <= data['slot'] <= 96))):
        return reply({'ok': False, 'error_code': 'INVALID_ALERT'}, 400)
    enabled = os.getenv('EXECUTION_PILOT_ENABLED') == 'true'
    if data['test_only'] == enabled:
        return reply({'ok': False, 'error_code': 'ALERT_MODE_DISABLED'}, 409)
    message = ('TEST ONLY — CryptoStarsSpace pilot alert through the existing scalp-alert sender. '
               'No trades or research collection were triggered.' if data['test_only'] else
               f"CryptoStarsSpace testnet observation pilot needs review.\n"
               f"Slot: {data['slot'] or 'unknown'}/96\nCategory: {data['category']}\n"
               'Disable the pilot and reconcile operational records. Do not retry uncertain collection.')
    try:
        import weekly_report
        sent = weekly_report.send_private(message)
    except Exception:
        # Exceptions may contain the bot-token-bearing URL. Never log them.
        return reply({'ok': False, 'error_code': 'ALERT_FAILED_OR_DELIVERY_UNKNOWN'}, 502)
    return reply({'ok': bool(sent)}, 200 if sent else 503)


@app.post("/api/research/ml/label")
def api_ml_research_label():
    return _ml_research_request("label")


@app.get("/api/cron/etf-snapshot")
@app.post("/api/cron/etf-snapshot")
def api_cron_etf_snapshot():
    """
    Persist today's BTC/ETH spot-ETF net flows into etf_flow_daily so a durable
    6-month / 1-year record accumulates independent of the provider's rolling
    window. Own cron (isolated time budget); idempotent per UTC day — the first
    run backfills the provider's whole window, later runs keep it current.
    """
    if not (_cron_authorized() or _scheduler_token_ok()):
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    try:
        import etf_store
        res = etf_store.snapshot_daily()
    except Exception as e:
        res = {"ok": False, "error": str(e)}
    print(f"[cron/etf-snapshot] {res}")
    return jsonify({"ok": bool(res.get("ok")), "result": res}), (200 if res.get("ok") else 503)


@app.get("/api/prices")
def api_prices():
    """
    Lightweight live-price endpoint. Returns the latest close for each requested symbol.
    Used by rec cards to show the live price without fetching full analysis.
    e.g. GET /api/prices?symbols=ETH,BLUR,HYPE
    """
    syms_param = request.args.get("symbols", "")
    requested  = [s.strip().upper() for s in syms_param.split(",") if s.strip()]
    result: Dict = {}
    for sym in requested:
        bs = SYMBOLS.get(sym)
        if not bs:
            continue
        try:
            price = client.get_current_price(bs)
            if price:
                result[sym] = round(price, 8)
        except Exception:
            pass
    return jsonify(result)


_engulf_cache: Dict = {"ts": 0, "data": None}
_engulf_lock = _threading.Lock()
_ENGULF_TTL  = 3600  # re-scan at most once per hour (1W candles don't change fast)

@app.get("/api/engulf-alerts")
def api_engulf_alerts():
    """
    Scan all tokens at 1W for confirmed engulfing patterns.
    Returns alerts for patterns detected within the last 2 candles.
    Cached 1 hour — no point scanning more often than weekly candle closes.
    """
    with _engulf_lock:
        if _engulf_cache["data"] is not None and \
                time.time() - _engulf_cache["ts"] < _ENGULF_TTL:
            return jsonify(_engulf_cache["data"])

    alerts = []
    interval = TF_INTERVAL["1W"]
    limit    = TF_LIMIT["1W"]

    SGT = timezone(timedelta(hours=8))

    def _scan(sym):
        try:
            bs     = SYMBOLS[sym]
            candles = client.get_spot_klines(bs, interval, limit)
            # detect_engulfing expects CLOSED candles only (closed-candle
            # contract) — strip the still-forming weekly bar here.
            closed, _live = _split_closed(candles, TF_SECONDS["1W"])
            patterns = detect_engulfing(closed, lookback=2)
            results = []
            for p in patterns:
                if p.get("candles_ago", 99) <= 2:
                    results.append({
                        "symbol":      sym,
                        "timeframe":   "1W",
                        "direction":   p["direction"],
                        "body_ratio":  p["body_ratio"],
                        "candles_ago": p["candles_ago"],
                        "timestamp":   p["timestamp"],
                        "engulf_open":  p.get("engulf_open"),
                        "engulf_close": p.get("engulf_close"),
                    })
            return results
        except Exception:
            return []

    with ThreadPoolExecutor(max_workers=8) as ex:
        for res in ex.map(_scan, SCAN_SYMBOLS):
            alerts.extend(res)

    # Most recent first
    alerts.sort(key=lambda x: (-x["candles_ago"], x["symbol"]))

    # Stable first-detection time (persisted), sequentially. Seed with the weekly
    # candle's close so an engulf that confirmed before we began persisting still
    # reads its real week-close time rather than the scan moment.
    now_ms = int(time.time() * 1000)
    for a in alerts:
        key  = f"{_PATTERN_SEEN_NS}engulf:{a['symbol']}:{a['timestamp']}"
        seed = _confirm_close_ms(a.get("timestamp"), "1W", now_ms)
        ms   = _alert_first_seen_ms(key, seed)
        a["first_ms"]    = ms
        a["detected_at"] = (datetime.fromtimestamp(ms / 1000, timezone.utc)
                            .astimezone(SGT).strftime("%b %d, %Y · %I:%M %p SGT"))

    data = {"alerts": alerts, "scanned_at": int(time.time())}
    with _engulf_lock:
        _engulf_cache["ts"]   = time.time()
        _engulf_cache["data"] = data
    return jsonify(data)


_pattern_bell_cache: Dict = {"ts": 0, "data": None}
_pattern_bell_lock  = _threading.Lock()
_PATTERN_BELL_TTL   = 1800   # 30 min — confirmations don't change faster than a bar

@app.get("/api/pattern-alerts")
def api_pattern_alerts():
    """Scan all tokens on 1H + 4H + 1D + 1W for freshly-CONFIRMED chart patterns
    (flags, reversals, triangles/wedges) for the in-app bell. Same detections that
    go to Telegram (which stays on the higher TFs). Cached 30 min. Parallelized
    over (symbol, timeframe) pairs for speed across the extra TFs.

    `detected_at` is the FIRST time we saw each alert (persisted, see
    `_pattern_first_seen_ms`), not the scan time — so a confirmation shows one
    stable detection timestamp across refreshes instead of looking re-detected."""
    with _pattern_bell_lock:
        if _pattern_bell_cache["data"] is not None and \
                time.time() - _pattern_bell_cache["ts"] < _PATTERN_BELL_TTL:
            return jsonify(_pattern_bell_cache["data"])

    SGT = timezone(timedelta(hours=8))

    def _scan(pair):
        sym, tf = pair
        try:
            closed = _fetch_closed_spot(sym, tf)
        except Exception:
            return []
        # The bell shows CONFIRMED patterns only. A forming (provisional)
        # divergence is an early Telegram-only heads-up; it is anchored on its
        # PRIOR pivot (for dedup), which is weeks old, so it neither renders nor
        # date-filters sensibly in the bell. Keep it out of this surface.
        return [{"symbol": sym, "timeframe": tf, **pat}
                for pat in _confirmed_patterns_for(closed, tf)
                if pat.get("kind") != "divergence_forming"]

    pairs = [(sym, tf) for sym in SCAN_SYMBOLS for tf in PATTERN_BELL_TFS]
    alerts: list = []
    with ThreadPoolExecutor(max_workers=12) as ex:
        for res in ex.map(_scan, pairs):
            alerts.extend(res)
    alerts.sort(key=lambda a: a.get("break_ts") or 0, reverse=True)

    # Stamp each alert with its FIRST-seen time (persisted), sequentially so the
    # KV file-fallback write stays single-threaded. `first_ms` is the stable
    # epoch; `detected_at` is that same instant formatted for display. Seed with
    # the confirmation candle's close so an alert that confirmed before we began
    # persisting still reads a real past time, not the scan moment.
    now_ms = int(time.time() * 1000)
    for a in alerts:
        key = _PATTERN_SEEN_NS + _pattern_alert_id(a["symbol"], a["timeframe"], a)[len(_PATTERN_ALERT_NS):]
        seed = _confirm_close_ms(a.get("break_ts"), a["timeframe"], now_ms)
        ms = _alert_first_seen_ms(key, seed)
        a["first_ms"] = ms
        a["detected_at"] = (datetime.fromtimestamp(ms / 1000, timezone.utc)
                            .astimezone(SGT).strftime("%b %d, %Y · %I:%M %p SGT"))

    data = {"alerts": alerts, "scanned_at": int(time.time())}
    with _pattern_bell_lock:
        _pattern_bell_cache["ts"]   = time.time()
        _pattern_bell_cache["data"] = data
    return jsonify(data)


@app.get("/api/smart-money")
def api_smart_money():
    """Aggregated Hyperliquid whale positioning for BTC + ETH (reporting only).

    Empty watchlist or a failed fetch returns ``{"ok": True, "data": None}`` —
    the card simply hides. Configure via the HYPERLIQUID_WATCHLIST env.
    """
    try:
        import hl_whales as _hl
        data = _hl.get_smart_money(("BTC", "ETH"))
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 200
    return jsonify({"ok": True, "data": data,
                    "watchlist_size": len(_hl.watchlist())})


_whale_cache: Dict = {"ts": 0, "data": None}
_whale_lock  = _threading.Lock()
_WHALE_TTL   = 300  # re-scan every 5 minutes

@app.get("/api/whale-alerts")
def api_whale_alerts():
    """Scan all tokens at 1H for recent whale activity (last 3 candles)."""
    with _whale_lock:
        if _whale_cache["data"] and time.time() - _whale_cache["ts"] < _WHALE_TTL:
            return jsonify(_whale_cache["data"])

    alerts = []
    def _scan(sym):
        try:
            bs      = SYMBOLS[sym]
            candles = client.get_spot_klines(bs, "1h", 60)
            # detect_whale_activity expects CLOSED candles only (closed-candle
            # contract) — strip the still-forming 1H bar here.
            closed, _live = _split_closed(candles, TF_SECONDS["1H"])
            events  = detect_whale_activity(closed, detect_window=3)
            SGT     = timezone(timedelta(hours=8))
            result  = []
            for e in events:
                dt_sgt  = datetime.fromtimestamp(e["timestamp"] / 1000, tz=SGT)
                result.append({**e, "symbol": sym,
                                "detected_at": dt_sgt.strftime("%b %d · %I:%M %p SGT")})
            return result
        except Exception:
            return []

    with ThreadPoolExecutor(max_workers=8) as ex:
        for res in ex.map(_scan, SCAN_SYMBOLS):
            alerts.extend(res)

    alerts.sort(key=lambda x: x["candles_ago"])
    data = {"alerts": alerts, "scanned_at": int(time.time())}
    with _whale_lock:
        _whale_cache["ts"]   = time.time()
        _whale_cache["data"] = data
    return jsonify(data)


# ── Paid-provider generation endpoints (journal / video) ─────────────────────
# Both call metered third-party providers, so both are gated the same way:
#   1. internal auth (_require_internal — fails CLOSED when no secret is set),
#   2. an explicit feature switch defaulting to OFF, so a fresh deploy cannot
#      spend on a provider until someone turns it on,
#   3. input caps, and sanitized errors so a provider message or key can never
#      reach the client.
def _int_env(name: str, default: int, lo: int, hi: int) -> int:
    """A bounded integer from the environment, defaulting on anything unparseable."""
    import os as _os
    try:
        return max(lo, min(hi, int(_os.getenv(name, "").strip() or default)))
    except (TypeError, ValueError):
        return default


MAX_VIDEO_SCRIPT_CHARS = _int_env("MAX_VIDEO_SCRIPT_CHARS", 2000, 1, 20000)


def _feature_enabled(name: str) -> bool:
    """A generation switch. OFF unless explicitly set to 1/true/yes/on."""
    import os as _os
    return _os.getenv(name, "").strip().lower() in ("1", "true", "yes", "on")


def _feature_disabled_response(name: str):
    """Controlled 503 for a switched-off generation endpoint. Names the switch,
    never a provider or a credential."""
    return jsonify({"error": "This generation endpoint is disabled",
                    "error_code": "FEATURE_DISABLED", "feature": name}), 503


@app.route("/api/journal/<symbol>", methods=["POST"])
def api_journal(symbol):
    guard = _require_internal()
    if guard:
        return guard
    if not _feature_enabled("JOURNAL_GENERATION_ENABLED"):
        return _feature_disabled_response("JOURNAL_GENERATION_ENABLED")
    symbol    = symbol.upper()
    timeframe = request.args.get("timeframe", "1W").upper()
    if symbol not in SYMBOLS:
        return jsonify({"error": f"Symbol {symbol} not supported"}), 404
    try:
        analysis = build_analysis(symbol, timeframe)
        journal  = generate_journal(symbol, timeframe, analysis)
        return jsonify({"journal": journal, "symbol": symbol, "timeframe": timeframe})
    except Exception:
        # Never surface a raw provider/library error — it can carry keys or URLs.
        app.logger.exception("journal generation failed for %s", symbol)
        return jsonify({"error": "Journal generation failed",
                        "error_code": "GENERATION_FAILED"}), 502


# ── Hyperliquid — read-only account state (Phase 1 of live execution) ─────────
# INTERNAL only and fail-closed. Reads OUR balance + open perp positions from
# Hyperliquid's public info endpoint — no signing, no orders, no agent key.
# Testnet vs mainnet is chosen by HYPERLIQUID_ENV. This is the proof-of-
# connection / reconcile foundation; it can place nothing.
@app.get("/api/hl/account")
def api_hl_account():
    guard = _require_hl_admin()
    if guard:
        return guard
    import hl_account as _hl
    if not _hl.configured():
        return jsonify({"ok": False, "configured": False,
                        "error_code": "HL_NOT_CONFIGURED",
                        "error": "HYPERLIQUID_ACCOUNT_ADDRESS is not set"}), 503
    try:
        return jsonify({"ok": True, **_hl.account_state()})
    except Exception:
        # Sanitized — never echo the raw upstream error.
        app.logger.exception("hyperliquid account read failed")
        return jsonify({"ok": False, "error_code": "HL_READ_FAILED",
                        "error": "Hyperliquid account read failed"}), 502


@app.get("/api/hl/scalp/observation-preflight")
def api_scalp_observation_preflight():
    """Admin-only configuration comparison; never claims, connects or sends."""
    guard = _require_hl_admin()
    if guard:
        return guard
    from scalp_observation_pilot import account_preflight
    try:
        result = account_preflight(request.args.get("account_hash"))
    except ValueError:
        result = {"ok": False, "error_code": "INVALID_ACCOUNT_HASH"}
        status = 400
    except Exception:
        result = {"ok": False, "error_code": "PREFLIGHT_UNAVAILABLE"}
        status = 503
    else:
        status = 200  # Failed checks are diagnostic results, not an HTTP failure.
    response = jsonify(result)
    response.headers["Cache-Control"] = "no-store"
    return response, status


@app.get("/api/hl/scalp/observation-storage-preflight")
def api_scalp_observation_storage_preflight():
    """Admin-only, direct read-only Redis connectivity diagnostic."""
    guard = _require_hl_admin()
    if guard:
        return guard
    from scalp_observation_pilot import storage_preflight
    try:
        result = storage_preflight()
    except Exception:
        result = {"ok": False, "read_only": True, "activates_collection": False,
                  "error_code": "PREFLIGHT_UNAVAILABLE"}
    response = jsonify(result)
    response.headers["Cache-Control"] = "no-store"
    return response, (200 if result["ok"] else 503)


@app.get("/api/hl/scalp/observation-claim-probe")
def api_scalp_observation_claim_probe_form():
    """Explicit operator control; opening this page never writes to Redis."""
    guard = _require_hl_admin()
    if guard:
        return guard
    response = app.response_class("""<!doctype html><html><head><meta charset="utf-8">
<title>Temporary storage check</title></head><body>
<h1>Temporary storage permission check</h1>
<p>This creates one separate Redis key which expires after 60 seconds.
It does not activate collection, consume the cohort claim, or place orders.</p>
<button id="probe">Run temporary permission check</button><pre id="result"></pre>
<script>
document.getElementById('probe').onclick = async function () {
  this.disabled = true;
  try {
    const r = await fetch(location.pathname, {method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({probe:'temporary-60s-key'})});
    document.getElementById('result').textContent = JSON.stringify(await r.json(), null, 2);
  } catch (_) {
    document.getElementById('result').textContent = 'Result unavailable. Do not retry automatically.';
  }
};
</script></body></html>""", mimetype="text/html")
    response.headers["Cache-Control"] = "no-store"
    return response


@app.post("/api/hl/scalp/observation-claim-probe")
def api_scalp_observation_claim_probe():
    """Explicit admin request to test an isolated expiring Redis key."""
    guard = _require_hl_admin()
    if guard:
        return guard
    body = request.get_json(silent=True)
    if not request.is_json or not isinstance(body, dict) or body.get("probe") != "temporary-60s-key":
        response = jsonify({"ok": False, "error_code": "EXPLICIT_PROBE_REQUIRED"})
        response.headers["Cache-Control"] = "no-store"
        return response, 400
    from scalp_observation_pilot import claim_permission_probe
    try:
        result = claim_permission_probe()
    except Exception:
        result = {"ok": False, "activates_collection": False,
                  "error_code": "CLAIM_PERMISSION_PROBE_FAILED"}
    response = jsonify(result)
    response.headers["Cache-Control"] = "no-store"
    return response, (200 if result["ok"] else 503)


@app.post("/api/hl/manage")
def api_hl_manage():
    """Position manager pass: once TP1 has filled, move the remainder's stop to
    entry (hl_manage). Run every few minutes by the hl-manage workflow; safe to
    call repeatedly. Internal (CRON_SECRET / HL token) or an admin session.
    Serialised with order placement so the two never act concurrently.
    Also accepts the narrow HL_MANAGE_TOKEN (the every-minute Cloudflare
    Worker), which authorises this endpoint only."""
    if not _hl_manage_token_ok():
        guard = _require_hl_admin()
        if guard:
            return guard
    import hl_account as _hl
    one_d = _hl_1d_pass()           # the 1D book's own testnet account (hl_1d)
    one_dm = _hl_1d_pass(net="mainnet")   # the 1D MAINNET book: off unless both switches are on
    users_dm = _hl_user_books_pass()      # each superadmin's own mainnet book (hl_books)
    whale = _whale_follow_tick()    # 🐋 followed whales, every 2 minutes (mainnet reads only)
    if not _hl.configured():
        return jsonify({"ok": False, "error_code": "HL_NOT_CONFIGURED", "hl_1d": one_d, "hl_1d_mainnet": one_dm,
                        "hl_1d_users": users_dm, "whale_follow": whale}), 503
    try:
        import hl_manage
        with _hl_execute_lock:
            out = hl_manage.run()
        _alert_manager_pass(out)
        return jsonify({**out, "hl_1d": one_d, "hl_1d_mainnet": one_dm, "hl_1d_users": users_dm,
                        "whale_follow": whale})
    except Exception:
        app.logger.exception("hyperliquid position manager failed")
        return jsonify({"ok": False, "error_code": "HL_MANAGE_FAILED",
                        "error": "Hyperliquid position manager failed"}), 502


# ── The 1D picks on their own Hyperliquid testnet account (hl_1d) ───────────
HL1D_TTL = 120 * 86_400


def _hl_1d_key(net=None) -> str:
    """The book's KV key - testnet keeps its original key; mainnet its own."""
    return f"hl1d:book:{_deploy_env()}" if str(net or "testnet") != "mainnet" else f"hl1d:book:mainnet:{_deploy_env()}"


def _hl_1d_book(net=None) -> dict:
    try:
        import kv as _kv
        v = json.loads(_kv.get_value(_hl_1d_key(net)) or "{}")
        return v if isinstance(v, dict) else {}
    except Exception:
        return {}


def _hl_1d_paused(net=None) -> bool:
    """The Vercel book's ON/OFF (the dashboard button). MAINNET starts OFF."""
    import hl_1d as _h1
    n = _h1._net(net)
    return _book_paused({"net": n, "kv": _hl_1d_key(n)})


def _kv_book(kv_key) -> dict:
    try:
        import kv as _kv
        v = json.loads(_kv.get_value(kv_key) or "{}")
        return v if isinstance(v, dict) else {}
    except Exception:
        return {}


def _book_resumed_ms(b) -> int:
    """When the owner last turned this book's trading ON (the drift alarm counts
    only trades closed since then); 0 if never."""
    try:
        import kv as _kv
        return int(_kv.get_value(b["kv"] + ":resumed_ms") or 0)
    except Exception:
        return 0


def _book_paused(b) -> bool:
    """A book's ON/OFF (the dashboard button): mainnet books start OFF and stay
    off when the KV cannot be read."""
    main = b["net"] == "mainnet"
    try:
        import kv as _kv
        v = _kv.get_value(b["kv"] + ":paused")
    except Exception:
        return main
    if v in ("0", "1"):
        return v == "1"
    return main


def _env_book(net=None) -> dict:
    """The book configured in Vercel env vars (testnet, or the owner's mainnet)."""
    import hl_1d as _h1
    import hl_books as _hb
    n = _h1._net(net)
    return {"id": f"env:{n}", "net": n, "source": "vercel", "address": _h1.address(n), "key": _h1.key(n),
            "tag": _h1.tag(n), "conf": _h1.cfg(n), "gate": _h1.gate(n), "kv": _hl_1d_key(n),
            "claim": f"hl1d:pnl:{_deploy_env()}" if n == "testnet" else f"hl1d:pnl:mainnet:{_deploy_env()}",
            "alerts": True, "owner": _hb.owner_id() if n == "mainnet" else None}


def _user_book(owner, row, key) -> dict:
    """A data owner's mainnet book (hl_books): its account, its key (decrypted,
    server-side only), its settings."""
    import hl_1d as _h1
    import hl_books as _hb
    st = (row or {}).get("settings") or _hb.effective({})
    addr = (row or {}).get("account_address") or ""
    if (row or {}).get("has_key") and not key:
        key_why = ("your saved agent key cannot be read (the app's secret changed) - paste it again below")
    else:
        key_why = "add your agent key below"
    conf = {k: st[k] for k in ("risk_usd", "leverage", "max_exposure_usd", "daily_loss_usd")}
    g = _h1.gate_for("mainnet", st.get("mode") or "test", addr, key,
                     names={"execute": "the book is off", "address": "connect your Hyperliquid account below",
                            "key": key_why})
    o = str(owner)
    return {"id": f"o:{o}", "net": "mainnet", "source": "dashboard", "address": addr, "key": key,
            "tag": f"1d-o-{o}", "conf": conf, "gate": g, "kv": f"hl1d:book:o:{o}:{_deploy_env()}",
            "claim": f"hl1d:pnl:o:{o}:{_deploy_env()}", "alerts": False, "owner": o, "row": row}


def _book_for_request(net):
    """(book, None) or (None, error response) for the caller.
    testnet: the operator (admin session or a server token), as before.
    mainnet: a server token reads the owner's Vercel book (the private reports);
    a SUPERADMIN session gets the book of ITS DATA OWNER (app_users.data_owner) -
    the Vercel one if HL_1D_MAINNET_OWNER names that data owner, else its
    hl_books one. Unmapped superadmins get no book; nobody else gets any, and
    no request can name another data owner's book."""
    import auth as _auth
    import hl_1d as _h1
    import hl_books as _hb
    n = _h1._net(net)
    if n == "testnet":
        guard = _require_hl_admin()
        return (None, guard) if guard else (_env_book(n), None)
    if _server_token_ok():
        return _env_book(n), None
    u = _auth.current_user()
    if not u:
        return None, (jsonify({"error": "Authentication required", "error_code": "AUTH_REQUIRED"}), 401)
    if u.get("role") != "superadmin":
        return None, (jsonify({"error": "Superadmin only", "error_code": "FORBIDDEN"}), 403)
    owner = str(u.get("data_owner") or "").strip().lower()
    if not owner:
        return None, (jsonify({"error": "This login is not mapped to a data owner yet - ask the account "
                                        "manager to set one in Users", "error_code": "NO_DATA_OWNER"}), 409)
    if _hb.owner_id() and owner == _hb.owner_id():
        return _env_book(n), None
    try:
        row = _hb.get(owner)
        key = _hb.key_for(owner) if row.get("has_key") else None
    except _hb.BooksUnavailable:
        return None, (jsonify({"error": "Mainnet books are not set up yet (run database migration 028)",
                               "error_code": "MIGRATION_REQUIRED"}), 503)
    except Exception:
        app.logger.exception("hl book read failed")
        return None, (jsonify({"error": "Could not read your book", "error_code": "BOOK_READ_FAILED"}), 503)
    return _user_book(owner, row, key), None


def _hl_user_books_pass(now_ms=None) -> list:
    """The every-minute pass for every superadmin's own book. Nothing runs while
    HL_ALLOW_MAINNET is off. Never raises; never returns a key."""
    import hl_1d as _h1
    if not _h1._flag("HL_ALLOW_MAINNET"):
        return []
    import hl_books as _hb
    try:
        books = _hb.active_books()
    except Exception as exc:
        return [{"error": type(exc).__name__}]
    out = []
    owner_addr = _h1.address("mainnet").lower()
    for bk in books:
        if bk["data_owner"] == _hb.owner_id():
            continue                                     # that data owner trades through the Vercel book
        if owner_addr and bk["account_address"].lower() == owner_addr:
            out.append({"book": f"o:{bk['data_owner']}", "ran": False, "reasons": ["same account as the owner's"]})
            continue
        row = {"account_address": bk["account_address"], "has_key": True, "settings": bk["settings"]}
        spec = _user_book(bk["data_owner"], row, bk["agent_key"])
        r = _hl_1d_pass(now_ms, spec=spec)
        out.append({"book": f"o:{bk['data_owner']}", **{k: v for k, v in r.items() if k in
                                                          ("ran", "placed", "filled", "closed", "blocked",
                                                           "reasons", "error")}})
    return out


def _hl_1d_status_fn():
    """signal_id -> the tracker's status (None when unknown), cached per pass.
    status.detail(signal_id) gives the row (entry / close price) for the
    reason a trade was let go."""
    cache, rows = {}, {}
    # Kept in KV for one hourly slot (hl_books.db_slot: refreshed just after the
    # outcome monitor, the job that updates these statuses, has woken the
    # database), so the every-minute pass no longer keeps Neon awake.
    import hl_books as _hb
    key = f"hl1d:sigstatus:{_hb.db_slot()}"
    try:
        kept = json.loads(_hb._kv_get(key) or "{}")      # one KV read per pass, all signals
    except Exception:
        kept = {}

    def status(sid):
        if sid not in cache:
            v = kept.get(sid)
            if isinstance(v, dict):
                rows[sid] = v.get("row")
                cache[sid] = v.get("status") or None
                return cache[sid]
            try:
                import signal_store as _st
                row = _st.get_signal(sid)
                rows[sid] = row
                cache[sid] = str(row.get("status") or "").upper() if row else None
                kept[sid] = json.loads(json.dumps({"status": cache[sid] or "", "row": row}, default=str))
                _hb._kv_set(key, json.dumps(kept))
            except Exception:
                cache[sid] = None                        # a failed read is never kept
        return cache[sid]
    status.detail = lambda sid: rows.get(sid)
    return status


# One pass per book at a time, across Vercel instances (owner, Dec 11 2026): the
# minute trigger can start a second pass while a slow one (placing the close's
# picks) still runs; both loaded the same book, so one save dropped the other's
# new record (KAS re-adopted and announced "placed" three times) and both sent
# the same fill. The lock expires with the function's 300 s limit.
HL1D_PASS_LOCK_S = 300


def _hl_1d_pass(now_ms=None, net=None, spec=None) -> dict:
    """One pass of a 1D book: place today's 1D close picks, follow the
    tracker, then the position manager (stop to entry after TP1, orphan
    clean-up) on that book's account. `spec` is the book (_env_book /
    _user_book); without it, the Vercel book of `net` ("testnet" default, or
    "mainnet": off unless HL_ALLOW_MAINNET and HL_1D_MAINNET_EXECUTE). Never raises.
    Skipped ("BUSY") while another pass of the same book is running."""
    b = spec or _env_book(net)
    if not b["gate"]["ok"]:
        return {"ran": False, "reasons": b["gate"]["reasons"]}
    lock, held = f"{b['kv']}:pass_lock", False
    try:
        try:
            import kv as _kv
            if _kv.kv_enabled():                        # no distributed lock in local development
                if not _kv.claim_durable(lock, ttl_seconds=HL1D_PASS_LOCK_S):
                    return {"ran": False, "reason": "BUSY", "net": b["net"]}
                held = True
            # Load the exact snapshot we will process, after acquiring the lock.
            # Only an explicitly missing value may initialize an empty book.
            raw = _kv.get_strict(b["kv"])
            book = {} if raw is None else json.loads(raw)
            if not isinstance(book, dict) or any(not isinstance(trade, dict) for trade in book.values()):
                raise ValueError("invalid 1D book")
        except Exception as exc:
            app.logger.warning("hl 1d pass skipped: KV lock/read failed (%s)", type(exc).__name__)
            return {"ran": False, "reason": "KV_ERROR", "net": b["net"]}
        return _hl_1d_pass_run(now_ms, b, book)
    finally:
        if held:
            try:
                _kv.release(lock)
            except Exception:
                pass


HL1D_NOTE_WINDOW_MS = 4 * 86_400_000   # P&L is attached within 3 days of a close; a day of slack


def _hl_1d_note_once(b, kind: str, r: dict) -> bool:
    """True the first time this book announces `kind` ("placed" / "filled") for
    this pick; a re-adopted entry or a repeated fill is not sent again. A KV
    error means "not sent" (a missed note beats re-sending every old one)."""
    sid = r.get("signal_id")
    if not sid:
        return True
    try:
        import kv as _kv
        return _kv.claim_once(f"{b['claim']}:{kind}:{sid}", ttl_seconds=30 * 86_400)
    except Exception:
        return False


def _dollar_trend_today(now_ms: int):
    """The US dollar's trend for the 1D dollar shadow check (hl_1d.dollar_trend),
    fetched from FRED at most once a UTC day (a failure retries after an hour).
    Never raises: the pass must not depend on it."""
    try:
        import kv as _kv
        day = datetime.fromtimestamp(now_ms / 1000, timezone.utc).strftime("%Y-%m-%d")
        key = f"hl:dollar_trend:{day}"
        raw = _kv.get_value(key)
        if raw is not None:
            return json.loads(raw).get("t") or None
        import hl_1d as _h1
        import macro as _mc
        t = _h1.dollar_trend(_mc._fetch_series("DTWEXBGS"), now_ms)
        _kv.set_value(key, json.dumps({"t": t or ""}), ttl_seconds=2 * 86_400 if t else 3_600)
        return t
    except Exception:
        return None


def _stable_trend_today(now_ms: int):
    """Total stablecoin supply trend for the 1D shadow check (hl_1d.stable_trend),
    from DefiLlama at most once a UTC day (a failure retries after an hour).
    Never raises: the pass must not depend on it."""
    try:
        import kv as _kv
        day = datetime.fromtimestamp(now_ms / 1000, timezone.utc).strftime("%Y-%m-%d")
        key = f"hl:stable_trend:{day}"
        raw = _kv.get_value(key)
        if raw is not None:
            return json.loads(raw).get("t") or None
        import hl_1d as _h1
        import requests as _rq
        chart = _rq.get("https://stablecoins.llama.fi/stablecoincharts/all", timeout=15).json()
        t = _h1.stable_trend(chart, now_ms)
        _kv.set_value(key, json.dumps({"t": t or ""}), ttl_seconds=2 * 86_400 if t else 3_600)
        return t
    except Exception:
        return None


def _vol_bands_today(picks, now_ms: int) -> dict:
    """{SYMBOL: COMPRESSION / NORMAL / EXPANSION} for today's picks, for the 1D
    volatility shadow check (hl_1d.vol_band). One daily-candle read per coin per
    UTC day (KV); demo candles are never used. Never raises."""
    out = {}
    try:
        import kv as _kv
        import hl_1d as _h1
        day = datetime.fromtimestamp(now_ms / 1000, timezone.utc).strftime("%Y-%m-%d")
        for p in picks or []:
            sym = str(p.get("symbol") or "").upper()
            if not sym or sym in out:
                continue
            key = f"hl:vol_band:{day}:{sym}"
            try:
                raw = _kv.get_value(key)
                if raw is not None:
                    t = json.loads(raw).get("t") or None
                else:
                    base = sym[:-4] if sym.endswith("USDT") else sym
                    cl = BinanceClient()
                    rows = cl.get_spot_klines(SYMBOLS.get(base) or f"{base}USDT", "1d", 140)
                    t = None if cl.data_source == "demo" else _h1.vol_band(rows, now_ms)
                    _kv.set_value(key, json.dumps({"t": t or ""}), ttl_seconds=2 * 86_400 if t else 3_600)
                if t:
                    out[sym] = t
            except Exception:
                continue
    except Exception:
        return out
    return out


def _hl_1d_pass_run(now_ms, b, book) -> dict:
    import hl_1d as _h1
    net = b["net"]
    g = b["gate"]
    try:
        import hl_account as _ha
        import hl_manage
        now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
        now = datetime.fromtimestamp(now_ms / 1000, timezone.utc)
        picks = list((_close_load(close_publish.close_key(now), close_publish.DAILY) or {}).get("recs") or [])
        conf = b["conf"]
        with _hl_execute_lock, _ha.using(b["address"], b["key"], b["tag"]):
            # "test": one real trade (waiting / open / filled), then only follow it
            tc = _h1.test_cap(book) if g["mode"] == "test" else {"cap": None, "used_by": None}
            cap = tc["cap"]
            since = _book_resumed_ms(b)
            io = _h1.real_io(status_fn=_hl_1d_status_fn(), net=net)
            try:
                total = io.total_usd()
            except Exception:
                total = None
            conf, scale = _h1.risk_scale(conf, total, net)
            if b.get("source") == "vercel" and _autotune_on():
                try:
                    import auto_tune as _at
                    conf = _at.apply_to_conf(conf, _autotune_state(), net)
                except Exception:
                    pass                                 # the env settings stay in force
                if net == "testnet":
                    _autotune_daily(now_ms)
            block = _h1.new_trades_block(book, now_ms, net=net, paused=_book_paused(b), conf=conf, drift_since=since)
            if block:
                cap = 0                                  # paused / daily loss stop / drift: follow, open nothing
            if block == "DRIFT" and b.get("alerts"):
                try:
                    import kv as _kv
                    if _kv.claim_once(f"{b['kv']}:drift_alert:{since}", ttl_seconds=365 * 86_400):
                        dr = _h1.drift(book, since)
                        _scalp_private(
                            f"🚨 1D {net} book: DRIFT ALARM - new trades stopped. Since trading was last turned on, "
                            f"{dr['why']}. Open trades keep their stops and targets. Check the record; turn trading "
                            f"ON again from the dashboard to resume (the count then restarts).")
                except Exception:
                    pass
            if picks and cap != 0:
                dt = _dollar_trend_today(now_ms)         # shadow tag only - changes no trade
                if dt:
                    conf = {**conf, "dollar_trend": dt}
                stt = _stable_trend_today(now_ms)        # shadow tag only - changes no trade
                if stt:
                    conf = {**conf, "stable_trend": stt}
                vb = _vol_bands_today(picks, now_ms)     # shadow tag only - changes no trade
                if vb:
                    conf = {**conf, "vol_bands": vb}
            res = _h1.step(book, picks, io=io, now_ms=now_ms, conf=conf, max_new=cap)
            res["risk_scale"] = scale
            # why picks waited (one store per UTC day; written only when a reason changes)
            try:
                import kv as _kv
                wkey = f"{b['kv']}:waits:{now.strftime('%Y-%m-%d')}"
                waits = json.loads(_kv.get_value(wkey) or "{}")
                for r in res["placed"]:
                    r["waited"] = _h1.wait_text(waits.get(r.get("symbol")), now_ms)
                waits, changed = _h1.track_waits(waits, res["skipped"], [r.get("symbol") for r in res["placed"]],
                                                 now_ms)
                if changed:
                    _kv.set_value(wkey, json.dumps(waits), ttl_seconds=2 * 86_400)
                res["waits"] = {k: {"since_ms": v["first_ms"], "reason_since_ms": v["reasons"][-1]["from_ms"]}
                                for k, v in waits.items()}
            except Exception:
                res["waits"] = {}
            try:
                import kv as _kv
                _kv.set_value(b["kv"], json.dumps(_h1.trim(book)), ttl_seconds=HL1D_TTL)
            except Exception:
                res["errors"].append({"step": "save", "error": "KV"})
            # P&L of the trades that closed (only FILLED picks count): Hyperliquid's
            # own round trips from the account's fills, fees included.
            need = [r for r in book.values() if r.get("state") == "closed" and r.get("pnl_usd") is None
                    and r.get("filled_ms") and now_ms - int(r.get("closed_ms") or now_ms) <= 3 * 86_400_000]
            if need:
                try:
                    start = min(int(r["filled_ms"]) for r in need) - 3_600_000
                    fills = _ha.fills_paged(_ha.account_address(), start, env=net)
                    if _h1.attach_pnl(book, _ha.closed_trades(fills, now_ms, days=10)):
                        import kv as _kv
                        _kv.set_value(b["kv"], json.dumps(_h1.trim(book)), ttl_seconds=HL1D_TTL)
                except Exception:
                    res["errors"].append({"step": "pnl", "error": "fills"})
            mng = hl_manage.run(env=net, evidence=False)
        rec = _h1.record(book)
        # alerts go to the OWNER's private Telegram - only for the Vercel books
        # (another user's trades are theirs; they read them on their page)
        say = _scalp_private if b["alerts"] else (lambda *a, **k: None)
        for kind in ("placed", "filled"):
            for r in res[kind]:
                if b["alerts"] and _hl_1d_note_once(b, kind, r):
                    say(_h1.note(kind, {**r, "_record": rec}, net))
        for n in res.get("shock_notes") or [{"what": w} for w in res.get("shocked") or []]:
            say(_h1.shock_note(n, net))
        for t in res.get("tp1_watch") or []:
            say(f"🎯 1D {_h1._net(net)} · {t}")
        for r in res["closed"]:
            if r.get("pnl_usd") is None:              # cancelled, or the P&L comes a pass later
                say(_h1.note("closed", {**r, "_record": rec}, net))
        # each traded close's P&L is said ONCE - now, or in a later pass when it arrives.
        # Once said, the record carries "noted" so later passes skip it without a KV
        # call; closes older than the P&L window can no longer need a note at all.
        noted = False
        for r in book.values():
            if r.get("pnl_usd") is None or not r.get("signal_id") or r.get("noted"):
                continue
            if now_ms - int(r.get("closed_ms") or now_ms) > HL1D_NOTE_WINDOW_MS:
                continue
            try:
                import kv as _kv
                key = f"{b['claim']}:{r['signal_id']}"
                if _kv.claim_once(key, ttl_seconds=30 * 86_400):
                    say(_h1.note("closed", {**r, "_record": rec}, net))
                    r["noted"] = noted = True
                elif _kv.exists(key):                    # said by an earlier pass
                    r["noted"] = noted = True
            except Exception:
                pass
        if noted:
            try:
                import kv as _kv
                _kv.set_value(b["kv"], json.dumps(_h1.trim(book)), ttl_seconds=HL1D_TTL)
            except Exception:
                pass
        last = {"at": datetime.fromtimestamp(now_ms / 1000, timezone.utc).isoformat(timespec="seconds"),
                "picks_today": [f"{p.get('symbol')} {p.get('direction')}" for p in picks],
                "placed": len(res["placed"]), "skipped": res["skipped"], "errors": res["errors"],
                "blocked": block, "mode": g["mode"], "test_used_by": tc["used_by"],
                "risk_scale": res.get("risk_scale"),
                "waits": res.get("waits"),
                "manager": {"actions": mng.get("actions"), "reason": mng.get("reason")}}
        try:
            import kv as _kv
            _kv.set_value(b["kv"] + ":last", json.dumps(last), ttl_seconds=2 * 86_400)
        except Exception:
            pass
        return {"ran": True, "net": net, "book": b["id"], "mode": g["mode"], "blocked": block,
                "placed": len(res["placed"]), "filled": len(res["filled"]),
                "closed": len(res["closed"]), "skipped": res["skipped"], "errors": res["errors"],
                "manager": {"actions": mng.get("actions"), "reason": mng.get("reason")},
                **_h1.summary(book)}
    except Exception as exc:
        app.logger.exception("hl 1d pass failed")
        try:
            import kv as _kv
            _kv.set_value(b["kv"] + ":last", json.dumps(
                {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                 "error": type(exc).__name__}), ttl_seconds=2 * 86_400)
        except Exception:
            pass
        return {"ran": False, "error": type(exc).__name__}


@app.get("/api/hl/1d/shadows")
def api_daily_shadows():
    import auth
    headers = {"Cache-Control": "private, no-store"}
    if not auth.is_admin():
        return jsonify({"error": "Forbidden"}), 403, headers
    import daily_shadow_view as view
    try:
        if request.args.get("study") == "picks":
            data = view.picks(_signal_store(), _fetch_alert_candles, SCAN_SYMBOLS)
        else:
            keys = dict(rsi=_rsi3_key(), signal=_sig1d_key(), reversal=_rev_fwd_key(), liquidation=_liqsh_key(),
                        premium=_moneysh_key("premium"), stable=_moneysh_key("stable"))
            data = dict(checkpoint=view.CHECKPOINT, paper=view.paper(keys))
        return jsonify(data), 200, headers
    except Exception:
        return jsonify({"error": "Study unavailable"}), 503, headers


@app.get("/api/hl/1d")
def api_hl_1d():
    """A 1D book: switches, sizing, its trades, record and stats. ?net=testnet
    (default; the operator) | mainnet (a superadmin's OWN book - see
    _book_for_request)."""
    b, err = _book_for_request(request.args.get("net"))
    if err:
        return err
    import hl_1d as _h1
    import hl_account as _ha
    import hl_books as _hb
    net = b["net"]
    book = _kv_book(b["kv"])
    now_ms = int(time.time() * 1000)
    paused = _book_paused(b)
    conf = b["conf"]
    rows = sorted(book.values(), key=lambda r: r.get("placed_ms") or 0)[-120:]
    out = {"gate": b["gate"], "config": conf, "network": net, "source": b["source"], "data_owner": b.get("owner"),
           "account": _ha._mask(b["address"]) if b["address"] else None,
           "summary": _h1.summary(book), "record": _h1.record(book), "stats": _h1.stats(book),
           "dollar_shadow": _h1.dollar_shadow(book),
           "stable_shadow": _h1.stable_shadow(book),
           "vol_shadow": _h1.vol_shadow(book),
           "paused": paused, "loss_24h_usd": _h1.loss_24h(book, now_ms),
           "blocked": _h1.new_trades_block(book, now_ms, net=net, paused=paused, conf=conf,
                                           drift_since=_book_resumed_ms(b)),
           "drift": _h1.drift(book, _book_resumed_ms(b)),
           "last_pass": _hl_1d_last(spec=b), "trades": rows}
    if b["source"] == "dashboard":
        row = b.get("row") or {}
        out["connection"] = {"data_owner": b["owner"], "account_address": row.get("account_address"),
                             "agent_address": row.get("agent_address"), "has_key": bool(row.get("has_key")),
                             "settings": row.get("settings"), "can_store_keys": _hb.can_store_keys()}
    return jsonify(out)


def _hl_1d_last(net=None, spec=None):
    try:
        import kv as _kv
        k = spec["kv"] if spec else _hl_1d_key(net)
        return json.loads(_kv.get_value(k + ":last") or "null")
    except Exception:
        return None


@app.post("/api/hl/1d/account")
def api_hl_1d_account():
    """A superadmin connects / updates their DATA OWNER's mainnet book: account
    address, agent key (stored encrypted, never returned), settings.
    {"remove_key": true} removes the key. The Vercel book is changed in Vercel."""
    import auth as _auth
    import hl_1d as _h1
    import hl_books as _hb
    u = _auth.current_user()
    if not u or u.get("role") != "superadmin":
        return jsonify({"ok": False, "error": "Superadmin only"}), 403
    owner = str(u.get("data_owner") or "").strip().lower()
    if not owner:
        return jsonify({"ok": False, "error": "This login is not mapped to a data owner yet"}), 409
    if _hb.owner_id() and owner == _hb.owner_id():
        return jsonify({"ok": False, "error": "Your book is set in Vercel (HL_1D_MAINNET_* variables)"}), 409
    body = request.get_json(silent=True) or {}
    try:
        if body.get("remove_key"):
            row = _hb.remove_key(owner)
        else:
            st = body.get("settings") if isinstance(body.get("settings"), dict) else {}
            acct, key = body.get("account_address"), body.get("agent_key")
            if acct is not None and not isinstance(acct, str) or key is not None and not isinstance(key, str):
                return jsonify({"ok": False, "error": "bad input"}), 400
            row = _hb.save(owner, account_address=acct, agent_key=key, settings=st,
                           taken=[_h1.address("mainnet")])
    except _hb.BookError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except _hb.BooksUnavailable:
        return jsonify({"ok": False, "error": "Run database migration 028 first"}), 503
    except Exception:
        app.logger.exception("hl book save failed")
        return jsonify({"ok": False, "error": "Could not save"}), 503
    return jsonify({"ok": True, "connection": {**row, "can_store_keys": _hb.can_store_keys()}})


def _insight_data(b) -> Dict:
    """What Listen and Ask read: today's 1D picks, BTC's last daily close, the
    live book (records, positions, block state). Every part is best-effort."""
    import hl_1d as _h1
    import hl_account as _ha
    now = datetime.now(timezone.utc)
    now_ms = int(now.timestamp() * 1000)
    d: Dict = {"now": now, "picks": [], "btc_chg": None, "positions": [], "book": {}, "blocked": None,
               "last": None, "close_rejected": {}, "close_day": None}
    try:
        d["close_day"] = close_publish.close_key(now)
        got = _close_load(d["close_day"], close_publish.DAILY) or {}
        d["picks"] = list(got.get("recs") or [])
        d["close_rejected"] = dict(got.get("rejected") or {})
    except Exception:
        pass
    try:
        c, why = _fetch_alert_candles("BTC", "1D", limit=3)
        if c and not why:
            last = c[-1]
            d["btc_chg"] = (float(last["close"]) - float(last["open"])) / float(last["open"]) * 100
    except Exception:
        pass
    try:
        d["book"] = _kv_book(b["kv"])
        d["blocked"] = _h1.new_trades_block(d["book"], now_ms, net=b["net"], paused=_book_paused(b), conf=b["conf"],
                                            drift_since=_book_resumed_ms(b))
        d["last"] = _hl_1d_last(spec=b)
    except Exception:
        pass
    try:
        if b["address"]:
            with _ha.using(b["address"], b["key"] or "", b["tag"]):
                d["positions"] = _ha.positions_detail(env=b["net"], days=1).get("positions") or []
    except Exception:
        pass
    return d


@app.get("/api/insight")
def api_insight():
    """The Listen button (owner, Dec 9 2026): a spoken summary of the latest
    daily close and the live 1D book, made when asked (insight_voice).
    ?audio=1 returns MP3 from ElevenLabs when configured; otherwise JSON
    {text, tts: "phone"} for the page to speak with the phone's own voice.
    Same access as the live book. Read-only."""
    b, err = _book_for_request("mainnet")
    if err:
        return err
    import insight_voice as _iv
    d = _insight_data(b)
    text = _iv.script(_iv.close_text(d["picks"], d["btc_chg"], d["now"].strftime("%-d %B")),
                      _iv.book_text(d["positions"], list(d["book"].values()), d["blocked"]))
    if request.args.get("audio") in ("1", "true") and _iv.tts_configured():
        try:
            return Response(_iv.tts(text), mimetype="audio/mpeg",
                            headers={"Cache-Control": "no-store", "X-Insight-Text": "1"})
        except Exception:
            app.logger.warning("insight tts failed")
    return jsonify({"text": text, "tts": "elevenlabs" if _iv.tts_configured() else "phone"})


def _ask_snapshot(b, question: str) -> Dict:
    """The data Ask answers from (compact JSON for Claude)."""
    import ask_assistant as _aa
    import hl_1d as _h1
    import insight_voice as _iv
    d = _insight_data(b)
    book = d["book"] or {}
    by_coin = {str(r.get("coin") or "").upper(): r for r in book.values() if r.get("state") == "open"}

    def iso(ms):
        return datetime.fromtimestamp(int(ms) / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if ms else None
    now_ms = int(d["now"].timestamp() * 1000)
    pos = []
    for p in d["positions"]:
        r = by_coin.get(str(p.get("coin") or "").upper()) or {}
        pos.append({"coin": p.get("coin"), "side": p.get("side"), "entry": p.get("entry_px"), "mark": p.get("mark_px"),
                    "move_pct": p.get("move_pct"), "open_pnl_usd": p.get("unrealized_pnl_usd"),
                    "size_usd": p.get("position_value_usd"), "stop": p.get("sl_px"),
                    "targets_resting": p.get("tp_all_px"), "next_target_dist_pct": p.get("tp_dist_pct"),
                    "stop_dist_pct": p.get("sl_dist_pct"), "tp1_hit": _iv.tp1_hit(p, r),
                    "planned_targets": r.get("tps"), "risk_usd": r.get("risk_usd"), "target_split": r.get("tp_split"),
                    "last_target_error": (r.get("tp_errors") or [{}])[-1].get("error") if r.get("tp_errors") else None,
                    "opened": iso(r.get("filled_ms")),
                    "held_hours": round((now_ms - int(r["filled_ms"])) / 3_600_000, 1) if r.get("filled_ms") else None})
    pend = [{"coin": r.get("coin"), "direction": r.get("direction"), "limit": r.get("entry"), "stop": r.get("sl"),
             "targets": r.get("tps"), "placed": iso(r.get("placed_ms"))}
            for r in book.values() if r.get("state") == "pending"]
    closed = sorted((r for r in book.values() if r.get("state") == "closed" and r.get("filled_ms")),
                    key=lambda r: -int(r.get("closed_ms") or 0))[:10]
    snap = {
        "now": d["now"].strftime("%Y-%m-%d %H:%M UTC"),
        "settings": {k: b["conf"].get(k) for k in ("risk_usd", "daily_loss_usd", "leverage", "max_exposure_usd")},
        "switch_mode": (b.get("gate") or {}).get("mode"), "new_trades_blocked": d["blocked"],
        "btc_last_daily_close_change_pct": None if d["btc_chg"] is None else round(d["btc_chg"], 2),
        "today_1d_picks": [{"symbol": p.get("symbol"), "direction": p.get("direction"), "strength": p.get("strength"),
                            "entry": p.get("entry"), "stop": p.get("sl"), "targets": p.get("tp_targets"),
                            "rr": p.get("rr_ratio"), "price": p.get("live_price") or p.get("current_price"),
                            "btc_aligned": p.get("btc_aligned"), "higher_tf": p.get("htf_dir")}
                           for p in d["picks"]],
        "close_day": d.get("close_day"),
        # every other coin scanned at the 1D close and why it was not a pick
        "not_picked_1d": d.get("close_rejected") or {},
        "open_positions": pos, "waiting_to_fill": pend,
        "recent_closed": [{"coin": r.get("coin"), "direction": r.get("direction"), "entry": r.get("fill_px") or r.get("entry"),
                           "exit": r.get("exit_px"), "pnl_usd": r.get("pnl_usd"), "r": r.get("r_mult"),
                           "reason": r.get("reason"), "closed": iso(r.get("closed_ms"))} for r in closed],
        "record": _h1.record(book) if book else None,
        "last_run_skipped": ((d["last"] or {}).get("skipped") if isinstance(d["last"], dict) else None),
    }
    coins = {}
    for sym in _aa.coins_in(question, list(SYMBOLS), _iv.NAMES):
        try:
            a = get_analysis(sym, "1D")
            sig = a.get("signal") or {}
            import pattern_align as _pa
            pa = _pa.summarize({tf: _with_tracked_patterns(sym, tf, get_analysis(sym, tf)) for tf in _pa.TFS})
            side = "bullish_reasons" if sig.get("direction") == "LONG" else "bearish_reasons"
            coins[sym] = {"price": a.get("price") or a.get("live_price"),
                          "signal_1d": {"direction": sig.get("direction"), "strength": sig.get("strength", sig.get("score")),
                                        "entry": sig.get("entry"), "stop": sig.get("sl"),
                                        "targets": sig.get("tp_targets"), "rr": sig.get("rr_ratio"),
                                        "reasons": [str(x)[:110] for x in (sig.get(side) or [])[:4]]},
                          "close_1d": (d.get("close_rejected") or {}).get(sym)
                          or ("picked" if any(p.get("symbol") == sym for p in d["picks"]) else None),
                          "pattern_alignment": pa["verdict"]["text"],
                          "patterns": [f"{x['tf']} {x['name']} {x['direction']} {x['status']}" for x in pa["patterns"]][:6]}
        except Exception:
            coins[sym] = {"error": "analysis unavailable"}
    if coins:
        snap["coins_asked_about"] = coins
    return snap


@app.post("/api/ask")
def api_ask():
    """Ask CryptoStarsSpace (ask_assistant): {question, history?} -> {answer}.
    Answers only from the app's own data. Same access as the live book."""
    b, err = _book_for_request("mainnet")
    if err:
        return err
    import ask_assistant as _aa
    import insight_voice as _iv
    body = request.get_json(silent=True) or {}
    q = str(body.get("question") or "").strip()
    if not q:
        return jsonify({"error": "Ask a question"}), 400
    if not _aa.configured():
        return jsonify({"error": "ANTHROPIC_API_KEY is not set on the server", "error_code": "ASK_NOT_CONFIGURED"}), 503
    try:
        ans = _aa.answer(q[:_aa.MAX_Q], _ask_snapshot(b, q), _aa.clean_history(body.get("history")))
    except Exception as exc:
        app.logger.warning("ask failed: %s", type(exc).__name__)
        return jsonify({"error": "The assistant could not answer right now - try again", "error_code": "ASK_FAILED"}), 502
    return jsonify({"answer": ans, "tts": "elevenlabs" if _iv.tts_configured() else "phone"})


@app.get("/api/ask/context")
def api_ask_context():
    """Private mode: the data a question is answered from, as compact text for
    the open model running in the owner's browser (ask_assistant.compact_context).
    No AI service is called here. Same access as the live book."""
    b, err = _book_for_request("mainnet")
    if err:
        return err
    import ask_assistant as _aa
    q = str(request.args.get("q") or "")[:_aa.MAX_Q]
    return jsonify({"system": _aa.SYSTEM_SMALL, "context": _aa.compact_context(_ask_snapshot(b, q))})


@app.post("/api/speak")
def api_speak():
    """{text} -> MP3 from ElevenLabs (insight_voice.tts) for an Ask answer.
    204 when no voice is configured (the page then uses the phone's voice)."""
    b, err = _book_for_request("mainnet")
    if err:
        return err
    import insight_voice as _iv
    text = str((request.get_json(silent=True) or {}).get("text") or "").strip()[:_iv.MAX_CHARS]
    if not text or not _iv.tts_configured():
        return ("", 204)
    try:
        return Response(_iv.tts(text), mimetype="audio/mpeg", headers={"Cache-Control": "no-store"})
    except Exception:
        app.logger.warning("speak tts failed")
        return ("", 204)


@app.get("/api/hl/1d/live")
def api_hl_1d_live():
    """The book's account on Hyperliquid right now (?net=): balance, open
    positions with mark / stop / targets / liquidation, and closed round trips
    (?days=, default 90). Read-only. Same access as /api/hl/1d."""
    b, err = _book_for_request(request.args.get("net"))
    if err:
        return err
    import hl_account as _ha
    net = b["net"]
    if not b["address"]:
        return jsonify({"configured": False, "network": net})
    days = _int_arg("days", 90, 1, 365)
    try:
        with _ha.using(b["address"], b["key"] or "", b["tag"]):
            d = _ha.positions_detail(env=net, days=days)
            try:                                         # USDC can sit in SPOT, not perps
                sd = _ha.spot_usdc_detail(env=net)
            except Exception:
                sd = {"total": None, "hold": 0.0}
        bal = _ha.balance_view(d.get("account_value_usd"), d.get("withdrawable_usd"), sd["total"], sd["hold"],
                               perps_used=d.get("total_margin_used_usd"))
        return jsonify({**d, "spot_usdc": sd["total"], "spot_hold": sd["hold"], "balance": bal, "network": net})
    except Exception:
        app.logger.exception("hl 1d live read failed")
        return jsonify({"ok": False, "error": "Hyperliquid read failed", "network": net}), 502


@app.get("/api/hl/1d/reconcile")
def api_hl_1d_reconcile():
    """READ-ONLY reconciliation of a 1D book against its Hyperliquid account
    (?net=testnet|mainnet, ?days= of fills, default 14): position sizes vs the
    book, entry fills and reductions, duplicate entries (and whether they share
    one client order id), stop coverage, take-profit integrity, orphans, margin.
    Same access as /api/hl/1d. Places, cancels and writes NOTHING; anything it
    could not read is listed under "unavailable", never shown as empty."""
    b, err = _book_for_request(request.args.get("net"))
    if err:
        return err
    import hl_account as _ha
    import hl_reconcile as _rc
    net = b["net"]
    now_ms = int(time.time() * 1000)
    days = _int_arg("days", 14, 1, 60)
    unavailable, book = [], {}
    try:
        import kv as _kv
        raw = _kv.get_strict(b["kv"])
        book = {} if raw is None else json.loads(raw)
        if not isinstance(book, dict):
            raise ValueError("book")
    except Exception:
        unavailable.append("book")
        book = {}
    if not b["address"]:
        return jsonify({"configured": False, "network": net})
    state = orders = fills = mids = hist = None
    with _ha.using(b["address"], b["key"] or "", b["tag"]):
        addr = _ha.account_address()
        reads = {
            "positions": lambda: _ha._post_info({"type": "clearinghouseState", "user": addr}, env=net),
            "orders": lambda: _ha._post_info({"type": "frontendOpenOrders", "user": addr}, env=net),
            "fills": lambda: _ha.fills_paged(addr, now_ms - days * 86_400_000, env=net),
            "mids": lambda: _ha.all_mids(env=net),
            "order_history": lambda: _ha._post_info({"type": "historicalOrders", "user": addr}, env=net),
            "spot": lambda: _ha.spot_usdc_detail(env=net),
        }
        got = {}
        for name, fn in reads.items():
            try:
                got[name] = fn()
            except Exception:
                got[name] = None
                unavailable.append(name)
        state, orders, fills, mids, hist = (got["positions"], got["orders"], got["fills"], got["mids"],
                                            got["order_history"])
    if orders is not None and not isinstance(orders, list):
        orders = None
        unavailable.append("orders")
    rep = _rc.reconcile(net, book, state, orders, fills, mids, hist, now_ms=now_ms, unavailable=unavailable,
                        spot=got.get("spot"))
    rep.update(account_masked=_ha._mask(b["address"]), fills_days=days, read_only=True,
               last_pass=_hl_1d_last(spec=b), safety_guard=bool(getattr(__import__("hl_1d"), "safety_guard_on", lambda: False)()))
    return jsonify(rep)


@app.post("/api/hl/1d/reduce-to-record")
def api_hl_1d_reduce_to_record():
    """TESTNET ONLY, admin: cut one coin's position back to the size the 1D
    book recorded (a duplicate entry), owner-approved Dec 16 2026 for GRAM.
    JSON {"net": "testnet", "coin": "GRAM", "dry_run": true|false,
    "confirm": "GRAM", "expect_excess": <from the dry run>}. A dry run (the
    default) only returns the plan (hl_reconcile.reduce_plan). Executing needs
    confirm == coin and the dry run's excess, runs under the book's pass lock,
    re-reads the account, then: a reduce-only market close of the excess; if
    that filled, cancels the resting take-profit LIMIT orders on the coin and
    resets the record's target retries so the bot re-places TP1/TP2 for the
    recorded size. Stops are never touched. Mainnet is refused."""
    body = request.get_json(silent=True) or {}
    import hl_1d as _h1
    net = _h1._net(body.get("net"))
    if net != "testnet":
        return jsonify({"error": "testnet only", "error_code": "TESTNET_ONLY"}), 403
    b, err = _book_for_request(net)
    if err:
        return err
    coin = str(body.get("coin") or "").strip()
    if not coin or not b["address"]:
        return jsonify({"error": "coin and a configured testnet account are required"}), 400
    import hl_account as _ha
    import hl_exchange as _he
    import hl_execution as _hx
    import hl_reconcile as _rc
    import kv as _kv

    def read():
        raw = _kv.get_strict(b["kv"])
        book = {} if raw is None else json.loads(raw)
        with _ha.using(b["address"], b["key"] or "", b["tag"]):
            addr = _ha.account_address()
            st = _ha._post_info({"type": "clearinghouseState", "user": addr}, env=net)
            od = _ha._post_info({"type": "frontendOpenOrders", "user": addr}, env=net)
        return book, st, od

    dry = body.get("dry_run", True) is not False
    if dry:
        try:
            book, st, od = read()
        except Exception as exc:
            return jsonify({"ok": False, "reason": f"read failed ({type(exc).__name__})"}), 502
        return jsonify({**_rc.reduce_plan(book, st, od, coin), "dry_run": True})
    if str(body.get("confirm") or "") != coin:
        return jsonify({"error": "type the coin name to confirm", "error_code": "CONFIRM"}), 400
    lock = f"{b['kv']}:pass_lock"
    try:
        if not _kv.claim_durable(lock, ttl_seconds=HL1D_PASS_LOCK_S):
            return jsonify({"ok": False, "reason": "the bot is running a pass - try again in a minute"}), 409
    except Exception:
        return jsonify({"ok": False, "reason": "database unavailable - nothing done"}), 503
    try:
        try:
            book, st, od = read()
        except Exception as exc:
            return jsonify({"ok": False, "reason": f"read failed ({type(exc).__name__}) - nothing done"}), 502
        plan = _rc.reduce_plan(book, st, od, coin)
        if not plan["ok"]:
            return jsonify({**plan, "done": False}), 409
        try:
            expect = float(body.get("expect_excess"))
        except (TypeError, ValueError):
            expect = None
        if expect is None or abs(expect - plan["excess"]) > 10 ** -plan["sz_decimals"] / 2:
            return jsonify({**plan, "done": False, "reason": "the position changed since the dry run - review again"}), 409
        out = {**plan, "dry_run": False}
        cloid = _hx.client_order_id(f"1d-reduce:{plan['signal_id']}", "reduce", f"{plan['excess']:g}")
        with _ha.using(b["address"], b["key"] or "", b["tag"]):
            try:
                resp = _he.send_market_reduce(plan["coin"], plan["excess"], cloid, net)
                outcome, detail = _h1._tp1_order_outcome(resp, stop=False, requested=plan["excess"])
            except Exception as exc:
                outcome, detail = "unknown", type(exc).__name__
            out["reduce"] = {"outcome": outcome, "detail": str(detail)}
            if outcome not in ("filled", "partial"):
                out["done"] = False
                out["reason"] = "the reduce was not confirmed filled - take-profits left as they were; check the page"
                return jsonify(out), 502
            cancelled = []
            for oid in plan["cancel_oids"]:
                try:
                    ok, why = _he.action_ok(_he.cancel_order(plan["coin"], oid, net))
                except Exception as exc:
                    ok, why = False, type(exc).__name__
                cancelled.append({"oid": oid, "ok": ok, "detail": why})
            out["cancelled"] = cancelled
        r = book.get(plan["signal_id"]) or {}
        r.pop("tp_retry_ms", None)
        r.update(tp_tries={}, tps_ok=False,
                 reduced_to_record={"ms": int(time.time() * 1000), "excess": plan["excess"],
                                    "outcome": outcome, "cancelled": sum(1 for c in cancelled if c["ok"])})
        book[plan["signal_id"]] = r
        _kv.set_value(b["kv"], json.dumps(_h1.trim(book)), ttl_seconds=HL1D_TTL)
        try:
            saved = json.loads(_kv.get_strict(b["kv"]) or "{}").get(plan["signal_id"], {}).get("reduced_to_record")
        except Exception:
            saved = None
        out["book_saved"] = bool(saved)
        out["done"] = True
        return jsonify(out)
    finally:
        try:
            _kv.release(lock)
        except Exception:
            pass


# ── Auto-tune (auto_tune.py): testnet first; mainnet only with HL_AUTO_TUNE_MAINNET ──
AUTOTUNE_STATE, AUTOTUNE_VERDICT = "hl:autotune:state", "hl:autotune:verdict"


def _autotune_on() -> bool:
    return os.getenv("HL_AUTO_TUNE", "").strip().lower() in ("1", "true", "yes", "on")


def _autotune_mainnet() -> bool:
    return os.getenv("HL_AUTO_TUNE_MAINNET", "").strip().lower() in ("1", "true", "yes", "on")


def _autotune_state():
    import auto_tune as _at
    import kv as _kv
    try:
        st = json.loads(_kv.get_strict(AUTOTUNE_STATE) or "null")
    except Exception:
        return None                                      # unreadable: no overrides (env settings)
    return st if isinstance(st, dict) else _at.empty_state()


def _autotune_inputs():
    """Both Vercel books and their drift alarms, for the daily check."""
    import hl_1d as _h1
    books, drift = {}, {}
    for net in ("testnet", "mainnet"):
        try:
            b = _env_book(net)
            books[net] = _kv_book(b["kv"])
            drift[net] = bool(_h1.drift(books[net], _book_resumed_ms(b)).get("tripped"))
        except Exception:
            books[net], drift[net] = {}, False
    return books, drift


def _autotune_save_and_say(state, actions):
    import kv as _kv
    _kv.set_value(AUTOTUNE_STATE, json.dumps(state), ttl_seconds=3650 * 86_400)
    for a in actions:
        if a.get("kind") in ("no_change",):
            continue
        try:
            _scalp_private(f"🧪 Auto-tune · {a['text']}")
        except Exception:
            pass


def _autotune_promotion_verdict():
    """Only the shared store's latest readable verdict can promote to mainnet."""
    import kv as _kv
    try:
        verdict = json.loads(_kv.get_strict(AUTOTUNE_VERDICT) or "{}")
    except Exception:
        return {}
    return verdict if isinstance(verdict, dict) else {}


def _autotune_daily(now_ms):
    """Once per UTC day (from the testnet pass): reverts, the mainnet schedule,
    promotion at the weekly / monthly close. Never raises."""
    try:
        import auto_tune as _at
        import kv as _kv
        t = datetime.fromtimestamp(now_ms / 1000, timezone.utc)
        if t.hour != 0 or not 10 <= t.minute < 30:      # once a day, after the daily close
            return
        day = t.strftime("%Y-%m-%d")
        if not _kv.claim_once(f"hl:autotune:tick:{day}", ttl_seconds=3 * 86_400):
            return
        state = _autotune_state()
        if state is None:
            return
        verdict = _autotune_promotion_verdict()
        books, drift = _autotune_inputs()
        acts = _at.tick(state, books, drift, verdict, now_ms, enabled=True, mainnet_allowed=_autotune_mainnet())
        if acts:
            _autotune_save_and_say(state, acts)
    except Exception:
        app.logger.exception("auto-tune daily check failed")


@app.post("/api/hl/autotune/verdict")
def api_autotune_verdict():
    """The weekly replay's verdict (GitHub Actions, auto_tune.py --post). Server
    token only. Stores it, maybe starts a TESTNET change (HL_AUTO_TUNE=1), runs
    the daily check, and tells the owner's private Telegram."""
    if not _server_token_ok():
        return jsonify({"error": "unauthorized"}), 401
    import auto_tune as _at
    import kv as _kv
    verdict = request.get_json(silent=True) or {}
    if not isinstance(verdict.get("pairs"), list):
        return jsonify({"error": "bad verdict"}), 400
    now_ms = int(time.time() * 1000)
    verdict["received_ms"] = now_ms
    _kv.set_value(AUTOTUNE_VERDICT, json.dumps(verdict), ttl_seconds=60 * 86_400)
    state = _autotune_state()
    if state is None:
        return jsonify({"ok": False, "reason": "auto-tune state unreadable - nothing changed"}), 503
    acts = _at.on_verdict(state, verdict, now_ms, enabled=_autotune_on())
    if _autotune_on():
        books, drift = _autotune_inputs()
        saved_verdict = _autotune_promotion_verdict()
        acts += _at.tick(state, books, drift, saved_verdict if saved_verdict == verdict else {}, now_ms,
                         enabled=True, mainnet_allowed=_autotune_mainnet())
    try:
        _scalp_private(_at.render(verdict))
    except Exception:
        pass
    _autotune_save_and_say(state, acts)
    return jsonify({"ok": True, "actions": acts, "settings": {n: _at.settings(state, n) for n in ("testnet", "mainnet")}})


@app.get("/api/hl/autotune")
def api_autotune():
    """Admin: the active tuned settings per network, the change history, the
    pending mainnet step and the latest weekly verdict's passing pairs."""
    guard = _require_hl_admin()
    if guard:
        return guard
    import auto_tune as _at
    import kv as _kv
    state = _autotune_state()
    try:
        verdict = json.loads(_kv.get_value(AUTOTUNE_VERDICT) or "{}")
    except Exception:
        verdict = {}
    return jsonify({"enabled": _autotune_on(), "mainnet_allowed": _autotune_mainnet(),
                    "state_readable": state is not None,
                    "settings": {n: _at.settings(state, n) for n in ("testnet", "mainnet")},
                    "changes": (state or {}).get("changes", [])[-20:], "pending": (state or {}).get("pending"),
                    "verdict": {"received_ms": verdict.get("received_ms"), "n_signals": verdict.get("n_signals"),
                                "passing": [p for p in verdict.get("pairs") or [] if p.get("pass")]},
                    "menu": _at.MENU})


@app.get("/api/hl/1d/check")
def api_hl_1d_check():
    """PRE-FLIGHT for a 1D book (?net=), read-only - nothing is signed or sent:
    the switches, the agent key (valid, and approved for the account), the
    balances the book sees, the market data, and a DRY RUN of today's picks
    (what it would place, at what size / margin, or why it would skip) as if
    trading were ON. Same access as /api/hl/1d."""
    b, err = _book_for_request(request.args.get("net"))
    if err:
        return err
    import copy
    import hl_1d as _h1
    import hl_account as _ha
    import hl_meta as _hm
    net = b["net"]
    out = {"network": net, "gate": b["gate"], "checks": []}

    def check(name, ok, detail=""):
        out["checks"].append({"name": name, "ok": ok, "detail": detail})

    g = out["gate"]
    check("Switches and settings", g["ok"], "; ".join(g["reasons"]) or f"mode {g['mode']}")
    addr, key = b["address"], b["key"]
    agent = None
    if key:
        try:
            from eth_account import Account
            agent = Account.from_key(key).address
            check("Agent key is a valid private key", True, f"agent {_ha._mask(agent)}")
        except Exception:
            check("Agent key is a valid private key", False, "could not read the key - check it in Vercel")
    if agent and addr:
        if agent.lower() == addr.lower():
            check("Agent key is an API wallet (cannot withdraw)", False,
                  "this is the wallet's OWN key - it can withdraw; use an API wallet from Hyperliquid -> More -> API")
        else:
            try:
                agents = _ha._post_info({"type": "extraAgents", "user": addr}, env=net) or []
                names = {str(x.get("address") or "").lower(): x for x in agents if isinstance(x, dict)}
                hit = names.get(agent.lower())
                if hit:
                    vu = hit.get("validUntil")
                    exp = (f" · valid until {datetime.fromtimestamp(int(vu) / 1000, timezone.utc):%Y-%m-%d}"
                           if vu else "")
                    check("Agent key is approved for this account", True, f"name '{hit.get('name') or ''}'{exp}")
                    if vu and int(vu) - time.time() * 1000 < 7 * 86_400_000:
                        check("Agent approval does not expire soon", False, "expires within 7 days - renew it")
                else:
                    check("Agent key is approved for this account", False,
                          f"{_ha._mask(agent)} is not an approved API wallet of {_ha._mask(addr)} on {net} - "
                          f"approve it in Hyperliquid -> More -> API (on {net}), or the address is a different wallet")
            except Exception as exc:
                check("Agent key is approved for this account", None, f"could not check ({type(exc).__name__})")
    paused = _book_paused(b)
    out["paused"] = paused
    try:
        import kv as _kv
        pr = _kv.probe(b["kv"])
    except Exception as exc:
        pr = {"configured": True, "ok": False, "error": type(exc).__name__}
    out["kv"] = pr
    if not pr.get("configured"):
        check("Database (KV) works", None, "KV is not configured - local file only (not for Vercel)")
    elif pr.get("ok"):
        check("Database (KV) works", True, f"write + read back in {pr.get('ms')} ms · book "
              + ("found" if pr.get("key_found") else "NOT found - empty or a different database"))
    else:
        check("Database (KV) works", False, f"{pr.get('error')} - the 1D book cannot be read, so the bot "
              "skips its passes (stops and targets stay on Hyperliquid)")
    check("Dashboard state", True, "trading OFF - press Turn trading ON to start" if paused else "trading ON")
    if not addr:
        return jsonify(out)
    now_ms = int(time.time() * 1000)
    try:
        with _ha.using(addr, key or "", b["tag"]):
            st = _ha.account_state(env=net)
            try:
                sd = _ha.spot_usdc_detail(env=net)
            except Exception:
                sd = {"total": None, "hold": 0.0}
            perps, spot = st.get("account_value_usd"), sd["total"]
            bal = _ha.balance_view(perps, st.get("withdrawable_usd"), spot, sd["hold"],
                                   perps_used=st.get("total_margin_used_usd"))
            out["balance"] = {"perps_usd": perps, "spot_usdc": spot, **bal}
            check("Account has USDC", bal["total_usd"] > 0,
                  f"total ${bal['total_usd']:,.2f} · in orders / positions ${bal['in_use_usd']:,.2f} · "
                  f"free ${bal['free_usd']:,.2f}"
                  + (" (unified account)" if bal["unified"] else
                     f" (perps ${perps or 0:,.2f} + spot ${spot or 0:,.2f})"))
            table = _hm.asset_table(env=net)
            check("Hyperliquid market data", bool(table), f"{len(table or {})} perp markets on {net}")
            # the dry run: today's picks through the real step, with every send faked
            picks = list((_close_load(close_publish.close_key(datetime.fromtimestamp(now_ms / 1000, timezone.utc)),
                                      close_publish.DAILY) or {}).get("recs") or [])
            book = copy.deepcopy(_kv_book(b["kv"]))
            io = _h1.real_io(status_fn=_hl_1d_status_fn(), net=net)
            sent = []
            io.place = lambda coin, is_buy, size, px, sl, tp, cl, lev: sent.append(coin) or {"state": "resting"}
            io.tp = io.cancel = io.close = lambda *a, **k: {"status": "ok"}
            io.cancel_exits = lambda coin: None
            # The dry run must never consume a live entry or TP claim.
            io.claim = io.claim_strict = lambda sid: True
            io.claim_tp1_watch = lambda sid, intent: True
            io.reduce = io.be_stop = lambda *a, **k: {"status": "ok"}
            io.release = lambda sid: None
            conf = b["conf"]
            cap = _h1.test_cap(book)["cap"] if g["mode"] == "test" else None
            block = _h1.new_trades_block(book, now_ms, net=net, paused=False, conf=conf,
                                         drift_since=_book_resumed_ms(b))
            res = _h1.step(book, picks, io=io, now_ms=now_ms, conf=conf, max_new=0 if block else cap)
            out["dry_run"] = {"picks": [f"{p.get('symbol')} {p.get('direction')}" for p in picks],
                              "would_place": [{"coin": r["coin"], "direction": r["direction"], "entry": r["entry"],
                                               "sl": r["sl"], "notional_usd": r["notional_usd"],
                                               "margin_usd": round(r["notional_usd"] / r["leverage"], 2),
                                               "leverage": r["leverage"], "risk_usd": r["risk_usd"]}
                                              for r in res["placed"]],
                              "skipped": res["skipped"], "errors": res["errors"], "blocked": block,
                              "test_mode_cap": cap}
    except Exception as exc:
        app.logger.exception("hl 1d check failed")
        check("Read the account on Hyperliquid", False, type(exc).__name__)
    oks = [c["ok"] for c in out["checks"]]
    out["ready"] = all(x is not False for x in oks)
    return jsonify(out)


def _hl_1d_body():
    body = request.get_json(silent=True) or {}
    b, err = _book_for_request(body.get("net"))
    return body, b, err


@app.post("/api/hl/1d/pause")
def api_hl_1d_pause():
    """Pause / resume NEW trades on a 1D book ({"net", "paused": bool}).
    Open trades are still followed (stops, targets, 7-day close). Same access
    as /api/hl/1d: a superadmin switches only their own book."""
    body, b, err = _hl_1d_body()
    if err:
        return err
    net = b["net"]
    paused = bool(body.get("paused"))
    try:
        import kv as _kv
        _kv.set_value(b["kv"] + ":paused", "1" if paused else "0", ttl_seconds=365 * 86_400)
        if not paused:                                   # turning ON restarts the drift alarm's count
            _kv.set_value(b["kv"] + ":resumed_ms", str(int(time.time() * 1000)), ttl_seconds=365 * 86_400)
    except Exception:
        return jsonify({"ok": False, "error": "could not save"}), 503
    if b["alerts"]:
        _scalp_private(f"{'⏹' if paused else '▶️'} 1D {net} book: trading turned {'OFF' if paused else 'ON'} "
                       f"from the dashboard (new trades {'stopped' if paused else 'allowed'}; open trades stay managed)")
    return jsonify({"ok": True, "net": net, "paused": paused})


@app.post("/api/hl/1d/close")
def api_hl_1d_close():
    """Close one coin's position on a 1D book at market ({"net", "coin"}) and
    cancel its stop / targets. Same access as /api/hl/1d (a superadmin closes
    only in their own account); mainnet needs HL_ALLOW_MAINNET."""
    import hl_1d as _h1
    import hl_account as _ha
    import hl_exchange as _he
    import hl_execution as _hx
    body, b, err = _hl_1d_body()
    if err:
        return err
    net = b["net"]
    coin = str(body.get("coin") or "").strip().upper()
    if not coin or not coin.replace("-", "").isalnum() or len(coin) > 20:
        return jsonify({"ok": False, "error": "bad coin"}), 400
    if net == "mainnet" and not _h1._flag("HL_ALLOW_MAINNET"):
        return jsonify({"ok": False, "error": "HL_ALLOW_MAINNET is off"}), 403
    if not (b["address"] and b["key"]):
        return jsonify({"ok": False, "error": "the account is not set"}), 409
    now_ms = int(time.time() * 1000)
    try:
        with _hl_execute_lock, _ha.using(b["address"], b["key"], b["tag"]):
            pos = {str(p.get("coin") or "").upper() for p in
                   (_ha.account_state(env=net).get("open_positions") or [])}
            if coin not in pos:
                return jsonify({"ok": False, "error": f"no open {coin} position"}), 404
            io = _h1.real_io(status_fn=lambda sid: None, net=net)
            book = _kv_book(b["kv"])
            mine = [r for r in book.values() if _h1._ckey(r.get("coin")) == coin
                    and r.get("state") in ("open", "pending")]
            # Evaluate every record, not a short-circuiting generator.
            entries_gone = all([_h1.cancel_entry_rest(r, io) for r in mine])
            if not entries_gone:
                # Persist the unresolved entry before the market close so a
                # partial close or failed response still leaves a retryable record.
                import kv as _kv
                try:
                    _kv.set_value(b["kv"], json.dumps(_h1.trim(book)), ttl_seconds=HL1D_TTL)
                except Exception:
                    app.logger.warning("could not save pending 1d entry cleanup")
            ok, detail = _he.order_accepted(_he.send_market_close(
                coin, _hx.client_order_id(f"1dclose:{coin}", "close", str(now_ms)), net))
            if not ok:
                return jsonify({"ok": False, "error": str(detail)[:160]}), 502
            if not io.confirm_flat(coin):
                # immediate-or-cancel on a thin book: part is still open - its stop stays
                return jsonify({"ok": False, "error": "the market close filled only part of the position - "
                                                      "its stop is kept; try again"}), 409
            if not entries_gone:
                # A flat position is not a completed cleanup while its entry
                # is still live or unknown. Preserve the active book/stop.
                return jsonify({"ok": False, "error": "position flat but entry cancellation not confirmed - "
                                                      "record and protection retained"}), 409
            io.cancel_exits(coin)
            for r in mine:
                r.update(state="closed", closed_ms=now_ms, reason="closed from the dashboard")
            import kv as _kv
            _kv.set_value(b["kv"], json.dumps(_h1.trim(book)), ttl_seconds=HL1D_TTL)
    except Exception as exc:
        app.logger.exception("hl 1d close failed")
        return jsonify({"ok": False, "error": type(exc).__name__}), 502
    if b["alerts"]:
        _scalp_private(f"✋ 1D {net} book: {coin} closed at market from the dashboard")
    return jsonify({"ok": True, "net": net, "coin": coin})


# How far back the every-minute manager looks for fully-closed trades to alert
# on. Each trade is alerted once (deduped), so this only bounds the catch-up
# after an outage, and what the first run after a deploy reports.
CLOSED_ALERT_LOOKBACK_H = 3


def _alert_manager_pass(out):
    """Private alerts after a manager pass: stop moved / remainder closed /
    failures, plus any trade that fully closed recently. Never raises."""
    try:
        import ops_alerts
        if not ops_alerts.chat_id() or not (out or {}).get("ran"):
            return
        ops_alerts.notify_manager(out.get("results") or [])
        import hl_account as _hl
        now_ms = int(time.time() * 1000)
        fills = _hl._post_info({"type": "userFillsByTime", "user": _hl.account_address(),
                                "startTime": now_ms - 14 * 86_400_000}) or []
        ops_alerts.notify_closed(
            _hl.closed_trades(fills, now_ms, CLOSED_ALERT_LOOKBACK_H / 24))
    except Exception:
        app.logger.exception("manager alerts failed")


# How close an HL trade's open or close must be to the scalp book's record of
# it (same coin and side) to be that scalp. The book acts on the 15-minute
# run, and records a stop or target hit by HL at the next run.
_SCALP_MATCH_MS = 20 * 60_000


def _scalp_match(t, rows):
    """The scalp_trades row that is this closed HL trade, or None. Matched on
    coin and side, then on the nearer of the open times or the close times."""
    coin = str(t.get("coin") or "").upper()
    side = "LONG" if t.get("side") == "long" else "SHORT"
    best = None
    for r in rows:
        if r["symbol"] != coin or r["direction"] != side:
            continue
        gaps = [abs(a - b) for a, b in ((t.get("closed_at"), r["closed_ms"]),
                                        (t.get("opened_at"), r["opened_ms"]),
                                        (t.get("opened_at"), r["placed_ms"])) if a and b]
        gap = min(gaps) if gaps else None
        if gap is not None and gap <= _SCALP_MATCH_MS and (best is None or gap < best[0]):
            best = (gap, r)
    return best[1] if best else None


def _tag_hl_closed(trades, days) -> None:
    """Which book each closed HL trade came from: a 15m scalp (with its exit
    reason) when the scalp book's record matches it, else the 4H book. With
    the 4H auto-exec switched off the scalp book is the only thing trading,
    so an unmatched trade is still a scalp (its exit reason just unknown).
    In place; best-effort, never raises."""
    def _ms(v):
        try:
            return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp() * 1000
        except (TypeError, ValueError):
            return None
    try:
        import scalp_store as _ss
        raw = _ss.recent(_deploy_env(), days=int(days) + 2, limit=2000)
    except Exception:
        raw = []
    rows = [{"symbol": str(r.get("symbol") or "").upper(),
             "direction": str(r.get("direction") or "").upper(),
             "closed_ms": _ms(r.get("closed_at")), "opened_ms": _ms(r.get("filled_at")),
             "placed_ms": _ms(r.get("placed_at")), "exit_reason": r.get("exit_reason")}
            for r in raw if r.get("status") in ("CLOSED", "OPEN")]
    try:
        import hl_autoexec
        four_h = hl_autoexec.is_auto_enabled()
    except Exception:
        four_h = True
    for t in trades:
        m = _scalp_match(t, rows)
        if m:
            t["book"] = "15m scalp"
            t["exit_reason"] = m.get("exit_reason")
        else:
            t["book"] = "4H" if four_h else "15m scalp"


@app.get("/api/hl/positions")
def api_hl_positions():
    """Open positions with live mark, stop-loss, take-profit, P&L and R:R for the
    dashboard's positions table. Admin-only (HL token or an admin session), like
    /api/hl/account; read-only."""
    guard = _require_hl_admin()
    if guard:
        return guard
    import hl_account as _hl
    if not _hl.configured():
        return jsonify({"ok": False, "configured": False,
                        "error_code": "HL_NOT_CONFIGURED"}), 503
    days = None
    if request.args.get("days"):
        days = _int_arg("days", 3, 1, _hl.MAX_CLOSED_DAYS)
    try:
        out = _hl.positions_detail(days=days)
        _tag_hl_closed(out.get("closed_trades") or [], days or out.get("closed_days") or 3)
        return jsonify({"ok": True, **out})
    except Exception:
        app.logger.exception("hyperliquid positions read failed")
        return jsonify({"ok": False, "error_code": "HL_READ_FAILED",
                        "error": "Hyperliquid positions read failed"}), 502


# PUBLIC connection status — a safe summary the dashboard (or a browser) can read
# without the internal secret. Account state is already public on-chain; the
# balance figure is shown only on testnet (redacted on mainnet). Cached briefly
# so public traffic cannot hammer the upstream Hyperliquid info endpoint.
_hl_status_cache: Dict = {"ts": 0.0, "data": None}
_hl_status_lock  = _threading.Lock()
_HL_STATUS_TTL   = 20

@app.get("/api/hl/status")
def api_hl_status():
    import hl_account as _hl
    # Single-flight: hold the lock across the refresh (double-checked), so a
    # burst of concurrent misses on a cold / just-expired cache makes ONE
    # upstream call — the rest wait and read the value it stored, instead of all
    # stampeding Hyperliquid. public_status never raises and is bounded by its
    # own timeout, so the wait is short.
    with _hl_status_lock:
        if _hl_status_cache["data"] is None or \
                time.time() - _hl_status_cache["ts"] >= _HL_STATUS_TTL:
            _hl_status_cache["data"] = _hl.public_status()
            _hl_status_cache["ts"]   = time.time()
        return jsonify(_hl_status_cache["data"])


# PUBLIC perp metadata for our tradeable symbols — szDecimals, max leverage and
# the numeric asset id order payloads use. Public reference data; cached in
# hl_meta. Lets you see which symbols are even listed on Hyperliquid.
@app.get("/api/hl/meta")
def api_hl_meta():
    import hl_meta as _hm
    table = _hm.asset_table()
    ours = {}
    for sym in SCAN_SYMBOLS:
        coin = _hm.resolve_coin(sym, table)
        ours[sym] = table.get(coin) if coin else None
    return jsonify({"count": len(table), "min_order_usd": _hm.HL_MIN_ORDER_USD,
                    "symbols": ours})


# INTERNAL dry sizing preview — "if we placed this signal, what size / can we?".
# Fail-closed (it reads our collateral). Places NOTHING; pure can_place preview.
@app.get("/api/hl/plan")
def api_hl_plan():
    guard = _require_hl_admin()
    if guard:
        return guard
    import hl_meta as _hm
    symbol = (request.args.get("symbol") or "").upper()
    try:
        entry = float(request.args.get("entry") or 0)
    except (TypeError, ValueError):
        entry = 0.0
    notional = _hm._num_env("HL_TRADE_NOTIONAL_USD", 12.0)
    leverage = _hm._num_env("HL_LEVERAGE", 3.0)
    try:
        notional = float(request.args.get("notional") or notional)
        leverage = float(request.args.get("leverage") or leverage)
    except (TypeError, ValueError):
        pass
    if not symbol or entry <= 0:
        return jsonify({"ok": False, "error_code": "BAD_PARAMS",
                        "error": "symbol and a positive entry are required"}), 400
    try:
        return jsonify(_hm.plan_order(symbol, entry, notional_usd=notional,
                                      leverage=leverage))
    except Exception:
        app.logger.exception("hyperliquid plan preview failed")
        return jsonify({"ok": False, "error_code": "HL_PLAN_FAILED",
                        "error": "Hyperliquid plan preview failed"}), 502


# INTERNAL — whether live order placement is armed, and why not. Fail-closed.
# Reveals only presence booleans (never the agent key). No signer/placement path
# exists yet regardless of the switches, so this always reads live_ready:false.
@app.get("/api/hl/arm-status")
def api_hl_arm_status():
    guard = _require_hl_admin()
    if guard:
        return guard
    import hl_execution as _hx
    return jsonify(_hx.arm_status())


# INTERNAL — manually place ONE live open for a symbol (the human-in-the-loop
# first-order path). Fail-closed AND only acts when armed; still testnet-only
# unless HL_ALLOW_MAINNET. Every guard (sizing, exposure/order caps, reconcile,
# exact-once) runs in hl_exchange.open_position. A business reject returns 200
# with ok:false and the reason; only an internal error is a 5xx.
#
# Serialized by a lock so two concurrent requests on the same warm instance
# reconcile-then-place one at a time and cannot both pass the exposure cap.
# (Full cross-instance atomic reservation lands with the Phase 4b executor.)
_hl_execute_lock = _threading.Lock()

@app.post("/api/hl/execute")
def api_hl_execute():
    guard = _require_hl_admin()
    if guard:
        return guard
    import hl_exchange as _hx, hl_account as _ha
    import uuid as _uuid
    symbol = (request.args.get("symbol") or "").upper()
    direction = (request.args.get("direction") or "LONG").upper()
    # An explicit ref makes the intent idempotent (a retry no-ops); when omitted
    # each call gets a UNIQUE ref so distinct manual orders don't collide on one
    # ledger key (which would wrongly report ALREADY_PLACED until the TTL).
    ref = request.args.get("ref") or f"manual:{symbol}:{_uuid.uuid4().hex[:8]}"
    try:
        entry = float(request.args.get("entry") or 0)
        candle_ts = int(request.args.get("candle_ts") or 0)
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error_code": "BAD_PARAMS"}), 400
    if not symbol or entry <= 0 or direction not in ("LONG", "SHORT"):
        return jsonify({"ok": False, "error_code": "BAD_PARAMS",
                        "error": "symbol, positive entry, direction LONG|SHORT required"}), 400
    try:
        with _hl_execute_lock:
            acct = _ha.account_state()
            # Include spot USDC: in a unified account it is the usable perp
            # collateral (perps accountValue reads 0), so the margin check needs it.
            try:
                acct["spot_usdc_usd"] = _ha.spot_usdc()
            except Exception:
                pass
            result = _hx.open_position(
                {"symbol": symbol, "entry": entry, "direction": direction,
                 "id": ref, "candle_ts": candle_ts}, account_state=acct)
        return jsonify(result)
    except Exception:
        app.logger.exception("hyperliquid execute failed")
        return jsonify({"ok": False, "error_code": "HL_EXECUTE_FAILED",
                        "error": "Hyperliquid execute failed"}), 502


def _hl_confirmed_published(store, sver, *, limit=30):
    """The latest published slot's Confirmed-tier signals, ladder attached.

    Reads OPEN/PENDING rows of the CURRENT strategy_version (newest first),
    attaches their TP ladders, and lets hl_autoexec keep only the newest slot's
    Confirmed cohort. Scoped to this deployment's environment.
    """
    import hl_autoexec as _ax
    page = store.list_signals(
        statuses=["OPEN", "PENDING"], strategy_version=sver,
        environment=_deploy_env(), limit=limit, with_total=False)
    rows = page.get("items") or []
    store.attach_targets(rows)
    # Current slot only: never re-attempt an earlier slot's signals.
    slot_start_utc = _slot_start(datetime.now(_SGT)).astimezone(timezone.utc)
    return _ax.select_confirmed(rows, not_before=slot_start_utc)


def _hl_signal_atr(symbol):
    """ATR(14) of the symbol's CLOSED 2H candles, or None (demo/stale data, or
    a fetch error). Used only to widen the placed stop."""
    import hl_autoexec as _ax
    try:
        closed, _skip = _fetch_alert_candles(str(symbol or "").upper(), "2H")
    except Exception:
        return None
    return _ax.atr(closed) if closed else None


def _hl_auto_execute_run():
    """One auto-execute pass (see _hl_auto_execute_pass), logged per slot so
    /api/hl/decisions can say later whether it ran. Never raises."""
    out = _hl_auto_execute_pass()
    _record_hl_slot_run(out)
    return out


def _hl_auto_execute_pass():
    """Run one auto-execute pass over the latest Confirmed-tier published set.

    Returns a summary dict (never raises). Gated on the arm switch AND the
    dedicated HL_AUTO_EXECUTE switch; the per-order guards (mainnet block, caps,
    exact-once, reconcile) live in open_position. Serialised on the same lock as
    the manual endpoint so the two can never place concurrently.
    """
    import hl_autoexec as _ax, hl_account as _ha, hl_execution as _hx
    import signal_publish as _sp
    gate = _ax.gate_status()
    if not gate["ready"]:
        return {"ok": True, "ran": False, "reason": "NOT_READY", "gate": gate}
    import db as _db
    if not _db.db_configured():
        return {"ok": False, "ran": False, "reason": "DB_NOT_CONFIGURED"}
    store = _signal_store()
    rows = _hl_confirmed_published(store, _sp.strategy_version())
    signals = [_ax.to_signal(r) for r in rows]
    busy = _scalp_busy_symbols()
    if busy:                               # a scalp entry / position holds the coin
        signals = [s_ for s_ in signals if str(s_.get("symbol") or "").upper() not in busy]
    if not signals:
        return {"ok": True, "ran": True, "attempted": 0, "executed": 0,
                "reason": "NO_CONFIRMED_SIGNALS", "results": []}
    signals, skipped = _hl_low_vol_filter(signals, gate["min_strength"])
    if skipped:
        try:                               # private alert; never fatal
            import ops_alerts
            ops_alerts.notify_low_vol(skipped)
        except Exception:
            app.logger.exception("low-vol alert failed")
    signals, against, _wk = _hl_weekly_lean_filter(signals)
    if against:
        try:                               # private alert; never fatal
            import ops_alerts
            ops_alerts.notify_against_lean(against)
        except Exception:
            app.logger.exception("weekly-lean alert failed")
    low_vol, skipped = skipped, skipped + against
    if not signals:
        _record_hl_signal_runs([], [], skipped)
        return {"ok": True, "ran": True, "attempted": 0, "executed": 0,
                "reason": ("LOW_VOLATILITY" if not against else
                           "AGAINST_WEEKLY_LEAN" if not low_vol else "FILTERED"),
                "results": [], "skipped_low_vol": low_vol, "skipped_weekly_lean": against}
    if _ax.stop_atr_add() > 0:
        # v54: the placed stop sits HL_STOP_ATR_ADD x ATR(14, 2H) beyond the
        # signal's. No usable 2H data → the signal's own stop (never none).
        for s_ in signals:
            s_["atr"] = _hl_signal_atr(s_.get("symbol"))
    with _hl_execute_lock:
        acct = _ha.account_state()
        try:
            acct["spot_usdc_usd"] = _ha.spot_usdc()
        except Exception:
            pass
        scalp_coins = set(_scalp_records())
        if scalp_coins:                    # the scalp book has its own exposure cap
            acct["open_positions"] = [p for p in acct.get("open_positions") or []
                                      if str(p.get("coin")) not in scalp_coins]
        try:                               # leftover exits of closed trades
            open_orders = _ha._post_info({"type": "frontendOpenOrders",
                                          "user": _ha.account_address()}) or []
        except Exception:
            open_orders = None             # the position manager still cleans up
        capture, events = None, []
        if os.getenv("HL_TESTNET_CAPTURE_SCOPE") and _ha._env() == "testnet":
            from published_order_recorder import prepare
            capture = prepare(acct, _ha.account_address(), events)
        try:
            out = _ax.execute(signals, account_state=acct, open_orders=open_orders,
                              **({"capture": capture} if capture else {}))
        finally:
            if events:
                from published_order_recorder import flush
                flush(events)
    _record_hl_signal_runs(signals, out.get("results") or [], skipped)
    try:                                   # private trade/problem alerts; never fatal
        import ops_alerts
        ops_alerts.notify_execution(signals, out)
    except Exception:
        app.logger.exception("trade alert failed")
    out["ok"] = True
    out["ran"] = True
    out["min_strength"] = gate["min_strength"]
    if low_vol:
        out["skipped_low_vol"] = low_vol
    if against:
        out["skipped_weekly_lean"] = against
    overridden = [s_ for s_ in signals if s_.get("lean_override")]
    if overridden:
        # Strong enough to trade against the strong weekly lean (soft v57).
        out["weekly_lean_overridden"] = [
            f"{s_.get('symbol')} {s_.get('direction')} {s_.get('confidence_score')}"
            for s_ in overridden]
    return out


# v57 (HL only): skip a signal that points against a STRONG weekly market
# lean (the 8 AM update's 1W lean, |score| >= 0.3: about a third of days). On
# the live HL book this lifted Jan-May $13.32 -> $19.44 and Jun-Oct $5.58 ->
# $8.03, with a lower drawdown in both (weekly_trend_compare). The channel is
# unchanged.
# OFF by default since Oct 14: the weekly lean lags at turns — it read
# "strong bullish" for two weeks of falling prices (Oct 1-14) and the filter
# skipped every 69+ short (AVAX 97.9, ALGO 78, XLM 77.5), and on a later
# window its Jun-Oct backtest edge was negative (-$1.03). HL_WEEKLY_LEAN_FILTER=1
# turns it back on.
def _weekly_lean_filter_on() -> bool:
    return os.getenv("HL_WEEKLY_LEAN_FILTER", "").strip().lower() in (
        "1", "true", "on", "yes")


# The soft version: a signal at HL_WEEKLY_LEAN_OVERRIDE+ strength still opens
# against a strong lean. Strict by default: in the backtest the 85+ signals let
# through lost in both periods (strict $19.44 / $8.03 vs soft-85 $16.33 /
# $7.73, soft-80 worse still), so it is opt-in. Unset, 0 or over 100: strict.
DEFAULT_WEEKLY_LEAN_OVERRIDE = None


def _weekly_lean_override():
    """The strength at or above which a signal is NOT skipped, or None (strict)."""
    raw = os.getenv("HL_WEEKLY_LEAN_OVERRIDE", "").strip()
    if not raw:
        return DEFAULT_WEEKLY_LEAN_OVERRIDE
    try:
        v = float(raw)
    except ValueError:
        return DEFAULT_WEEKLY_LEAN_OVERRIDE
    return v if 0 < v <= 100 else None


def _hl_weekly_lean_filter(signals, lean=None):
    """(kept, skipped, lean): drops signals against a strong weekly lean,
    unless their strength reaches the override (those are kept and marked
    "lean_override"). No fresh stored lean, a mixed or non-strong lean, or the
    switch off: keeps everything. Never raises."""
    try:
        if not _weekly_lean_filter_on():
            return signals, [], None
        lean = lean if lean is not None else _stored_weekly_lean()
        if not lean or not lean.get("strong") or lean.get("lean") not in ("bullish", "bearish"):
            return signals, [], lean
        against = "SHORT" if lean["lean"] == "bullish" else "LONG"
        override = _weekly_lean_override()
        kept, skipped = [], []
        for s_ in signals:
            cs = s_.get("confidence_score")
            if str(s_.get("direction") or "").upper() == against and \
                    override is not None and cs is not None and cs >= override:
                kept.append({**s_, "lean_override": True})
            elif str(s_.get("direction") or "").upper() == against:
                skipped.append({**s_, "skip_reason": "AGAINST_WEEKLY_LEAN",
                                "weekly_lean": lean["lean"], "lean_bear": lean.get("bear"),
                                "lean_bull": lean.get("bull")})
            else:
                kept.append(s_)
        return kept, skipped, lean
    except Exception:
        return signals, [], None


# ── 15m scalp book (HL testnet only; scalp_live) ─────────────────────────────

def _scalp_key():
    return f"scalp_open:{_deploy_env()}"


def _scalp_records() -> dict:
    """{HL coin: {"coin", "symbol", "direction", "entry", "opened_ms"}} of the
    scalps this book opened and believes still open. Never raises."""
    try:
        import kv as _kv
        data = json.loads(_kv.get_value(_scalp_key()) or "{}")
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _scalp_save(records) -> None:
    try:
        import kv as _kv
        _kv.set_value(_scalp_key(), json.dumps(records or {}), ttl_seconds=3 * 86_400)
    except Exception:
        pass


# ── portfolio / re-entry state (scalp_guard), kept in the same KV as the book ──
SCALP_LOCK_TTL_S = 330  # exceeds the deployed 300-second invocation limit


def _scalp_lock_take(lock: str):
    import kv
    import secrets
    token = secrets.token_hex(16)
    if not kv.kv_enabled():
        return None
    try:
        if kv._kv_cmd("SET", lock, token, "NX", "EX", SCALP_LOCK_TTL_S,
                      require_result=True) == "OK":
            return token
    except Exception:
        app.logger.warning("Scalp lease unavailable")
    return None


def _scalp_lock_drop(lock: str, token: str) -> None:
    import kv
    # A delayed worker must never delete its successor's lease.
    script = "if redis.call('GET',KEYS[1]) == ARGV[1] then return redis.call('DEL',KEYS[1]) end return 0"
    try:
        kv._kv_cmd("EVAL", script, 1, lock, token, require_result=True)
    except Exception:
        app.logger.warning("Scalp lease release failed, awaiting expiry")


SCALP_AUDIT_CAP = 200


def _scalp_exits_key():
    return f"scalp:exits:{_deploy_env()}"


def _scalp_exits() -> dict:
    """{"SYM:DIR": {"reason", "at_ms", "reset", ...}}: how each coin / direction
    last ended (scalp_guard.record_exit). Never raises."""
    try:
        import kv as _kv
        data = json.loads(_kv.get_value(_scalp_exits_key()) or "{}")
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _scalp_exits_save(memory) -> None:
    try:
        import kv as _kv
        import scalp_guard as _sg
        _kv.set_value(_scalp_exits_key(), json.dumps(memory or {}),
                      ttl_seconds=_sg.EXIT_MEMORY_MS // 1000 + 86_400)
    except Exception:
        pass


def _scalp_heat_key():
    return f"scalp:heat:{_deploy_env()}"


def _scalp_heat() -> dict:
    """The hot-market state (scalp_guard.heat_update): qualifying setups per
    closed candle, targets hit, cooldowns. Never raises."""
    try:
        import kv as _kv
        data = json.loads(_kv.get_value(_scalp_heat_key()) or "{}")
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _scalp_heat_save(heat) -> None:
    try:
        import kv as _kv
        import scalp_guard as _sg
        _kv.set_value(_scalp_heat_key(), json.dumps(heat or {}),
                      ttl_seconds=_sg.HEAT_KEEP_MS // 1000 + 3_600)
    except Exception:
        pass


SCALP_REPAIR_EVERY_S = 3600


def _scalp_repair(recs, now_ms, *, fills=None) -> dict:
    """Fill in results the history never got, from the account's fills: a
    timeout recorded with no exit price, and a row still OPEN / PENDING long
    after the book let it go. Each is settled only from the fills inside its
    own window (placed .. placed + max hold + 1h), so a later trade on the coin
    is not mixed in. Nothing found: a filled row is closed as "unknown" (no
    P&L, never a guessed stop), a never-filled one is cancelled. At most once
    an hour, 20 rows a pass. Never raises."""
    import kv as _kv
    import hl_account as _ha
    import scalp_live as _sl
    import scalp_store as _ss
    out = {"checked": 0, "settled": 0, "unknown": 0, "cancelled": 0}
    try:
        env = _deploy_env()
        if not _kv.claim(f"scalp:repair:{env}", ttl_seconds=SCALP_REPAIR_EVERY_S):
            return {**out, "skipped": "ran this hour"}
        hold = _sl.max_hold_ms()
        live = {str(r.get("symbol")) + ":" + str(r.get("slot_ms")) for r in (recs or {}).values()}
        rows = [r for r in _ss.to_repair(env, stale_before_ms=now_ms - hold - 2 * 3_600_000)
                if f"{r['symbol']}:{r['slot_ms']}" not in live]
        if not rows:
            return out
        if fills is None:
            fills = _ha._post_info({"type": "userFills", "user": _ha.account_address()}) or []
        tried_key = f"scalp:repair_tried:{env}"
        try:
            tried = json.loads(_kv.get_value(tried_key) or "{}")
        except Exception:
            tried = {}
        for r in rows:
            out["checked"] += 1
            key = f"{r['symbol']}:{r['slot_ms']}"
            until = int(r["placed_ms"] or 0) + hold + 3_600_000
            res = _sl.settle(fills, r, timed_out=r.get("exit_reason") == "timeout",
                             until_ms=until)
            if res and res.get("exit_price") is not None:
                _ss.closed(env, r, at_ms=res.get("closed_ms") or until, result=res)
                out["settled"] += 1
                tried.pop(key, None)
                continue
            tried[key] = int(tried.get(key) or 0) + 1
            if tried[key] < 3 and r["status"] == "CLOSED":
                continue                      # the close fill may still appear
            if res is None and not r.get("filled_ms"):
                _ss.cancelled(env, r, reason="never filled (repaired from the account's fills)")
                out["cancelled"] += 1
            else:
                _ss.closed(env, r, at_ms=r.get("closed_ms") or until,
                           result={"exit_reason": "unknown", "pnl_usd": None,
                                   **({"fill_price": res.get("fill_price"),
                                       "filled_ms": res.get("filled_ms"),
                                       "fees_usd": res.get("fees_usd")} if res else {})})
                out["unknown"] += 1
            tried.pop(key, None)
        try:
            _kv.set_value(tried_key, json.dumps(dict(list(tried.items())[-500:])),
                          ttl_seconds=14 * 86_400)
        except Exception:
            pass
    except Exception as exc:
        out["error"] = type(exc).__name__
    return out


def _scalp_slot_key(slot_ms):
    return f"scalp:slot:{_deploy_env()}:{int(slot_ms)}"


def _scalp_slot_entries(slot_ms) -> int:
    """New entries (and adds) already made on this 15m candle, by any run."""
    try:
        import kv as _kv
        return int(json.loads(_kv.get_value(_scalp_slot_key(slot_ms)) or "{}").get("entries") or 0)
    except Exception:
        return 0


def _scalp_slot_save(slot_ms, entries) -> None:
    try:
        import kv as _kv
        _kv.set_value(_scalp_slot_key(slot_ms), json.dumps({"entries": int(entries)}),
                      ttl_seconds=86_400)
    except Exception:
        pass


def _scalp_audit(entry) -> None:
    """One line of the trade audit (entries, protection, exits), bounded."""
    _kv_append_json(f"scalp:audit:{_deploy_env()}", entry, cap=SCALP_AUDIT_CAP)


def _scalp_exit_reason(res, *, timed_out=False, flip=False) -> str:
    """The exit reason to remember: a confirmed one from the fills, else
    "unknown" - never a guessed stop-out."""
    if flip:
        return "flip"
    if timed_out:
        return "timeout"
    r = (res or {}).get("exit_reason")
    if not res or res.get("exit_price") is None or r in (None, ""):
        return "unknown"
    return r


def _scalp_engine_read(win, tf, symbol):
    import candle_analysis
    import scalp_live as _sl
    a = candle_analysis.build_candle_analysis(list(win), tf, symbol)
    if tf == "15M":
        # The owner's rule (Nov 2026): on the 15m scalp a divergence scores
        # only at an oversold bottom / overbought top (signals.divergence_at_extreme).
        a["div_need_extreme"] = True
    sig = generate_signal(a)
    if tf == "15M":
        # The fresh reversal reads the scalp score adds (scalp_live.blend).
        sig = {**sig, "_reversal": _sl.reversal_reads(a, list(win))}
    return sig


def _scalp_daily_leans(now_ms: int):
    """The previous closed day's money leans (computed at 00:40 UTC), or None
    when the stored reading is missing or older than 2 days."""
    try:
        s = _hlliq_get("moneylean", None) or {}
        day = int(s.get("day") or 0)
        today = int(now_ms) // 86_400_000 * 86_400_000
        if not day or today - day > 2 * 86_400_000:
            return None
        return {"premium": s.get("premium"), "stable": s.get("stable")}
    except Exception:
        return None


def _scalp_lean_note(now_ms: int, leans) -> None:
    """Once a day, privately: which way the lean filter lets the scalp trade."""
    try:
        import kv as _kv
        day = datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
        if not _kv.claim(f"scalp:leannote:{_deploy_env()}:{day}", ttl_seconds=2 * 86_400):
            return
        if not leans:
            msg = "no fresh daily lean reading - no scalps today"
        else:
            sides = {s for s in (leans.get("premium"), leans.get("stable")) if s}
            allowed = (f"only {next(iter(sides))} scalps" if len(sides) == 1 else
                       "no scalps (the leans disagree)" if sides else "no scalps (no lean today)")
            msg = (f"premium {leans.get('premium') or 'none'}, stablecoins "
                   f"{leans.get('stable') or 'none'} → {allowed}")
        _scalp_private(f"🧭 Scalp lean filter today: {msg}")
    except Exception:
        pass


def _scalp_private(text) -> None:
    try:                                   # the owner's PRIVATE chat only
        import weekly_report
        weekly_report.send_private(text)
    except Exception:
        app.logger.exception("scalp alert failed")


def _scalp_busy_symbols() -> set:
    """Symbols the scalp book has a pending entry or an open scalp on: the 4h
    auto-exec leaves them alone (HL holds one position per coin)."""
    return {str(r.get("symbol") or "").upper() for r in _scalp_records().values()}


def _scalp_leverage(sym, table=None) -> int:
    """The coin's fixed-margin leverage: its market-cap tier, capped by HL."""
    import scalp_live as _sl
    import hl_meta as _hm
    try:
        mcap = client.get_market_cap(SYMBOLS[sym])
    except Exception:
        mcap = None
    hl_max = None
    if table:
        coin = _hm.resolve_coin(sym, table)
        hl_max = (table.get(coin) or {}).get("max_leverage") if coin else None
    return _sl.fixed_leverage(mcap, hl_max)


def _scalp_size(sym, coin, setup, *, acct, table, recs):
    """(sized can_place plan, None) or (None, reject dict): a fixed margin at
    the setup's leverage, or (fixed margin off) risk-sized."""
    import scalp_live as _sl
    import hl_meta as _hm
    import math
    if any(r.get("protection") in ("UNPROTECTED_OPEN", "ADD_UNWIND_FAILED", "STOP_UNVERIFIED")
           for r in recs.values()):
        return None, {"symbol": sym, "ok": False, "reason": "UNRESOLVED_PROTECTION"}
    lease = acct.get("_scalp_lease")
    if lease:
        import kv
        lock, owner = lease
        try:
            owned = kv.get_strict(lock) == owner
        except Exception:
            owned = False
        if not owned:
            return None, {"symbol": sym, "ok": False, "reason": "LEASE_LOST"}
    free = acct.get("_scalp_free_usd")
    if type(free) not in (int, float) or not math.isfinite(free) or free < 0:
        return None, {"symbol": sym, "ok": False, "reason": "MARGIN_UNKNOWN"}
    free = max(0.0, free - acct.get("_scalp_reserved_usd", 0.0))
    if setup.get("leverage") and _sl.fixed_margin_usd() > 0:
        lev = int(setup["leverage"])
        size = {"notional_usd": round(_sl.fixed_margin_usd() * lev, 2), "leverage": lev}
    else:
        try:
            mcap = client.get_market_cap(SYMBOLS[sym])
        except Exception:
            mcap = None
        size = _sl.size_plan(setup["limit"], setup["sl"], mcap,
                             hl_max=(table.get(coin) or {}).get("max_leverage"))
    plan = _hm.can_place(sym, setup["limit"], notional_usd=size["notional_usd"],
                         leverage=size["leverage"], free_collateral_usd=free, table=table)
    if not plan.get("ok"):
        return None, {"symbol": sym, "ok": False, "reason": plan.get("reason")}
    book = sum(float(r.get("notional_usd") or 0) for r in recs.values())
    if book + plan["notional_usd"] > _sl.max_exposure_usd() + 1e-9:
        return None, {"symbol": sym, "ok": False, "reason": "MAX_EXPOSURE",
                      "scalp_exposure_usd": round(book, 2)}
    margin = plan["notional_usd"] / plan["leverage"]
    if not math.isfinite(margin) or margin <= 0 or margin > free:
        return None, {"symbol": sym, "ok": False, "reason": "INSUFFICIENT_MARGIN"}
    plan["scalp_free_usd"] = free  # before reserving this order
    return plan, None


def _scalp_reserve_margin(acct, plan):
    """Reserve after admission, retaining the reservation on uncertain sends."""
    margin = plan["notional_usd"] / plan["leverage"]
    acct["_scalp_reserved_usd"] = acct.get("_scalp_reserved_usd", 0.0) + margin


def _scalp_stop_ack(response):
    """Only an identified resting stop authorizes replacing existing protection."""
    try:
        statuses = response["response"]["data"]["statuses"]
        if response["status"] == "ok" and isinstance(statuses, list) and len(statuses) == 1:
            status = statuses[0]
            if isinstance(status, dict) and set(status) == {"resting"}:
                oid = status["resting"]["oid"]
                if type(oid) is int and oid > 0:
                    return True, None
    except (KeyError, TypeError):
        pass
    return False, "stop resting order not confirmed"


def _scalp_market(setup, *, acct, table, recs, now_ms, orders=None,
                  observation_order_functions=None, observation_capture=None) -> dict:
    """An engine-triggered scalp: a MARKET open through hl_autoexec.execute
    (stale-entry guard against the 15m close, exact-once id, the structure stop
    and target attached right after the fill), risk-sized. Never raises."""
    # Explicit injection only. Keep the entire workflow, including emergency
    # protection, inside run so journal persistence cannot precede protection.
    if observation_capture is not None:
        return observation_capture.run(
            lambda wrappers: _scalp_market(
                setup, acct=acct, table=table, recs=recs, now_ms=now_ms,
                orders=orders, observation_order_functions=wrappers),
            account_state=acct)
    import scalp_live as _sl
    import hl_autoexec as _ax
    import hl_exchange as _he
    import hl_execution as _hx
    import hl_meta as _hm
    sym = setup["symbol"]
    if not _sl.valid_engine_score(setup):
        return {"symbol": sym, "ok": False, "reason": "INVALID_STRENGTH"}
    coin = _hm.resolve_coin(sym, table)
    if coin is None:
        return {"symbol": sym, "ok": False, "reason": "SYMBOL_NOT_ON_HYPERLIQUID"}
    plan, reject = _scalp_size(sym, coin, setup, acct=acct, table=table, recs=recs)
    if reject:
        return reject
    sig = {"symbol": sym, "entry": setup["entry"], "direction": setup["direction"],
           "id": _sl.signal_id(sym), "candle_ts": setup["slot_ms"], "sl": setup["sl"],
           "tp1": setup["target"], "tp2": None, "confidence_score": setup["strength"]}
    # Per-scalp size; the scalp book's exposure cap was checked above, so the
    # 4h book's cap must not apply to it.
    cfg = {**_he.caps(), "notional_usd": plan["notional_usd"], "leverage": plan["leverage"],
           "max_exposure_usd": 1e12, "max_orders_per_run": 1_000,
           "scalp_free_usd": plan["scalp_free_usd"]}
    observe_kwargs = {}
    if observation_order_functions is not None and _he.hl_account._env() == "testnet":
        observe_kwargs = dict(open_fn=observation_order_functions[0],
                              exit_fn=observation_order_functions[1])
    _scalp_reserve_margin(acct, plan)
    out = _ax.execute([sig], account_state=acct, table=table, cfg=cfg, open_orders=orders,
                      **observe_kwargs)
    r = (out.get("results") or [{}])[0]
    if not r.get("ok"):
        return {"symbol": sym, "ok": False, "reason": r.get("reason"),
                **{k: r[k] for k in ("drift_pct", "allowed_pct") if r.get(k) is not None}}
    exits = r.get("exits")
    confirmed, detail = _scalp_stop_ack(exits.get("sl") if isinstance(exits, dict) else None)
    if not confirmed or r.get("sl_ack") != "accepted" or r.get("exits_ok") is not True:
        r = {**r, "exits_ok": False, "exits_error": r.get("exits_error") or detail or "stop unverified",
             "sl_ack": "rejected" if r.get("sl_ack") == "rejected" else "unverified"}
    px = r.get("mark_px") or setup["entry"]
    placed_sl = (r.get("exit_prices") or {}).get("sl") or setup["sl"]
    q = setup.get("quality") or {}
    atr = q.get("atr")
    dist = abs(float(px) - float(placed_sl)) if px and placed_sl else None
    audit = {"signal_slot_ms": setup["slot_ms"], "ref_entry": setup.get("entry"),
             "fill_px": px, "fill_px_source": "mark at fill (exact fill from fills on close)",
             "size": r.get("size"), "placed_sl": placed_sl, "sl_ack": r.get("sl_ack"),
             "sl_trigger": "stop-market (isMarket trigger, reduce-only)",
             "atr_15m": atr, "fill_to_stop_pct": round(dist / float(px) * 100, 3)
             if dist and px else None,
             "fill_to_stop_atr": round(dist / atr, 2) if dist and atr else None,
             "strength": setup.get("strength")}
    recs[coin] = {"coin": coin, "symbol": sym, "direction": setup["direction"], "limit": px,
                  "sl": placed_sl, "target": setup["target"], "placed_ms": now_ms,
                  "slot_ms": setup["slot_ms"], "last_entry_slot": setup["slot_ms"],
                  "reset_since_entry": False, "size": r.get("size"),
                  "notional_usd": r.get("notional_usd") or plan["notional_usd"],
                  "leverage": plan["leverage"], "state": "open", "opened_ms": now_ms,
                  "fill_price": px, "kind": "engine", "audit": audit,
                  **({"tps": [setup["target"]]} if setup.get("fixed") else {}),
                  **({} if r.get("exits_ok", True) else {"exits_error": r.get("exits_error")})}
    import scalp_store as _ss
    if not r["exits_ok"]:
        # The stop was not confirmed: an unprotected scalp is closed at once
        # rather than left to run (the 4h book only alerts; a scalp has no
        # reason to be held without its stop).
        cloid = _hx.client_order_id(sig["id"], "unprotected", setup["slot_ms"])
        try:
            closed, _d = _he.order_accepted(_he.send_market_close(coin, cloid))
        except Exception:
            closed = False
        left = _scalp_left_open(coin) if closed else None
        outcome = "UNPROTECTED_CLOSED" if closed and left == 0 else "UNPROTECTED_OPEN"
        recs[coin]["protection"] = outcome
        _ss.placed(_deploy_env(), recs[coin], rr=setup.get("rr"))
        _scalp_audit({"at_ms": now_ms, "event": "entry", "symbol": sym, "coin": coin,
                      "direction": setup["direction"], **audit, "protection": outcome,
                      "exits_error": r.get("exits_error")})
        if outcome == "UNPROTECTED_CLOSED":
            recs.pop(coin, None)
            _ss.closed(_deploy_env(), {**audit, "coin": coin, "symbol": sym,
                                       "direction": setup["direction"], "slot_ms": setup["slot_ms"]},
                       at_ms=now_ms, result={"exit_reason": "unprotected"})
        return {"symbol": sym, "ok": False, "reason": outcome, "entered": True,
                "exits_error": r.get("exits_error"), "notional_usd": plan["notional_usd"],
                "leverage": plan["leverage"]}
    recs[coin]["protection"] = "STOP_CONFIRMED"
    _ss.placed(_deploy_env(), recs[coin], rr=setup.get("rr"))
    _scalp_audit({"at_ms": now_ms, "event": "entry", "symbol": sym, "coin": coin,
                  "direction": setup["direction"], **audit,
                  "protection": recs[coin]["protection"]})
    return {"symbol": sym, "ok": True, "state": "open", "notional_usd": recs[coin]["notional_usd"],
            "leverage": plan["leverage"], "protection": recs[coin]["protection"]}


def _scalp_left_open(coin: str) -> Optional[float]:
    """The size HL still holds on `coin` right now (0 when flat), or None when
    the account can't be read."""
    try:
        import hl_account as _ha
        state = _ha.account_state()
        positions = state.get("open_positions")
        if state.get("positions_incomplete") or not isinstance(positions, list) or state.get("account_value_usd") is None:
            return None
        for p in positions:
            if str(p.get("coin") or "").upper() == coin.upper():
                return abs(float(p["size"]))
        return 0.0
    except Exception:
        return None


def _scalp_flip(rec, setup, *, acct, table, recs, orders, now_ms, gate=None, memory=None) -> dict:
    """An opposite engine signal on a running scalp: close it at market,
    cancel its stop / target, record its result, then open the new direction
    (HL holds one net position per coin, so both can't run) only when the
    signal is SCALP_FLIP_MIN_STRENGTH+ and the coin has not flipped within
    SCALP_FLIP_COOLDOWN_HOURS; otherwise it is closed and the book waits.
    Never raises."""
    import scalp_live as _sl
    import hl_account as _ha
    import hl_exchange as _he
    import hl_execution as _hx
    import scalp_store as _ss
    sym, coin = rec["symbol"], rec["coin"]
    cloid = _hx.client_order_id(_sl.signal_id(sym), "flip", setup["slot_ms"])
    try:
        ok, _d = _he.order_accepted(_he.send_market_close(coin, cloid))
    except Exception:
        ok = False
    if not ok:
        return {"symbol": sym, "ok": False, "reason": "FLIP_CLOSE_FAILED"}
    # A market close on a thin book can fill only PART of the position. Its stop
    # and target are cancelled only once HL shows the coin flat; otherwise they
    # stay (reduce-only, they cover what is left) and the scalp stays recorded.
    left = _scalp_left_open(coin)
    if left != 0:
        what = "could not confirm the close" if left is None else f"{left:g} still open"
        return {"symbol": sym, "ok": False, "reason": "FLIP_CLOSE_PARTIAL",
                "note": f"{sym}: the close on an opposite signal filled only part "
                        f"({what}); its stop and target were kept"}
    for o in [o for o in orders if str(o.get("coin")) == coin and o.get("reduceOnly")]:
        try:
            _he.cancel_order(coin, o.get("oid"))
        except Exception:
            pass
    try:
        fills = _ha._post_info({"type": "userFills", "user": _ha.account_address()}) or []
    except Exception:
        fills = []
    res = _sl.settle(fills, rec) or {}
    _ss.closed(_deploy_env(), rec, at_ms=now_ms, result={**res, "exit_reason": "flip"})
    if memory is not None:
        import scalp_guard as _sg
        _sg.record_exit(memory, sym, rec["direction"], "flip", now_ms, source="flip")
    _scalp_audit({"at_ms": now_ms, "event": "exit", "symbol": sym, "coin": coin,
                  "direction": rec["direction"], "exit_reason": "flip",
                  "exit_px": res.get("exit_price"), "pnl_usd": res.get("pnl_usd"),
                  **(rec.get("audit") or {})})
    recs.pop(coin, None)
    closed = (f"closed {sym} {rec['direction']} on an opposite signal"
              + (f" (${res['pnl_usd']:+.2f})" if res.get("pnl_usd") is not None else ""))
    # The account snapshot still shows the old position and its exits.
    acct["open_positions"] = [p for p in acct.get("open_positions") or []
                              if str(p.get("coin")) != coin]
    import kv as _kv
    flip_key = f"scalp:flipped:{_deploy_env()}:{coin}"
    try:
        recent = bool(_kv.exists(flip_key))
    except Exception:
        recent = False
    why = _sl.flip_block(setup, flipped_recently=recent) or (gate(setup) if gate else None)
    if why:
        # Close and wait: in chop the opposite read is usually noise.
        return {"symbol": sym, "ok": True, "closed": True, "flipped": False,
                "note": closed + f"; not opening {setup['direction']} ({why})"}
    rest = [o for o in orders if str(o.get("coin")) != coin]
    r = _scalp_market(setup, acct=acct, table=table, recs=recs, now_ms=now_ms, orders=rest)
    if not r.get("ok"):
        return {**r, "note": closed + f"; the {setup['direction']} did not open ({r.get('reason')})"}
    try:
        _kv.claim(flip_key, ttl_seconds=max(60, _sl.flip_cooldown_ms() // 1000))
    except Exception:
        pass
    note = (closed + f"; opened {sym} {setup['direction']} {setup['strength']:g} at market "
            f"(${r['notional_usd']:,.0f} at {r['leverage']:g}x, ${_sl.risk_usd():g} risk)")
    return {**r, "flipped": True, "note": note}


def _scalp_add_gate(rec, setup, *, mark, stop, notional, batch) -> Optional[str]:
    """Why an add must not happen (None: it may). Adds are off unless
    SCALP_MAX_ADDS > 0; then a distinct fresh setup and the book's room."""
    import scalp_live as _sl
    import scalp_guard as _sg
    if int(rec.get("adds") or 0) >= _sl.max_adds():
        return "ADDS_OFF" if _sl.max_adds() == 0 else "MAX_ADDS"
    why = _sg.add_block(rec, setup)
    if why:
        return why
    now = int(time.time() * 1000)
    why = _sg.hot_block(getattr(batch, "heat", None), rec["direction"], now) or \
        _sg.win_block(getattr(batch, "heat", None), rec["direction"], now)
    if why:
        return why
    if batch is not None:
        return batch.check(rec["direction"], _sg.risk_usd(mark, stop, notional), add=True)
    return None


def _scalp_protect_add(coin, *, long, before, added, stop_px, stops, sid, ts) -> dict:
    """After an add filled: a stop for the WHOLE position, confirmed, before
    the old stops go. If it is not confirmed, the added size is closed again
    (reduce-only) so only the original, still-protected part remains; if even
    that fails the result says so loudly. Never raises."""
    import hl_exchange as _he
    import hl_execution as _hx
    total = _scalp_left_open(coin)
    if total is None:
        total = before + added                       # account unreadable: the planned size
    try:
        ok, detail = _scalp_stop_ack(_he.send_stop(
            coin, not long, total, stop_px, cloid=_hx.client_order_id(sid, "sl-add", ts)))
    except Exception as exc:
        ok, detail = False, type(exc).__name__
    if ok:
        for o in stops or []:
            try:
                _he.cancel_order(coin, o.get("oid"))
            except Exception:
                pass
        return {"ok": True, "protection": "STOP_CONFIRMED", "total": total}
    extra = max(0.0, total - before)
    try:
        undone, _d = _he.order_accepted(_he.send_market_reduce(
            coin, extra, _hx.client_order_id(sid, "add-unwind", ts)))
    except Exception:
        undone = False
    left = _scalp_left_open(coin) if undone else None
    if undone and left is not None and abs(left - before) <= max(1e-9, before * 0.001):
        return {"ok": False, "protection": "ADD_UNWOUND", "reason": "ADD_UNWOUND",
                "detail": f"stop for the whole size rejected ({detail}); the add was closed, "
                          "the original part keeps its stop"}
    return {"ok": False, "protection": "ADD_UNWIND_FAILED", "reason": "ADD_UNWIND_FAILED",
            "detail": f"stop for the whole size rejected ({detail}) and the added size could "
                      f"not be confirmed closed ({'unknown' if left is None else left} held) - "
                      "check the position on Hyperliquid now"}


def _scalp_add_fixed(rec, setup, st, *, mark, table, acct, recs, batch=None,
                     now_ms=None) -> Optional[dict]:
    """Fixed-margin add: another $margin at market at the scalp's leverage,
    then the stop (for the WHOLE size, placed first, the old one cancelled
    after), TP1 (half) and TP2 re-fixed from the new average entry. None when
    it can't add (max adds reached, TP1 already taken, the order rejected).
    Never raises."""
    import scalp_live as _sl
    import hl_autoexec as _ax
    import hl_exchange as _he
    import hl_execution as _hx
    import hl_meta as _hm
    import scalp_guard as _sg
    sym, coin = rec["symbol"], rec["coin"]
    if mark is None or not st.get("entry"):
        return None
    if rec.get("size") and st["size"] < float(rec["size"]) * 0.98:
        return None                                # TP1 already took part: leave it be
    lev = int(rec.get("leverage") or setup.get("leverage") or 10)
    long = st["side"] == "long"
    if int(rec.get("adds") or 0) >= _sl.max_adds():
        return {"symbol": sym, "ok": False,
                "reason": "ADDS_OFF" if _sl.max_adds() == 0 else "MAX_ADDS"}
    if not _sl.add_price_ok(st["entry"], mark, long):
        return None                                # default: only while in profit
    plan, reject = _scalp_size(sym, coin, {"limit": mark, "sl": rec.get("sl"), "leverage": lev},
                               acct=acct, table=table, recs=recs)
    if reject:
        return None
    sz = int((table.get(coin) or {}).get("sz_decimals") or 0)
    projected_avg = (st["entry"] * st["size"] + mark * plan["size"]) / (st["size"] + plan["size"])
    stop_px = _hm.round_price(_sg.never_looser(rec["direction"], st.get("cur_sl"),
                                               _sl.roe_levels(projected_avg, rec["direction"],
                                                              lev)["sl"]), sz)
    why = _scalp_add_gate(rec, setup, mark=mark, stop=stop_px, notional=plan["notional_usd"],
                          batch=batch)
    if why:
        return {"symbol": sym, "ok": False, "reason": why}
    sid, ts = _sl.signal_id(sym), setup["slot_ms"]
    _scalp_reserve_margin(acct, plan)
    try:
        ok, _d = _he.order_accepted(_he.send_market_open(
            coin, long, plan["size"], _hx.client_order_id(sid, "add", ts), leverage=lev))
    except Exception:
        ok = False
    if not ok:
        return None
    prot = _scalp_protect_add(coin, long=long, before=st["size"], added=plan["size"],
                              stop_px=stop_px, stops=st["stops"], sid=sid, ts=ts)
    if batch is not None:
        batch.commit(rec["direction"], _sg.risk_usd(mark, stop_px, plan["notional_usd"]) or 0.0,
                     add=True)                    # the add filled: it used the candle's room
    _scalp_audit({"at_ms": now_ms, "event": "add", "symbol": sym, "coin": coin,
                  "direction": rec["direction"], "add_px": mark, "added_size": plan["size"],
                  "stop_px": stop_px, "protection": prot["protection"]})
    if not prot["ok"]:
        rec["protection"] = prot["protection"]
        return {"symbol": sym, "ok": False, "reason": prot["reason"],
                "note": f"{sym}: {prot['detail']}"}
    total = round(prot["total"], sz)
    old_avg = st["entry"]
    avg = (old_avg * st["size"] + mark * (total - st["size"])) / total if total else old_avg
    lv = _sl.roe_levels(avg, rec["direction"], lev)
    px = lambda v: _hm.round_price(v, sz)                             # noqa: E731
    exit_buy = not long
    warn = ""
    for o in st["tps"]:
        try:
            _he.cancel_order(coin, o.get("oid"))
        except Exception:
            pass
    split = _ax.plan_tp_split(total, sz, px(lv["tp1"]), px(lv["tp2"]))
    legs = ([(px(lv["tp1"]), split[0]), (px(lv["tp2"]), split[1])] if split
            else [(px(lv["tp1"]), total)])
    placed = []
    for k, (lvl, size) in enumerate(legs, start=1):
        try:
            tp_ok, _d = _he.order_accepted(_he.send_take_profit(
                coin, exit_buy, size, lvl, cloid=_hx.client_order_id(sid, f"tp{k}-add", ts)))
        except Exception:
            tp_ok = False
        if tp_ok:
            placed.append(f"TP{k} {lvl:,.6g}")
    rec.update(adds=int(rec.get("adds") or 0) + 1, limit=round(avg, 8), sl=stop_px,
               target=legs[-1][0], tps=[lvl for lvl, _s in legs], size=total,
               notional_usd=round(float(rec.get("notional_usd") or 0) + plan["notional_usd"], 2),
               last_entry_slot=setup["slot_ms"], reset_since_entry=False,
               protection="STOP_CONFIRMED")
    import scalp_store as _ss
    _ss.levels(_deploy_env(), rec)
    note = (f"added ${_sl.fixed_margin_usd():g} margin to {sym} {rec['direction']} at ~{mark:,.6g} "
            f"({lev}x): avg entry {old_avg:,.6g} → {avg:,.6g}; SL {stop_px:,.6g} for the whole size"
            + (", " + ", ".join(placed) if placed else "") + warn)
    return {"symbol": sym, "ok": True, "added": plan["notional_usd"], "note": note}


def _scalp_add(rec, setup, st, add, *, mark, table, acct, recs, batch=None,
               now_ms=None) -> Optional[dict]:
    """Add to a running scalp (a same-way signal at a price add_price_ok allows): a market add sized for
    $SCALP_RISK_USD to the stop, then the stop re-placed for the WHOLE
    position (first, the old one cancelled after) and the take-profits re-laid
    as a ladder for the whole size. None when the add can't be placed (the
    caller then just updates the levels). Never raises."""
    import scalp_live as _sl
    import hl_exchange as _he
    import hl_execution as _hx
    import hl_meta as _hm
    import scalp_guard as _sg
    sym, coin = rec["symbol"], rec["coin"]
    plan, reject = _scalp_size(sym, coin, {"limit": mark, "sl": add["stop"]}, acct=acct,
                               table=table, recs=recs)
    if reject:
        return None
    stop_px = _sg.never_looser(rec["direction"], st.get("cur_sl"), float(add["stop"]))
    why = _scalp_add_gate(rec, setup, mark=mark, stop=stop_px, notional=plan["notional_usd"],
                          batch=batch)
    if why:
        return {"symbol": sym, "ok": False, "reason": why}
    long = st["side"] == "long"
    sid, ts = _sl.signal_id(sym), setup["slot_ms"]
    _scalp_reserve_margin(acct, plan)
    try:
        ok, _d = _he.order_accepted(_he.send_market_open(
            coin, long, plan["size"], _hx.client_order_id(sid, "add", ts),
            leverage=plan["leverage"]))
    except Exception:
        ok = False
    if not ok:
        return None
    sz = int((table.get(coin) or {}).get("sz_decimals") or 0)
    px = lambda v: _hm.round_price(v, sz)                             # noqa: E731
    prot = _scalp_protect_add(coin, long=long, before=st["size"], added=plan["size"],
                              stop_px=px(stop_px), stops=st["stops"], sid=sid, ts=ts)
    if batch is not None:
        batch.commit(rec["direction"], _sg.risk_usd(mark, stop_px, plan["notional_usd"]) or 0.0,
                     add=True)
    _scalp_audit({"at_ms": now_ms, "event": "add", "symbol": sym, "coin": coin,
                  "direction": rec["direction"], "add_px": mark, "added_size": plan["size"],
                  "stop_px": px(stop_px), "protection": prot["protection"]})
    if not prot["ok"]:
        rec["protection"] = prot["protection"]
        return {"symbol": sym, "ok": False, "reason": prot["reason"],
                "note": f"{sym}: {prot['detail']}"}
    total = round(prot["total"], sz)
    old_avg = st["entry"]
    avg = (old_avg * st["size"] + mark * (total - st["size"])) / total if total else old_avg
    exit_buy = not long
    warn = ""
    ladder = (_sl.tp_ladder(st["cur_tps"], float(setup["target"]), total, sz, long=long,
                            mark=mark)
              or _sl.split(st["cur_tps"] or [float(setup["target"])], total, sz, mark))
    placed = []
    if ladder:
        for o in st["tps"]:
            try:
                _he.cancel_order(coin, o.get("oid"))
            except Exception:
                pass
        for k, (lvl, size) in enumerate(ladder, start=1):
            try:
                tp_ok, _d = _he.order_accepted(_he.send_take_profit(
                    coin, exit_buy, size, px(lvl), cloid=_hx.client_order_id(sid, f"tp{k}-add", ts)))
            except Exception:
                tp_ok = False
            if tp_ok:
                placed.append(f"TP{k} {px(lvl):,.6g} ({round(size / total * 100):d}%)")
        rec["target"] = px(ladder[-1][0])
        rec["tps"] = [px(lvl) for lvl, _s in ladder]
    rec.update(adds=int(rec.get("adds") or 0) + 1, limit=round(avg, 8), sl=px(stop_px),
               size=total, notional_usd=round(float(rec.get("notional_usd") or 0)
                                              + plan["notional_usd"], 2),
               last_entry_slot=setup["slot_ms"], reset_since_entry=False,
               protection="STOP_CONFIRMED")
    import scalp_store as _ss
    _ss.levels(_deploy_env(), rec)
    note = (f"added to {sym} {rec['direction']} at ~{mark:,.6g} (${plan['notional_usd']:,.0f} at "
            f"{plan['leverage']:g}x, +${_sl.risk_usd():g} risk): avg entry {old_avg:,.6g} → "
            f"{avg:,.6g}; SL {px(stop_px):,.6g} for the whole size"
            + (f"; TP ladder " + ", ".join(placed) if placed else "") + warn)
    return {"symbol": sym, "ok": True, "added": plan["notional_usd"], "note": note}


def _scalp_update(rec, setup, *, positions, orders, mids, table, acct=None, recs=None,
                  batch=None, now_ms=None) -> dict:
    """A fresh signal the same way on a running scalp: move its target, and
    its stop only if tighter (scalp_live.plan_update). New orders first, then
    the old ones cancelled, so the position is never without a stop. Never
    raises."""
    import scalp_live as _sl
    import hl_exchange as _he
    import hl_execution as _hx
    import hl_meta as _hm
    sym, coin = rec["symbol"], rec["coin"]
    try:
        mark = float((mids or {}).get(coin))
    except (TypeError, ValueError):
        mark = None
    if setup.get("fixed") and _sl.fixed_margin_usd() > 0:
        # Fixed exits: a same-way signal only adds $margin and re-fixes them.
        st = _sl.exit_state(rec, positions, orders, mark)
        if acct is not None and recs is not None and st is not None:
            r = _scalp_add_fixed(rec, setup, st, mark=mark, table=table, acct=acct, recs=recs,
                                 batch=batch, now_ms=now_ms)
            if r:
                return r
        return {"symbol": sym, "ok": False, "reason": "FIXED_LEVELS_KEPT"}
    if acct is not None and recs is not None:
        st = _sl.exit_state(rec, positions, orders, mark)
        add = _sl.plan_add(rec, setup, st, mark)
        if add:
            r = _scalp_add(rec, setup, st, add, mark=mark, table=table, acct=acct, recs=recs,
                           batch=batch, now_ms=now_ms)
            if r:
                return r
    sz = int((table.get(coin) or {}).get("sz_decimals") or 0)
    plan = _sl.plan_update(rec, setup, positions, orders, mark, sz_decimals=sz)
    if plan is None:
        return {"symbol": sym, "ok": False, "reason": "POSITION_EXISTS"}
    exit_buy = plan["side"] != "long"
    sid, ts = _sl.signal_id(sym), setup["slot_ms"]
    done = []

    def _px(v):
        return _hm.round_price(v, sz)
    try:
        if plan["new_sl"] is not None:
            ok, _d = _scalp_stop_ack(_he.send_stop(
                coin, exit_buy, plan["size"], _px(plan["new_sl"]),
                cloid=_hx.client_order_id(sid, "sl-upd", ts)))
            if ok:
                for oid in plan["cancel_sl"]:
                    try:
                        _he.cancel_order(coin, oid)
                    except Exception:
                        pass
                done.append(f"SL {plan['cur_sl']:,.6g} → {plan['new_sl']:,.6g}"
                            if plan["cur_sl"] else f"SL → {plan['new_sl']:,.6g}")
                rec["sl"] = _px(plan["new_sl"])
        if plan["tp_ladder"] is not None:
            # The take-profits are re-laid as a ladder: the old ones cancelled
            # first (the stop stays, so the position is never unprotected),
            # then one reduce-only limit per level.
            for oid in plan["cancel_tp"]:
                try:
                    _he.cancel_order(coin, oid)
                except Exception:
                    pass
            placed = []
            n = len(plan["tp_ladder"])
            for k, (px, size) in enumerate(plan["tp_ladder"], start=1):
                ok, _d = _he.order_accepted(_he.send_take_profit(
                    coin, exit_buy, size, _px(px),
                    cloid=_hx.client_order_id(sid, f"tp{k}-upd", ts)))
                if ok:
                    placed.append(f"TP{k} {_px(px):,.6g} ({round(size / plan['size'] * 100):d}%)")
            if placed:
                done.append("TP ladder " + ", ".join(placed)
                            + ("" if len(placed) == n else f" ({n - len(placed)} rejected)"))
                rec["target"] = _px(plan["tp_ladder"][-1][0])
                rec["tps"] = [_px(px) for px, _sz in plan["tp_ladder"]]
    except Exception as exc:
        return {"symbol": sym, "ok": False, "reason": "UPDATE_FAILED", "error": type(exc).__name__}
    if not done:
        return {"symbol": sym, "ok": False, "reason": "UPDATE_REJECTED"}
    import scalp_store as _ss
    _ss.levels(_deploy_env(), rec)
    kept = (" (stop kept: the new one would widen it)" if plan.get("kept_sl") is not None
            and plan["new_sl"] is None else "")
    note = f"updated {sym} {rec['direction']}: " + ", ".join(done) + kept
    return {"symbol": sym, "ok": True, "updated": ", ".join(done), "note": note}


def _scalp_place(setup, *, acct, table, recs, now_ms, orders=None) -> dict:
    """One resting limit entry with its stop + target attached. Never raises."""
    import scalp_live as _sl
    import hl_account as _ha
    import hl_exchange as _he
    import hl_execution as _hx
    import hl_meta as _hm
    sym = setup["symbol"]
    coin = _hm.resolve_coin(sym, table)
    if coin is None:
        return {"symbol": sym, "ok": False, "reason": "SYMBOL_NOT_ON_HYPERLIQUID"}
    sid, ts = _sl.signal_id(sym), setup["slot_ms"]
    cloid = _hx.client_order_id(sid, "open", ts)
    known = _ha.order_known(cloid)
    if known is not False:
        return {"symbol": sym, "ok": False,
                "reason": "ALREADY_PLACED" if known else "ORDER_STATUS_UNAVAILABLE"}
    # Risk sizing: $SCALP_RISK_USD lost at the stop, leverage capped by the
    # coin's market-cap tier and Hyperliquid's own maximum; the scalp book's
    # own exposure cap (the 4h book keeps HL_MAX_EXPOSURE_USD).
    plan, reject = _scalp_size(sym, coin, setup, acct=acct, table=table, recs=recs)
    if reject:
        return reject
    sz = int((table.get(coin) or {}).get("sz_decimals") or 0)
    px, sl, tp = (_hm.round_price(v, sz) for v in (setup["limit"], setup["sl"], setup["target"]))
    _scalp_reserve_margin(acct, plan)
    try:
        resp = _he.send_limit_open_with_tpsl(
            coin, setup["direction"] == "LONG", plan["size"], px, sl, tp, cloid=cloid,
            sl_cloid=_hx.client_order_id(sid, "sl", ts), tp_cloid=_hx.client_order_id(sid, "tp1", ts),
            leverage=plan["leverage"])
    except Exception as exc:
        return {"symbol": sym, "ok": False, "reason": "SEND_FAILED", "error": type(exc).__name__}
    st = _he.entry_status(resp)
    if st["state"] == "error":
        return {"symbol": sym, "ok": False, "reason": "SEND_REJECTED", "detail": st.get("error")}
    recs[coin] = {"coin": coin, "symbol": sym, "direction": setup["direction"], "limit": px,
                  "sl": sl, "target": tp, "oid": st.get("oid"), "placed_ms": now_ms,
                  "slot_ms": ts, "size": plan["size"], "notional_usd": plan["notional_usd"],
                  "leverage": plan["leverage"],
                  "state": "open" if st["state"] == "filled" else "pending",
                  **({"opened_ms": now_ms, "fill_price": st.get("avg_px")}
                     if st["state"] == "filled" else {})}
    import scalp_store as _ss
    _ss.placed(_deploy_env(), recs[coin], rr=setup.get("rr"))
    return {"symbol": sym, "ok": True, "state": recs[coin]["state"],
            "notional_usd": plan["notional_usd"], "leverage": plan["leverage"]}


def _scalp_gate(setup, *, memory, batch, mids, table, now_ms, heat=None) -> tuple:
    """(reason or None, detail, risk $) for a NEW position: the stop-out
    re-entry rule, the closed-candle entry quality, the live-price check, then
    the book's limits. Mirrored LONG / SHORT; missing inputs are reasons."""
    import scalp_live as _sl
    import scalp_guard as _sg
    import hl_meta as _hm
    if not _sl.valid_engine_score(setup):
        return "INVALID_STRENGTH", {}, None
    sym, d = setup["symbol"], setup["direction"]
    h = heat if heat is not None else getattr(batch, "heat", None)
    why = _sg.reentry_block(memory, sym, d, now_ms) or _sg.hot_block(h, d, now_ms) or \
        _sg.win_block(h, d, now_ms)
    if why:
        return why, {}, None
    q = setup.get("quality")
    if q is None:
        return "ENTRY_QUALITY_UNKNOWN", {}, None
    if not q.get("ok"):
        return "ENTRY_QUALITY", {"quality": q}, None
    coin = _hm.resolve_coin(sym, table) if table else None
    try:
        mark = float((mids or {}).get(coin)) if coin else None
    except (TypeError, ValueError):
        mark = None
    live = _sg.live_check(d, mark, setup.get("sl"), setup.get("target"), setup.get("entry"))
    if not live.get("ok"):
        return "LIVE_PRICE", {"live": live}, None
    if setup.get("leverage") and _sl.fixed_margin_usd() > 0:
        notional = _sl.fixed_margin_usd() * float(setup["leverage"])
    else:
        stop_pct = abs(float(setup["entry"]) - float(setup["sl"])) / float(setup["entry"])
        notional = _sl.risk_usd() / max(stop_pct, _sl.MIN_STOP_PCT)
    risk = _sg.risk_usd(mark, setup.get("sl"), notional)
    why = batch.check(d, risk)
    return why, {"live": live, "quality": q}, risk


def _scalp_hl(setups, now_ms, reads=None, *, observation_pilot=None, btc_bars=None) -> dict:
    """Manage the running scalps (cancel stale entries, promote fills, time out,
    settle and remember how each ended), then take NEW entries from the RANKED
    setups within the book's limits (scalp_guard): per candle, per direction,
    in all and $ at risk, each counted the moment it fills; the stop-out
    re-entry rule; the entry-quality and live-price checks. Running scalps are
    always managed, even when new entries are blocked. One pass at a time
    (KV lock). Testnet only. Never raises."""
    import scalp_live as _sl
    import scalp_guard as _sg
    import hl_account as _ha
    import hl_exchange as _he
    import hl_execution as _hx
    import hl_meta as _hm
    import kv as _kv
    if not _sl.auto_enabled():
        return {"ran": False, "reason": "HL_SCALP_AUTO_EXECUTE_OFF"}
    if _ha._env() != "testnet":
        return {"ran": False, "reason": "TESTNET_ONLY"}
    if not _hx.arm_status()["armed"]:
        return {"ran": False, "reason": "DISARMED"}
    lock = f"scalp:lock:{_deploy_env()}"
    token = _scalp_lock_take(lock)
    if not token:
        return {"ran": False, "reason": "BUSY"}         # another pass holds the book
    out: dict = {"ran": True}
    try:
        with _hl_execute_lock:
            acct = dict(_ha.account_state())
            if acct.get("positions_incomplete"):
                return {"ran": False, "reason": "POSITIONS_UNKNOWN"}
            acct["_scalp_lease"] = (lock, token)
            try:
                acct["_scalp_free_usd"] = _ha.scalp_testnet_free_usd(acct)
            except Exception:
                # Losing collateral evidence blocks new risk, not management.
                acct["_scalp_free_usd"] = None
            positions = acct.get("open_positions") or []
            try:
                orders = _ha._post_info({"type": "frontendOpenOrders",
                                         "user": _ha.account_address()}) or []
            except Exception:
                orders = None
            recs = _scalp_records()
            memory = _sg.prune(_scalp_exits(), now_ms)
            heat = _scalp_heat()
            try:
                mids = _ha.all_mids() or {}
            except Exception:
                mids = {}
            act = _sl.sweep(recs, positions, orders, mids, now_ms=now_ms)
            import scalp_store as _ss
            env = _deploy_env()
            fills = None
            if act["close"] or act["drop"]:
                try:
                    fills = _ha._post_info({"type": "userFills",
                                            "user": _ha.account_address()}) or []
                except Exception:
                    fills = None
            notes = []

            def _ended(rec, res, reason):
                _sg.record_exit(memory, rec["symbol"], rec["direction"], reason, now_ms,
                                source="fills" if res else "no fills")
                if reason == "target":
                    _sg.heat_target(heat, rec["direction"], now_ms)
                _scalp_audit({"at_ms": now_ms, "event": "exit", "symbol": rec["symbol"],
                              "coin": rec.get("coin"), "direction": rec["direction"],
                              "exit_reason": reason,
                              "exit_px": (res or {}).get("exit_price"),
                              "exit_ms": (res or {}).get("closed_ms"),
                              "fill_px_actual": (res or {}).get("fill_price"),
                              "pnl_usd": (res or {}).get("pnl_usd"),
                              "held_ms": now_ms - int(rec.get("opened_ms") or now_ms),
                              **(rec.get("audit") or {})})
            for coin in act["promote"]:
                px = next((p.get("entry_px") for p in positions
                           if str(p.get("coin")) == coin), None)
                recs[coin].update(state="open", opened_ms=now_ms)
                _ss.filled(env, recs[coin], at_ms=now_ms, price=px)
                notes.append(f"filled {recs[coin]['symbol']} {recs[coin]['direction']}")
            for coin in act["cancel"]:
                rec = recs[coin]
                oids = [rec.get("oid")] + [o.get("oid") for o in orders or []
                                           if str(o.get("coin")) == coin and o.get("reduceOnly")]
                for oid in oids:
                    try:
                        _he.cancel_order(coin, oid)
                    except Exception:
                        pass
                recs.pop(coin, None)
                _ss.cancelled(env, rec, reason="not filled in 2h or price through the stop")
                notes.append(f"cancelled {rec['symbol']} (not filled in 2h or through its stop)")
            timed = []
            for coin in act["close"]:
                rec = recs[coin]
                cloid = _hx.client_order_id(_sl.signal_id(rec["symbol"]), "timeout",
                                            rec.get("opened_ms"))
                try:
                    ok, _detail = _he.order_accepted(_he.send_market_close(coin, cloid))
                except Exception:
                    ok = False
                if ok:
                    recs.pop(coin, None)
                    timed.append(rec)
            if timed:
                # The fills read above came BEFORE these closes, so they hold
                # no exit: read them again, or the timeout is recorded with no
                # exit price and only the fees as its P&L. A close fill that is
                # still missing is settled by a later pass (_scalp_repair).
                try:
                    fills = _ha._post_info({"type": "userFills",
                                            "user": _ha.account_address()}) or []
                except Exception:
                    pass
            for rec in timed:
                res = _sl.settle(fills, rec, timed_out=True) if fills is not None else None
                if res and res.get("exit_price") is None:
                    res = {**res, "pnl_usd": None}     # not known yet: not a "fees only" loss
                _ss.closed(env, rec, at_ms=now_ms, result=res or {"exit_reason": "timeout"})
                _ended(rec, res, "timeout")
                notes.append((f"closed {rec['symbol']} at the session end (12:00 to 08:00 next day SGT, Mon-Fri starts)"
                              if not _sl.in_session(now_ms) else
                              f"closed {rec['symbol']} after {_sl.max_hold_ms() // 3_600_000}h")
                             + (f" (${res['pnl_usd']:+.2f})"
                                if res and res.get("pnl_usd") is not None else ""))
            for coin in act["drop"]:
                rec = recs.pop(coin, None) or {}
                res = _sl.settle(fills, rec) if (fills is not None and rec) else None
                if res and res.get("exit_price") is not None:
                    _ss.closed(env, rec, at_ms=now_ms, result=res)
                    _ended(rec, res, _scalp_exit_reason(res))
                    notes.append(f"{rec['symbol']} closed at {res['exit_reason']} "
                                 f"(${res['pnl_usd']:+.2f})")
                elif rec.get("state") == "open":
                    # Gone, but the fills can't say how: "unknown", never a
                    # guessed stop-out (it starts no cooldown).
                    _ss.closed(env, rec, at_ms=now_ms, result=res or {"exit_reason": "unknown"})
                    _ended(rec, res, "unknown")
                elif rec.get("state") == "pending" and fills is not None:
                    _ss.cancelled(env, rec, reason="gone from HL without a fill")
            repair = _scalp_repair(recs, now_ms, fills=fills)
            if repair.get("settled") or repair.get("unknown") or repair.get("cancelled"):
                out["repair"] = repair
            # This candle's reads: a direction with no qualifying setup resets a
            # stop-out (and makes a running scalp's next same-way setup fresh).
            for sym, rd in (reads or {}).items():
                _sg.observe(memory, sym, rd, max((s["slot_ms"] for s in setups), default=now_ms))
                for r in recs.values():
                    if r.get("symbol") == sym and r.get("direction") in rd and \
                            not rd[r["direction"]]:
                        r["reset_since_entry"] = True
            if reads:                # how hot: this candle's qualifying setups, all coins
                heat = _sg.heat_update(
                    heat, max((s["slot_ms"] for s in setups),
                              default=now_ms // _sl.M15_MS * _sl.M15_MS),
                    sum(1 for rd in reads.values() if rd.get("LONG")),
                    sum(1 for rd in reads.values() if rd.get("SHORT")), now_ms=now_ms)
            table = _hm.asset_table()
            held = {str(p.get("coin") or "").upper() for p in positions}
            slot = max((s["slot_ms"] for s in setups), default=None)
            batch = _sg.Batch(recs, max_open=_sl.max_open(),
                              entries_this_candle=_scalp_slot_entries(slot) if slot else 0)
            batch.heat = heat
            results, decisions = [], []

            def _gate(s):
                why, _det, _risk = _scalp_gate(s, memory=memory, batch=batch, mids=mids,
                                               table=table, now_ms=now_ms)
                return why
            for rank, s in enumerate(setups, start=1):
                # Reject before a flip can close a position or an update can add risk.
                if s.get("kind") == "engine" and not _sl.valid_engine_score(s):
                    results.append({"symbol": s["symbol"], "ok": False, "reason": "INVALID_STRENGTH"})
                    decisions.append({"rank": rank, "symbol": s["symbol"], "direction": s["direction"],
                                      "decision": "rejected", "reason": "INVALID_STRENGTH"})
                    batch.note("INVALID_STRENGTH")
                    continue
                coin = (_hm.resolve_coin(s["symbol"], table) or "").upper()
                if coin:                  # the levels onto HL's own prices
                    s = _sl.on_hl_prices(s, _ha.candle_close(
                        _hm.resolve_coin(s["symbol"], table), s["slot_ms"] - _sl.M15_MS))
                dec = {"rank": rank, "symbol": s["symbol"], "direction": s["direction"],
                       "strength": s.get("strength"),
                       "ext_atr": (s.get("quality") or {}).get("ext_atr")}
                rec = next((r for c, r in recs.items() if c.upper() == coin), None)
                if rec is not None and rec.get("state") == "open" and \
                        s.get("kind") == "engine" and s["direction"] != rec["direction"]:
                    before = batch.candle
                    r = _scalp_flip(rec, s, acct=acct, table=table, recs=recs,
                                    orders=orders or [], now_ms=now_ms, gate=_gate, memory=memory)
                    if r.get("flipped"):
                        batch.commit(s["direction"], _sg.record_risk(recs.get(coin) or {}))
                    results.append(r)
                    decisions.append({**dec, "decision": "flip" if r.get("flipped") else "close",
                                      "reason": r.get("reason")})
                    if r.get("note"):
                        notes.append(r["note"])
                    if batch.candle != before:
                        _scalp_slot_save(slot, batch.candle)
                    _scalp_save(recs)
                    continue
                if rec is not None and rec.get("state") == "open":
                    r = _scalp_update(rec, s, positions=positions, orders=orders or [],
                                      mids=mids, table=table, acct=acct, recs=recs,
                                      batch=batch, now_ms=now_ms)
                    results.append(r)
                    decisions.append({**dec, "decision": "managed",
                                      "reason": r.get("reason") or "updated"})
                    if r.get("note"):
                        notes.append(r["note"])
                    if r.get("added"):
                        _scalp_slot_save(slot, batch.candle)
                    _scalp_save(recs)
                    continue
                if coin in held or coin in {c.upper() for c in recs}:
                    results.append({"symbol": s["symbol"], "ok": False, "reason": "POSITION_EXISTS"})
                    decisions.append({**dec, "decision": "rejected", "reason": "POSITION_EXISTS"})
                    batch.note("POSITION_EXISTS")
                    continue
                if s.get("kind") == "engine":
                    why, detail, risk = _scalp_gate(s, memory=memory, batch=batch, mids=mids,
                                                    table=table, now_ms=now_ms)
                else:                     # the old sweep -> FVG limit book: limits only
                    stop_pct = max(abs(float(s["limit"]) - float(s["sl"])) / float(s["limit"]),
                                   _sl.MIN_STOP_PCT)
                    risk = _sg.risk_usd(s["limit"], s["sl"], _sl.risk_usd() / stop_pct)
                    why, detail = batch.check(s["direction"], risk), {}
                if why:
                    batch.note(why.split(" ")[0])
                    results.append({"symbol": s["symbol"], "ok": False, "reason": why})
                    decisions.append({**dec, "decision": "rejected", "reason": why,
                                      **{k: v for k, v in detail.items() if k in ("live", "quality")}})
                    continue
                try:
                    place = _scalp_market if s.get("kind") == "engine" else _scalp_place
                    # Explicit injection only, after all existing admission gates.
                    # Limits, adds, flips and manager actions keep their own paths.
                    if observation_pilot is not None and s.get("kind") == "engine":
                        r = observation_pilot.run_market(
                            place, s, acct=acct, table=table, recs=recs,
                            now_ms=now_ms, orders=orders)
                    else:
                        r = place(s, acct=acct, table=table, recs=recs, now_ms=now_ms,
                                  orders=orders)
                except Exception as exc:
                    r = {"symbol": s["symbol"], "ok": False, "reason": "ERROR",
                         "error": type(exc).__name__}
                results.append(r)
                if r.get("ok") or r.get("entered"):
                    # Counted at once: the next candidate in this batch sees it.
                    batch.commit(s["direction"], risk or 0.0)
                    _scalp_slot_save(slot, batch.candle)
                    _scalp_save(recs)
                decisions.append({**dec, "decision": "entered" if r.get("ok") else "failed",
                                  "reason": r.get("reason"), "protection": r.get("protection")})
                if r.get("ok") and s.get("kind") == "engine":
                    notes.append(f"opened {s['symbol']} {s['direction']} {s['strength']:g} at "
                                 f"market (${r['notional_usd']:,.0f} at {r['leverage']:g}x, "
                                 f"${_sl.risk_usd():g} risk)"
                                 + (f"; levels moved {s['basis_pct']:+.2f}% onto HL's price"
                                    if abs(s.get("basis_pct") or 0) >= 0.05 else ""))
                elif r.get("ok"):
                    notes.append(f"placed {s['symbol']} {s['direction']} limit {s['limit']:,.6g} "
                                 f"(${r['notional_usd']:,.0f} at {r['leverage']:g}x, "
                                 f"${_sl.risk_usd():g} risk)")
                elif r.get("entered"):
                    notes.append(f"⚠️ {s['symbol']} opened but its stop was not confirmed: "
                                 f"{r.get('reason')}")
            _scalp_save(recs)
            _scalp_exits_save(memory)
            _scalp_heat_save(heat)
        out.update({"results": results, "notes": notes, "held": sorted(held),
                    "open": {c: r.get("state") for c, r in recs.items()},
                    "batch": {"slot_ms": slot, "candidates": len(setups),
                              "entered": sum(1 for d in decisions if d["decision"] == "entered"),
                              **batch.view()},
                    "decisions": decisions})
        if notes:
            _scalp_private("🪤 scalp book (testnet): " + "; ".join(notes))
    except Exception as exc:
        out.update({"ok": False, "error": type(exc).__name__})
    finally:
        _scalp_lock_drop(lock, token)
    if "decisions" in out and out.get("ok", True) and env == "production":
        try:
            import scalp_expiry_shadow as shadow
            shadow.observe(env, acct, recs, timed, orders, fills, table, now_ms,
                           setups, results, decisions)
        except Exception as exc:
            app.logger.warning("Scalp expiry shadow skipped (%s)", type(exc).__name__)
        try:
            import scalp_rf_shadow
            scalp_rf_shadow.observe(env, acct, setups, decisions, recs, now_ms)
        except Exception as exc:
            app.logger.warning("Scalp RF shadow skipped (%s)", type(exc).__name__)
        try:
            import scalp_paired_shadow
            scalp_paired_shadow.observe(env, acct, setups, decisions, recs, now_ms)
        except Exception as exc:
            app.logger.warning("Scalp paired shadow skipped (%s)", type(exc).__name__)
        if os.getenv("SCALP_BTC_FAST_SHADOW") == "1":
            try:
                import scalp_btc_fast_shadow
                scalp_btc_fast_shadow.observe(env, acct, setups, decisions, recs, now_ms, btc_bars)
            except Exception as exc:
                app.logger.warning("Scalp BTC fast shadow skipped (%s)", type(exc).__name__)
        if os.getenv("SCALP_ADAPTIVE_BTC_SHADOW") == "1":
            try:
                import scalp_adaptive_shadow
                scalp_adaptive_shadow.observe(env, acct, setups, decisions, recs, now_ms, btc_bars)
            except Exception as exc:
                app.logger.warning("Scalp adaptive BTC shadow skipped (%s)", type(exc).__name__)
    return out


_HL_SKIP_TEXT = {
    "TESTNET_ONLY": "the book trades on testnet only",
    "DISARMED": "Hyperliquid execution is disarmed",
    "BUSY": "another pass was running; it will be looked at again next candle",
}


def _scalp_why_not(new, hl) -> str:
    """The alert goes out before the book runs; this follow-up says which
    alerted setups were NOT traded and why, in words. "" when all traded."""
    import scalp_guard as _sg
    if not isinstance(hl, dict):
        return ""
    if hl.get("ran") is False:
        if not hl.get("reason") or hl.get("reason") == "HL_SCALP_AUTO_EXECUTE_OFF":
            return ""                    # the alert already says "alert only"
        reason = _HL_SKIP_TEXT.get(hl.get("reason"), str(hl.get("reason")))
        return "🚦 Not traded: " + ", ".join(f"{s['symbol']} {s['direction']}" for s in new) \
            + f" - {reason}."
    by = {(d.get("symbol"), d.get("direction")): d for d in hl.get("decisions") or []}
    lines = []
    for s in new:
        d = by.get((s["symbol"], s["direction"]))
        if d is None:
            r = next((x for x in hl.get("results") or [] if x.get("symbol") == s["symbol"]), None)
            if r and not (r.get("ok") or r.get("entered")):
                lines.append(f"• {s['symbol']} {s['direction']}: order failed "
                             f"({r.get('reason') or r.get('error') or 'unknown'})")
            continue
        if d.get("decision") == "rejected":
            lines.append(f"• {s['symbol']} {s['direction']}: {_sg.explain(d)}")
        elif d.get("decision") == "failed":
            lines.append(f"• {s['symbol']} {s['direction']}: the order did not go through "
                         f"({d.get('reason') or 'unknown'})")
    return ("🚦 Alerted but NOT traded:\n" + "\n".join(lines)) if lines else ""


def _scalp_run(now_ms=None, *, fetch_fn=None, read_fn=None, observation_pilot=None) -> dict:
    """One 15m pass of the sweep -> FVG scalp book: find setups completed on
    the latest close with the 1H read agreeing, alert them privately, run the
    HL book. Never raises."""
    import scalp_live as _sl
    if not _sl.enabled():
        return {"ok": True, "ran": False, "reason": "SCALP_DISABLED"}
    _t0 = time.time()
    now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    fetch_fn = fetch_fn or (lambda sym, iv: _sl.fetch_closed(SYMBOLS[sym], now_ms, interval=iv,
                                                            count=245 if iv == "15m" else 241))
    read_fn = read_fn or _scalp_engine_read
    signal_bars = {}

    def _one(sym):
        try:
            m15 = fetch_fn(sym, "15m")
            signal_bars[sym] = m15
            why_not = _sl.untradeable(sym, float(m15[-1]["close"]) if m15 else None,
                                      hl_table, hl_mids, _hm.resolve_coin)
            if why_not:
                skipped[sym] = why_not
                return None
            fresh = bool(m15) and len(m15) >= _sl.WINDOW and \
                0 <= now_ms - (int(m15[-1]["timestamp"]) + _sl.M15_MS) < _sl.M15_MS
            if _sl.mode() == "blend":
                # The 15m engine triggers; sweep -> FVG and the 1H read only add
                # (or, the 1H against, take) strength — no requirement.
                s, why = _sl.blend(m15, sym, read_fn, now_ms=now_ms,
                                   h1_fn=lambda: fetch_fn(sym, "1h"))
                if why:
                    rejected.append(why)
                    if why.endswith("INVALID_STRENGTH"):
                        return None  # Unknown evidence cannot reset a stop-out cooldown.
                if s is not None and _sl.fixed_margin_usd() > 0:
                    # The owner's fixed exits: % of a fixed margin at the
                    # coin's leverage, replacing the structure stop / target.
                    s = _sl.fix_levels(s, _scalp_leverage(sym, hl_table))
                if s is not None:
                    # Execution eligibility from the CLOSED candles (scalp_guard):
                    # stretch from the mean, room to the opposing swing.
                    s = {**s, "quality": _sg.entry_quality(m15, s["direction"], s["entry"],
                                                            s["sl"])}
                if fresh:            # this candle's read, for the stop-out reset rule
                    reads[sym] = {"LONG": bool(s and s["direction"] == "LONG"),
                                  "SHORT": bool(s and s["direction"] == "SHORT")}
                return s
            s = _sl.new_setup(m15, sym, now_ms=now_ms)
            if s is None:
                return None
            return s if _sl.confirmed(s, m15, lambda: fetch_fn(sym, "1h"), read_fn) else None
        except Exception:
            return None

    rejected: list = []
    skipped: dict = {}
    reads: dict = {}
    import hl_meta as _hm
    import scalp_guard as _sg
    hl_table, hl_mids = None, None
    if _sl.auto_enabled():
        try:                               # which coins HL can actually trade now
            import hl_account as _ha
            hl_table, hl_mids = _hm.asset_table(), _ha.all_mids()
        except Exception:
            hl_table, hl_mids = None, None
    syms = [s for s in _sl.SYMBOLS if s in SYMBOLS]
    with ThreadPoolExecutor(max_workers=6) as ex:
        found = [x for x in ex.map(_one, syms) if x]
    # Explicit ranking (scalp_guard.rank_key): entry quality passed, then the
    # higher score, then the less stretched entry. R:R is the same 1.5 for
    # every fixed-exit scalp, so sorting by it left the coin list to decide.
    found.sort(key=_sg.rank_key)
    # New scalps only Mon-Fri 04:00-24:00
    # UTC; outside it nothing new is alerted or opened (sweep closes the rest).
    if not _sl.in_session(now_ms):
        rejected.append("OUTSIDE_SESSION")
        found_in_session = []
    else:
        found_in_session = found
    # Daily money-lean filter (owner, Nov 22 2026): only scalps that the
    # previous day's Coinbase premium / stablecoin lean agrees with and none
    # is against (scalp_lean_filter_compare: PF 1.17 / 1.18 in both periods
    # vs 0.86 / 0.83 unfiltered). No fresh reading -> no scalps.
    if _sl.lean_filter_enabled() and found_in_session:
        _leans = _scalp_daily_leans(now_ms)
        _kept = [x for x in found_in_session if _sl.lean_allows(x["direction"], _leans)]
        if len(_kept) < len(found_in_session):
            rejected.append(f"LEAN_FILTER: {len(found_in_session) - len(_kept)} skipped "
                            f"(premium {(_leans or {}).get('premium') or 'none'}, "
                            f"stable {(_leans or {}).get('stable') or 'none'})")
        found_in_session = _kept
        _scalp_lean_note(now_ms, _leans)
    new = []
    for x in found_in_session:
        try:
            import kv as _kv
            if _kv.claim(f"scalp:sig:{_deploy_env()}:{x['symbol']}:{x['slot_ms']}",
                         ttl_seconds=2 * 86_400):
                new.append(x)
        except Exception:
            pass
    if new:
        _scalp_private(_sl.message(new, auto=_sl.auto_enabled()))
    pilot_kwargs = ({"observation_pilot": observation_pilot}
                    if observation_pilot is not None else {})
    if os.getenv("SCALP_BTC_FAST_SHADOW") == "1" or os.getenv("SCALP_ADAPTIVE_BTC_SHADOW") == "1":
        pilot_kwargs["btc_bars"] = signal_bars.get("BTC")
    hl = _scalp_hl(new, now_ms, reads=reads, **pilot_kwargs)
    if observation_pilot is not None:
        try:
            status = observation_pilot.scan_status(found, found_in_session, new, skipped, hl)
            print("[scalp-observation]", json.dumps(status, sort_keys=True))
        except Exception:
            pass  # Diagnostic failure cannot affect the existing runner.
    if new:
        why_not = _scalp_why_not(new, hl)
        if why_not:
            _scalp_private(why_not)
    label = [f"{x['symbol']} {x['direction']} {x['strength']:g} R:R {x['rr']:g}"
             + (f" [{x['score_parts']} vs {_sl.min_strength():g}]" if x.get("score_parts") else "")
             if x.get("kind") == "engine" else f"{x['symbol']} {x['direction']} R:R {x['rr']:g}"
             for x in found]
    details = [d for d in (_scalp_score_record(x) for x in found) if d]
    _kv_append_json(f"scalp:runs:{_deploy_env()}", {
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "setups": label,
        "coins": len(syms), "ms": int((time.time() - _t0) * 1000),
        **({"score_details": details} if details else {}),
        **({"rejected": sorted(rejected)} if rejected else {}),
        **({"skipped": skipped} if skipped else {}),
        **{k: hl.get(k) for k in ("reason", "results", "notes", "error", "held", "batch",
                                  "decisions", "repair") if hl.get(k)}},
        cap=96)
    try:
        import scalp_signal_shadow
        scalp_signal_shadow.observe(_deploy_env(), found, found_in_session, new, hl, signal_bars, now_ms)
    except Exception as exc:
        app.logger.warning("Scalp signal shadow skipped (%s)", type(exc).__name__)
    return {"ok": True, "ran": True, "coins": len(syms), "signals": label,
            "rejected": sorted(rejected), "skipped": skipped,
            "new": len(new), "scalp_hl": hl}


@app.post("/api/cron/scalp")
def api_cron_scalp():
    """The 15m scalp book (scalp_live), every 15 minutes from the scheduler.
    Internal: CRON_SECRET or the scheduler token."""
    if not (_cron_authorized() or _scheduler_token_ok()):
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    from scalp_observation_pilot import configured_pilot
    pilot = configured_pilot()
    out = _scalp_run(**({"observation_pilot": pilot} if pilot is not None else {}))
    out["amd"] = _amd_run()          # the AMD forward test: alerts + paper only
    out["htf_forward"] = _htf_fwd_run()   # the 4-hourly forward paper book: settle only
    return jsonify(out)


# ── AMD forward test (amd_live): private alerts and paper trades, no orders ──
AMD_PAPER_TTL = 90 * 86_400


def _amd_key() -> str:
    return f"amd:paper:{_deploy_env()}"


def _amd_load() -> list:
    try:
        import kv as _kv
        v = json.loads(_kv.get_value(_amd_key()) or "[]")
        return v if isinstance(v, list) else []
    except Exception:
        return []


def _amd_save(trades) -> None:
    try:
        import kv as _kv
        import amd_live as _al
        _kv.set_value(_amd_key(), json.dumps(list(trades)[-_al.KEEP:]),
                      ttl_seconds=AMD_PAPER_TTL)
    except Exception:
        pass


def _amd_run(now_ms=None, *, fetch_fn=None) -> dict:
    """One 15m pass of the AMD forward test: settle open paper trades on
    closed candles, then alert (privately) and paper-book any London AMD
    setup completed on the latest close. Never places an order. Never raises."""
    import amd_live as _al
    if not _al.enabled():
        return {"ran": False, "reason": "AMD_OFF"}
    try:
        import kv as _kv
        import scalp_live as _sl
        now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
        fetch_fn = fetch_fn or (lambda sym: _sl.fetch_closed(SYMBOLS[sym], now_ms,
                                                             interval="15m", count=245))
        syms = [s for s in _al.COINS if s in SYMBOLS]

        def _bars(sym):
            try:
                return sym, fetch_fn(sym) or []
            except Exception:
                return sym, []
        with ThreadPoolExecutor(max_workers=7) as ex:
            bars = dict(ex.map(_bars, syms))
        trades = _amd_load()
        closed, new, changed = [], [], False
        for i, t in enumerate(trades):
            if not isinstance(t, dict) or t.get("state") != "open":
                continue
            res = _al.settle(t, bars.get(t.get("symbol")) or [])
            if res:
                trades[i], changed = res, True
                if res["state"] == "closed":
                    closed.append(res)
        known = {t.get("id") for t in trades if isinstance(t, dict)}
        env = _deploy_env()
        for sym in syms:
            s = _al.latest(sym, bars.get(sym) or [], now_ms)
            if s and s["id"] not in known and \
                    _kv.claim(f"amd:sig:{env}:{s['id']}", ttl_seconds=2 * 86_400):
                trades.append(s)
                new.append(s)
                changed = True
        if changed:
            _amd_save(trades)
        tally = _al.summary([t for t in trades if isinstance(t, dict)])
        for s in new:
            _scalp_private(_al.alert(s))
        for t in closed:
            if _kv.claim(f"amd:closed:{env}:{t['id']}", ttl_seconds=2 * 86_400):
                _scalp_private(_al.closed_note(t, tally))
        return {"ran": True, "new": len(new), "closed": len(closed), **tally}
    except Exception as exc:
        return {"ran": False, "error": type(exc).__name__}


def _scalp_score_record(setup) -> dict:
    """The structured score of one engine setup (scalp_live.compose_score's
    score_detail) with who / which close it was read on, for the run log. {}
    for a setup without one (sweep_fvg mode). Never raises."""
    try:
        d = setup.get("score_detail")
        if not isinstance(d, dict):
            return {}
        close_ms = int(setup.get("slot_ms") or 0)
        struct, rev, ctx = (d.get("structure") or {}), (d.get("reversal") or {}), \
            (d.get("context") or {})
        return {"symbol": setup.get("symbol"), "direction": setup.get("direction"),
                "close_ms": close_ms,
                "close_at": (datetime.fromtimestamp(close_ms / 1000, timezone.utc)
                             .isoformat(timespec="seconds") if close_ms else None),
                "base": d.get("base"),
                "structure": {"kind": struct.get("kind"), "points": struct.get("points")},
                "reversal": {"reads": rev.get("reads") or {}, "raw": rev.get("raw"),
                             "points": rev.get("points"), "cap": rev.get("cap")},
                "context": {"raw": ctx.get("raw"), "points": ctx.get("points"),
                            "cap": ctx.get("cap")},
                "h1": d.get("h1"), "regime": d.get("regime") or {"applied": False},
                "final": d.get("final"), "threshold": d.get("threshold"),
                "passes": d.get("passes")}
    except Exception:                                    # noqa: BLE001
        return {}


def _scalp_score_details(runs) -> list:
    """Every structured score in the run log, newest run first, each tagged
    with its run's time. Older runs (formatted strings only) and malformed
    entries are skipped."""
    out = []
    for run in reversed(runs or []):
        if not isinstance(run, dict):
            continue
        for d in run.get("score_details") or []:
            if isinstance(d, dict):
                out.append({"run_at": run.get("at"), **d})
    return out


def _scalp_history() -> dict:
    import scalp_store as _ss
    rows = _ss.recent(_deploy_env(), days=14)
    return {"summary_14d": _ss.summary(rows), "history": rows}


@app.get("/api/hl/scalp/signal-shadow")
def api_scalp_signal_shadow():
    guard = _require_hl_admin()
    if guard:
        return guard
    try:
        import scalp_signal_shadow
        return jsonify(scalp_signal_shadow.report(_deploy_env())), 200, {"Cache-Control": "no-store"}
    except Exception:
        return jsonify({"status": "unavailable"}), 503, {"Cache-Control": "no-store"}


@app.get("/api/hl/scalp/rf-shadow")
def api_scalp_rf_shadow():
    guard = _require_hl_admin()
    if guard:
        return guard
    try:
        import scalp_rf_shadow
        return jsonify(scalp_rf_shadow.report(_deploy_env())), 200, {"Cache-Control": "no-store"}
    except Exception:
        return jsonify({"status": "unavailable"}), 503, {"Cache-Control": "no-store"}


@app.get("/api/hl/scalp/ml-monitor")
def api_scalp_ml_monitor():
    import scalp_ml_monitor as monitor
    headers = {"Cache-Control": "private, no-store"}
    if not monitor.authorized(request, _deploy_env()):
        return jsonify({"error": "Unauthorized"}), 401, headers
    try:
        return jsonify(monitor.snapshot()), 200, headers
    except Exception as exc:
        app.logger.warning("Scalp monitor unavailable (%s)", type(exc).__name__)
        return jsonify({"status": "unavailable"}), 503, headers


@app.get("/api/hl/scalp/chop-monitor")
def api_scalp_chop_monitor():
    import scalp_ml_monitor as monitor
    headers = {"Cache-Control": "private, no-store"}
    if not monitor.authorized(request, _deploy_env()):
        return jsonify({"error": "Unauthorized"}), 401, headers
    try:
        return jsonify(monitor.chop_snapshot()), 200, headers
    except Exception as exc:
        app.logger.warning("CHOP monitor unavailable (%s)", type(exc).__name__)
        return jsonify({"status": "unavailable"}), 503, headers


@app.get("/api/hl/scalp/btc-fast-shadow")
def api_scalp_btc_fast_shadow():
    guard = _require_hl_admin()
    if guard:
        return guard
    try:
        import scalp_btc_fast_shadow
        return jsonify(scalp_btc_fast_shadow.report(_deploy_env())), 200, {"Cache-Control": "no-store"}
    except Exception:
        return jsonify({"status": "unavailable"}), 503, {"Cache-Control": "no-store"}


@app.get("/api/hl/scalp/adaptive-btc-shadow")
def api_scalp_adaptive_shadow():
    guard = _require_hl_admin()
    if guard:
        return guard
    try:
        import scalp_adaptive_shadow
        return jsonify(scalp_adaptive_shadow.report(_deploy_env())), 200, {"Cache-Control": "no-store"}
    except Exception:
        return jsonify({"status": "unavailable"}), 503, {"Cache-Control": "no-store"}


@app.get("/api/hl/scalp/paired-shadow")
def api_scalp_paired_shadow():
    guard = _require_hl_admin()
    if guard:
        return guard
    try:
        import scalp_paired_shadow
        return jsonify(scalp_paired_shadow.report(_deploy_env())), 200, {"Cache-Control": "no-store"}
    except Exception:
        return jsonify({"status": "unavailable"}), 503, {"Cache-Control": "no-store"}


@app.get("/api/hl/scalp/expiry-shadow")
def api_scalp_expiry_shadow():
    guard = _require_hl_admin()
    if guard:
        return guard
    try:
        import scalp_expiry_shadow as shadow
        return jsonify(shadow.report(_deploy_env())), 200, {"Cache-Control": "no-store"}
    except Exception:
        return jsonify({"status": "unavailable"}), 503


@app.get("/api/hl/scalp")
def api_hl_scalp():
    """The scalp book: the scalps it holds and its last runs. Admin only."""
    guard = _require_hl_admin()
    if guard:
        return guard
    import scalp_live as _sl
    import scalp_guard as _sg
    runs = _kv_json_list(f"scalp:runs:{_deploy_env()}")[-48:]
    for run in runs:                  # the reason in words, for the terminal page
        for d in (run.get("decisions") or []) if isinstance(run, dict) else []:
            if isinstance(d, dict) and d.get("decision") == "rejected" and "why" not in d:
                try:
                    d["why"] = _sg.explain(d)
                except Exception:
                    pass
    return jsonify({"enabled": _sl.enabled(), "auto": _sl.auto_enabled(),
                    "mode": _sl.mode(), "min_strength": _sl.min_strength(),
                    "setup": ((f"score = 15m engine (0-100) + context capped at "
                               f"{_sl.context_cap():g} (SMC sequence +{_sl.SMC_BONUS:g} or "
                               f"sweep -> FVG +{_sl.SWEEP_BONUS:g}; fresh bottom / top, "
                               f"divergence, Fib, S/R together at most "
                               f"{_sl.reversal_group_cap():g}) +/- {_sl.H1_POINTS:g} for "
                               f"the 1H read; {_sl.min_strength():g}+ trades (a score, not a "
                               "probability). Exits: "
                               + (f"${_sl.fixed_margin_usd():g} margin at "
                                  f"{_sl.scalp_leverage()}x, stop -{_sl.SL_ROE_PCT:g}% / "
                                  f"TP +{_sl.TP1_ROE_PCT:g}% of margin"
                                  if _sl.fixed_margin_usd() > 0 else
                                  f"swing / ATR stop, swing / {_sl.target_r():g}R target"))
                              if _sl.mode() == "blend"
                              else "sweep -> FVG, gap top, R:R 1.5+"),
                    "score_caps": {"reversal_group": _sl.reversal_group_cap(),
                                   "context": _sl.context_cap(),
                                   "regime": "reported in each setup's score_detail, not applied"},
                    "max_hold_hours": _sl.max_hold_ms() / 3_600_000,
                    "max_open": _sl.max_open(),
                    "session": {"enabled": _sl.session_enforced(), "start_hour_utc": _sl.SESSION_START_H,
                                "end_hour_utc_exclusive": _sl.SESSION_END_H, "weekdays_only": True},
                    "confirm": (_sl.confirm_mode() if _sl.mode() == "sweep_fvg"
                                else "none: the 1H read is +/-5 points"),
                    "sizing": {"risk_usd": _sl.risk_usd(), "margin_usd": _sl.margin_usd(),
                               "max_exposure_usd": _sl.max_exposure_usd(),
                               "leverage_by_market_cap": "mega 20x, large 10x, mid 7x, "
                                                         "small 5x, micro 3x (HL max caps)"},
                    "open": _scalp_records(),
                    **_scalp_history(),
                    "runs": runs,
                    "score_details": _scalp_score_details(runs),
                    "portfolio": _scalp_portfolio_view(),
                    "trade_audit": _kv_json_list(f"scalp:audit:{_deploy_env()}")[-60:],
                    "amd_forward": _amd_forward_view(),
                    "htf_forward": _htf_fwd_view(),
                    "rev_forward": _rev_fwd_view(),
                    "sig1d_forward": _sig1d_view(),
                    "rsi3_forward": _rsi3_view(),
                    "timings": _timings_view(runs)})


def _scalp_portfolio_view() -> dict:
    """The book against its limits now, and each coin / direction's stop-out
    state (cooldown left, reset seen). Read only. Never raises."""
    try:
        import scalp_live as _sl
        import scalp_guard as _sg
        recs = _scalp_records()
        now_ms = int(time.time() * 1000)
        reentry = {}
        for k, e in sorted(_sg.prune(_scalp_exits(), now_ms).items()):
            sym, d = k.split(":", 1)
            reentry[k] = {**e, "blocked": _sg.reentry_block({k: e}, sym, d, now_ms)}
        slot = now_ms // _sl.M15_MS * _sl.M15_MS
        return {"limits": _sg.limits(_sl.max_open()), "state": _sg.book_state(recs),
                "entries_this_candle": _scalp_slot_entries(slot), "max_adds": _sl.max_adds(),
                "protection": {c: r.get("protection") for c, r in recs.items()},
                "reentry": reentry, "hot_market": _sg.heat_view(_scalp_heat(), now_ms)}
    except Exception as exc:
        return {"error": type(exc).__name__}


def _amd_forward_view() -> dict:
    import amd_live as _al
    trades = [t for t in _amd_load() if isinstance(t, dict)]
    return {"enabled": _al.enabled(), "alert_only": True, "coins": list(_al.COINS),
            "exits": ("the engine's exits as the live scalp (swing / ATR stop, swing or 1.5R "
                      "target), $10 at the stop, max 24h (paper; from Nov 22 2026 - earlier "
                      "trades: $50 at 11x, -10% / +15% of margin, max 4h)"),
            "summary": _al.summary(trades), "recent": trades[-30:]}


def _hl_low_vol_filter(signals, floor):
    """(kept, skipped): v56 drops a signal whose strength clears the floor by
    less than the low-volatility dock while the coin's 1H ATR is under 0.8x
    its 120h median. Only those near the floor fetch candles; unknown
    volatility (no data) keeps the signal. Never raises."""
    import hl_autoexec as _ax
    dock = _ax.low_vol_dock()
    if dock <= 0:
        return signals, []
    kept, skipped = [], []
    for s_ in signals:
        cs = s_.get("confidence_score")
        ratio = None
        if cs is not None and cs - dock < floor:
            try:
                closed, _skip = _fetch_alert_candles(str(s_.get("symbol") or "").upper(), "1H")
                ratio = _ax.atr_ratio(closed) if closed else None
            except Exception:
                ratio = None
        if _ax.low_vol_skip(s_, ratio, floor=floor, dock=dock):
            skipped.append({**s_, "atr_ratio": round(ratio, 3), "low_vol_dock": dock,
                            "floor": floor})
        else:
            kept.append(s_)
    return kept, skipped


# ── HL run log (for /api/hl/decisions) ───────────────────────────────────────
# What each auto-exec pass did, kept 14 days in KV: per slot (did it run, and
# if not why) and per signal (each attempt's outcome). Without it, a signal
# that never became a trade leaves no trace of why.
HL_RUN_LOG_TTL = 14 * 24 * 3600
HL_RUN_LOG_MAX = 6                         # attempts kept per key (catch-up re-runs)


def _hl_signal_run_key(sig):
    return f"hlrun:{_deploy_env()}:{sig.get('id')}:{sig.get('candle_ts')}"


def _hl_slot_run_key(slot_start):
    return f"hlslot:{_deploy_env()}:{slot_start.isoformat()}"


def _kv_append_json(key, entry, cap=None):
    """Append `entry` to the JSON list at `key` (newest last, capped). Never raises."""
    try:
        import kv as _kv
        try:
            cur = json.loads(_kv.get_value(key) or "[]")
            cur = cur if isinstance(cur, list) else []
        except (TypeError, ValueError):
            cur = []
        cur = (cur + [entry])[-(cap or HL_RUN_LOG_MAX):]
        _kv.set_value(key, json.dumps(cur), ttl_seconds=HL_RUN_LOG_TTL)
    except Exception:                                    # noqa: BLE001
        pass


def _kv_json_list(key):
    try:
        import kv as _kv
        v = json.loads(_kv.get_value(key) or "[]")
        return v if isinstance(v, list) else []
    except Exception:                                    # noqa: BLE001
        return []


def _record_hl_signal_runs(signals, results, skipped):
    at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for sig, res in zip(signals or [], results or []):
        e = {"at": at, "ok": bool(res.get("ok")), "reason": res.get("reason")}
        for k in ("drift_pct", "allowed_pct"):
            if res.get(k) is not None:
                e[k] = res[k]
        _kv_append_json(_hl_signal_run_key(sig), e)
    for sig in skipped or []:
        reason = sig.get("skip_reason") or "LOW_VOLATILITY"
        e = {"at": at, "ok": False, "reason": reason}
        if reason == "LOW_VOLATILITY":
            e["atr_ratio"] = sig.get("atr_ratio")
        else:
            e.update({k: sig.get(k) for k in ("weekly_lean", "lean_bear", "lean_bull")})
        _kv_append_json(_hl_signal_run_key(sig), e)


def _hl_boost_key(slot_start):
    return f"hlboost:{_deploy_env()}:{slot_start.isoformat()}"


def _record_hl_boosts(slot_start, extras):
    """Keep which HL extras a boost lifted this slot ({SYMBOL: "+5 daily
    momentum close"}), 14 days, for /api/hl/decisions. Never raises."""
    try:
        marks = {str(r.get("symbol")).upper(): f"+{r['hl_boost']:g} {r.get('hl_boost_reason')}"
                 for r in extras or [] if r.get("hl_boost")}
        if marks:
            import kv as _kv
            _kv.set_value(_hl_boost_key(slot_start), json.dumps(marks),
                          ttl_seconds=14 * 86_400)
    except Exception:
        pass


def _hl_boosts(slot_start) -> dict:
    try:
        import kv as _kv
        raw = _kv.get_value(_hl_boost_key(slot_start))
        data = json.loads(raw) if raw else {}
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _record_hl_slot_run(out, now_sgt=None):
    out = out if isinstance(out, dict) else {}
    now_sgt = now_sgt or datetime.now(_SGT)
    _kv_append_json(_hl_slot_run_key(_slot_start(now_sgt)), {
        "at": now_sgt.astimezone(timezone.utc).isoformat(timespec="seconds"),
        **{k: out.get(k) for k in ("ran", "attempted", "executed", "reason", "error_code")
           if out.get(k) is not None}})


ROUTINE_RUN_REASONS = ("ALREADY_PLACED", "POSITION_EXISTS")


HL_LIVE_ORDER_STATES = ("open", "triggered")


def _fmt_fill(fill):
    t = fill.get("time")
    when = (datetime.fromtimestamp(t / 1000, _SGT).strftime(" at %b %d %-I:%M%p SGT")
            if t else "")
    return f"filled {fill.get('sz'):g} @ {fill.get('px'):g}{when}"


def _hl_history_verdict(*, listed, placed, runs, stale_alert, slot_runs, order=None):
    """One recorded signal's fate, from the evidence. Pure. `order` is the
    exchange's record ({"status", "fill"}) when it knows the order."""
    if placed is True:
        order = order or {}
        status, fill = order.get("status"), order.get("fill")
        if fill:
            return "opened", f"opened on HL: {_fmt_fill(fill)}"
        if status == "filled":
            return "opened", "opened on HL (filled; fill older than the fills read)"
        if status in HL_LIVE_ORDER_STATES:
            return "opened", f"order on HL, not filled yet ({status})"
        if status:
            return "order_failed", f"order reached HL but was {status}, never filled"
        return "opened", "opened on HL (the exchange knows the order)"
    if listed is False:
        return "not_listed", "not listed on Hyperliquid (skipped silently)"
    real = [r for r in runs if r.get("reason") not in ROUTINE_RUN_REASONS] or runs
    if real:
        r = real[0]
        if r.get("reason") == "STALE_ENTRY":
            return "stale", (f"not opened: stale entry (price {r.get('drift_pct')}% from "
                             f"entry, limit {r.get('allowed_pct')}%)")
        if r.get("reason") == "LOW_VOLATILITY":
            return "low_vol", f"not opened: quiet market (ATR {r.get('atr_ratio')}x)"
        if r.get("reason") == "AGAINST_WEEKLY_LEAN":
            return "against_lean", (f"not opened: against a strong {r.get('weekly_lean')} "
                                    f"weekly lean ({r.get('lean_bear')} coins bearish, "
                                    f"{r.get('lean_bull')} bullish)")
        return "rejected", f"not opened: {r.get('reason')}"
    if stale_alert:
        return "stale", "not opened: stale entry (the ⏭ alert was sent)"
    not_run = [r for r in slot_runs if not r.get("ran")]
    if slot_runs and len(not_run) == len(slot_runs):
        return "not_run", ("auto-exec didn't run for this slot ("
                           f"{not_run[-1].get('reason') or not_run[-1].get('error_code') or '?'})")
    if slot_runs:
        seen = ", ".join(f"{r.get('reason') or ('ran' if r.get('ran') else 'not run')}"
                         f" (attempted {r.get('attempted', '?')})" for r in slot_runs[-3:])
        return "not_attempted", f"auto-exec ran but never attempted this signal — runs: {seen}"
    if placed is None:
        return "unknown", "unknown: the order lookup failed"
    return "no_record", ("not placed, and no run record (before run logging, or the "
                         "publish's HL step never ran)")


def _hl_decisions(days=10, min_strength=None):
    """Every recorded signal at min_strength+ in the last `days` and what HL did
    with it. One database read; the per-signal exchange and KV lookups run in
    parallel so the request stays well inside the function time limit. Never
    raises."""
    try:
        import time as _time
        from concurrent.futures import ThreadPoolExecutor
        t0 = _time.monotonic()
        import db as _db
        if not _db.db_enabled():
            return {"error": "DB_NOT_CONFIGURED", "signals": []}
        import hl_account as _ha
        import hl_autoexec as _ax
        import hl_execution as _hx
        import hl_meta as _hm
        import ops_alerts as _oa
        import signal_publish as _sp
        floor = _ax.auto_min_strength() if min_strength is None else float(min_strength)
        kinds = {_sp.STRATEGY_NAME: "published", _sp.HL_EXTRA_STRATEGY_NAME: "hl_extra"}
        rows = _signal_store().list_recorded_since(
            datetime.now(timezone.utc) - timedelta(days=int(days)),
            strategy_names=list(kinds), min_strength=floor, limit=500)
        configured = _ha.configured()
        table, fills, fills_ok = {}, {}, None
        if configured:
            try:
                table = _hm.asset_table()
            except Exception:
                table = {}
            try:                          # one read: every fill since the window began
                fills = _ha.fills_by_oid(_ha.fills_since(
                    int((datetime.now(timezone.utc) - timedelta(days=int(days) + 1))
                        .timestamp() * 1000)))
                fills_ok = True
            except Exception:
                fills_ok = False

        def one(r):
            sig = _ax.to_signal(r)
            coin = _hm.resolve_coin(sig.get("symbol"), table) if table else None
            listed = (coin is not None) if table else None
            placed, order = None, None
            if configured and listed is not False:
                try:
                    st = _ha.order_status(_hx.client_order_id(
                        sig.get("id"), "open", sig.get("candle_ts")))
                except Exception:
                    st = None
                placed = st.get("known") if st else None
                if placed:
                    order = {"status": st.get("status"), "fill": fills.get(st.get("oid"))}
            gen = r.get("generated_at")
            try:
                gen_t = datetime.fromisoformat(str(gen).replace("Z", "+00:00"))
            except (TypeError, ValueError):
                gen_t = None
            slot_runs = (_kv_json_list(_hl_slot_run_key(_slot_start(gen_t.astimezone(_SGT))))
                         if gen_t else [])
            code, text = _hl_history_verdict(
                listed=listed, placed=placed,
                runs=_kv_json_list(_hl_signal_run_key(sig)),
                stale_alert=_oa.was_sent(f"stale:{sig.get('id')}:{sig.get('candle_ts')}"),
                slot_runs=slot_runs, order=order)
            boost = (_hl_boosts(_slot_start(gen_t.astimezone(_SGT))).get(
                str(sig.get("symbol") or "").upper()) if gen_t else None)
            return {"published": gen_t.astimezone(_SGT).strftime("%b %d %-I%p SGT")
                    if gen_t else gen, "_t": gen_t.isoformat() if gen_t else str(gen),
                    "symbol": sig.get("symbol"), "direction": sig.get("direction"),
                    "strength": sig.get("confidence_score"),
                    "row": kinds.get(r.get("strategy_name"), r.get("strategy_name")),
                    "hl": text, "code": code, **({"boost": boost} if boost else {})}

        rows = [r for r in rows if (_ax._f(r.get("confidence_score")) or 0) >= floor]
        with ThreadPoolExecutor(max_workers=8) as pool:
            out = list(pool.map(one, rows))
        out.sort(key=lambda x: x.pop("_t"))
        counts = {}
        for x in out:
            counts[x["code"]] = counts.get(x["code"], 0) + 1
        return {"days": int(days), "floor": floor, "counts": counts, "signals": out,
                # Which account and network the orders were looked up on: trades
                # show under THIS address (the main account, not the API wallet).
                "account": _ha._mask(_ha.account_address()) if configured else None,
                "network": _ha._env(), "fills_read": fills_ok,
                "elapsed_ms": int((_time.monotonic() - t0) * 1000)}
    except Exception:
        app.logger.exception("hl decisions failed")
        return {"error": "DECISIONS_FAILED", "signals": []}


def _hl_decision(sig, *, floor, table, held, known_fn):
    """Why HL did or didn't open one RECORDED signal. Pure apart from known_fn
    (the exchange's order lookup by client order id)."""
    import hl_execution as _hx
    import hl_meta as _hm
    s = sig.get("confidence_score")
    if s is None or s < floor:
        return f"below the floor ({s if s is not None else '—'} < {floor:g})"
    coin = _hm.resolve_coin(sig.get("symbol"), table) if table else None
    if table and coin is None:
        return "not listed on Hyperliquid (skipped silently)"
    try:
        known = known_fn(_hx.client_order_id(sig.get("id"), "open", sig.get("candle_ts")))
    except Exception:
        known = None
    if known is True:
        return "opened on HL (order placed)"
    if coin and coin.upper() in held:
        return "not opened: a position on this coin was already open"
    if known is None:
        return "unknown: the order lookup failed"
    return ("not opened: stale entry, a quiet market (low-volatility dock), against a "
            "strong weekly lean, a cap, or an exchange reject — see the ⏭ / ⛔ Telegram "
            "alert, /api/hl/decisions or the Cloudflare hl summary")


def _hl_slot_status(now_sgt=None) -> dict:
    """The signals RECORDED in the current 4H slot (published top three and
    HL-only extras) and HL's decision for each. Never raises."""
    try:
        import db as _db
        if not _db.db_enabled():
            return {"error": "DB_NOT_CONFIGURED", "signals": []}
        import hl_account as _ha
        import hl_autoexec as _ax
        import hl_meta as _hm
        import signal_publish as _sp
        now_sgt = now_sgt or datetime.now(_SGT)
        start = _slot_start(now_sgt)
        end = start + timedelta(hours=PUBLICATION_INTERVAL_HOURS)
        store = _signal_store()
        rows = []
        for name, kind in ((_sp.STRATEGY_NAME, "published"),
                           (_sp.HL_EXTRA_STRATEGY_NAME, "hl_extra")):
            rows += [(kind, r) for r in store.list_published_between(
                start, end, strategy_version=_sp.STRATEGY_VERSION,
                strategy_name=name, limit=20)]
        table, held, known_fn = {}, set(), (lambda cloid: None)
        if _ha.configured():
            try:
                table = _hm.asset_table()
            except Exception:
                table = {}
            try:
                held = {str(p.get("coin") or "").upper()
                        for p in _ha.account_state().get("open_positions") or []}
            except Exception:
                held = set()
            known_fn = _ha.order_known
        floor = _ax.auto_min_strength()
        out = []
        for kind, r in rows:
            sig = _ax.to_signal(r)
            out.append({"symbol": sig.get("symbol"), "direction": sig.get("direction"),
                        "strength": sig.get("confidence_score"), "row": kind,
                        "hl": (_hl_decision(sig, floor=floor, table=table, held=held,
                                            known_fn=known_fn)
                               if _ha.configured() else "Hyperliquid not configured")})
        return {"slot_start": start.isoformat(), "signals": out}
    except Exception:
        app.logger.exception("hl slot status failed")
        return {"error": "SLOT_STATUS_FAILED", "signals": []}


@app.get("/api/hl/strength-diag")
def api_hl_strength_diag():
    """Why is (or isn't) anything reaching the auto-exec floor right now?

    Runs the publish scan as a DRY RUN — nothing is written (no signals, no HL
    extras, no audit rows, no cache) — and returns every candidate's strength
    path (1H/2H, BTC, structure, liquidation, options, the v53 caps, any
    rejection), strongest first by pre-calibration strength, the published
    top three with their strength, and the HL extras that would be recorded
    (v55 boosts marked). Admin only: the HL admin token, CRON_SECRET, or a
    signed-in admin session. Query: n (lines, default 15, max 60).

    Also returns what was RECORDED at this slot's publish and HL's decision
    for each (opened / already open / not listed / below the floor / stale or
    rejected), since the dry run reflects prices NOW, not at the publish."""
    guard = _require_hl_admin()
    if guard:
        return guard
    import hl_autoexec as _ax
    try:
        n = max(1, min(int(request.args.get("n", 15)), 60))
    except ValueError:
        n = 15
    try:
        result = _compute_recommendations(dry_run=True)
    except Exception:
        app.logger.exception("strength diagnostic failed")
        return jsonify({"ok": False, "error_code": "STRENGTH_DIAG_FAILED"}), 500
    floor = _ax.auto_min_strength()
    now_top3 = [f"{r.get('symbol')} {r.get('direction')} "
                f"{r.get('display_strength') or r.get('strength')}"
                for r in result.get("recommendations") or []]
    slot = _hl_slot_status()
    return jsonify({
        "ok": True, "dry_run": True,
        "generated_at": result.get("generated_at"), "slot": result.get("slot"),
        "floor": floor, "auto_enabled": _ax.is_auto_enabled(),
        "bottom_read_boost": _bottom_read_boost(),
        # Coins with an active 1D bottom/top read in the stored daily list (0
        # also when the list is missing or stale — then nothing is boosted).
        "coins_with_bottom_reads": len(_hl_bottom_reads()),
        # What was actually RECORDED at this slot's publish, and what HL did
        # with each — the answer to "why didn't X open?".
        "recorded_this_slot": slot.get("signals") or [],
        **({"recorded_error": slot["error"]} if slot.get("error") else {}),
        # Everything below is the scan run NOW: what WOULD be published from
        # current prices. Signals publish (and HL trades) only at the slot's
        # publish run, so a coin scoring 69+ here mid-slot is not traded until
        # the next slot.
        "top3_if_published_now": now_top3,
        "hl_extra_if_published_now": result.get("hl_extra_preview") or [],
        "strength_diag_now": (result.get("strength_diag_full") or [])[:n],
        "live_data_effect_now": result.get("live_data_effect"),
    })


@app.get("/api/hl/decisions")
def api_hl_decisions():
    """What HL did with every recorded signal at the floor (or ?min=) over the
    last ?days= (default 10, max 14): opened (the exchange knows the order),
    not listed, stale entry, quiet market, rejected, auto-exec didn't run, or
    no record. Admin only (HL admin token, CRON_SECRET or an admin session)."""
    guard = _require_hl_admin()
    if guard:
        return guard
    try:
        days = max(1, min(int(request.args.get("days", 10)), 14))
    except ValueError:
        days = 10
    try:
        min_s = float(request.args["min"]) if request.args.get("min") else None
    except ValueError:
        min_s = None
    return jsonify({"ok": True, **_hl_decisions(days, min_s)})


@app.get("/api/hl/auto-status")
def api_hl_auto_status():
    """Would auto-execute run right now, and over how many Confirmed signals —
    without placing anything. Internal (admin token or CRON_SECRET)."""
    guard = _require_hl_admin()
    if guard:
        return guard
    import hl_autoexec as _ax
    import signal_publish as _sp
    body = _ax.gate_status()
    try:
        import kv as _kv
        # False = no shared KV store: app-side once-only claims don't persist
        # between serverless invocations (exchange-side checks still apply).
        body["durable_dedupe"] = _kv.kv_enabled()
    except Exception:
        body["durable_dedupe"] = False
    try:
        import db as _db
        if _db.db_configured():
            rows = _hl_confirmed_published(_signal_store(), _sp.strategy_version())
            body["confirmed_pending"] = [
                {"symbol": (r.get("symbol") or "").upper(),
                 "direction": r.get("direction"),
                 "confidence_score": r.get("confidence_score")}
                for r in rows]
    except Exception:
        body["confirmed_pending"] = None
    return jsonify(body)


@app.post("/api/hl/auto-execute")
def api_hl_auto_execute():
    """Execute the latest Confirmed-tier published set (Phase 4b). POST-only;
    internal (admin token or CRON_SECRET). Safe to call repeatedly — the
    exact-once claim and reconcile in open_position make a re-run a no-op for
    anything already placed."""
    guard = _require_hl_admin()
    if guard:
        return guard
    try:
        return jsonify(_hl_auto_execute_run())
    except Exception:
        app.logger.exception("hyperliquid auto-execute failed")
        return jsonify({"ok": False, "error_code": "HL_AUTO_EXECUTE_FAILED",
                        "error": "Hyperliquid auto-execute failed"}), 502


# ── Persisted signal history (Neon Postgres) ─────────────────────────────────
# Reads are public (the dashboard shows them). Every MUTATION requires the
# project's existing CRON_SECRET, the same protection the alert endpoints use —
# arbitrary clients must never be able to close, cancel or archive a signal.

def _signal_store():
    """Import the store lazily so a deploy without a database still boots."""
    import signal_store as _s
    return _s


def _deploy_env() -> str:
    """This deployment's environment label (production / preview / local)."""
    import deploy_context as _dc
    return _dc.environment()


def _db_guard():
    """Return an error response when the database is unusable, else None."""
    import db as _db
    if not _db.db_configured():
        return jsonify({"error": "Signal history is not configured",
                        "error_code": "DB_NOT_CONFIGURED"}), 503
    return None


def _internal_auth_ok() -> bool:
    """
    Same convention as /api/patterns/alert: a shared CRON_SECRET via bearer
    token or x-cron-secret header. When no secret is configured the mutation
    routes stay CLOSED rather than open — failing safe.
    """
    import os as _os
    secret = _os.getenv("CRON_SECRET", "")
    if not secret:
        return False
    auth = request.headers.get("authorization", "")
    hdr  = request.headers.get("x-cron-secret", "")
    return auth == f"Bearer {secret}" or hdr == secret


def _require_internal():
    if not _internal_auth_ok():
        return jsonify({"error": "Unauthorized", "error_code": "FORBIDDEN"}), 401
    return None


def _server_token_ok() -> bool:
    """A SERVER-SIDE secret only: the internal CRON_SECRET or the dedicated
    HL_ADMIN_TOKEN (Bearer or x-hl-token). No session is consulted. This is the
    headless/bootstrap credential — it does NOT accept a signed-in user of any
    role. Fail-closed when neither secret is configured or matches."""
    import os as _os
    if _internal_auth_ok():                              # CRON_SECRET path
        return True
    token = _os.getenv("HL_ADMIN_TOKEN", "")
    if not token:
        return False
    auth = request.headers.get("authorization", "")
    hdr = request.headers.get("x-hl-token", "")
    return auth == f"Bearer {token}" or hdr == token


def _hl_admin_ok() -> bool:
    """Auth for the Hyperliquid admin endpoints: a server token (CRON_SECRET or
    HL_ADMIN_TOKEN) OR a signed-in OPERATOR admin (session cookie), so the HL
    buttons work from the UI without exposing the token to the browser."""
    if _server_token_ok():
        return True
    try:
        import auth as _auth
        return _auth.is_admin()
    except Exception:                                    # noqa: BLE001
        return False


_HL_MANAGE_PATH = "/api/hl/manage"


def _token_ok(env_name: str, header: str) -> bool:
    """A narrow shared-secret check: env var `env_name` presented via `header`
    or `Authorization: Bearer`. Fail-closed when unset or under 16 characters;
    constant-time compare."""
    import hmac
    import os as _os
    token = _os.getenv(env_name, "")
    if len(token) < 16:                                  # unset or too weak → closed
        return False
    want = token.encode()
    hdr = request.headers.get(header, "")
    auth = request.headers.get("authorization", "")
    bearer = auth[7:] if auth.startswith("Bearer ") else ""
    return any(hmac.compare_digest(v.encode(), want) for v in (hdr, bearer) if v)


def _hl_manage_token_ok() -> bool:
    """The NARROW credential for the position manager only: HL_MANAGE_TOKEN via
    `x-hl-manage-token` or `Authorization: Bearer`. Meant for an outside
    scheduler (a Cloudflare Worker) so it never needs CRON_SECRET or the HL
    admin token. Accepted by /api/hl/manage and nothing else."""
    return _token_ok("HL_MANAGE_TOKEN", "x-hl-manage-token")


# The scheduled jobs an outside scheduler (the Cloudflare Worker) may trigger
# with SCHEDULER_TOKEN: publishing (which also runs HL auto-exec), the outcome
# monitor, the daily Telegram/Twitter run, pattern alerts, the daily data
# snapshots and the ML research collect/label jobs. POST only.
_SCHEDULER_PATHS = ("/api/cron/publish", "/api/cron/telegram", "/api/signals/monitor",
                    "/api/cron/close",
                    "/api/cron/daily", "/api/patterns/alert",
                    "/api/cron/etf-snapshot", "/api/cron/market-snapshot",
                    "/api/cron/tao-snapshot", "/api/cron/weekly-report",
                    "/api/research/ml/collect", "/api/research/ml/label",
                    "/api/cron/scalp", "/api/cron/rev-forward", "/api/cron/hl-liq",
                    "/api/cron/swiftedge", "/api/cron/polymarket", "/api/cron/exit-8h")


def _scheduler_token_ok() -> bool:
    """SCHEDULER_TOKEN (header `x-scheduler-token` or Bearer), valid ONLY for a
    POST to one of _SCHEDULER_PATHS. It cannot place orders directly, read the
    account, manage users or reach any other endpoint, so CRON_SECRET never has
    to leave Vercel and GitHub."""
    if request.method != "POST" or (request.path or "").rstrip("/") not in _SCHEDULER_PATHS:
        return False
    return _token_ok("SCHEDULER_TOKEN", "x-scheduler-token")


def _execution_pilot_token_ok():
    return (request.method == 'POST'
            and request.path in {'/api/research/execution-pilot/tick',
                                 '/api/research/execution-pilot/alert'}
            and _token_ok('EXECUTION_PILOT_TOKEN', 'x-execution-pilot-token'))


def _runtime_probe(fn) -> dict:
    t0 = time.time()
    try:
        fn()
        return {"ok": True, "ms": int((time.time() - t0) * 1000)}
    except Exception as exc:                             # noqa: BLE001
        return {"ok": False, "ms": int((time.time() - t0) * 1000), "error": type(exc).__name__}


@app.get("/api/hl/runtime")
def api_hl_runtime():
    """Where the server runs and which data sources answer from there (admin
    only). Binance futures geo-blocks some regions; when it fails, funding
    falls back to OKX and the OI / liquidation reads degrade - this says so.
    Read only: a few public pings and one KV read."""
    guard = _require_hl_admin()
    if guard:
        return guard
    import kv as _kv
    import hl_account as _ha
    s = _requests.Session()

    def get(url, **params):
        r = s.get(url, params=params or None, timeout=6)
        r.raise_for_status()
        return r
    probes = {
        "binance_spot": lambda: get("https://api.binance.com/api/v3/ping"),
        "binance_futures": lambda: get("https://fapi.binance.com/fapi/v1/premiumIndex",
                                       symbol="BTCUSDT"),
        "okx": lambda: get("https://www.okx.com/api/v5/public/funding-rate",
                           instId="BTC-USDT-SWAP"),
        "hyperliquid": lambda: _ha._post_info({"type": "meta"}),
        "kv": lambda: _kv.get_value(f"scalp:runs:{_deploy_env()}"),
    }
    with ThreadPoolExecutor(max_workers=len(probes)) as ex:
        futs = {k: ex.submit(_runtime_probe, fn) for k, fn in probes.items()}
        res = {k: f.result() for k, f in futs.items()}
    notes = []
    if not res["binance_futures"]["ok"]:
        notes.append("Binance futures is unreachable from this region: funding uses OKX, "
                     "liquidations and the Binance OI fallback are estimates (shown, not scored). "
                     "A non-US region (e.g. Frankfurt) would fix it - check the KV database's "
                     "region first, since every KV call crosses to it.")
    return jsonify({"region": os.getenv("VERCEL_REGION") or os.getenv("AWS_REGION") or "unknown",
                    "env": _deploy_env(), "probes": res, "notes": notes,
                    "kv_configured": _kv.kv_enabled()})


def _require_hl_admin():
    if not _hl_admin_ok():
        return jsonify({"error": "Unauthorized", "error_code": "FORBIDDEN"}), 401
    return None


# ── Dashboard authentication ─────────────────────────────────────────────────
# Enforcement is centralized here and DEFAULT-OFF (AUTH_REQUIRED). When on, every
# /api/* route needs a session EXCEPT the auth + health endpoints and any request
# that already carries valid internal auth (CRON_SECRET or the HL admin token) —
# so the crons, the GitHub workflows and token-driven HL calls keep working while
# the browser-facing API sits behind login.

_AUTH_ALWAYS_OPEN = ("/api/auth/login", "/api/auth/logout", "/api/auth/me")


@app.before_request
def _enforce_dashboard_auth():
    import auth as _auth
    if not _auth.enforcement_enabled():
        return None
    p = (request.path or "")
    if not p.startswith("/api/"):
        return None                                       # static/dashboard: not Flask's to gate
    if p.rstrip("/") in _AUTH_ALWAYS_OPEN or p.startswith("/api/health"):
        return None
    # Internal callers (CRON_SECRET) and token-driven HL admin bypass the LOGIN
    # gate — they authenticate their own way and must keep working headless. Use
    # the FAIL-CLOSED internal check (not _cron_authorized, which is permissive
    # when CRON_SECRET is unset) so a missing secret can never open the gate.
    # Dedicated report handler always authenticates, even with login disabled.
    if request.endpoint in ("api_scalp_ml_monitor", "api_scalp_chop_monitor") and request.method == "GET":
        return None
    if _internal_auth_ok() or _hl_admin_ok():
        return None
    # The narrow manager token opens exactly one path, nothing else.
    if p.rstrip("/") == _HL_MANAGE_PATH and request.method == "POST" and _hl_manage_token_ok():
        return None
    # The narrow scheduler token opens only the scheduled-job paths (POST).
    if _scheduler_token_ok():
        return None
    if _execution_pilot_token_ok():
        return None
    u = _auth.current_user()
    if u is None:
        return jsonify({"error": "Authentication required",
                        "error_code": "AUTH_REQUIRED"}), 401
    # Role visibility (separation of duties): trades / tracker / publish /
    # Hyperliquid are the OPERATOR's (admin) — a user or user_admin session is
    # refused server-side, not merely hidden in the UI. Internal-token callers
    # already returned above, so this only restricts browser sessions.
    # superadmin = admin + their own mainnet book (each /api/hl/1d handler checks
    # whose book it is); only the operator roles reach the trades surfaces.
    if _is_trades_path(p) and u.get("role") not in ("admin", "superadmin"):
        return jsonify({"error": "Not permitted for this role",
                        "error_code": "FORBIDDEN_ROLE"}), 403
    return None


# Trades / tracker / publish / Hyperliquid surfaces — admin-only for a session.
# (User management lives under /api/auth/users and is gated to user_admin in its
# own handlers; /api/auth/* is never a trades path.)
_TRADES_PREFIXES = ("/api/recommendations", "/api/paper", "/api/hl", "/api/telegram")


def _is_trades_path(p: str) -> bool:
    if p.startswith("/api/signals"):
        return True
    return any(p == pre or p.startswith(pre + "/") or p.startswith(pre + "?")
               for pre in _TRADES_PREFIXES)


@app.post("/api/auth/login")
def api_auth_login():
    import auth as _auth
    if not _auth.secret_configured():
        return jsonify({"ok": False, "error_code": "AUTH_NOT_CONFIGURED",
                        "error": "APP_SECRET_KEY is not set"}), 503
    body = _json_body()
    username = _req_str(body.get("username")) or _req_str(request.form.get("username"))
    password = _req_str(body.get("password")) or _req_str(request.form.get("password"))
    if not username or not password:
        return jsonify({"ok": False, "error_code": "BAD_PARAMS",
                        "error": "username and password required"}), 400
    username = username.strip()
    try:
        user = _auth.do_login(username, password)
    except Exception:
        app.logger.exception("login failed")
        return jsonify({"ok": False, "error_code": "AUTH_ERROR"}), 500
    if not user:
        # One message for every failure mode — no user enumeration.
        return jsonify({"ok": False, "error_code": "INVALID_CREDENTIALS",
                        "error": "invalid username or password"}), 401
    return jsonify({"ok": True, "user": {"username": user["username"],
                                         "role": user["role"]}})


@app.post("/api/auth/logout")
def api_auth_logout():
    import auth as _auth
    _auth.clear_session()
    return jsonify({"ok": True})


@app.get("/api/auth/me")
def api_auth_me():
    import auth as _auth
    u = _auth.current_user()
    if not u:
        return jsonify({"authenticated": False,
                        "auth_required": _auth.enforcement_enabled(),
                        "auth_configured": _auth.secret_configured()}), 401
    return jsonify({"authenticated": True,
                    "user": {"username": u.get("username"), "role": u.get("role")},
                    "auth_required": _auth.enforcement_enabled()})


@app.get("/api/auth/users")
def api_auth_users_list():
    import auth as _auth
    import user_store as _us
    if not _auth.can_manage_users():
        return jsonify({"error": "User admin only", "error_code": "FORBIDDEN"}), 403
    try:
        return jsonify({"users": _us.list_users()})
    except Exception:
        app.logger.exception("list users failed")
        return jsonify({"error": "Unavailable", "error_code": "AUTH_ERROR"}), 500


@app.post("/api/auth/users")
def api_auth_users_create():
    """Create an account. A user_admin SESSION may create users from the UI; to
    BOOTSTRAP the first accounts (before any user_admin exists) the internal
    CRON_SECRET or HL_ADMIN_TOKEN is accepted instead."""
    import auth as _auth
    import user_store as _us
    # user_admin session, or the SERVER token for bootstrap. Not an admin session
    # (the operator does not manage users) — _server_token_ok excludes sessions.
    if not (_auth.can_manage_users() or _server_token_ok()):
        return jsonify({"error": "Forbidden", "error_code": "FORBIDDEN"}), 403
    body = _json_body()
    username = _req_str(body.get("username"))
    password = _req_str(body.get("password"))
    role = _req_str(body.get("role"))
    data_owner = _req_str(body.get("data_owner"))
    if (username is None or password is None or (body.get("role") is not None and role is None)
            or (body.get("data_owner") is not None and data_owner is None)):
        return jsonify({"ok": False, "error_code": "BAD_PARAMS",
                        "error": "username, password (and role / data_owner, if given) must be strings"}), 400
    username = username.strip()
    role = (role or "user").strip().lower()
    try:
        user = _us.create_user(username, password, role=role,
                               **({"data_owner": data_owner} if data_owner else {}))
    except _us.UserValidationError as exc:
        return jsonify({"ok": False, "error_code": "INVALID_USER",
                        "error": str(exc)}), 400
    except _us.AuthUnavailable as exc:
        return jsonify({"ok": False, "error_code": "AUTH_NOT_MIGRATED",
                        "error": str(exc)}), 503
    except Exception:
        app.logger.exception("create user failed")
        return jsonify({"ok": False, "error_code": "AUTH_ERROR"}), 500
    return jsonify({"ok": True, "user": user})


def _req_str(value):
    """A JSON field coerced to str, or None when it is missing or a non-string
    (a JSON number/bool/list). Callers treat None as a 400 rather than letting a
    later .strip()/len() raise and surface as a 500."""
    return value if isinstance(value, str) else None


def _json_body():
    """The request's JSON as a MAPPING. request.get_json() can return a list,
    string or number for a truthy non-object body (e.g. `[1]`), on which `.get()`
    would raise — so anything that is not a dict becomes {} and the field checks
    turn it into a clean 400."""
    body = request.get_json(silent=True)
    return body if isinstance(body, dict) else {}


def _bad_uuid(uid):
    """A 400 response when `uid` is not a valid UUID, else None. The app_users id
    is a UUID column, so a malformed path segment would otherwise reach Postgres
    and raise an invalid-text-representation error surfaced as a 500."""
    import uuid as _uuid
    try:
        _uuid.UUID(str(uid))
        return None
    except (ValueError, TypeError, AttributeError):
        return jsonify({"ok": False, "error_code": "BAD_PARAMS",
                        "error": "invalid user id"}), 400


def _require_user_admin_session():
    """User-management gate. Returns an error response or None. These mutate
    EXISTING accounts, so the bootstrap token is NOT accepted — only a signed-in
    user_admin (the account-manager role; the operator admin cannot manage
    users)."""
    import auth as _auth
    if not _auth.can_manage_users():
        return jsonify({"error": "User admin only", "error_code": "FORBIDDEN"}), 403
    return None


def _forbid_self(uid):
    """Block a user_admin from changing their OWN role/status/existence — prevents
    self-escalation (e.g. promoting oneself to admin) and self-lockout. Returns an
    error response or None. (Changing one's own password uses /api/auth/password.)"""
    import auth as _auth
    u = _auth.current_user()
    if u and str(u.get("id")) == str(uid):
        return jsonify({"error": "cannot change your own account here; ask another user_admin",
                        "error_code": "FORBIDDEN_SELF"}), 403
    return None


def _user_mgmt(fn, *, ok_key="user"):
    """Run a user_store mutation and map its errors to responses uniformly."""
    import user_store as _us
    try:
        result = fn()
    except _us.LastAdminError as exc:
        return jsonify({"ok": False, "error_code": "LAST_ADMIN",
                        "error": str(exc)}), 409
    except _us.UserValidationError as exc:
        return jsonify({"ok": False, "error_code": "INVALID_USER",
                        "error": str(exc)}), 400
    except _us.MigrationRequired as exc:
        return jsonify({"ok": False, "error_code": "MIGRATION_REQUIRED",
                        "error": str(exc)}), 503
    except _us.AuthUnavailable as exc:
        return jsonify({"ok": False, "error_code": "AUTH_NOT_MIGRATED",
                        "error": str(exc)}), 503
    except Exception:
        app.logger.exception("user management op failed")
        return jsonify({"ok": False, "error_code": "AUTH_ERROR"}), 500
    return jsonify({"ok": True, ok_key: result})


@app.post("/api/auth/users/<uid>/password")
def api_auth_user_reset_password(uid):
    guard = _require_user_admin_session()
    if guard:
        return guard
    bad = _bad_uuid(uid)
    if bad:
        return bad
    import user_store as _us
    pw = _req_str(_json_body().get("password"))
    if pw is None:
        return jsonify({"ok": False, "error_code": "BAD_PARAMS",
                        "error": "password must be a string"}), 400
    return _user_mgmt(lambda: _us.set_password(uid, pw))


@app.get("/api/auth/setup")
def api_auth_setup_status():
    """Mainnet books setup state for the account manager's Users panel."""
    guard = _require_user_admin_session()
    if guard:
        return guard
    import hl_books as _hb
    try:
        return jsonify({"ok": True, **_hb.setup_status()})
    except Exception:
        app.logger.exception("setup status failed")
        return jsonify({"ok": False, "error": "database unavailable"}), 503


@app.post("/api/auth/setup/mainnet-books")
def api_auth_setup_books():
    """The account manager's one-click setup: runs migration 028 (superadmin
    profile, data owners, mainnet books, app settings). Idempotent."""
    guard = _require_user_admin_session()
    if guard:
        return guard
    import hl_books as _hb
    try:
        st = _hb.apply_setup()
    except Exception as exc:
        from db import sanitize_db_error
        app.logger.exception("mainnet books setup failed")
        return jsonify({"ok": False, "error": f"setup failed: {sanitize_db_error(exc)}"[:300]}), 500
    return jsonify({"ok": True, **st})


@app.post("/api/auth/setup/mainnet-owner")
def api_auth_setup_owner():
    """Which data owner owns the book whose keys are in Vercel
    ({"data_owner": "santosh"}, "" to clear). Account manager only."""
    guard = _require_user_admin_session()
    if guard:
        return guard
    import hl_books as _hb
    v = _json_body().get("data_owner")
    if v is not None and not isinstance(v, str):
        return jsonify({"ok": False, "error": "data_owner must be a string"}), 400
    try:
        _hb.set_owner(v)
        return jsonify({"ok": True, **_hb.setup_status()})
    except _hb.BookError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except _hb.BooksUnavailable as exc:
        return jsonify({"ok": False, "error": str(exc)}), 409
    except Exception:
        app.logger.exception("set mainnet owner failed")
        return jsonify({"ok": False, "error": "database unavailable"}), 503


@app.post("/api/auth/users/<uid>/data-owner")
def api_auth_user_set_data_owner(uid):
    """Map a user to a DATA OWNER ({"data_owner": "santosh"}, or "" to unmap):
    whose 1D mainnet book a superadmin sees. Account manager (user_admin) only."""
    guard = _require_user_admin_session()
    if guard:
        return guard
    bad = _bad_uuid(uid)
    if bad:
        return bad
    import user_store as _us
    v = _json_body().get("data_owner")
    if v is not None and not isinstance(v, str):
        return jsonify({"ok": False, "error_code": "BAD_PARAMS", "error": "data_owner must be a string"}), 400
    return _user_mgmt(lambda: _us.set_data_owner(uid, v))


@app.post("/api/auth/users/<uid>/role")
def api_auth_user_set_role(uid):
    guard = _require_user_admin_session()
    if guard:
        return guard
    bad = _bad_uuid(uid)
    if bad:
        return bad
    mine = _forbid_self(uid)                              # no self-promotion
    if mine:
        return mine
    import user_store as _us
    role = _req_str(_json_body().get("role"))
    if role is None:
        return jsonify({"ok": False, "error_code": "BAD_PARAMS",
                        "error": "role must be a string"}), 400
    return _user_mgmt(lambda: _us.set_role(uid, role.strip().lower()))


@app.post("/api/auth/users/<uid>/disable")
def api_auth_user_set_disabled(uid):
    guard = _require_user_admin_session()
    if guard:
        return guard
    bad = _bad_uuid(uid)
    if bad:
        return bad
    mine = _forbid_self(uid)                              # no self-disable (lockout)
    if mine:
        return mine
    import user_store as _us
    body = _json_body()
    disabled = body.get("disabled")
    # Require the key to be PRESENT and a real JSON boolean — no default. A
    # missing key (e.g. a non-object body coerced to {}) or a truthy string must
    # not silently disable the target; that is a destructive action.
    if "disabled" not in body or not isinstance(disabled, bool):
        return jsonify({"ok": False, "error_code": "BAD_PARAMS",
                        "error": "disabled must be present and true or false (boolean)"}), 400
    return _user_mgmt(lambda: _us.set_disabled(uid, disabled))


@app.delete("/api/auth/users/<uid>")
def api_auth_user_delete(uid):
    guard = _require_user_admin_session()
    if guard:
        return guard
    bad = _bad_uuid(uid)
    if bad:
        return bad
    mine = _forbid_self(uid)                              # no self-delete (lockout)
    if mine:
        return mine
    import user_store as _us
    return _user_mgmt(lambda: _us.delete_user(uid), ok_key="deleted")


@app.post("/api/auth/password")
def api_auth_change_own_password():
    """Any signed-in user changes their OWN password after confirming the current
    one. Not admin-gated — it only ever touches the caller's account."""
    import auth as _auth
    import user_store as _us
    u = _auth.current_user()
    if not u:
        return jsonify({"error": "Authentication required",
                        "error_code": "AUTH_REQUIRED"}), 401
    body = _json_body()
    current = _req_str(body.get("current_password"))
    new = _req_str(body.get("new_password"))
    if current is None or new is None:
        return jsonify({"ok": False, "error_code": "BAD_PARAMS",
                        "error": "current_password and new_password must be strings"}), 400
    # Verify-and-replace happen in ONE row-locked transaction (user_store), so an
    # admin reset cannot interleave between the check and the write.
    try:
        updated = _us.change_own_password(u["id"], current, new)
    except _us.BadCurrentPassword:
        return jsonify({"ok": False, "error_code": "INVALID_CREDENTIALS",
                        "error": "current password is incorrect"}), 401
    except _us.UserValidationError as exc:
        return jsonify({"ok": False, "error_code": "INVALID_USER",
                        "error": str(exc)}), 400
    except _us.MigrationRequired as exc:
        return jsonify({"ok": False, "error_code": "MIGRATION_REQUIRED",
                        "error": str(exc)}), 503
    except _us.AuthUnavailable as exc:
        return jsonify({"ok": False, "error_code": "AUTH_NOT_MIGRATED",
                        "error": str(exc)}), 503
    except Exception:
        app.logger.exception("self password change failed")
        return jsonify({"ok": False, "error_code": "AUTH_ERROR"}), 500
    # The change bumped the session version, which would revoke THIS cookie too.
    # Re-issue the caller's session at the new version so they stay logged in
    # while any OTHER sessions (the point of the change) are invalidated.
    _auth.set_session(updated)
    return jsonify({"ok": True})


def _int_arg(name, default, lo, hi):
    """Bounded integer query parameter — never trust the client's number."""
    try:
        v = int(request.args.get(name, default))
    except (TypeError, ValueError):
        return default
    return max(lo, min(v, hi))


def _db_error_response(exc):
    import db as _db
    msg = _db.sanitize_db_error(exc)
    print(f"[signals-api] {msg}")
    return jsonify({"error": "Signal history unavailable",
                    "error_code": "DB_UNAVAILABLE"}), 503


@app.get("/api/signals/active")
def api_signals_active():
    """
    Signals still working (OPEN / PARTIAL_TP). Archived rows excluded.

    Scoped to THIS deployment's environment by default, so a production
    deployment never serves signals a preview deploy wrote into the shared
    database. ?environment=all to see every environment.
    """
    guard = _db_guard()
    if guard:
        return guard
    store = _signal_store()
    try:
        items = store.list_active_signals(
            limit=_int_arg("limit", 50, 1, 100),
            environment=request.args.get("environment"))
        return jsonify({"items": items, "count": len(items),
                        "environment": _deploy_env()})
    except store.SignalValidationError as exc:
        return jsonify({"error": str(exc), "error_code": "BAD_REQUEST"}), 400
    except Exception as exc:
        return _db_error_response(exc)


@app.get("/api/signals/history")
def api_signals_history():
    """
    Paginated history, newest first.

    Filters: symbol, timeframe, direction, status (repeatable), strategy_version,
    exchange, include_archived=1, environment. Archived rows are hidden by
    default, and results are scoped to this deployment's environment unless
    environment=all (or a specific slug) is given. include_targets=1 adds each
    signal's target ladder (one extra query for the page).
    """
    guard = _db_guard()
    if guard:
        return guard
    store = _signal_store()
    try:
        page = store.list_signals(
            statuses=request.args.getlist("status") or None,
            symbol=request.args.get("symbol"),
            timeframe=request.args.get("timeframe"),
            direction=request.args.get("direction"),
            strategy_version=request.args.get("strategy_version"),
            exchange=request.args.get("exchange"),
            include_archived=request.args.get("include_archived") == "1",
            environment=request.args.get("environment"),
            limit=_int_arg("limit", store.DEFAULT_PAGE_SIZE, 1, store.MAX_PAGE_SIZE),
            offset=_int_arg("offset", 0, 0, 10_000_000),
        )
        if request.args.get("include_targets") == "1":
            store.attach_targets(page.get("items") or [])
        return jsonify(page)
    except store.SignalValidationError as exc:
        return jsonify({"error": str(exc), "error_code": "BAD_REQUEST"}), 400
    except Exception as exc:
        return _db_error_response(exc)


@app.get("/api/signals/outcomes")
def api_signals_outcomes():
    """Completed signals only — the closed-outcome view."""
    guard = _db_guard()
    if guard:
        return guard
    store = _signal_store()
    try:
        return jsonify(store.list_signals(
            statuses=["TP_HIT", "SL_HIT", "CLOSED", "EXPIRED", "CANCELLED"],
            symbol=request.args.get("symbol"),
            strategy_version=request.args.get("strategy_version"),
            include_archived=request.args.get("include_archived") == "1",
            environment=request.args.get("environment"),
            limit=_int_arg("limit", store.DEFAULT_PAGE_SIZE, 1, store.MAX_PAGE_SIZE),
            offset=_int_arg("offset", 0, 0, 10_000_000),
        ))
    except store.SignalValidationError as exc:
        return jsonify({"error": str(exc), "error_code": "BAD_REQUEST"}), 400
    except Exception as exc:
        return _db_error_response(exc)


def _report_sample_window(rows):
    limit = _int_arg("limit", 500, 1, 1000)
    offset = _int_arg("offset", 0, 0, 10000000)
    return {"rows_analyzed": len(rows), "limit": limit, "offset": offset,
            "possibly_truncated": len(rows) == limit,
            "next_offset": offset + len(rows) if len(rows) == limit else None,
            "oldest_closed_at": rows[-1].get("closed_at") if rows else None,
            "newest_closed_at": rows[0].get("closed_at") if rows else None,
            "scope": "bounded closed-trade sample; not a lifetime account",
            "total_matching_rows": None}


@app.get("/api/signals/postmortem-report")
def api_signals_postmortem_report():
    """
    Aggregate postmortem across CLOSED signals — why the losers lost.

    Reads every terminal signal of a strategy_version with its decision
    snapshot, and ranks the decision-time flags by how much more often they
    preceded a loss than a win. Read-only, and it changes no live parameter:
    any weighting change it suggests is a new strategy_version, backtested and
    human-approved.

    Query params:
      strategy_version   which rule-set (default: the current default). Rows
                         are never pooled across versions — v44 and v45 stops,
                         targets and strength differ, so their trades are not
                         comparable.
      environment        environment scope (defaults to this deployment's)
      limit              max closed rows to pull (default 500)
      min_strength       only trades with confidence_score >= this (e.g. 69 to
                         inspect the "Confirmed" tier in isolation)
      max_strength       only trades with confidence_score < this (e.g. pair with
                         min_strength=51, max_strength=69 for the "Strong" tier)
    """
    guard = _db_guard()
    if guard:
        return guard
    store = _signal_store()
    import postmortem_report as _pm
    sver = request.args.get("strategy_version") or _strategy_version_for_reports()

    import math as _math

    def _farg(name):
        """Parse a strength bound. Absent/empty -> None. A malformed or
        non-finite value (e.g. 'oops', 'NaN', 'Infinity') is REJECTED rather
        than silently dropped, so a typo'd bound can never masquerade as an
        unfiltered tier analysis (or echo non-standard JSON numbers)."""
        v = request.args.get(name)
        if v is None or v == "":
            return None
        try:
            f = float(v)
        except (TypeError, ValueError):
            raise ValueError(name)
        if not _math.isfinite(f):
            raise ValueError(name)
        return f
    try:
        lo, hi = _farg("min_strength"), _farg("max_strength")
    except ValueError as bad:
        return jsonify({"error": f"invalid {bad} (expected a finite number)"}), 400

    try:
        rows = store.list_closed_with_snapshots(
            strategy_version=sver,
            environment=request.args.get("environment"),
            include_archived=True,       # analytics keep archived history
            min_strength=lo, max_strength=hi,
            offset=_int_arg("offset", 0, 0, 10000000),
            limit=_int_arg("limit", 500, 1, 1000))
        if lo is not None or hi is not None:
            # Same discriminators, but over only a strength band — so we can see
            # what separates winners from losers WITHIN the 69+ cohort rather
            # than across all trades. build_report splits win/loss itself.
            def _in_band(r):
                cs = r.get("confidence_score")
                if cs is None:
                    return False
                cs = float(cs)
                return (lo is None or cs >= lo) and (hi is None or cs < hi)
            rows = [r for r in rows if _in_band(r)]
        report = _pm.build_report(rows, strategy_version=sver)
        report["sample_window"] = _report_sample_window(rows)
        if lo is not None or hi is not None:
            report["strength_band"] = {"min": lo, "max": hi, "rows": len(rows)}
        return jsonify(report)
    except Exception as exc:
        return _db_error_response(exc)


@app.get("/api/signals/indicator-attribution")
def api_signals_indicator_attribution():
    """Which parts of the strength score earned their points on REAL closed
    signals: per section (incl. the live-only funding / order book /
    long-short ones), the realised return when it pushed with the trade vs
    against / silent, and the edge. Uses signals recorded since the score
    breakdown started being stored. Query: limit (default 1000), min_with
    (default 10), strategy_version. Admin only."""
    guard = _require_hl_admin()
    if guard:
        return guard
    guard = _db_guard()
    if guard:
        return guard
    import live_attribution as _la
    store = _signal_store()
    try:
        rows = store.list_closed_with_snapshots(
            strategy_version=request.args.get("strategy_version"),
            include_archived=True,
            limit=_int_arg("limit", 1000, 1, 1000))
        return jsonify({"ok": True, **_la.report(
            rows, min_with=_int_arg("min_with", _la.MIN_WITH, 1, 1000))})
    except Exception as exc:
        return _db_error_response(exc)


@app.get("/api/signals/analytics")
def api_signals_analytics():
    """
    Read-off analytics across CLOSED signals — the questions the postmortem does
    not ask: is the published strength calibrated (does a higher number actually
    win more?), where do winners and losers separate on excursion, are the TP
    rungs ever reached, and how/when do trades resolve.

    Reads the same closed-with-snapshot feed as the postmortem. Read-only, and it
    changes no live parameter.

    Query params:
      strategy_version   which rule-set (default: the current default). Rows are
                         never pooled across versions.
      environment        environment scope (defaults to this deployment's)
      limit              max closed rows to pull (default 500)
    """
    guard = _db_guard()
    if guard:
        return guard
    store = _signal_store()
    import signal_analytics as _an
    sver = request.args.get("strategy_version") or _strategy_version_for_reports()
    try:
        rows = store.list_closed_with_snapshots(
            strategy_version=sver,
            environment=request.args.get("environment"),
            include_archived=True,       # analytics keep archived history
            offset=_int_arg("offset", 0, 0, 10000000),
            limit=_int_arg("limit", 500, 1, 1000))
        report = _an.build_analytics(rows, strategy_version=sver)
        report["sample_window"] = _report_sample_window(rows)
        return jsonify(report)
    except Exception as exc:
        return _db_error_response(exc)


@app.get("/api/paper/account")
def api_paper_account():
    """
    Paper account — what auto-executing the published signals would have made or
    lost at a fixed notional. Pure preview over the CLOSED-signal feed: no keys,
    no orders, no exchange. This is the safe first step before any live executor.

    Query params:
      trade_size_usd    notional per trade (default 1.0). Below Hyperliquid's
                        ~$10 minimum it models a trade the exchange would reject —
                        fine for simulation, flagged in live_readiness.
      start_balance_usd starting paper balance (default 1000)
      fee_bps           taker fee per side in basis points (default 3.5)
      strategy_version  which rule-set (default: current). Rows are one version.
      environment       environment scope (defaults to this deployment's)
      limit             max closed rows to pull (default 500)
    """
    guard = _db_guard()
    if guard:
        return guard
    store = _signal_store()
    import paper_account as _pa
    sver = request.args.get("strategy_version") or _strategy_version_for_reports()
    try:
        size = float(request.args.get("trade_size_usd", 1.0))
        start = float(request.args.get("start_balance_usd", 1000.0))
        fee = float(request.args.get("fee_bps", _pa.DEFAULT_FEE_BPS))
        lev = float(request.args.get("leverage", 1.0))
    except (TypeError, ValueError):
        return jsonify({"error": "trade_size_usd, start_balance_usd, fee_bps and "
                        "leverage must be numbers", "error_code": "BAD_REQUEST"}), 400
    try:
        rows = store.list_closed_with_snapshots(
            strategy_version=sver,
            environment=request.args.get("environment"),
            include_archived=True,       # analytics keep archived history
            offset=_int_arg("offset", 0, 0, 10000000),
            limit=_int_arg("limit", 500, 1, 1000))
    except Exception as exc:
        return _db_error_response(exc)
    try:
        report = _pa.build_paper_account(
            rows, trade_size_usd=size, start_balance_usd=start,
            fee_bps=fee, leverage=lev, strategy_version=sver)
        report["sample_window"] = _report_sample_window(rows)
        return jsonify(report)
    except _pa.PaperAccountConfigError as exc:
        return jsonify({"error": str(exc), "error_code": "BAD_REQUEST"}), 400


@app.get("/api/signals/timing-report")
def api_signals_timing_report():
    """
    When and on what timeframe the trades work — POOLED across every
    strategy_version, because timeframe and time-of-day are structural, not a
    property of one rule-set (pooling per-version would only starve the buckets).

    Two reads: timeframe efficiency (win rate, expectancy, and expectancy per day
    of capital at risk for 1H / 2H / 4H) and session performance (win rate and
    expectancy by non-overlapping UTC session and by hour). Read-only; a filter it
    suggests is a new strategy_version, not a live change.

    Query params:
      environment   environment scope (defaults to this deployment's)
      limit         max closed rows to pull (default 500)
    """
    guard = _db_guard()
    if guard:
        return guard
    store = _signal_store()
    import signal_analytics as _an
    try:
        # The timing report reads only signal-row fields (timeframe, timestamps,
        # realized return, version) — never the snapshot JSONB. Pooling every
        # version through list_closed_with_snapshots pulled ~hundreds of heavy
        # indicator_values/market_context blobs and timed out; list_signals is
        # the lean, snapshot-free fetch that carries everything this needs.
        result = store.list_signals(
            statuses=sorted(store.TERMINAL_STATUSES),
            strategy_version=None,          # pool every version on purpose
            environment=request.args.get("environment"),
            include_archived=True,          # timing analytics keep archived history
            with_total=False,
            limit=_int_arg("limit", 500, 1, store.MAX_PAGE_SIZE))
        return jsonify(_an.build_timing_report(result.get("items", [])))
    except Exception as exc:
        return _db_error_response(exc)


@app.get("/api/signals/cadence")
def api_signals_cadence():
    """
    How fast the closed-trade sample is filling for a strategy_version, and when
    the postmortem milestones (~15 and ~30 closed) land at the current rate.

    v45 reset the count — v44 and v45 trades are not poolable. Read-only; the
    projection is an estimate that moves as the rate settles, and `now` is the
    server clock at request time.

    Query params: `strategy_version` (default: current), `environment`, `limit`.
    """
    guard = _db_guard()
    if guard:
        return guard
    store = _signal_store()
    import postmortem_report as _pm
    sver = request.args.get("strategy_version") or _strategy_version_for_reports()
    limit = _int_arg("limit", 1000, 1, store.MAX_PAGE_SIZE)
    try:
        got, offset = [], 0
        while len(got) < limit:
            page = store.list_signals(
                strategy_version=sver,
                environment=request.args.get("environment"),
                include_archived=True,      # cadence analytics keep archived history
                limit=min(limit - len(got), store.MAX_PAGE_SIZE),
                offset=offset, with_total=False)
            items = page.get("items") or []
            got.extend(items)
            if len(items) < store.MAX_PAGE_SIZE:
                break
            offset += len(items)
        rep = _pm.cadence_report(got, now=datetime.now(timezone.utc))
        rep["strategy_version"] = sver
        return jsonify(rep)
    except Exception as exc:
        return _db_error_response(exc)


@app.get("/api/signals/postmortems")
def api_signals_postmortems():
    """Post-trade analyses, newest first."""
    guard = _db_guard()
    if guard:
        return guard
    store = _signal_store()
    try:
        return jsonify(store.list_postmortems(
            outcome=request.args.get("outcome"),
            strategy_version=request.args.get("strategy_version"),
            limit=_int_arg("limit", store.DEFAULT_PAGE_SIZE, 1, store.MAX_PAGE_SIZE),
            offset=_int_arg("offset", 0, 0, 10_000_000),
        ))
    except Exception as exc:
        return _db_error_response(exc)


_DASHBOARD_BUILD: dict = {}

def dashboard_build() -> Optional[str]:
    """
    The ``?v=`` stamp on dashboard.js, read out of index.html.

    Served to the page so it can tell whether the JS it is running is the JS
    this deploy ships. An installed PWA can keep an old bundle alive across a
    deploy — the tracker then renders through a fallback path and simply looks
    like the grouping and collapse controls were removed, with nothing on screen
    saying otherwise.

    Parsed rather than hard-coded: a constant here would be one more thing to
    remember to bump, and a build stamp that lies is worse than none.
    """
    if "value" in _DASHBOARD_BUILD:
        return _DASHBOARD_BUILD["value"]
    value = None
    try:
        path = os.path.join(os.path.dirname(os.path.dirname(__file__)),
                            "dashboard", "index.html")
        with open(path, "r", encoding="utf-8") as fh:
            m = re.search(r"dashboard\.js\?v=(\w+)", fh.read())
        value = m.group(1) if m else None
    except Exception:
        value = None                     # never break a response over this
    _DASHBOARD_BUILD["value"] = value
    return value


def _tracker_prices(symbols) -> dict:
    """
    Live price per symbol for the tracker, best-effort.

    A missing price is NOT an error — the row renders without live progress
    rather than reporting a move of zero.

    Two tiers, cheapest first:

    1. **Peek** at the analysis cache. Free when the dashboard is already warm,
       and it never BUILDS one. Calling ``get_analysis`` here was the bug: on a
       cold serverless instance nothing is cached, so every symbol triggered a
       full ``build_analysis`` — candles, funding, open interest, CVD, on-chain
       — just to read one number. With forty-odd working signals and a 6s
       budget, nothing finished and the whole table rendered priceless.
    2. **One ticker call** for whatever is left, the same cheap path
       ``/api/prices`` uses. Milliseconds each, so the budget is now generous
       rather than hopeless.
    """
    wanted = {s for s in symbols if s}
    if not wanted:
        return {}

    out: dict = {}
    remaining = set()
    for sym in wanted:
        key = _analysis_cache_key(sym, "2H")
        with _analysis_cache_lock:
            entry = _analysis_cache.get((sym, "2H"))
        data = entry["data"] if entry and entry.get("key") == key else None
        price = data and (data.get("live_price")
                          or (data.get("signal") or {}).get("current_price"))
        if price:
            out[sym] = price
        else:
            remaining.add(sym)

    if not remaining:
        return out

    def _one(sym):
        # Retired symbols included: the tracker still shows their open trades,
        # and a row without live progress is the thing this avoids.
        base = _exchange_pair(sym)
        if not base:
            return sym, None
        return sym, client.get_current_price(base)

    # In parallel AND on a deadline. The tracker's job is to show the state of
    # your trades; live progress is a bonus on top. Serially, one slow upstream
    # fetch held the whole table hostage — and even in parallel, a stalled
    # provider would. Past the budget we return what arrived and the remaining
    # rows simply render without live progress, which build_row already handles.
    budget = float(os.getenv("TRACKER_PRICE_BUDGET_S", "6") or 6)
    # One ticker call each, so the pool can be wide: the limit is the provider's
    # patience, not ours. Forty working signals at six workers meant seven waves.
    ex = ThreadPoolExecutor(max_workers=min(len(remaining), 16))
    try:
        futures = [ex.submit(_one, s) for s in remaining]
        try:
            for fut in as_completed(futures, timeout=budget):
                try:
                    sym, price = fut.result()
                except Exception:
                    continue
                if price:
                    out[sym] = price
        except (FuturesTimeout, TimeoutError):
            # Aliases of each other on 3.11+, distinct classes before it.
            print(f"[tracker] price budget {budget}s exceeded — "
                  f"{len(out)}/{len(wanted)} symbols priced "
                  f"({len(wanted) - len(remaining)} from cache)")
    finally:
        # Do not block the response waiting for the stragglers to finish.
        ex.shutdown(wait=False, cancel_futures=True)
    return out


@app.get("/api/signals/tracker")
def api_signals_tracker():
    """
    Working signals, plus trades that closed in the last few days.

    This is the "how is it going" view: ladder state, distance to the next
    target, distance to the stop, and the next course of action. Read-only —
    it reports what the monitor recorded, and never advances a signal itself.

    ?days=N widens the closed window (default 3, max 30).
    ?environment=all includes rows written by other deployments.
    """
    guard = _db_guard()
    if guard:
        return guard
    store = _signal_store()
    import signal_tracker as tracker
    days = _int_arg("days", tracker.CLOSED_WINDOW_DAYS, 1, 365)
    env = request.args.get("environment")
    import signal_publish as _sp
    try:
        active = store.list_active_signals(limit=100, environment=env)
        closed = []
        for page in range(1 if days <= 3 else 4 if days <= 31 else 20):   # 100 a page
            got = store.list_signals(statuses=list(tracker.TERMINAL_STATUSES),
                                     environment=env, limit=50 if days <= 3 else 100,
                                     offset=page * 100, with_total=False)["items"]
            closed += got
            if len(got) < 100:
                break
        # Published signals only: the HL-only extras were never posted, and
        # what HL actually traded has its own section.
        active = [r for r in active if r.get("strategy_name") != _sp.HL_EXTRA_STRATEGY_NAME]
        closed = [r for r in closed if r.get("strategy_name") != _sp.HL_EXTRA_STRATEGY_NAME]
        store.attach_targets(active)
        store.attach_targets(closed)
    except store.SignalValidationError as exc:
        return jsonify({"error": str(exc), "error_code": "BAD_REQUEST"}), 400
    except Exception as exc:
        return _db_error_response(exc)

    prices = _tracker_prices([r.get("symbol") for r in active])
    view = tracker.build_tracker(active, closed, prices, window_days=days)
    view["environment"] = _deploy_env()
    # Which dashboard bundle this deploy ships. The page compares it with the
    # bundle it is actually running and says so when they differ — see
    # dashboard_build(). Carried on a response the dashboard already polls, so
    # it costs no extra request.
    view["frontend_build"] = dashboard_build()
    return jsonify(view)


@app.get("/api/patterns/history")
def api_pattern_history():
    """
    What the detectors saw, and when — newest bar first.

    A LOG. Nothing in the scoring path reads it, so it can never move a signal;
    it exists to answer "was this pattern ever confirmed, how long did it last,
    and what followed?" once the candles have aged out of every lookback.

    Empty (not an error) until migration 005 has been run, so a deploy that
    lands before the migration degrades to "no history yet".
    """
    guard = _db_guard()
    if guard:
        return guard
    try:
        import pattern_store as _pstore
        rows = _pstore.list_events(
            symbol=request.args.get("symbol"),
            timeframe=request.args.get("timeframe"),
            pattern_kind=request.args.get("kind"),
            status=request.args.get("status"),
            environment=request.args.get("environment") or _deploy_env(),
            limit=_int_arg("limit", 100, 1, 500),
        )
    except Exception as exc:
        return _db_error_response(exc)
    return jsonify({"events": rows, "count": len(rows),
                    "environment": _deploy_env(),
                    "kinds": list(_pstore.PATTERN_KINDS),
                    "statuses": list(_pstore.OBSERVABLE_STATUSES)})


@app.get("/api/patterns/stats")
def api_pattern_stats():
    """
    How patterns worked out, grouped by timeframe and pattern kind.

    Answers "how many flags on 1H were invalidated versus confirmed" from the
    log rather than from memory. Counts DISTINCT pattern identities, not rows —
    a pattern that stays confirmed for six bars logs six observations, and
    counting those would say six confirmations about one pattern.

    Still a LOG. Nothing in the scoring path reads it, so a lopsided
    invalidation rate can inform a decision but can never move a signal on its
    own — the same rule that keeps postmortem data out of live parameters.

    ?days=N narrows or widens the window (default 30). A shorter window is a
    truer count, a longer one a bigger sample; see pattern_store.stats.
    """
    guard = _db_guard()
    if guard:
        return guard
    try:
        import pattern_store as _pstore
        out = _pstore.stats(
            days=_int_arg("days", 30, 1, 365),
            symbol=request.args.get("symbol"),
            environment=request.args.get("environment") or _deploy_env(),
        )
    except Exception as exc:
        return _db_error_response(exc)
    out["environment"] = _deploy_env()
    return jsonify(out)


@app.post("/api/signals/monitor")
def api_signals_monitor():
    """
    Advance every working signal against the market. Internal only.

    This is what makes an outcome history exist: without it every signal stays
    PENDING forever. It fills working orders whose entry price traded, records
    target and stop hits, withdraws orders that never filled, expires stale
    positions, and measures MFE/MAE. Idempotent — each decision is keyed on the
    CANDLE that caused it, so running it twice over the same candles changes
    nothing.
    """
    unauth = None if _scheduler_token_ok() else _require_internal()
    if unauth:
        return unauth
    guard = _db_guard()
    if guard:
        return guard
    import signal_monitor as monitor
    store = _signal_store()

    def _candles(symbol, timeframe):
        # Closed candles only. A forming candle can un-touch a level before it
        # closes, and recording a hit from one would write an outcome the market
        # never confirmed.
        # Close trades (1D / business week / 1W) are walked on finer candles:
        # one weekly bar would touch both a target and the stop.
        tf = timeframe or "2H"
        return _monitor_candles(symbol, close_publish.MONITOR_TF.get(tf, tf))

    try:
        summary = monitor.run_monitor(
            store, _candles,
            max_age_hours=_int_arg("max_age_hours",
                                   monitor.DEFAULT_MAX_AGE_HOURS, 1, 24 * 30),
            fill_window_hours=_int_arg("fill_window_hours",
                                       monitor.DEFAULT_FILL_WINDOW_HOURS,
                                       1, 24 * 30),
            # Stay inside the serverless ceiling (vercel.json maxDuration).
            # Being killed mid-run records nothing; stopping short records what
            # it got and the next tick resumes.
            budget_seconds=float(os.getenv("MONITOR_BUDGET_S",
                                           monitor.DEFAULT_BUDGET_SECONDS)),
            limit=_int_arg("limit", 100, 1, 200),
            windows=close_publish.WINDOWS)
    except Exception as exc:
        return _db_error_response(exc)
    print(f"[monitor] checked={summary['checked']} filled={summary['filled']} "
          f"tp={summary['targets_hit']} sl={summary['stopped']} "
          f"expired={summary['expired']} cancelled={summary['cancelled']} "
          f"skipped={summary.get('skipped', 0)} "
          f"truncated={summary.get('truncated')} "
          f"in {summary.get('elapsed_s')}s {summary.get('timing')} "
          f"errors={len(summary['errors'])}")
    return jsonify(summary)


@app.get("/api/signals/<signal_id>")
def api_signal_detail(signal_id):
    """One signal with its targets, decision snapshot, events and postmortem."""
    guard = _db_guard()
    if guard:
        return guard
    try:
        sig = _signal_store().get_signal(signal_id)
    except Exception as exc:
        return _db_error_response(exc)
    if not sig:
        return jsonify({"error": "Signal not found", "error_code": "NOT_FOUND"}), 404
    return jsonify(sig)


@app.post("/api/signals/<signal_id>/void")
def api_signal_void(signal_id):
    """Void a CLOSED signal whose outcome came from bad data, so every
    statistic leaves it out. Internal only. Body or query: reason (3-300
    chars). The signal row is not changed; the void is an append-only record
    (migration 017). Idempotent."""
    unauth = _require_internal()
    if unauth:
        return unauth
    guard = _db_guard()
    if guard:
        return guard
    body = request.get_json(silent=True) or {}
    reason = body.get("reason") or request.args.get("reason") or ""
    store = _signal_store()
    try:
        return jsonify({"ok": True, **store.void_signal(signal_id, reason=reason)})
    except store.InvalidTransition as exc:
        return jsonify({"ok": False, "error": str(exc), "error_code": "INVALID_TRANSITION"}), 409
    except store.SignalValidationError as exc:
        return jsonify({"ok": False, "error": str(exc), "error_code": "BAD_REQUEST"}), 400
    except Exception as exc:
        return _db_error_response(exc)


@app.post("/api/signals/<signal_id>/archive")
def api_signal_archive(signal_id):
    """Soft-archive a COMPLETED signal. Internal only. Nothing is deleted."""
    unauth = _require_internal()
    if unauth:
        return unauth
    guard = _db_guard()
    if guard:
        return guard
    store = _signal_store()
    try:
        return jsonify(store.archive_signal(signal_id))
    except store.InvalidTransition as exc:
        return jsonify({"error": str(exc), "error_code": "INVALID_TRANSITION"}), 409
    except store.SignalValidationError as exc:
        return jsonify({"error": str(exc), "error_code": "NOT_FOUND"}), 404
    except Exception as exc:
        return _db_error_response(exc)


@app.post("/api/signals/<signal_id>/postmortem")
def api_signal_postmortem(signal_id):
    """
    Attach or replace a post-trade analysis. Internal only.

    Analysis output only — this never changes live strategy parameters.
    """
    unauth = _require_internal()
    if unauth:
        return unauth
    guard = _db_guard()
    if guard:
        return guard
    store = _signal_store()
    body = request.get_json(silent=True) or {}
    outcome = (body.get("outcome") or "").strip()
    if not outcome:
        return jsonify({"error": "outcome is required", "error_code": "BAD_REQUEST"}), 400
    try:
        import signal_publish as _sp
        return jsonify(store.upsert_postmortem(
            signal_id,
            outcome=outcome,
            strategy_version=(body.get("strategy_version") or _sp.strategy_version()),
            mfe_pct=body.get("maximum_favorable_excursion_pct"),
            mae_pct=body.get("maximum_adverse_excursion_pct"),
            duration_minutes=body.get("duration_minutes"),
            failed_conditions=body.get("failed_conditions"),
            analysis_summary=body.get("analysis_summary"),
        ))
    except store.SignalValidationError as exc:
        return jsonify({"error": str(exc), "error_code": "BAD_REQUEST"}), 400
    except Exception as exc:
        return _db_error_response(exc)


@app.get("/api/db/health")
def api_db_health():
    """
    Connectivity + migration state, reported separately.

    `reachable` and `migrated` are distinct fields with distinct error codes,
    because they need different fixes:

      DB_NOT_CONFIGURED  — no DATABASE_URL; set it and redeploy
      DB_UNAVAILABLE     — cannot connect; check the URL / Neon / environment
      DB_NOT_MIGRATED    — connects fine, tables absent; RUN THE MIGRATION
      DB_SCHEMA_UNREADABLE — connects, but the role cannot inspect the schema

    Still 503 for anything but fully healthy, since persistence is genuinely
    unavailable in every one of those states — the code says which.

    Deliberately exposes NO connection string, host, username, password or
    database name.
    """
    import db as _db
    info = _db.healthcheck()
    return jsonify(info), (200 if info.get("ok") else 503)


@app.get("/api/db/usage")
def api_db_usage():
    """Storage report for the free-tier budget. Internal only."""
    unauth = _require_internal()
    if unauth:
        return unauth
    guard = _db_guard()
    if guard:
        return guard
    try:
        return jsonify(_signal_store().usage_report())
    except Exception as exc:
        return _db_error_response(exc)


# ── Video generation (D-ID + ElevenLabs) ──────────────────────────────────────

@app.route("/api/video/create", methods=["POST"])
def api_video_create():
    guard = _require_internal()
    if guard:
        return guard
    if not _feature_enabled("VIDEO_GENERATION_ENABLED"):
        return _feature_disabled_response("VIDEO_GENERATION_ENABLED")
    body   = request.get_json(silent=True) or {}
    script = (body.get("script") or "").strip()
    if not script:
        return jsonify({"error": "No script provided",
                        "error_code": "EMPTY_SCRIPT"}), 400
    if len(script) > MAX_VIDEO_SCRIPT_CHARS:
        # Cap before the provider call so we never pay to render an oversized job.
        return jsonify({"error": "Script too long",
                        "error_code": "SCRIPT_TOO_LONG",
                        "max_chars": MAX_VIDEO_SCRIPT_CHARS,
                        "got_chars": len(script)}), 400
    try:
        result = create_talk(script)
        return jsonify({
            "talk_id":   result.get("id"),
            "status":    result.get("status"),
            "truncated": result.get("truncated", False),
        })
    except Exception:
        # Provider errors can carry the API key, an auth URL or a signed request —
        # never echo them. Log server-side, return a generic code.
        app.logger.exception("video generation failed")
        return jsonify({"error": "Video generation failed",
                        "error_code": "GENERATION_FAILED"}), 502


@app.route("/api/video/status/<talk_id>")
def api_video_status(talk_id):
    try:
        result = get_talk(talk_id)
        return jsonify({
            "status":     result.get("status"),
            "result_url": result.get("result_url"),
            "error":      result.get("error"),
        })
    except Exception:
        app.logger.exception("video status lookup failed")
        return jsonify({"error": "Video status lookup failed",
                        "error_code": "STATUS_FAILED"}), 502


# ── Static files ──────────────────────────────────────────────────────────────
ROOT      = os.path.join(os.path.dirname(__file__), "..")
DASHBOARD = os.path.join(ROOT, "dashboard")

@app.route("/dashboard/")
@app.route("/dashboard/<path:filename>")
def serve_dashboard(filename="index.html"):
    return send_from_directory(DASHBOARD, filename)

@app.get("/api/_whoami")
def api_whoami():
    """Diagnostic: echo the request EXACTLY as Flask received it.

    When every /api/* call 404s, the question is whether the platform forwarded
    the original URL or a rewritten one. This shows the path Flask actually saw,
    so a routing/rewrite problem can be told apart from an app problem."""
    return jsonify({
        "ok": True,
        "path": request.path,
        "full_path": request.full_path,
        "script_root": request.script_root,
        "url": request.url,
        "method": request.method,
        "args": dict(request.args),
        "analysis_route_registered": any(
            str(r.rule) == "/api/analysis/<symbol>" for r in app.url_map.iter_rules()),
        "strict_slashes": app.url_map.strict_slashes,
    })


@app.route("/<path:filename>")
def serve_root(filename):
    # Don't catch API routes — but say WHICH path missed, so a 404 here is
    # diagnosable instead of an anonymous "not found".
    if filename.startswith("api/"):
        return jsonify({"error": "not found",
                        "path_seen_by_flask": request.path,
                        "hint": "no API route matched this path"}), 404
    return send_from_directory(ROOT, filename)

@app.route("/")
def serve_home():
    return redirect("/dashboard/", code=302)


# ── Entry point ───────────────────────────────────────────────────────────────
if __name__ == "__main__":
    port = int(os.getenv("PORT", 8000))
    print(f"\n{'='*48}")
    print(f"  CryptoMonk AI — http://localhost:{port}")
    print(f"  Dashboard → http://localhost:{port}/dashboard/")
    print(f"{'='*48}\n")

    try:
        from waitress import serve
        serve(app, host="0.0.0.0", port=port, threads=8)
    except ImportError:
        app.run(host="0.0.0.0", port=port, threaded=True)
