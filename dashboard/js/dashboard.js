/* ─── Build stamps ────────────────────────────────────────────────────────────
   TWO of them, because there are two things that go stale independently and
   conflating them is how this page ended up reporting "build 179" while running
   v185 code.

   CODE_BUILD — baked into this file. What is actually executing.
   SHELL_BUILD — the ?v= on this script's tag, which comes from index.html. The
     server IGNORES that query string and serves whatever dashboard.js currently
     is, so a stale shell still pulls fresh code. It measures the HTML, not the
     JS.

   The old single stamp read the query string and called itself "the build",
   which is the shell's answer to a question about the code.                  */
const CODE_BUILD = '305';                 // bump with index.html's ?v= — tested
const SHELL_BUILD = (() => {
  try {
    const src = (document.currentScript && document.currentScript.src) || '';
    return (/[?&]v=([^&]+)/.exec(src) || [, '?'])[1];
  } catch (_) { return '?'; }
})();
const APP_BUILD = CODE_BUILD;             // kept: callers mean "what am I running"
window.CM_BUILD = { code: CODE_BUILD, shell: SHELL_BUILD };
console.log(`CryptoMonk code ${CODE_BUILD} / shell ${SHELL_BUILD}`);
document.addEventListener('DOMContentLoaded', () => {
  const el = document.getElementById('buildTag');
  if (el) el.textContent = `build ${CODE_BUILD}`;
});

/* ─── State ───────────────────────────────────────────────────────────────── */
const S = {
  symbol: 'BTC',
  timeframe: '1W',
  analysis: null,
  mainChart: null,
  candleSeries: null,
  rsiChart: null,
  rsiSeries: null,
  spotCvdChart: null,
  spotCvdSeries: null,
  futCvdChart: null,
  futCvdSeries: null,
  journalData: null,
  spotCvdSource: 'auto',
  futCvdSource: 'auto',
  fvgPriceLines: [],   // track FVG overlays so they can be cleared on token/TF switch
  overlayPriceLines: [], // swing high/low + realized price horizontal lines
  sessionShade: null,      // trading-session range boxes
  structChart: null,       // dedicated market-structure chart
  revCharts: [],           // per-pattern mini charts (reversal card)
  triCharts: [],           // per-pattern mini charts (triangle card)
  ichimokuSpanASeries: null,
  ichimokuSpanBSeries: null,
};

// How far a measured-move target may sit from price before the chart stops
// stretching its y-axis to include it. Past this the target is an axis label
// only, so the candles stay readable instead of collapsing into a thin band.
const TARGET_ANCHOR_MAX_PCT = 0.25;
// A live flag chart runs to today's candle while the flag ended at most this many bars ago.
const FLAG_LIVE_MAX_BARS = 30;

const API = location.port === '' || location.port === '80' || location.port === '443'
  ? '/api'
  : `${location.protocol}//${location.hostname}:8000/api`;

/* ─── Formatting helpers ──────────────────────────────────────────────────── */
const fmt = (v, d = 4) => v == null ? '—' : Number(v).toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d });
// Smart price formatter: adapts decimal places to price magnitude
const fmtPrice = v => {
  if (v == null) return '—';
  const n = Math.abs(Number(v));
  let d;
  if      (n >= 1000) d = 2;
  else if (n >= 1)    d = 4;
  else if (n >= 0.1)  d = 5;
  else if (n >= 0.01) d = 6;
  else                d = 8;
  return '$' + Number(v).toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d });
};
const fmtK = (v) => {
  if (v == null) return '—';
  const n = Number(v);
  if (Math.abs(n) >= 1e9) return `$${(n / 1e9).toFixed(2)}B`;
  if (Math.abs(n) >= 1e6) return `$${(n / 1e6).toFixed(2)}M`;
  if (Math.abs(n) >= 1e3) return `$${(n / 1e3).toFixed(2)}K`;
  return `$${n.toFixed(2)}`;
};
const pct = (v) => v == null ? '—' : `${Number(v) >= 0 ? '+' : ''}${Number(v).toFixed(2)}%`;
const ts = (ms) => new Date(ms).toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: '2-digit' });

/* ─── Chart colour theme ──────────────────────────────────────────────────── */
const CHART_OPTS = {
  layout: { background: { color: '#111827' }, textColor: '#94a3b8', fontSize: 13 },
  grid: { vertLines: { color: '#1e2d44' }, horzLines: { color: '#1e2d44' } },
  crosshair: { mode: 1 },
  rightPriceScale: { borderColor: '#1e2d44' },
  timeScale: { borderColor: '#1e2d44', timeVisible: true },
};

/* ─── Init charts ─────────────────────────────────────────────────────────── */
function initCharts() {
  const mainEl = document.getElementById('mainChart');
  S.mainChart = LightweightCharts.createChart(mainEl, {
    ...CHART_OPTS,
    width: mainEl.clientWidth,
    height: mainEl.clientHeight || 380,
  });
  S.candleSeries = S.mainChart.addCandlestickSeries({
    upColor: '#10b981', downColor: '#ef4444',
    borderUpColor: '#10b981', borderDownColor: '#ef4444',
    wickUpColor: '#10b981', wickDownColor: '#ef4444',
  });

  // autoscaleInfoProvider: () => null prevents these overlay series from
  // stretching the Y-axis — only candles drive the price scale.
  const _overlayOpts = { priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false, autoscaleInfoProvider: () => null };

  // Ichimoku cloud boundaries (Span A / Span B) — purple/cyan, distinct from
  // every other overlay color on the chart.
  S.ichimokuSpanASeries = S.mainChart.addLineSeries({ ..._overlayOpts, color: '#a855f7', lineWidth: 2, lineStyle: 2 });
  S.ichimokuSpanBSeries = S.mainChart.addLineSeries({ ..._overlayOpts, color: '#22d3ee', lineWidth: 2, lineStyle: 2 });

  // Auto-drawn diagonal trendlines. LOCAL = near-price actionable line (solid,
  // thick, red=resistance / green=support); MACRO = multi-week context line
  // (grey, dashed). Colours match the chart legend.
  S.trendlineSeries      = S.mainChart.addLineSeries({ ..._overlayOpts, color: '#ef4444', lineWidth: 3 });
  S.trendlineMacroSeries = S.mainChart.addLineSeries({ ..._overlayOpts, color: '#cbd5e1', lineWidth: 2, lineStyle: 2 });
  // MAJOR = the hand-drawn-style line from the window's biggest swing (amber).
  S.trendlineMajorSeries = S.mainChart.addLineSeries({ ..._overlayOpts, color: '#f59e0b', lineWidth: 2 });

  // EMA 50 (pink) and EMA 200 (yellow) — the 200 is the key dynamic S/R the
  // "200 EMA retest" play trades off. autoscale off so a far EMA200 can't
  // stretch the price axis (candles drive the scale).
  S.ema50Series  = S.mainChart.addLineSeries({ ..._overlayOpts, color: '#f472b6', lineWidth: 1 });
  S.ema200Series = S.mainChart.addLineSeries({ ..._overlayOpts, color: '#facc15', lineWidth: 2 });
  // SMA 100 (orange) / SMA 200 (magenta), dashed so they read apart from the
  // EMAs: the simple averages traders watch as 15m support / resistance.
  S.sma100Series = S.mainChart.addLineSeries({ ..._overlayOpts, color: '#fb923c', lineWidth: 1, lineStyle: 2 });
  S.sma200Series = S.mainChart.addLineSeries({ ..._overlayOpts, color: '#e879f9', lineWidth: 2, lineStyle: 2 });
  // SMA 50 (green, dashed) - with the SMA 200 it makes the golden / death cross.
  S.sma50Series = S.mainChart.addLineSeries({ ..._overlayOpts, color: '#34d399', lineWidth: 1, lineStyle: 2 });
  // The crosses themselves, as markers on an invisible copy of the SMA 50, so
  // they toggle on their own and never clash with the Elliott-wave markers on
  // the candles.
  S.maCrossSeries = S.mainChart.addLineSeries({ ..._overlayOpts, color: 'rgba(0,0,0,0)', lineWidth: 1 });

  // Trading-session range boxes (intraday) behind the candles.
  S.sessionShade = new SessionShade(S.mainChart, S.candleSeries);
  try { S.candleSeries.attachPrimitive(S.sessionShade); } catch (_) {}

  // Chart patterns (reversals / triangles / wedges) are drawn in their OWN mini
  // charts inside their cards — NOT overlaid here — so the main chart stays clean.

  const rsiEl = document.getElementById('rsiChart');
  S.rsiChart = LightweightCharts.createChart(rsiEl, {
    ...CHART_OPTS,
    width: rsiEl.clientWidth,
    height: 120,
  });
  // RSI lives on 0-100: a fixed range keeps the 70 / 30 lines in place. With
  // autoscale the panel framed only the data - a coin pinned at RSI 30-38 for a
  // month showed a 30-35 scale, the OB 70 line fell off the bottom and its badge
  // landed under OS 30 with a stray "250.00".
  S.rsiSeries = S.rsiChart.addLineSeries({
    color: '#f59e0b', lineWidth: 2,
    autoscaleInfoProvider: () => ({ priceRange: { minValue: 0, maxValue: 100 } }),
  });

  /* Overbought / oversold thresholds as PRICE LINES, not data series.

     They used to be two-point line series anchored at `Date.now()/1000 - 9e7`
     — ninety million seconds, which is 2.85 YEARS. So every RSI panel carried a
     hidden data point in 2023, the chart's time domain stretched back to it,
     and fitContent() had to frame three years to show thirty days. That stray
     "2023" on the axis was this, not the RSI data.

     A price line is horizontal by definition: it has no time coordinate, so it
     cannot drag the axis. It also gets its own scale label for free, which is
     what the 70 / 30 badges are. */
  S.rsiSeries.createPriceLine({
    price: 70, color: '#ef444455', lineWidth: 1, lineStyle: 2,
    axisLabelVisible: true, title: 'OB',
  });
  S.rsiSeries.createPriceLine({
    price: 30, color: '#10b98155', lineWidth: 1, lineStyle: 2,
    axisLabelVisible: true, title: 'OS',
  });

  // CVD mini charts
  const sEl = document.getElementById('spotCvdChart');
  S.spotCvdChart = LightweightCharts.createChart(sEl, {
    ...CHART_OPTS, width: sEl.clientWidth, height: 80,
    rightPriceScale: { visible: false },
    timeScale: { visible: false },
  });
  S.spotCvdSeries = S.spotCvdChart.addAreaSeries({ lineColor: '#10b981', topColor: '#10b98133', bottomColor: '#10b98100', lineWidth: 2 });

  const fEl = document.getElementById('futCvdChart');
  S.futCvdChart = LightweightCharts.createChart(fEl, {
    ...CHART_OPTS, width: fEl.clientWidth, height: 80,
    rightPriceScale: { visible: false },
    timeScale: { visible: false },
  });
  S.futCvdSeries = S.futCvdChart.addAreaSeries({ lineColor: '#6366f1', topColor: '#6366f133', bottomColor: '#6366f100', lineWidth: 2 });

  // Keep every chart sized to its container. ResizeObserver fires on ANY
  // layout change — phone rotation, tablet sidebar wrap, PWA window resize,
  // browser zoom — where window 'resize' alone is unreliable (mobile rotation
  // and CSS-driven wraps often don't dispatch it). CVD minis included: they
  // were never resized before and broke when the sidebar reflowed.
  const _fit = () => {
    if (mainEl.clientWidth) S.mainChart.resize(mainEl.clientWidth, mainEl.clientHeight || 420);
    if (rsiEl.clientWidth)  S.rsiChart.resize(rsiEl.clientWidth, rsiEl.clientHeight || 120);
    if (sEl.clientWidth)    S.spotCvdChart.resize(sEl.clientWidth, sEl.clientHeight || 80);
    if (fEl.clientWidth)    S.futCvdChart.resize(fEl.clientWidth, fEl.clientHeight || 80);
    // Re-fit the visible range after the box changes. Without this, a chart
    // that GROWS (sidebar reflow, font load, rotation) keeps its old range
    // anchored left and the right half of the canvas stays blank — candles and
    // trendlines look like they "stop" mid-chart.
    try { S.mainChart.timeScale().fitContent(); } catch (_) {}
    try { S.rsiChart.timeScale().fitContent(); } catch (_) {}
    try { S.spotCvdChart.timeScale().fitContent(); } catch (_) {}
    try { S.futCvdChart.timeScale().fitContent(); } catch (_) {}
  };
  let _fitRaf = null;
  const _fitSoon = () => {           // coalesce bursts of observer callbacks
    if (_fitRaf) return;
    _fitRaf = requestAnimationFrame(() => { _fitRaf = null; _fit(); });
  };
  if (window.ResizeObserver) {
    const ro = new ResizeObserver(_fitSoon);
    [mainEl, rsiEl, sEl, fEl].forEach(el => ro.observe(el));
  }
  window.addEventListener('resize', _fitSoon);
  window.addEventListener('orientationchange', () => setTimeout(_fit, 250));
}

/* ─── Fetch dashboard overview ────────────────────────────────────────────── */
const TICKER_SYMS = ['BTC', 'ETH', 'LINK', 'TAO', 'HYPE', 'ONDO'];
let _tickerData = {};   // {sym: {price, change_pct, ref_close}}
const TICKER_STALE_MS = 120000;
const tickerPriceValid = value => typeof value === 'number' && Number.isFinite(value) && value > 0;

async function loadTicker() {
  try {
    const res = await fetch(`${API}/dashboard`);
    if (!res.ok) return;
    const data = await res.json();
    // Cache price + change + the change baseline (ref_close) per symbol; the
    // fast live-price poll refreshes the price against that baseline between
    // these (heavier) full refreshes.
    TICKER_SYMS.forEach(sym => {
      const d = data[sym];
      if (!d || d.error || !tickerPriceValid(d.price)) return;
      const prev = _tickerData[sym];
      if (prev && prev.checked_at) {
        // A live-checked price is the source of truth. Overview data may be
        // cached and this request can take 20-30s on a cold start, so it must
        // not overwrite a newer checked price or wipe its "Checked" time —
        // only refresh the daily-change baseline. checked_at keeps ageing, so
        // the item still turns stale if the live poll stops succeeding.
        if (d.ref_close) {
          prev.ref_close  = d.ref_close;
          prev.change_pct = +(((prev.price - d.ref_close) / d.ref_close) * 100).toFixed(2);
        }
        return;
      }
      _tickerData[sym] = {
        price:      d.price,
        change_pct: d.change_pct ?? 0,
        ref_close:  d.ref_close ?? d.price,
        // Overview data may be cached; only the lightweight price request
        // proves that this browser successfully checked the price recently.
        checked_at: null,
      };
    });
    renderTicker();
  } catch (_) {}
}

function renderTicker() {
  const bar = document.getElementById('tickerBar');
  if (!bar) return;
  // Keep the animated track mounted across live-price refreshes so it never
  // restarts its scroll. Two equal groups make the wrap seamless.
  if (!bar.querySelector('.ticker-track')) {
    bar.innerHTML = '<div class="ticker-track"><div class="ticker-group"></div><div class="ticker-group" aria-hidden="true"></div></div>';
    bar.tabIndex = 0;
    bar.setAttribute('aria-label', 'Live cryptocurrency prices. Hover or focus to pause scrolling.');
    const markup = TICKER_SYMS.map(sym => `<div class="ticker-item" data-symbol="${sym}"><span class="ticker-sym">${sym}</span><span class="ticker-price">—</span><span class="ticker-chg">—</span><span class="ticker-freshness">Waiting</span></div>`).join('');
    bar.querySelectorAll('.ticker-group').forEach(group => { group.innerHTML = markup; });
    const track = bar.querySelector('.ticker-track');
    const setSpeed = () => {
      const width = bar.querySelector('.ticker-group').getBoundingClientRect().width;
      if (width > 0) track.style.animationDuration = `${width / 30}s`;
    };
    if (typeof ResizeObserver !== 'undefined') new ResizeObserver(setSpeed).observe(bar);
    setSpeed();
    const toggle = document.getElementById('tickerToggle');
    if (toggle) toggle.addEventListener('click', () => {
      const paused = bar.classList.toggle('is-paused');
      toggle.textContent = paused ? '▶' : 'Ⅱ';
      toggle.setAttribute('aria-pressed', String(paused));
      toggle.setAttribute('aria-label', paused ? 'Resume price ticker' : 'Pause price ticker');
      toggle.title = paused ? 'Resume price ticker' : 'Pause price ticker';
    });
  }
  TICKER_SYMS.forEach(sym => {
    const d = _tickerData[sym];
    const age = d?.checked_at == null ? null : Math.max(0, Date.now() - d.checked_at);
    const stale = age == null || age >= TICKER_STALE_MS;
    bar.querySelectorAll(`[data-symbol="${sym}"]`).forEach(item => {
      item.querySelector('.ticker-price').textContent = d ? fmtPrice(d.price) : '—';
      const change = item.querySelector('.ticker-chg');
      const chg = d?.change_pct;
      change.textContent = Number.isFinite(chg) ? pct(chg) : '—';
      change.className = `ticker-chg ${Number.isFinite(chg) ? (chg >= 0 ? 'up' : 'dn') : ''}`;
      item.classList.toggle('is-stale', stale);
      item.querySelector('.ticker-freshness').textContent = age == null ? (d ? 'Unverified' : 'Waiting') : stale ? `Stale ${Math.floor(age / 60000)}m` : 'Checked';
      item.title = age == null ? 'Waiting for a successful price check' : `Price checked ${Math.floor(age / 1000)} seconds ago; exchange quote age is unavailable`;
    });
  });
}

/* Fast, lightweight live-price poll (no full analysis) — updates just the price
   and recomputes today's change against the cached ref_close baseline. */
async function loadLivePrices() {
  if (!Object.keys(_tickerData).length) return;   // wait for the first full load
  try {
    const syms = TICKER_SYMS.join(',');
    const response = await fetch(`${API}/prices?symbols=${syms}`);
    if (!response.ok) return;
    const prices = await response.json();
    let changed = false;
    TICKER_SYMS.forEach(sym => {
      const p = prices[sym];
      const d = _tickerData[sym];
      if (tickerPriceValid(p) && d) {
        d.price = p;
        d.checked_at = Date.now();
        if (d.ref_close) d.change_pct = +(((p - d.ref_close) / d.ref_close) * 100).toFixed(2);
        changed = true;
      }
    });
    if (changed) renderTicker();
  } catch (_) {}
}

/* ─── Main data load ──────────────────────────────────────────────────────── */
// Instant-render cache: the analysis endpoint is slow on a cold serverless start
// (~20-30s to fetch candles + derivatives + on-chain). We stash the last result
// per symbol+timeframe in localStorage and paint it IMMEDIATELY on open, so the
// dashboard is usable in <1s and only shows a subtle "Refreshing…" while fresh
// data loads in the background — instead of a full-screen block. Keyed by build
// so a deploy that changes the shape never renders stale/incompatible data.
function _analysisCacheKey() { return `cm_an_${CODE_BUILD}_${S.symbol}_${S.timeframe}`; }

async function loadAnalysis() {
  let hadCache = false;
  try {
    const cached = localStorage.getItem(_analysisCacheKey());
    if (cached) {
      const data = JSON.parse(cached);
      S.analysis = data;
      renderAll(data);
      renderMyTrades();
      hadCache = true;
      setLoading(false);                                    // usable instantly
      document.getElementById('lastUpdated').textContent = 'Refreshing…';
    }
  } catch (_) { hadCache = false; }                         // bad/absent cache → normal load

  if (!hadCache) setLoading(true);                          // first-ever load: show the overlay once
  try {
    const url = `${API}/analysis/${S.symbol}?timeframe=${S.timeframe}`;
    const res = await fetch(url);
    if (!res.ok) {
      // Surface the SERVER's message when there is one. A JSON body means the
      // Flask app answered (e.g. unsupported symbol); a non-JSON 404 means the
      // request never reached it — the serverless function isn't deployed.
      const raw = await res.text().catch(() => '');
      let err = {};
      try { err = JSON.parse(raw); } catch (_) {}
      const detail = err.error || err.detail;
      if (detail) throw new Error(`HTTP ${res.status} — ${detail}`);
      throw new Error(res.status === 404
        ? `HTTP 404 — API not reachable at ${url} (deployment issue, not the app)`
        : `HTTP ${res.status}`);
    }
    S.analysis = await res.json();
    try { localStorage.setItem(_analysisCacheKey(), JSON.stringify(S.analysis)); } catch (_) {}
    renderAll(S.analysis);
    renderMyTrades();
    document.getElementById('lastUpdated').textContent = 'Updated ' + new Date().toLocaleTimeString();
  } catch (e) {
    console.error('Analysis failed:', e);
    // Only hard-error when there's nothing on screen; if we painted from cache,
    // keep it and note the refresh failed.
    if (hadCache) document.getElementById('lastUpdated').textContent = 'Update failed — showing cached';
    else showError(e.message);
  } finally {
    setLoading(false);
  }
}

function renderAll(a) {
  S.lastAnalysis = a;   // remember for legend-toggle re-renders of the main chart
  // Show data source banner
  const banner = document.getElementById('demoBanner');
  const src = a.data_source || 'demo';
  const cgSuffix = a.coinglass_enabled ? ' + <strong>CoinGlass</strong> derivatives.' : '';
  const srcLabels = {
    binance:   a.coinglass_enabled ? ['🟢', 'Binance', `Live data via Binance.${cgSuffix}`, 'cg-banner'] : null,
    coingecko: ['🟡', 'CoinGecko', `Live price & volume via CoinGecko. Derivatives estimated.${cgSuffix}`, 'cg-banner'],
    kraken:    ['🟢', 'Kraken',    `Live OHLCV via Kraken.${cgSuffix}`, 'cg-banner'],
    gateio:    ['🟢', 'Gate.io',   `Live OHLCV via Gate.io.${cgSuffix}`, 'cg-banner'],
    kucoin:    ['🟢', 'KuCoin',    `Live OHLCV via KuCoin.${cgSuffix}`, 'cg-banner'],
    demo:      ['⚡', 'Demo Mode', 'All APIs unreachable. Synthetic data shown. Check <a href="/api/diagnostics" target="_blank">diagnostics</a>.', ''],
  };
  const info = srcLabels[src];
  if (!info) {
    banner.className = 'demo-banner cg-banner';
    banner.innerHTML = `● <strong>${src.toUpperCase()}</strong> — Live OHLCV via ${src.toUpperCase()}.${cgSuffix}`;
  } else {
    banner.className = `demo-banner ${info[3]}`;
    banner.innerHTML = `${info[0]} <strong>${info[1]}</strong> — ${info[2]}`;
  }

  renderPrice(a);
  renderSignal(a.signal);
  renderSignalProgress(a);
  renderDivWatch(a.rsi_live_watch || a.rsi_forming_watch, a.timeframe, a);
  renderMACDCard(a.macd);
  renderNewsCard(a.news);
  renderEMACard(a.ema_trend, a.ema_lines && a.ema_lines.ma_cross, a.timeframe);
  renderSupertrendCard(a.supertrend);
  renderIchimokuCard(a.ichimoku);
  renderBollingerCard(a.bollinger);
  renderRsiDivCard(a.rsi_divergence, a.candles, a.rsi_series,
                   { price: a.live_price ?? a.signal_price, rsi: a.rsi });
  renderRsiRetestNote(a.rsi_retest);
  renderRsiSwingPanel(a.rsi_markers, a.candles, a.rsi_series,
                      { price: a.live_price ?? a.signal_price, rsi: a.rsi });
  renderVwapCard(a.vwap);
  renderStochRsiCard(a.stoch_rsi);
  renderVolSignalCard(a.vol_signal);
  renderBtcMiningCard(a.btc_mining, a.symbol);
  renderOnchainMetrics(a.btc_mining, a.symbol, a.lth_supply);
  renderBmsb(a.bmsb);
  renderFib(a.fib);
  renderGoMiningAdvisor(a.gomining_strategy, a.symbol, a.gomining_token_signal);
  renderLSCard(a.long_short);
  renderWhaleActivity(a.whale_activity || []);
  renderArkhamPanel(a.whale_sells);
  renderEtfFlows(a.etf_flows, a.symbol);
  renderGtk(a.gomining_tokenomics, a.symbol);
  renderTaoEco(a.tao_ecosystem, a.symbol);
  renderTaoFlowHist(a.tao_ecosystem, a.symbol);
  renderMarketContext(a.markets, a.regime);
  trackSignal(a);
  evaluateSignals(a);
  renderFNGCard(a.fear_greed);
  renderRSICard(a.rsi);
  renderFunding(a.funding_rate);
  renderOI(a.open_interest);
  renderOiRotation(a.regime, a.symbol);
  renderLiquidations(a.liquidations);
  renderHlLiq(a.symbol);
  renderPatternAlign(a.symbol);
  renderGex(a.symbol);
  renderSwift(a.symbol);
  renderSwiftWidget(a.symbol);
  renderPolymarket();
  renderSmartMoney(a.smart_money);
  renderMarketCap(a.market_cap);
  renderMainChart(a.candles, a.fvgs, a.supertrend, a.ichimoku, a.btc_mining, a.symbol,
                  { ...(a.trendline || {}), major: a.major_trendline }, a.sr_zones, a.ema_lines, a.htf_levels, a.fib);
  renderRSIChart(a.rsi_series, a.rsi_markers);
  renderCVDCharts(a.spot_cvd, a.agg_cvd || a.futures_cvd, a.futures_available);
  renderCVDDivergence(a.cvd_divergence);
  renderOBV(a.obv);
  renderFVGTable(a.fvgs);
  S._patArgs = { flags: a.flags, rev: a.reversal_patterns, tri: a.triangle_patterns,
                  candles: a.candles, signal: a.signal, diag: a.flag_diagnostics };
  _renderPatternLists();      // flags, reversals, triangles: high-chance first (see _patternChance)
  renderStructurePanel(a.structure_panel);
  renderStructureChart(a);
  // The card lists the last 4 closed candles (engulfing_recent); the score
  // itself reads only the newest one (a.engulfing).
  renderEngulfing(a.engulfing_recent || a.engulfing, a.timeframe, a.engulfing_near_miss);
  renderTradeManagement(a);
  renderElliottWave(a.elliott_wave);
  renderConfluence(a.signal);
  renderHtfConfluence(a);
  renderBtcContext(a);
  renderOrderBook(a.order_book);
  renderHolidayBanner(a.upcoming_holidays);
  renderOptionsBanner(a.options_expiry);
  applyHtfContext(a.timeframe);
  document.getElementById('chartTitle').textContent = `${a.symbol}/USDT · ${a.timeframe}`;
}

/* ─── Higher-timeframe context tagging ─────────────────────────────────────────
   ETF flows, macro, BTC on-chain, market regime, GoMining & TAO tokenomics are
   all daily → multi-week signals. On 1H/2H they can't move an intraday candle,
   so they're de-weighted in scoring (backend) AND flagged with a badge + dimmed
   here so the user reads them as reference context, not intraday triggers. */
function applyHtfContext(tf) {
  const lowTf = ['15M', '1H', '2H'].includes(tf);
  const sections = ['onchainMetricsSection', 'gominingSection', 'etfFlowsSection',
                    'taoEcoSection', 'cryptoRegimeSection', 'macroSection'];
  sections.forEach(id => {
    const sec = document.getElementById(id);
    if (!sec) return;
    sec.classList.toggle('htf-dim', lowTf);
    let badge = sec.querySelector('.htf-badge');
    if (lowTf && !badge) {
      const host = sec.querySelector('.card-title, .card-header, .card');
      if (host) {
        badge = document.createElement('span');
        badge.className = 'htf-badge';
        badge.textContent = '🗓️ daily+ context';
        host.insertBefore(badge, host.firstChild);
      }
    } else if (!lowTf && badge) {
      badge.remove();
    } else if (badge) {
      badge.textContent = '🗓️ daily+ context';
    }
  });
}

/* ─── Price panel ─────────────────────────────────────────────────────────── */
function renderPrice(a) {
  const c = a.candles;
  if (!c?.length) return;
  // a.candles is CLOSED candles only now; the live (forming) candle ships
  // separately. Display the live price when available, falling back to the
  // last closed close for older cached payloads.
  const closedLast = c[c.length - 1];
  const closedPrev = c.length > 1 ? c[c.length - 2] : closedLast;
  const last   = a.live_candle || closedLast;                 // for H/L/Vol
  const livePx = (a.live_price != null) ? a.live_price : closedLast.close;
  // % change of the current bar: vs last closed if a candle is forming,
  // else last closed vs the previous closed candle.
  const base = (a.live_candle ? closedLast.close : closedPrev.close) || livePx;
  const chg = base ? (livePx - base) / base * 100 : 0;
  const up = chg >= 0;

  document.getElementById('priceSymbol').textContent = `${a.symbol}/USDT`;
  document.getElementById('priceValue').textContent = fmtPrice(livePx);
  const chgEl = document.getElementById('priceChange');
  chgEl.textContent = `${up ? '▲' : '▼'} ${pct(chg)}`;
  chgEl.className = `price-change ${up ? 'up' : 'dn'}`;
  const periodEl = document.getElementById('priceChangePeriod');
  if (periodEl) {
    // "as of" = the live candle's fetch moment. Each timeframe is cached
    // independently for up to 30 min, so small price differences between TFs
    // are timing + per-TF data source, not bad data.
    const src = a.data_source ? ` · ${a.data_source}` : '';
    const asOf = a.generated_at ? new Date(a.generated_at).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'})
                                : new Date(last.timestamp).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});
    periodEl.textContent = `${a.timeframe} change · as of ${asOf}${src}`;
  }
  document.getElementById('priceHigh').textContent = `H: ${fmtPrice(last.high)}`;
  document.getElementById('priceLow').textContent  = `L: ${fmtPrice(last.low)}`;
  document.getElementById('priceVol').textContent  = `Vol: ${fmtK(last.volume)}`;
  const liveTag = document.getElementById('priceLiveTag');
  if (liveTag) liveTag.textContent = a.live_candle ? `Now (${a.timeframe} forming):` : 'Last candle:';

  // The LAST CLOSED candle in full - the one every signal on this page is
  // computed from (the forming candle is display only, never analysed).
  const pc = document.getElementById('priceClosed');
  if (pc) {
    if (a.live_candle && closedLast) {
      pc.style.display = '';
      const cc = closedLast;
      const cChg = cc.open ? (cc.close - cc.open) / cc.open * 100 : null;
      const when = new Date(+cc.timestamp);
      const intraday = !['1D', '1W', 'BW', '1M'].includes(a.timeframe);
      // daily+ candles open at 00:00 UTC - name their UTC day, not the local one
      const day = when.toLocaleDateString([], intraday ? { month: 'short', day: 'numeric' }
                                                       : { month: 'short', day: 'numeric', timeZone: 'UTC' });
      // intraday: show the candle's whole window (open - close), local time - the
      // open time alone read as "closed at 8 AM" for the 8 AM - 4 PM candle
      const tfMin = { '1m': 1, '5m': 5, '15m': 15, '30m': 30, '1H': 60, '2H': 120, '4H': 240,
                      '6H': 360, '8H': 480, '12H': 720 }[a.timeframe];
      const hm = d => d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
      const span = intraday
        ? ' ' + hm(when) + (tfMin ? '–' + hm(new Date(+cc.timestamp + tfMin * 60000)) : '')
        : '';
      document.getElementById('priceClosedHead').textContent =
        `Last closed ${a.timeframe} · ${day}${span}` +
        (cChg != null ? ` · ${cChg >= 0 ? '▲' : '▼'} ${pct(cChg)}` : '');
      document.getElementById('pcO').textContent = `O: ${fmtPrice(cc.open)}`;
      document.getElementById('pcH').textContent = `H: ${fmtPrice(cc.high)}`;
      document.getElementById('pcL').textContent = `L: ${fmtPrice(cc.low)}`;
      document.getElementById('pcC').textContent = `C: ${fmtPrice(cc.close)}`;
      document.getElementById('priceClosedFoot').textContent =
        `Vol ${fmtK(cc.volume)} · signals use this closed candle, not the live one`;
    } else {
      pc.style.display = 'none';
    }
  }

  // Data-quality chip — signals are computed on the last CLOSED candle. Warn
  // when the data isn't clean enough to trade on.
  const dqEl = document.getElementById('priceDataQuality');
  if (dqEl) {
    const dq = a.data_quality || 'good';
    const rs = (a.data_quality_reasons || []).join(' · ');
    if (dq === 'good') {
      dqEl.style.display = 'none';
    } else {
      dqEl.style.display = '';
      dqEl.className = `price-dq ${dq === 'invalid' ? 'dq-invalid' : 'dq-degraded'}`;
      dqEl.textContent = dq === 'invalid' ? `⛔ Not tradeable — ${rs}` : `⚠️ Degraded data — ${rs}`;
      dqEl.title = 'Signals are computed on the last closed candle. ' +
        (a.signal_price != null ? `Signal price ${fmtPrice(a.signal_price)}.` : '');
    }
  }
}

/* ─── Signal panel ────────────────────────────────────────────────────────── */
function renderSignal(s) {
  if (!s) return;
  const dir = s.direction || 'NEUTRAL';
  const str = s.strength || 0;

  const dirEl = document.getElementById('signalDir');
  dirEl.textContent = dir;
  dirEl.className = `signal-direction ${dir}`;

  const bar = document.getElementById('signalBar');
  bar.style.width = `${str}%`;
  bar.className = `signal-bar ${dir === 'LONG' ? 'bull' : dir === 'SHORT' ? 'bear' : ''}`;
  document.getElementById('signalStrength').textContent = `${str}/100`;

  // Tier badge + position size guide
  const tierWrap  = document.getElementById('signalTierWrap');
  const tierBadge = document.getElementById('signalTierBadge');
  const sizeGuide = document.getElementById('signalSizeGuide');
  if (s.tier && dir !== 'NEUTRAL') {
    const tierCls = { Weak: 'tier-weak', Moderate: 'tier-moderate', Strong: 'tier-strong', Confirmed: 'tier-confirmed' };
    tierBadge.textContent  = s.tier;
    tierBadge.className    = `signal-tier-badge ${tierCls[s.tier] || ''}`;
    sizeGuide.textContent  = s.size_guide || '';
    tierWrap.style.display = '';
  } else {
    tierWrap.style.display = 'none';
  }

  // Exhaustion & reversal analysis for this specific TF
  const exhEl = document.getElementById('signalExhaustion');
  if (exhEl) {
    const exhFlag  = s.exhaustion_flag;
    const revCount = s.reversal_count || 0;
    const parts = [];
    if (exhFlag) {
      const zone = dir === 'LONG' ? 'overbought' : 'oversold';
      parts.push(`<span class="sig-exh-warn">⚠ ${zone} at this TF — entry is overextended</span>`);
    }
    if (revCount > 0) {
      const names  = s.flipped_indicators || [];
      const label  = revCount === 1 ? '1 indicator just flipped' : `${revCount} indicators just flipped`;
      const detail = names.length
        ? `<div class="sig-flip-list">${names.map(n => `<span class="sig-flip-item">⚡ ${n}</span>`).join('')}</div>`
        : '';
      parts.push(`<span class="sig-rev-badge">⚡ ${label} direction</span>${detail}`);
    }
    if (parts.length) {
      exhEl.innerHTML = parts.join('');
      exhEl.style.display = '';
    } else {
      exhEl.innerHTML = '';
      exhEl.style.display = 'none';
    }
  }

  // Reversal Radar — exhaustion (in uptrends) / bottoming (in downtrends)
  const radEl = document.getElementById('signalRadar');
  if (radEl) {
    const rr = s.reversal_radar;
    if (rr && rr.mode && (rr.count > 0 || rr.level !== 'low')) {
      const isTop = rr.mode === 'top';
      const lvl   = rr.level || 'low';
      const lvlCls = { low: 'rr-low', building: 'rr-building', elevated: 'rr-elevated', high: 'rr-high' }[lvl] || 'rr-low';
      const icon  = isTop ? '🛑' : '🟢';
      const title = isTop ? 'TOPPING RISK' : 'BOTTOMING WATCH';
      const gauge = rr.applicable ? Math.round((rr.count / rr.applicable) * 100) : 0;
      const sigs  = (rr.signals || []).map(x =>
        `<div class="rr-sig"><span class="rr-sig-label">${isTop ? '▼' : '▲'} ${x.label}</span>${x.note ? `<span class="rr-sig-note">${x.note}</span>` : ''}</div>`
      ).join('');
      radEl.className = `reversal-radar ${lvlCls} ${isTop ? 'rr-top' : 'rr-bottom'}`;
      radEl.innerHTML = `
        <div class="rr-head">
          <span class="rr-title">${icon} REVERSAL RADAR · ${title}</span>
          <span class="rr-count">${rr.count}/${rr.applicable}</span>
        </div>
        <div class="rr-gauge-bg"><div class="rr-gauge-bar" style="width:${gauge}%"></div></div>
        <div class="rr-level">${lvl.toUpperCase()} — ${rr.verdict || ''}</div>
        ${sigs ? `<div class="rr-sigs">${sigs}</div>` : ''}`;
      radEl.style.display = '';
    } else {
      radEl.innerHTML = '';
      radEl.style.display = 'none';
    }
  }

  // Squeeze priming — funding ↔ CVD divergence (set up vs primed)
  const sqEl = document.getElementById('signalSqueeze');
  if (sqEl) {
    const sq = s.squeeze_priming;
    if (sq && sq.mode) {
      const isShort = sq.mode === 'short_squeeze';
      const primed  = sq.state === 'primed';
      const dirTxt  = isShort ? 'SHORT squeeze' : 'LONG squeeze';
      const arrow   = isShort ? '↑ bounce risk' : '↓ flush risk';
      const state   = primed ? 'PRIMED' : 'building';
      const fr      = sq.funding != null ? `funding ${Number(sq.funding).toFixed(4)}%` : '';
      const lev     = sq.leverage_only ? ' · leverage-only' : '';
      sqEl.className = `squeeze-chip ${primed ? 'sq-primed' : 'sq-building'} ${isShort ? 'sq-short' : 'sq-long'}`;
      sqEl.innerHTML =
        `<div class="sq-head"><span class="sq-title">${primed ? '🎯' : '👀'} ${dirTxt} — ${state}</span>` +
        `<span class="sq-dir">${arrow}</span></div>` +
        `<div class="sq-sub">${fr}${lev}${primed ? ' — crowded side is paying' : ' — watch funding to confirm'}</div>`;
      sqEl.style.display = '';
    } else {
      sqEl.innerHTML = '';
      sqEl.style.display = 'none';
    }
  }

  // SMC structure: Acc+EQL/EQH+FVG setup + CHoCH + Liquidity Grab
  const smcEl = document.getElementById('signalSMC');
  if (smcEl) {
    const acc   = s.acc_setup;
    const choch = s.choch;
    const liq   = s.liq_grab;
    const rows  = [];

    // ICT Triple-combo setup — shown first as highest-confidence signal
    if (acc) {
      const isBull = acc.signal === 'bullish';
      const cls    = isBull ? 'bull' : 'bear';
      const icon   = isBull ? '🚀 PUMP' : '💣 DUMP';
      const eq     = acc.eq_level;
      const eqTxt  = eq ? `${eq.touches}× @ ${fmtPrice(eq.price)}` : '';
      const rngTxt = acc.range ? `range ${acc.range.range_pct}%` : '';
      rows.push(`<div class="smc-row smc-acc-setup">
        <span class="smc-label">ICT Setup</span>
        <span class="smc-val ${cls}">${icon}</span>
        <span class="smc-sub">${isBull ? 'EQL' : 'EQH'} ${eqTxt} · ${rngTxt} · strength ${acc.strength}</span>
      </div>`);
    }

    if (choch) {
      const cls  = choch.signal === 'bullish' ? 'bull' : 'bear';
      const icon = choch.signal === 'bullish' ? '▲' : '▼';
      const age  = choch.candles_ago === 0 ? 'this candle' : `${choch.candles_ago}c ago`;
      rows.push(`<div class="smc-row">
        <span class="smc-label">CHoCH</span>
        <span class="smc-val ${cls}">${icon} ${choch.signal.charAt(0).toUpperCase()+choch.signal.slice(1)}</span>
        <span class="smc-sub">${choch.label} · ${age}</span>
      </div>`);
    }

    if (liq) {
      const cls  = liq.signal === 'bullish' ? 'bull' : 'bear';
      const icon = liq.signal === 'bullish' ? '⚡↑' : '⚡↓';
      const age  = liq.candles_ago === 0 ? 'this candle' : `${liq.candles_ago}c ago`;
      rows.push(`<div class="smc-row">
        <span class="smc-label">Liq. Grab</span>
        <span class="smc-val ${cls}">${icon} ${liq.signal.charAt(0).toUpperCase()+liq.signal.slice(1)}</span>
        <span class="smc-sub">${liq.label} · ${age}</span>
      </div>`);
    }

    if (rows.length) {
      smcEl.innerHTML = `<div class="smc-header">SMART MONEY STRUCTURE</div>${rows.join('')}`;
      smcEl.style.display = '';
    } else {
      smcEl.innerHTML = '';
      smcEl.style.display = 'none';
    }
  }

  const price = (n) => n ? `$${Number(n).toLocaleString('en-US', { maximumFractionDigits: 4 })}` : '—';
  document.getElementById('lvlEntry').textContent = price(s.entry);
  document.getElementById('lvlSL').textContent    = price(s.sl);
  const tps = s.tp_targets || [];
  document.getElementById('lvlTP1').textContent = price(tps[0]);
  document.getElementById('lvlTP2').textContent = price(tps[1]);
  document.getElementById('lvlTP3').textContent = price(tps[2]);
  document.getElementById('lvlRR').textContent  = s.rr_ratio ? `${s.rr_ratio}x` : '—';

  // Chased-entry warning — price already ran past the pattern's breakout, so the
  // R/R at the live entry is poor. Shown right under the levels.
  const cw = document.getElementById('chaseWarn');
  if (cw) {
    if (s.chase_warning && s.chase_warning.message) {
      cw.textContent = s.chase_warning.message;
      cw.style.display = '';
    } else {
      cw.style.display = 'none';
    }
  }
}

/* What price has done SINCE the signal's candle closed (Nov 2026). The levels
   are set at that close; on 1D / 1W the forming candle can already have run to
   the targets or the stop (BTC 1W SHORT from 66,754: the week's low 55,134 was
   past TP3 60,000) - the card must say so instead of looking like a fresh entry. */
function signalProgress(s, live, livePx) {
  const dir = s && s.direction;
  if (!s || !['LONG', 'SHORT'].includes(dir) || !s.entry) return null;
  const tps = (s.tp_targets || []).filter(x => x != null);
  const hi = live && live.high != null ? +live.high : livePx;
  const lo = live && live.low != null ? +live.low : livePx;
  if (hi == null || lo == null) return null;
  const long = dir === 'LONG';
  const reached = tps.filter(t => long ? hi >= t : lo <= t).length;
  const stopped = s.sl != null && (long ? lo <= s.sl : hi >= s.sl);
  const p = n => `$${Number(n).toLocaleString('en-US', { maximumFractionDigits: 4 })}`;
  const away = livePx != null ? (livePx / s.entry - 1) * 100 : null;
  const now = away != null ? ` Price now ${p(livePx)} (${away >= 0 ? '+' : ''}${away.toFixed(1)}% from the entry).` : '';
  if (stopped && reached) {
    return `⚠ Since this candle closed, price touched BOTH the stop (${p(s.sl)}) and TP${reached} ` +
      `— the setup has resolved one way or the other; not a fresh entry.${now}`;
  }
  if (stopped) return `⛔ Stop already hit since the signal's candle closed (${p(s.sl)}) — this setup failed; not a fresh entry.${now}`;
  if (reached && reached === tps.length) {
    return `🎯 Already past the last target (TP${reached} ${p(tps[reached - 1])}) since the signal's candle ` +
      `closed — the move it called has played out; entering now is not this setup.${now}`;
  }
  if (reached) {
    return `🎯 TP${reached} already reached since the signal's candle closed (${p(tps[reached - 1])}) — ` +
      `much of the move is spent; an entry now has far less room to the remaining target.${now}`;
  }
  return null;
}

function renderSignalProgress(a) {
  const el = document.getElementById('signalProgress');
  if (!el) return;
  const msg = signalProgress(a.signal, a.live_candle, a.live_price);
  el.textContent = msg || '';
  el.style.display = msg ? '' : 'none';
}

/* ─── RSI gauge (canvas arc) ──────────────────────────────────────────────── */
function renderRSICard(rsi) {
  const val = rsi ?? 50;
  document.getElementById('rsiValue').textContent = rsi != null ? rsi.toFixed(1) : '—';
  let label, color;
  if (val < 30)       { label = 'OVERSOLD'; color = '#10b981'; }
  else if (val > 70)  { label = 'OVERBOUGHT'; color = '#ef4444'; }
  else if (val < 45)  { label = 'Bearish Zone'; color = '#f59e0b'; }
  else if (val > 55)  { label = 'Bullish Zone'; color = '#f59e0b'; }
  else                { label = 'Neutral'; color = '#6366f1'; }
  document.getElementById('rsiLabel').textContent = label;
  document.getElementById('rsiValue').style.color = color;

  const canvas = document.getElementById('rsiGauge');
  const ctx = canvas.getContext('2d');
  const W = Math.min(120, canvas.parentElement.clientWidth - 8);
  const H = Math.round(W * 70 / 120);
  canvas.width = W; canvas.height = H;
  ctx.clearRect(0, 0, W, H);

  const cx = W / 2, cy = H - 6, r = Math.min(cx, cy) - 4;
  const start = Math.PI, end = 0;

  // Background arc
  ctx.beginPath();
  ctx.arc(cx, cy, r, start, end);
  ctx.strokeStyle = '#1e2d44';
  ctx.lineWidth = 10;
  ctx.lineCap = 'round';
  ctx.stroke();

  // Value arc
  const angle = start + (val / 100) * Math.PI;
  ctx.beginPath();
  ctx.arc(cx, cy, r, start, angle);
  ctx.strokeStyle = color;
  ctx.stroke();

  // Needle
  const nx = cx + (r - 5) * Math.cos(angle);
  const ny = cy + (r - 5) * Math.sin(angle);
  ctx.beginPath();
  ctx.moveTo(cx, cy);
  ctx.lineTo(nx, ny);
  ctx.strokeStyle = '#e2e8f0';
  ctx.lineWidth = 2;
  ctx.stroke();
}

/* ─── Funding Rate ────────────────────────────────────────────────────────── */
function renderFunding(f) {
  if (!f) return;
  const cur = f.current ?? 0;
  const el = document.getElementById('fundingValue');
  el.textContent = `${cur >= 0 ? '+' : ''}${cur.toFixed(4)}%`;
  const fMock = f.source === 'mock';         // every live source failed: a placeholder
  el.style.opacity = fMock ? '0.55' : '';
  el.title = fMock ? 'Estimated — no live funding source reachable; not scored'
                   : (f.source ? `Live funding via ${String(f.source).toUpperCase()}` : '');
  el.style.color = cur >= 0 ? 'var(--bear)' : 'var(--bull)';
  // Same basis and thresholds as the score: the 8h-equivalent rate.
  const iv  = Number(f.interval_hours) || 8;
  const r8  = f.current_8h != null ? Number(f.current_8h) : cur * 8 / iv;
  document.getElementById('fundingLabel').textContent = fMock ? 'Estimated — no live data, not scored' :
    r8 > 0.04 ? 'Longs paying a lot — bearish (extreme)' :
    r8 > 0.015 ? 'Longs paying — bearish signal' :
    r8 < -0.02 ? 'Shorts paying a lot — bullish (extreme)' :
    r8 < -0.005 ? 'Shorts paying — bullish signal' :
    'Neutral funding';

  const hist = f.history || [];
  const maxAbs = Math.max(...hist.map(h => Math.abs(h.rate)), 0.001);
  const barsEl = document.getElementById('fundingHistory');
  barsEl.innerHTML = hist.slice(-12).map(h => {
    const pxH = Math.max(4, Math.abs(h.rate) / maxAbs * 28);
    const cls = h.rate >= 0 ? 'pos' : 'neg';
    return `<div class="mini-bar ${cls}" style="height:${pxH}px" title="${h.rate.toFixed(4)}%"></div>`;
  }).join('');
}

/* ─── Open Interest ───────────────────────────────────────────────────────── */
/* ─── ALT/BTC OI rotation badge on the Open Interest card ─────────────────── */
function renderOiRotation(regime, symbol) {
  const el = document.getElementById('oiRotation');
  if (!el) return;
  const oi = regime?.oi;
  if (!oi || oi.alt_btc_ratio == null) { el.style.display = 'none'; return; }
  const cls = oi.zone === 'room-to-run' ? 'bull'
            : (oi.zone === 'alt-froth' || oi.zone === 'heating') ? 'bear' : '';
  const lbl = oi.zone === 'alt-froth' ? '⚠ exit alts'
            : oi.zone === 'heating' ? 'heating'
            : oi.zone === 'room-to-run' ? 'room to run' : 'balanced';
  el.style.display = '';
  el.className = `oi-rotation ${cls}`;
  el.title = `${oi.note || ''} · BTC OI $${oi.btc_oi_b}B · ETH $${oi.eth_oi_b}B · ALTs $${oi.alt_oi_b}B (OKX perps)`;
  el.textContent = `ALT/BTC ${oi.alt_btc_ratio} — ${lbl}`;
}

function renderOI(oi) {
  if (!oi) return;
  const valEl = document.getElementById('oiValue');
  valEl.textContent = fmtK(oi.value);
  // Flag when the value is a mock estimate (no live perp data reachable) vs a
  // live exchange source, so a fixed fallback number can't be mistaken for real.
  const src = oi.source;
  if (src === 'mock') {
    valEl.title = 'Estimated — live open-interest source unavailable';
    valEl.style.opacity = '0.55';
  } else {
    valEl.title = src ? `Live OI (USD) via ${src.toUpperCase()}` : '';
    valEl.style.opacity = '';
  }
  const badge = document.getElementById('oiChange');
  const chg = oi.change_pct ?? 0;
  badge.textContent = pct(chg);
  badge.className = `metric-badge ${chg >= 0 ? 'up' : 'dn'}`;
  badge.title = oi.window_bars ? `OI change over ~5 candles of this timeframe (${oi.window_bars}×${oi.period} bars)` : '';
  if (oi.scored === false) {
    badge.title = `Not scored: ${oi.not_scored || 'different window'}`;
    badge.style.opacity = '0.55';
  } else {
    badge.style.opacity = '';
  }

  // OI-price quadrant + squeeze read — who is entering the market right now
  const qEl = document.getElementById('oiQuadrant');
  if (qEl) {
    const M = {
      shorts_building: ['⛽ Shorts crowding in — OI↑ while price↓', 'oiq-bull', 'short-squeeze fuel building'],
      longs_building:  ['📈 New longs opening — OI↑ with price↑',   'oiq-neut', 'trend conviction'],
      short_covering:  ['🔄 Short covering — OI↓ with price↑',      'oiq-warn', 'rally without new money — weaker'],
      long_liquidation:['🧯 Long liquidation — OI↓ with price↓',    'oiq-bear', 'deleveraging / capitulation'],
    };
    if (oi.quadrant && M[oi.quadrant]) {
      let [txt, cls, sub] = M[oi.quadrant];
      if (oi.squeeze === 'short_squeeze_fuel') { cls = 'oiq-bull'; sub = 'SHORT-SQUEEZE fuel — funding flat/negative; a bounce forces shorts to buy back'; }
      if (oi.squeeze === 'long_squeeze_risk')  { cls = 'oiq-bear'; sub = 'LONG-SQUEEZE risk — hot funding; dips get violent'; }
      qEl.innerHTML = `<div class="oi-quad ${cls}">${txt}</div><div class="oi-quad-sub">${sub}</div>`;
      qEl.style.display = '';
    } else {
      qEl.style.display = 'none';
    }
  }

  // Sparkline
  const hist = oi.history || [];
  if (hist.length < 2) return;
  const canvas = document.getElementById('oiSparkline');
  if (!canvas.getContext) return;
  const ctx = canvas.getContext('2d');
  const W = canvas.clientWidth || 160, H = 40;
  canvas.width = W; canvas.height = H;
  const vals = hist.map(h => h.oi);
  const mn = Math.min(...vals), mx = Math.max(...vals), rng = mx - mn || 1;
  const pts = vals.map((v, i) => [i / (vals.length - 1) * W, H - ((v - mn) / rng) * (H - 4) - 2]);
  ctx.beginPath();
  ctx.moveTo(...pts[0]);
  pts.slice(1).forEach(p => ctx.lineTo(...p));
  ctx.strokeStyle = chg >= 0 ? '#10b981' : '#ef4444';
  ctx.lineWidth = 1.5;
  ctx.stroke();
}

/* ─── Liquidations ────────────────────────────────────────────────────────── */
function renderLiquidations(l) {
  if (!l) return;
  document.getElementById('liqLongs').textContent  = fmtK(l.longs_liquidated);
  document.getElementById('liqShorts').textContent = fmtK(l.shorts_liquidated);
  const liqMock = l.source === 'mock';      // every live source failed: a placeholder
  document.getElementById('liqTotal').textContent  =
    `Total: ${fmtK(l.total)}${liqMock ? ' · estimated (no live data), not scored' : ''}`;
  ['liqLongs', 'liqShorts'].forEach(id => {
    const e = document.getElementById(id);
    if (e) e.style.opacity = liqMock ? '0.55' : '';
  });

  // Max-pain / squeeze bias — which way forced-position pain leans.
  const bEl = document.getElementById('liqBias');
  if (bEl) {
    const b = l.bias;
    if (b && b.direction && b.direction !== 'balanced') {
      const up = b.direction === 'upside';
      const arrow = up ? '▲' : '▼';
      const cls   = up ? 'bullish' : 'bearish';
      const lean  = b.strength === 'strong' ? '' : ' (lean)';
      bEl.className = `liq-bias ${cls}`;
      bEl.innerHTML = `${arrow} Max pain to the ${up ? 'upside' : 'downside'}${lean}` +
        `${b.reason ? `<span class="liq-bias-why">${b.reason}</span>` : ''}`;
      bEl.style.display = '';
    } else if (b && b.direction === 'balanced') {
      bEl.className = 'liq-bias';
      bEl.innerHTML = `⚖ Leverage balanced<span class="liq-bias-why">no clear max-pain direction</span>`;
      bEl.style.display = '';
    } else {
      bEl.style.display = 'none';
    }
  }
}

/* GEX - BTC / ETH options dealers' gamma (gex.py, Deribit, a snapshot every
   4 hours). Context only until gex_test passes. Also draws the call wall, put
   wall and gamma flip on the main chart. */
async function renderGex(sym) {
  const sec = document.getElementById('gexSection');
  const el = document.getElementById('gexCard');
  (S.gexLines || []).forEach(l => { try { S.candleSeries.removePriceLine(l); } catch (_) {} });
  S.gexLines = [];
  if (!sec || !el) return;
  if (sym !== 'BTC' && sym !== 'ETH') { sec.style.display = 'none'; return; }
  let g = null;
  try {
    const r = await fetch(`${API}/gex?coin=${sym}`);
    g = r.ok ? await r.json() : null;
  } catch (_) { g = null; }
  if (!g || !g.ok || !g.spot) { sec.style.display = 'none'; return; }
  const usd = v => { const a = Math.abs(v); const s = v < 0 ? '−' : '';
    return a >= 1e9 ? `${s}$${(a / 1e9).toFixed(2)}B` : a >= 1e6 ? `${s}$${(a / 1e6).toFixed(1)}M` : `${s}$${Math.round(a / 1e3)}K`; };
  const px = v => v == null ? '—' : `$${Math.round(v).toLocaleString('en-US')}`;
  const dist = v => v == null ? '' : ` <small>(${v >= g.spot ? '+' : ''}${((v / g.spot - 1) * 100).toFixed(1)}%)</small>`;
  const neg = g.regime === 'negative';
  const when = new Date(g.at_ms).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
  const exp = new Date(g.next_expiry_ms).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
  // the strike ladder: the 12 strikes within 10% with the most gamma, by strike
  const near = (g.strikes || []).filter(k => Math.abs(k.strike / g.spot - 1) <= 0.10)
    .sort((a, b) => (b.call_usd + b.put_usd) - (a.call_usd + a.put_usd)).slice(0, 12)
    .sort((a, b) => b.strike - a.strike);
  const top = Math.max(1, ...near.map(k => Math.max(k.call_usd, k.put_usd)));
  const ladder = near.map(k => {
    const here = Math.abs(k.strike - g.spot) === Math.min(...near.map(x => Math.abs(x.strike - g.spot)));
    return `<div class="gex-row${here ? ' gex-spot' : ''}"><span class="gex-k">${px(k.strike)}</span>
      <span class="gex-bar put" style="width:${(45 * k.put_usd / top).toFixed(1)}%"></span>
      <span class="gex-bar call" style="width:${(45 * k.call_usd / top).toFixed(1)}%"></span></div>`;
  }).join('');
  el.innerHTML = `
    <h3 class="card-title">GEX · options dealers' gamma <span class="card-sub">Deribit · ${when}</span></h3>
    <div class="gex-regime ${neg ? 'neg' : 'pos'}">${neg
      ? '⚡ NEGATIVE gamma - dealers chase moves: price tends to run and swing more'
      : '🧲 POSITIVE gamma - dealers buy dips / sell rips: price tends to be pinned and calmer'}</div>
    <div class="gex-grid">
      <div><span class="gex-l">Spot</span><span>${px(g.spot)}</span></div>
      <div><span class="gex-l">Gamma flip</span><span>${px(g.gamma_flip)}${dist(g.gamma_flip)}</span></div>
      <div><span class="gex-l">Call wall</span><span class="bear">${px(g.call_wall)}${dist(g.call_wall)}</span></div>
      <div><span class="gex-l">Put wall</span><span class="bull">${px(g.put_wall)}${dist(g.put_wall)}</span></div>
      <div><span class="gex-l">Net GEX</span><span class="${neg ? 'bear' : 'bull'}">${usd(g.net_gex_usd)} per 1%</span></div>
      <div><span class="gex-l">Next expiry</span><span>${exp} · ${(+g.next_expiry_oi).toLocaleString('en-US')} ${sym}</span></div>
    </div>
    ${ladder ? `<div class="gex-ladder"><div class="gex-legend"><span class="put">put gamma</span><span class="call">call gamma</span></div>${ladder}</div>` : ''}
    <div class="gex-note">Context only - the pre-registered tests (does negative gamma bring bigger moves? do the walls hold?) decide after ~60 days of snapshots.</div>`;
  sec.style.display = '';
  if (S.candleSeries) {
    const line = (price, color, title) => price ? S.candleSeries.createPriceLine(
      { price: +price, color, lineWidth: 1, lineStyle: 2, axisLabelVisible: true, title }) : null;
    S.gexLines = [line(g.call_wall, '#ef4444', 'Call wall'), line(g.put_wall, '#22c55e', 'Put wall'),
                  line(g.gamma_flip, '#eab308', 'γ flip')].filter(Boolean);
  }
}

/* Show the Hyperliquid positioning card when either of its blocks has data. */
function _hlPosSync() {
  const sec = document.getElementById('hlPosSection');
  if (!sec) return;
  const on = ['liqHl', 'liqSwift'].some(id => { const e = document.getElementById(id); return e && e.style.display !== 'none'; });
  sec.style.display = on ? '' : 'none';
}

/* Pattern alignment across 1D / 4H / 1H (pattern_align, display only): the
   CONFIRMED patterns' directions, each with its own track record, and one
   verdict. 1D sets the direction, 4H / 1H only time it. Fetched once per coin
   per 10 minutes (the analyses behind it are cached server-side). */
const _alignCache = {};
async function renderPatternAlign(sym) {
  const el = document.getElementById('patternAlign');
  if (!el || !sym) return;
  const esc = s => String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  let d = _alignCache[sym];
  if (!d || Date.now() - d._at > 600000) {
    try {
      const r = await fetch(`${API}/pattern-align/${sym}`);
      d = r.ok ? await r.json() : null;
    } catch (_) { d = null; }
    if (!d || d.error) { el.innerHTML = '<p class="empty">Pattern alignment unavailable right now</p>'; return; }
    d._at = Date.now();
    _alignCache[sym] = d;
  }
  if (S.symbol && S.symbol !== sym) return;             // the user moved on to another coin
  const v = d.verdict || {};
  const icon = { aligned: v.direction === 'up' ? '🟢' : '🔴', conflicting: '⚖️', lower_only: '⏱️', none: '·' }[v.state] || '·';
  const arrow = dir => dir === 'up' ? '▲' : '▼';
  const kindOf = p => p.kind === 'rev' ? 'rev' : p.kind === 'flag' ? 'flag' : 'tri';
  const row = p => {
    const rec = _patternRecord(p.type, p.tf);
    const tag = !rec ? '' : { better: ' · <span class="rec-tag rec-better">▲ Beat chance</span>',
      worse: ' · <span class="rec-tag rec-worse">⚠ Worse than random</span>',
      chance: ' · <span class="rec-tag rec-chance">≈ About chance</span>',
      few: ' · <span class="rec-tag rec-chance">Too few cases</span>' }[rec.verdict] || '';
    const when = p.status === 'confirmed' ? 'confirmed'
      : (p.level != null ? `forming · confirms on a ${p.tf} close ${p.direction === 'up' ? 'above' : 'below'} ${fmtPrice(p.level)}` : 'forming');
    return `<li class="align-row ${p.status}"><b>${esc(p.tf)}</b> ${arrow(p.direction)} ${esc(p.name)} · ${esc(when)}${tag}</li>`;
  };
  const pats = d.patterns || [];
  const sig = d.signals || {};
  const sigLine = ['1D', '4H', '1H'].filter(t => sig[t] && sig[t].direction)
    .map(t => `${t} ${esc(sig[t].direction)}${sig[t].strength != null ? ' ' + esc(Math.round(sig[t].strength)) : ''}`).join(' · ');
  el.innerHTML =
    `<div class="align-verdict align-${esc(v.state || 'none')}">${icon} ${esc(v.text || '')}</div>` +
    (pats.length ? `<ul class="align-list">${pats.map(row).join('')}</ul>` : '<p class="empty">No patterns on 1D, 4H or 1H right now</p>') +
    (sigLine ? `<div class="pattern-record">Engine signal: ${sigLine}</div>` : '') +
    '<div class="pattern-record">Only CONFIRMED patterns count; 1D sets the direction, 4H / 1H only time it. ' +
    'Chart reading only; nothing here changes a trade.</div>' +
    '<div class="pattern-record">📊 Tested on 4H (2 years, 45 coins, 20,932 breakouts, each to its own target): ' +
    'breakouts <b>with</b> a confirmed 1D reversal averaged +0.06R, with none −0.01R, <b>against</b> it −0.11R ' +
    '(−0.16R in the last year). Too small to trade on by itself, but avoid fighting the daily.</div>';
}

/* Hyperliquid liquidation clusters: exact liquidation prices of its larger
   wallets' open positions (hl_liq_levels). Information only, untested. */
async function renderHlLiq(sym) {
  const el = document.getElementById('liqHl');
  if (!el || !sym) return;
  try {
    const r = await fetch(`${API}/hl-liq?symbol=${sym}`);
    const d = r.ok ? await r.json() : {};
    const c = (d.coins || {})[sym];
    const wh = ((d.whales || {})[sym] || []).filter(w => (w.usd || 0) >= 20e6);
    if (!c || (!(c.above || []).length && !(c.below || []).length)) { el.style.display = 'none'; return; }
    const m = v => v >= 1e9 ? `$${(v / 1e9).toFixed(2)}B` : v >= 1e6 ? `$${(v / 1e6).toFixed(1)}M` : `$${Math.round(v / 1e3)}K`;
    const px = v => v >= 100 ? `$${Math.round(v).toLocaleString('en-US')}` : `$${(+v).toPrecision(4)}`;
    // PRICE LADDER (owner, Nov 30 2026), built for phone width: shorts'
    // liquidation levels above a "price now" divider, longs' below, a bar sized by
    // each level's $; then a split bar of the totals near price; then the whales
    // as two-line cards (no wide table to cut off). Explicit small font sizes so
    // the card's larger base font does not blow it up.
    const short = a => `${String(a).slice(0, 6)}…${String(a).slice(-4)}`;
    const above = (c.above || []).slice().sort((x, y) => y.px - x.px);      // far → near
    const below = (c.below || []).slice().sort((x, y) => y.px - x.px);      // near → far
    const maxUsd = Math.max(1, ...above.concat(below).map(b => b.usd));
    const whaleNear = p => wh.some(w => Math.abs(w.liq - p) / p < 0.003);
    const G = '#22c55e', R = '#ef4444', box = 'font-size:12px;line-height:1.35';
    const lrow = (b, bull) => {
      const col = bull ? G : R;
      const w = Math.max(3, Math.round(b.usd / maxUsd * 100));
      return `<div style="display:flex;align-items:center;gap:6px;padding:3px 0;${box}">` +
        `<span style="flex:0 0 74px;font-variant-numeric:tabular-nums">${px(b.px)}</span>` +
        `<span style="flex:0 0 44px;text-align:right;opacity:.6;font-size:11px">${b.pct > 0 ? '+' : ''}${b.pct.toFixed(1)}%</span>` +
        `<span style="flex:1 1 auto;min-width:30px"><span style="display:block;height:8px;border-radius:4px;background:${col};width:${w}%"></span></span>` +
        `<span style="flex:0 0 62px;text-align:right;font-weight:600;color:${col}">${m(b.usd)}</span>` +
        `<span style="flex:0 0 16px;text-align:center">${whaleNear(b.px) ? '🐋' : ''}</span></div>`;
    };
    const side = (lbl, col) => `<div style="font-size:10px;letter-spacing:.06em;opacity:.7;color:${col};margin-top:4px">${lbl}</div>`;
    const nowRow = `<div style="display:flex;justify-content:space-between;align-items:center;margin:4px 0;padding:4px 6px;` +
      `border-radius:6px;background:rgba(148,163,184,.12);${box}"><span>● price now</span>` +
      `<span style="font-weight:700">${px(c.price)}</span></div>`;
    const ladder = (above.length ? side('▲ SHORTS LIQUIDATED ABOVE (forced buying)', G) + above.map(b => lrow(b, true)).join('') : '') +
      nowRow +
      (below.length ? below.map(b => lrow(b, false)).join('') + side('▼ LONGS LIQUIDATED BELOW (forced selling)', R) : '');
    const split = (lbl, up, dn) => {
      if (up == null || dn == null || up + dn <= 0) return '';
      const pu = Math.round(up / (up + dn) * 100);
      return `<div style="margin-top:6px;${box}"><div style="display:flex;justify-content:space-between;font-size:11px">` +
        `<span style="color:${G}">shorts ${m(up)}</span><span style="opacity:.7">${lbl}</span><span style="color:${R}">longs ${m(dn)}</span></div>` +
        `<div style="display:flex;height:6px;border-radius:3px;overflow:hidden;margin-top:2px">` +
        `<span style="width:${pu}%;background:${G}"></span><span style="width:${100 - pu}%;background:${R}"></span></div></div>`;
    };
    const totals = split('within 5%', c.above_5pct_usd, c.below_5pct_usd) + split('within 10%', c.above_10pct_usd, c.below_10pct_usd);
    // 🐋 Whale watch: $20M+ positions within 3% of liquidation, one card each.
    const whales = wh.length
      ? `<div style="margin-top:12px;font-weight:600;font-size:13px">🐋 Whale watch <span style="font-weight:400;font-size:11px;opacity:.7">$20M+ within 3% of liquidation</span></div>` +
        wh.map(w => {
          const col = w.side === 'long' ? G : R;
          return `<div style="margin-top:6px;padding:6px 8px;border-radius:8px;border-left:3px solid ${col};background:rgba(148,163,184,.08);${box}">` +
            `<div style="display:flex;justify-content:space-between"><span style="color:${col};font-weight:700">` +
            `${w.side === 'long' ? '▲ LONG' : '▼ SHORT'} ${m(w.usd)}${w.leverage ? ` · ${w.leverage}x` : ''}</span>` +
            `<span style="font-weight:600">${w.dist_pct.toFixed(1)}% to liq</span></div>` +
            `<div style="display:flex;justify-content:space-between;font-size:11px;opacity:.85;margin-top:2px">` +
            `<span>entry ${px(w.entry)} → liq ${px(w.liq)}</span>` +
            `<a href="https://hypurrscan.io/address/${w.wallet}" target="_blank" rel="noopener">${short(w.wallet)} ↗</a></div></div>`;
        }).join('')
      : '';
    const age = d.ts ? Math.round((Date.now() - d.ts * 1000) / 60000) : null;
    el.innerHTML = `<div style="margin-top:8px;font-weight:600;font-size:13px">💧 Hyperliquid liquidation ladder</div>` +
      ladder + totals +
      `<div style="font-size:10px;opacity:.6;margin-top:6px;line-height:1.35" title="Hyperliquid is on-chain, so these are the exact liquidation prices of real positions. Shorts above price get force-bought if price rises there; longs below get force-sold. Only Hyperliquid, and only its larger wallets. 🐋 = one whale makes up most of that level. Not yet tested as a signal.">` +
      `exact · Hyperliquid's larger wallets only · ${c.wallets} wallets${age != null ? ` · ${age} min ago` : ''} · information, not tested ⓘ</div>` +
      whales;
    el.style.display = '';
  } catch (_) { el.style.display = 'none'; } finally { _hlPosSync(); }
}

/* Swiftedge order flow (third-party, free API; swiftedge.py): $1M+ trades,
   positioning flip, liquidation clusters. BTC / ETH / SOL / XRP only. */
async function renderSwift(sym) {
  const el = document.getElementById('liqSwift');
  if (!el || !sym) return;
  try {
    const r = await fetch(`${API}/swiftedge?symbol=${sym}`);
    const d = r.ok ? await r.json() : {};
    const c = (d.coins || {})[sym];
    if (!c) { el.style.display = 'none'; return; }
    const m = v => !v ? '—' : v >= 1e9 ? `$${(v / 1e9).toFixed(2)}B` : v >= 1e6 ? `$${(v / 1e6).toFixed(1)}M` : `$${Math.round(v / 1e3)}K`;
    const px = v => v >= 100 ? `$${Math.round(v).toLocaleString('en-US')}` : `$${(+v).toPrecision(4)}`;
    const lines = [];
    if (c.large_buy_usd != null && c.large_sell_usd != null) {
      // Net imbalance (owner, Nov 30 2026): which side the $1M+ market orders
      // lean, by how much (the bigger side vs the smaller - the pre-registered
      // "whale aggression" test's own measure; ⚡ at 20%+), and the avg size.
      const b = +c.large_buy_usd, s = +c.large_sell_usd, net = b - s;
      const big = Math.max(b, s), small = Math.min(b, s);
      const ex = small > 0 ? (big / small - 1) * 100 : null;
      const strong = small > 0 ? big / small >= 1.2 : big > 0;
      const cls = net > 0 ? 'bullish' : net < 0 ? 'bearish' : '';
      const n = parseInt(c.large_count, 10);
      const avg = n > 0 ? ` · ${n} trades, avg ${m((b + s) / n)}` : '';
      lines.push(`$1M+ trades 24h: <b class="${cls}">net ${net >= 0 ? '+' : '−'}${m(Math.abs(net))} ` +
                 `${net > 0 ? 'buying' : net < 0 ? 'selling' : 'even'}${ex != null ? ` (+${ex.toFixed(0)}%${strong ? ' ⚡' : ''})` : ''}</b>` +
                 `<br><span style="font-size:11px;opacity:.75"><span class="bullish">buys ${m(b)}</span> vs ` +
                 `<span class="bearish">sells ${m(s)}</span>${avg}${strong ? ' · ⚡ one side 20%+ bigger (untested)' : ''}</span>`);
    }
    const h = c.heatmap || {};
    const top = arr => (arr || []).slice().sort((x, y) => y.usd - x.usd)[0];
    const up = top(h.above), dn = top(h.below);
    if (up) lines.push(`<span class="bullish">▲ shorts ${m(up.usd)} @ ${px(up.price)} (${up.pct > 0 ? '+' : ''}${up.pct.toFixed(1)}%)</span>`);
    if (dn) lines.push(`<span class="bearish">▼ longs ${m(dn.usd)} @ ${px(dn.price)} (${dn.pct.toFixed(1)}%)</span>`);
    const p = c.positioning || {};
    if (p.flip) lines.push(`positioning flip ${px(p.flip)}${p.upper_wall ? ` · upper wall ${px(p.upper_wall)}` : ''}${p.lower_wall ? ` · lower wall ${px(p.lower_wall)}` : ''}`);
    if (!lines.length) { el.style.display = 'none'; return; }
    el.innerHTML = `<div style="margin-top:8px;font-weight:600">🌊 Swiftedge order flow</div>` +
      `<div style="font-size:12px;line-height:1.5">${lines.join('<br>')}</div>` +
      `<div style="font-size:11px;opacity:.7;margin-top:4px" title="Third-party data from swiftedge.uk's free API, refreshed hourly. Its liquidation levels for exchanges that publish no positions are estimates. Not yet tested as a signal.">` +
      `data: <a href="https://swiftedge.uk" target="_blank" rel="noopener">swiftedge.uk</a> · ` +
      `estimates off Hyperliquid · information, not yet tested ⓘ</div>`;
    el.style.display = '';
  } catch (_) { el.style.display = 'none'; } finally { _hlPosSync(); }
}

/* Swiftedge's free live order-book widget, BTC page only (the embed snippet
   has no documented coin setting). The iframe is created only while BTC is
   shown and removed otherwise, so it holds no live connection on other coins. */
function renderSwiftWidget(sym) {
  const sec = document.getElementById('swiftWidgetSection');
  const body = document.getElementById('swiftWidgetBody');
  if (!sec || !body) return;
  if (sym !== 'BTC') { body.innerHTML = ''; sec.style.display = 'none'; return; }
  if (!body.querySelector('iframe')) {
    body.innerHTML = '<iframe src="https://swiftedge.uk/embed/depth?m=3" width="100%" height="420" ' +
      'style="border:0;border-radius:10px;max-width:100%" loading="lazy" ' +
      'title="Live Bitcoin order book heatmap by Swiftedge"></iframe>';
  }
  sec.style.display = '';
}

/* Polymarket odds (polymarket.py): the most-traded macro and crypto markets.
   Information only - a crowd's real-money read, not a signal. */
async function renderPolymarket() {
  const sec = document.getElementById('polySection');
  const body = document.getElementById('polyBody');
  if (!sec || !body) return;
  try {
    const r = await fetch(`${API}/polymarket`);
    const d = r.ok ? await r.json() : {};
    const esc = s => String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
    const row = p => {
      const ch = p.change_7d ? ` <span class="${p.change_7d > 0 ? 'bullish' : 'bearish'}">(${p.change_7d > 0 ? '+' : ''}${p.change_7d.toFixed(0)} pts 7d)</span>` : '';
      const who = String(p.outcome).toLowerCase() === 'yes' ? '' : ` — ${esc(p.outcome)}`;
      const link = p.slug ? `https://polymarket.com/market/${encodeURIComponent(p.slug)}` : 'https://polymarket.com';
      return `<div><a href="${link}" target="_blank" rel="noopener">${esc(p.question)}</a>${who} → <b>${Number(p.prob).toFixed(0)}%</b>${ch}</div>`;
    };
    const parts = [];
    if ((d.macro || []).length) parts.push(`<div style="opacity:.7;margin-top:4px">🏛️ Macro</div>` + d.macro.slice(0, 4).map(row).join(''));
    if ((d.crypto || []).length) parts.push(`<div style="opacity:.7;margin-top:8px">🪙 Crypto</div>` + d.crypto.slice(0, 4).map(row).join(''));
    if (!parts.length) { sec.style.display = 'none'; return; }
    body.innerHTML = parts.join('') +
      `<div style="font-size:11px;opacity:.7;margin-top:8px">source: <a href="https://polymarket.com" target="_blank" rel="noopener">Polymarket</a> · ` +
      `odds = the market's price of each outcome · information, not yet tested</div>`;
    sec.style.display = '';
  } catch (_) { sec.style.display = 'none'; }
}

/* ─── Smart money (Hyperliquid whale positioning) ───────────────────────────
   Reporting only — where the tracked whale wallets are net positioned. Hidden
   when the watchlist is empty or the token isn't BTC/ETH (backend sends null). */
function renderSmartMoney(sm) {
  const card = document.getElementById('smartMoneyCard');
  if (!card) return;
  if (!sm || !sm.has_positions) { card.style.display = 'none'; return; }
  card.style.display = '';
  const val = document.getElementById('smValue');
  const lbl = document.getElementById('smLabel');
  const bull = sm.bias === 'long', bear = sm.bias === 'short';
  const pct = Math.abs(+sm.net_long_pct || 0);
  val.textContent = sm.bias === 'neutral' ? 'Neutral / split'
    : `${pct.toFixed(0)}% net ${bull ? 'long' : 'short'}`;
  val.style.color = bull ? 'var(--bull)' : bear ? 'var(--bear)' : 'var(--muted)';
  const money = v => `$${Math.round(v).toLocaleString('en-US')}`;
  const entry = bull ? sm.avg_long_entry : bear ? sm.avg_short_entry : null;
  const parts = [`${sm.long_wallets}L / ${sm.short_wallets}S of ${sm.wallets_ok} wallet${sm.wallets_ok === 1 ? '' : 's'}`];
  if (entry != null) parts.push(`avg entry ${money(entry)}`);
  if (sm.total_upnl != null) parts.push(`uPnL ${sm.total_upnl >= 0 ? '+' : '−'}${money(Math.abs(sm.total_upnl))}`);
  lbl.textContent = parts.join(' · ');
}

/* ─── Main candlestick chart ──────────────────────────────────────────────── */
function renderMarketCap(mcap) {
  const valEl  = document.getElementById('mcapValue');
  const rankEl = document.getElementById('mcapRank');
  if (!valEl) return;
  if (!mcap) { valEl.textContent = '—'; rankEl.textContent = 'via CoinGecko'; return; }
  const fmt = mcap >= 1e12 ? `$${(mcap/1e12).toFixed(2)}T`
            : mcap >= 1e9  ? `$${(mcap/1e9).toFixed(2)}B`
            : mcap >= 1e6  ? `$${(mcap/1e6).toFixed(1)}M`
            : `$${mcap.toLocaleString()}`;
  valEl.textContent  = fmt;
  rankEl.textContent = 'Live · CoinGecko';
}

// ── Toggleable chart layers ─────────────────────────────────────────────────
// Each legend item maps to a layer key; tapping it shows/hides that overlay so
// the user can declutter a busy chart. Choices persist per device. Default: all
// visible (a missing key = on).
const _LAYER_KEY = 'chart_layers_v1';
function _getLayers() { try { return JSON.parse(localStorage.getItem(_LAYER_KEY) || '{}'); } catch (_) { return {}; } }
function _layerVisible(k) { return _getLayers()[k] !== false; }
function _saveLayers(s) { try { localStorage.setItem(_LAYER_KEY, JSON.stringify(s)); } catch (_) {} }

function _syncLegendUI() {
  document.querySelectorAll('#chartLegend [data-layer]').forEach(el => {
    el.classList.toggle('legend-off', !_layerVisible(el.dataset.layer));
  });
}

function _toggleLayer(k) {
  const s = _getLayers();
  s[k] = s[k] === false ? true : false;   // flip; undefined → false (hide)
  _saveLayers(s);
  _syncLegendUI();
  // Re-render the main chart so both line-series visibility AND the rebuilt
  // price-line overlays (FVG / swings / zones / HTF) honour the new state.
  const a = S.lastAnalysis;
  if (a) renderMainChart(a.candles, a.fvgs, a.supertrend, a.ichimoku, a.btc_mining,
                         a.symbol, { ...(a.trendline || {}), major: a.major_trendline }, a.sr_zones,
                         a.ema_lines, a.htf_levels, a.fib);
}

function initLegendToggles() {
  document.querySelectorAll('#chartLegend [data-layer]').forEach(el => {
    el.addEventListener('click', () => _toggleLayer(el.dataset.layer));
  });
  _syncLegendUI();
}

function renderMainChart(candles, fvgs, supertrend, ichimoku, btcMining, symbol, trendline, srZones, emaLines, htfLevels, fib) {
  if (!candles?.length || !S.candleSeries) return;

  // Clear FVG + swing/realized price lines and wave markers from the previous token/TF.
  S.fvgPriceLines.forEach(pl => { try { S.candleSeries.removePriceLine(pl); } catch (_) {} });
  S.fvgPriceLines = [];
  S.overlayPriceLines.forEach(pl => { try { S.candleSeries.removePriceLine(pl); } catch (_) {} });
  S.overlayPriceLines = [];
  S.candleSeries.setMarkers([]);   // wave markers — replaced later by renderElliottWave

  // Show hours on the time axis for intraday TFs; dates only for daily+
  const intraday = ['15M', '1H', '2H', '4H', '8H', '12H'].includes(S.timeframe);
  S.mainChart.applyOptions({
    timeScale: { borderColor: '#1e2d44', timeVisible: intraday, secondsVisible: false },
  });

  // Adapt price precision to the token's magnitude so sub-dollar tokens like
  // GOMINING (~$0.28) don't collapse every level to "0.28". Precision is chosen
  // from the latest price and applied to the axis + all price-line labels.
  const lastPrice = Math.abs(candles[candles.length - 1].close) || 1;
  let prec, minMove;
  if      (lastPrice >= 1000) { prec = 2; minMove = 0.01; }
  else if (lastPrice >= 1)    { prec = 4; minMove = 0.0001; }
  else if (lastPrice >= 0.01) { prec = 5; minMove = 0.00001; }
  else                        { prec = 8; minMove = 0.00000001; }
  S.candleSeries.applyOptions({
    priceFormat: { type: 'price', precision: prec, minMove },
  });

  // candles = CLOSED candles (structure/overlays are computed from these);
  // append the live forming candle so the chart still shows current price.
  const _live = S.analysis && S.analysis.live_candle;
  const _drawCandles = (_live && _live.timestamp) ? candles.concat([_live]) : candles;
  const data = _drawCandles.map(c => ({
    time: Math.floor(c.timestamp / 1000),
    open: c.open, high: c.high, low: c.low, close: c.close,
  }));
  const unique = [...new Map(data.map(d => [d.time, d])).values()].sort((a, b) => a.time - b.time);
  S.candleSeries.setData(unique);

  // Restore autoscale on every render. Dragging/pinching the price axis turns
  // autoscale OFF permanently; the broken viewport then persists across data
  // refreshes — candles squish into a band and out-of-range level labels
  // (Swing/Realized/FVG) pile into a uniform stack that reads as "inverted".
  S.mainChart.priceScale('right').applyOptions({ autoScale: true });

  // FVG overlays — decluttered: cap at the 3 NEAREST unfilled gaps within 12%
  // of price (far-away gaps stacked labels without being tradeable), and only
  // BAG (strong) gaps get their top/bottom boundary lines — plain FVGs are a
  // single labelled midline, so the chart isn't a wall of dashed lines.
  if (fvgs?.length && _layerVisible('fvg')) {
    const px = candles[candles.length - 1].close;
    const unfilled = fvgs
      .filter(f => !f.filled && px > 0 && Math.abs(f.midpoint - px) / px <= 0.12)
      .sort((a, b) => Math.abs(a.midpoint - px) - Math.abs(b.midpoint - px))
      .slice(0, 3);
    unfilled.forEach(f => {
      const isBull = f.type === 'bullish';
      const isBag  = f.gap_type === 'bag';
      const color  = isBull ? 'rgba(16,185,129,0.6)' : 'rgba(239,68,68,0.6)';
      const dimCol = isBull ? 'rgba(16,185,129,0.25)' : 'rgba(239,68,68,0.25)';
      const arrow  = isBull ? '↑' : '↓';
      const label  = isBag ? 'BAG' : 'FVG';
      if (isBag) {
        S.fvgPriceLines.push(S.candleSeries.createPriceLine({ price: f.top,    color: dimCol, lineWidth: 2, lineStyle: 2, title: '', axisLabelVisible: false }));
        S.fvgPriceLines.push(S.candleSeries.createPriceLine({ price: f.bottom, color: dimCol, lineWidth: 2, lineStyle: 2, title: '', axisLabelVisible: false }));
      }
      S.fvgPriceLines.push(S.candleSeries.createPriceLine({ price: f.midpoint, color, lineWidth: isBag ? 2 : 1, lineStyle: 3, title: `${arrow} ${label} ${f.size_pct.toFixed(1)}%` }));
    });
  }

  // Session boxes — only present on intraday TFs (backend returns [] otherwise).
  if (S.sessionShade) {
    const _SC = { ASIA: '#38bdf8', LONDON: '#a855f7', US: '#22c55e' };
    const _sr = (S.analysis && S.analysis.session_ranges) || [];
    S.sessionShade.setData(_sr.map(b => {
      const c = _SC[b.session] || '#94a3b8';
      return { t0: Math.floor(b.start_ts / 1000), t1: Math.floor(b.end_ts / 1000),
               high: +b.high, low: +b.low, label: b.session,
               fill: c + '14', stroke: c + '66' };
    }));
  }

  // SuperTrend is deliberately NOT drawn here. It lives on the dedicated
  // structure chart, where it anchors the regime fade and the BUY/SELL flips.
  // Duplicating it here only crowded an already busy chart. The SuperTrend
  // CARD still reads from the same data, so nothing is lost.

  // Ichimoku cloud — Span A / Span B boundary lines tracking every candle.
  const ichiSeries = ichimoku?.series || [];
  if (ichiSeries.length) {
    S.ichimokuSpanASeries.setData(ichiSeries.map(p => ({ time: Math.floor(p.timestamp / 1000), value: p.span_a })));
    S.ichimokuSpanBSeries.setData(ichiSeries.map(p => ({ time: Math.floor(p.timestamp / 1000), value: p.span_b })));
  } else {
    S.ichimokuSpanASeries.setData([]);
    S.ichimokuSpanBSeries.setData([]);
  }
  const _ichiVis = _layerVisible('ichimoku');
  S.ichimokuSpanASeries.applyOptions({ visible: _ichiVis });
  S.ichimokuSpanBSeries.applyOptions({ visible: _ichiVis });

  // Swing high/low — last 5 closed candles (skip the live/forming candle).
  const closed = unique.length >= 6 ? unique.slice(-6, -1) : unique.slice(0, -1);
  if (closed.length && _layerVisible('swing')) {
    const swingHigh = Math.max(...closed.map(c => c.high));
    const swingLow  = Math.min(...closed.map(c => c.low));
    S.overlayPriceLines.push(S.candleSeries.createPriceLine({ price: swingHigh, color: '#94a3b899', lineWidth: 1, lineStyle: 3, title: 'Swing High' }));
    S.overlayPriceLines.push(S.candleSeries.createPriceLine({ price: swingLow,  color: '#94a3b899', lineWidth: 1, lineStyle: 3, title: 'Swing Low' }));
  }

  // ── Higher-timeframe swing levels ─────────────────────────────────────────
  // The 1D / 1W / 1M swing high & low projected onto this (lower) chart — the
  // structural levels that actually turn price. Colour-coded per anchor TF,
  // drawn as dashed horizontal lines with the price on the axis. Only levels
  // within a sane band of the visible range are drawn so a far-away monthly
  // swing can't stretch the price axis and flatten the candles.
  const _HTF_COL = { '1D': '#38bdf8', '1W': '#fb7185', '1M': '#c084fc' };
  const _lastPx = unique.length ? unique[unique.length - 1].close : 0;
  (htfLevels || []).forEach(lv => {
    if (!_layerVisible(`htf_${lv.tf}`)) return;
    const col = _HTF_COL[lv.tf] || '#94a3b8';
    [['high', lv.high, '▲'], ['low', lv.low, '▼']].forEach(([kind, price, arrow]) => {
      if (!price || !_lastPx) return;
      // skip levels too far from price — a distant monthly high/low forces the
      // price axis to stretch to it and flattens the candles. 45% keeps nearby
      // structural levels while dropping far-away macro extremes.
      if (Math.abs(price - _lastPx) / _lastPx > 0.45) return;
      S.overlayPriceLines.push(S.candleSeries.createPriceLine({
        price, color: col, lineWidth: 1, lineStyle: 2,
        title: `${lv.tf} ${arrow}`, axisLabelVisible: true,
      }));
    });
  });

  // Realized Price — BTC only, historically the strongest support/floor level.
  const rp = btcMining?.realized_price || btcMining?.mvrv?.realized_price;
  if (symbol === 'BTC' && rp && _layerVisible('realized')) {
    S.overlayPriceLines.push(S.candleSeries.createPriceLine({ price: rp, color: '#fbbf24', lineWidth: 2, lineStyle: 0, title: `Realized $${(rp/1000).toFixed(1)}K` }));
  }

  // Cycle-top band (MVRV 3.5× realized) — the ceiling mirror of the realized
  // floor. Only drawn when within 40% above price so it can't stretch the axis.
  const topSig  = btcMining?.top_signals;
  const lastPx  = unique.length ? unique[unique.length - 1].close : 0;
  if (symbol === 'BTC' && topSig?.top_band && lastPx && topSig.top_band / lastPx < 1.4) {
    S.overlayPriceLines.push(S.candleSeries.createPriceLine({
      price: topSig.top_band, color: '#f87171', lineWidth: 2, lineStyle: 0,
      title: `Top band $${(topSig.top_band/1000).toFixed(1)}K`,
    }));
  }

  // ── Diagonal trendlines — LOCAL (near price) + MACRO (multi-week) ─────────
  // Median bar interval (seconds) — used to project the lines forward.
  const _barSec = unique.length > 1
    ? (unique[unique.length - 1].time - unique[0].time) / (unique.length - 1)
    : 3600;
  const PROJ_BARS = 8;   // TradingView-style ray: extend ~8 bars past the live candle

  const _drawTrend = (series, line, isMacro) => {
    if (!line?.type || !line.anchor || !line.end) { series.setData([]); return; }
    const isRes = line.type === 'resistance';
    const broke = line.broken;                    // 'up' | 'down' | null
    let col, style, width;
    if (isMacro) {
      // Macro = neutral grey dashed context line (one legend colour).
      col = '#cbd5e1'; style = 2; width = 2;
    } else {
      // Local = solid, thick. Red = resistance / green = support; on a break the
      // line flips to the breakout-direction colour.
      col = isRes ? (broke === 'up' ? '#22c55e' : '#ef4444')
                  : (broke === 'down' ? '#ef4444' : '#22c55e');
      style = 0; width = 3;
    }
    series.applyOptions({ color: col, lineWidth: width, lineStyle: style });
    const t0 = Math.floor(line.anchor.timestamp / 1000);
    const t1 = Math.floor(line.end.timestamp    / 1000);
    const pts = [
      { time: t0, value: line.anchor.value },
      { time: t1, value: line.end.value },
    ];
    // Project forward past the live candle BAR BY BAR. The time scale spaces
    // points by bar slots, not by elapsed time — a single point 8 bars ahead
    // gets only ONE slot, compressing 8 bars of slope into it and making the
    // ray kink steeper at the end. One point per future bar keeps each slot
    // carrying exactly one bar of slope, so the line continues dead straight.
    if (t1 > t0) {
      const step = Math.max(1, Math.round(_barSec));
      const nBars = Math.max(1, Math.round((t1 - t0) / step));
      const slopePerBar = (line.end.value - line.anchor.value) / nBars;
      for (let k = 1; k <= PROJ_BARS; k++) {
        pts.push({ time: t1 + k * step, value: line.end.value + slopePerBar * k });
      }
    }
    series.setData(pts);
  };
  _drawTrend(S.trendlineSeries,      trendline?.local, false);
  _drawTrend(S.trendlineMacroSeries, trendline?.macro, true);
  S.trendlineSeries.applyOptions({ visible: _layerVisible('trendline') });
  S.trendlineMacroSeries.applyOptions({ visible: _layerVisible('macro') });

  // ── MAJOR trendline (owner, Nov 30 2026; display only) ───────────────────
  // From the biggest swing in all the fetched candles (e.g. TAO's October top on
  // 12H) through the later swing that touches it most - the line a trader draws
  // by hand. It usually starts before the chart's first candle, so it is CLIPPED
  // to that candle (its value there by the same slope): drawing the real anchor
  // would stretch the time axis.
  if (S.trendlineMajorSeries) {
    const mj = trendline?.major;
    if (mj?.anchor && mj?.end && unique.length) {
      const ta = Math.floor(mj.anchor.timestamp / 1000), te = Math.floor(mj.end.timestamp / 1000);
      const first = unique[0].time;
      const val = tt => mj.anchor.value + (mj.end.value - mj.anchor.value) * (tt - ta) / ((te - ta) || 1);
      const t0 = Math.max(ta, first);
      const step = Math.max(1, Math.round(_barSec));
      const pts = te > t0 ? [{ time: t0, value: val(t0) }, { time: te, value: mj.end.value }] : [];
      for (let k = 1; pts.length && k <= PROJ_BARS; k++) pts.push({ time: te + k * step, value: val(te + k * step) });
      const broke = mj.broken;
      S.trendlineMajorSeries.applyOptions({
        color: broke ? (broke === 'up' ? '#22c55e' : '#ef4444') : '#f59e0b',
        lineStyle: broke ? 3 : 0,
        title: `Major ${mj.type} ${mj.touches}x${broke ? ' (broken)' : ''}`,
      });
      S.trendlineMajorSeries.setData(pts);
    } else {
      S.trendlineMajorSeries.setData([]);
    }
    S.trendlineMajorSeries.applyOptions({ visible: _layerVisible('major') });
  }

  // ── EMA 50 / EMA 200 lines ────────────────────────────────────────────────
  const _emaData = (arr) => (arr || [])
    .map(p => ({ time: Math.floor(p.timestamp / 1000), value: p.value }))
    .filter((d, i, a) => i === 0 || d.time !== a[i - 1].time);
  S.ema50Series.setData(_emaData(emaLines?.ema50));
  S.ema200Series.setData(_emaData(emaLines?.ema200));
  S.ema50Series.applyOptions({ visible: _layerVisible('ema50') });
  S.ema200Series.applyOptions({ visible: _layerVisible('ema200') });
  S.sma100Series.setData(_emaData(emaLines?.sma100));
  S.sma200Series.setData(_emaData(emaLines?.sma200));
  S.sma100Series.applyOptions({ visible: _layerVisible('sma100') });
  S.sma200Series.applyOptions({ visible: _layerVisible('sma200') });
  const _sma50 = _emaData(emaLines?.sma50);
  S.sma50Series.setData(_sma50);
  S.sma50Series.applyOptions({ visible: _layerVisible('sma50') });
  // Golden (50 over 200) / death (50 under 200) crosses inside the drawn window.
  S.maCrossSeries.setData(_sma50);
  const _x0 = _sma50.length ? _sma50[0].time : Infinity;
  const _xm = ((emaLines?.ma_cross?.crosses) || [])
    .map(c => ({ time: Math.floor(c.timestamp / 1000), golden: c.type === 'golden' }))
    .filter(c => c.time >= _x0 && _sma50.some(d => d.time === c.time))
    .map(c => ({ time: c.time, position: c.golden ? 'belowBar' : 'aboveBar', color: c.golden ? '#22c55e' : '#ef4444',
                 shape: c.golden ? 'arrowUp' : 'arrowDown', text: c.golden ? 'Golden ✕' : 'Death ✕' }));
  try { S.maCrossSeries.setMarkers(_xm); } catch (_) {}
  S.maCrossSeries.applyOptions({ visible: _layerVisible('macross') });

  // ── Supply / demand zones — draw each band as top/mid/bottom price lines ──
  // (mirrors the FVG style; lightweight-charts v4 has no native filled boxes).
  const drawZone = (z, isRes) => {
    if (!z) return;
    const strong = z.status === 'inside' || z.status === 'approaching';
    const col    = isRes ? 'rgba(239,68,68,0.75)'  : 'rgba(16,185,129,0.75)';
    const dim    = isRes ? 'rgba(239,68,68,0.28)'  : 'rgba(16,185,129,0.28)';
    const label  = isRes ? 'Resistance Zone' : 'Support Zone';
    const tag    = z.status === 'inside' ? ' • IN ZONE' : z.status === 'approaching' ? ' • near' : '';
    S.overlayPriceLines.push(S.candleSeries.createPriceLine({ price: z.top,    color: dim, lineWidth: strong ? 2 : 1, lineStyle: 2, title: '', axisLabelVisible: false }));
    S.overlayPriceLines.push(S.candleSeries.createPriceLine({ price: z.mid,    color: col, lineWidth: strong ? 3 : 2, lineStyle: 3, title: `${label}${tag}` }));
    S.overlayPriceLines.push(S.candleSeries.createPriceLine({ price: z.bottom, color: dim, lineWidth: strong ? 2 : 1, lineStyle: 2, title: '', axisLabelVisible: false }));
  };
  if (_layerVisible('zones')) {
    if (srZones?.resistance) drawZone(srZones.resistance, true);
    if (srZones?.support)    drawZone(srZones.support, false);
  }

  // Fib golden pocket (0.5 / 0.618 / 0.786) lives on the Market Structure chart
  // now — the main chart was overcrowded. See renderStructureChart().

  S.mainChart.timeScale().fitContent();
}

/* ─── RSI sub-chart ───────────────────────────────────────────────────────── */
/* No data must CLEAR the chart, never leave the previous one on screen.

   This returned early without clearing, so switching timeframe when the new
   payload had no RSI left the OLD series rendered — its timestamps and, because
   lightweight-charts labels the price scale with each series' last value, its
   RSI number too. A 1D view could sit there showing a weekly RSI over a 2023
   axis with nothing saying so. On a trading dashboard a number from a different
   timeframe presented as the current one is worse than no number at all. */
function renderRSIChart(rsiSeries, markers) {
  if (!S.rsiSeries) return;
  const data = (rsiSeries || [])
    .filter(d => d && d.rsi != null && d.timestamp != null)
    .map(d => ({ time: Math.floor(d.timestamp / 1000), value: d.rsi }));
  if (!data.length) { clearRSIChart(); return; }
  const unique = [...new Map(data.map(d => [d.time, d])).values()].sort((a, b) => a.time - b.time);
  S.rsiSeries.setData(unique);

  // Oversold-bottom (green) / overbought-top (red) circles on swing pivots.
  // Only keep markers whose time lands on a plotted point, sorted ascending.
  const times = new Set(unique.map(d => d.time));
  const mk = (markers || [])
    .filter(m => m && m.timestamp != null)
    .map(m => {
      const os = m.kind === 'oversold_bottom';
      return { time: Math.floor(m.timestamp / 1000),
               position: os ? 'belowBar' : 'aboveBar',
               color: os ? '#22c55e' : '#ef4444', shape: 'circle',
               text: `${os ? 'OS' : 'OB'} ${m.rsi != null ? m.rsi : ''}`.trim() };
    })
    .filter(m => times.has(m.time))
    .sort((a, b) => a.time - b.time);
  try { S.rsiSeries.setMarkers(mk); } catch (_) {}
  try { S.rsiChart.timeScale().fitContent(); } catch (_) {}
}

/* Called the moment the symbol or timeframe changes, before the new analysis
   arrives — so a slow or failed request shows an empty panel rather than the
   previous selection's RSI. */
function clearRSIChart() {
  try { S.rsiSeries?.setData([]); } catch (_) {}
  try { S.rsiSeries?.setMarkers([]); } catch (_) {}
}

/* ─── CVD charts ──────────────────────────────────────────────────────────── */
function renderCVDCharts(spot, fut, futuresAvailable) {
  renderCVDPanel('spot', spot, S.spotCvdSeries, 'spotCvdVal', 'spotCvdTrend', true);
  if (futuresAvailable === false && !fut) {
    // Token has no perpetual market — show clear N/A instead of a copy of spot CVD
    document.getElementById('futCvdVal').textContent   = 'N/A';
    document.getElementById('futCvdVal').style.color   = 'var(--muted)';
    document.getElementById('futCvdTrend').textContent = 'No perp market';
    document.getElementById('futCvdTrend').className   = 'cvd-trend neutral';
    S.futCvdSeries.setData([]);
    _setFutCvdEmpty(true);
  } else {
    renderCVDPanel('fut', fut, S.futCvdSeries, 'futCvdVal', 'futCvdTrend', false);
    _setFutCvdEmpty(false);
  }
}

function renderOBV(o) {
  const card = document.getElementById('obvCard');
  if (!card) return;
  // No reading is not a zero reading. A card showing "flat" when OBV could not
  // be computed would be an assertion nobody made.
  if (!o || !o.trend) { card.style.display = 'none'; return; }
  card.style.display = '';
  const arrow = o.trend === 'rising' ? '▲' : o.trend === 'falling' ? '▼' : '—';
  const cls = o.divergence === 'bullish' ? 'bull'
            : o.divergence === 'bearish' ? 'bear'
            : o.trend === 'rising' ? 'bull' : o.trend === 'falling' ? 'bear' : '';
  const t = document.getElementById('obvTrend');
  if (t) { t.textContent = `${arrow} ${o.trend}`; t.className = cls; }
  const l = document.getElementById('obvLabel');
  if (l) { l.textContent = o.label || ''; l.className = `cvd-trend ${cls}`; }
}

function renderCVDDivergence(div) {
  const el = document.getElementById('cvdDivBanner');
  if (!el) return;
  if (!div || !div.type || div.type === 'neutral') { el.style.display = 'none'; return; }

  const icons = {
    futures_led_up:        '⚠',
    spot_led_up:           '✓',
    confirmed_up:          '✓✓',
    futures_led_down:      '⚠',
    spot_led_down:         '↓',
    confirmed_down:        '↓↓',
    futures_dominated_down:'⚠⚠',
    futures_heavy_down:    '⚠↓',
    futures_dominated_up:  '⚠⚠',
    spot_dominated_up:     '✓✓✓',
    spot_heavy_up:         '✓✓',
    spot_dominated_down:   '↓↓↓',
    spot_heavy_down:       '↓↓',
    spot_absorption_bullish: '✓⏳',
    spot_absorption_bearish: '↓⏳',
  };
  const sigCls = div.signal === 'bullish' ? 'bull' : div.signal === 'bearish' ? 'bear' : '';
  // Build magnitude badge — use spot_ratio when spot dominates, futures_ratio otherwise
  let ratioBadge = '';
  if (div.dominance && div.dominance !== 'balanced') {
    let ratioVal, domLabel;
    if (div.dominance === 'spot' && div.spot_ratio != null) {
      const r = div.spot_ratio;
      ratioVal = r >= 10 ? `${Math.round(r)}×` : `${r.toFixed(1)}×`;
      domLabel = `Spot ${ratioVal} futures`;
    } else if (div.dominance === 'futures' && div.futures_ratio != null) {
      const r = div.futures_ratio;
      ratioVal = r >= 10 ? `${Math.round(r)}×` : `${r.toFixed(1)}×`;
      domLabel = `Futures ${ratioVal} spot`;
    }
    if (domLabel) {
      ratioBadge = ` <span class="cvd-ratio-badge cvd-dom-${div.dominance}">${domLabel}</span>`;
    }
  }
  el.style.display = '';
  el.className = `cvd-div-banner cvd-div-${div.signal}`;
  el.innerHTML = `
    <span class="cvd-div-icon">${icons[div.type] || '·'}</span>
    <span class="cvd-div-label ${sigCls}">${div.label}</span>${ratioBadge}
    <span class="cvd-div-detail">${div.detail}</span>`;
}

function renderMACDCard(m) {
  if (!m) return;
  const trendEl = document.getElementById('macdTrend');
  const crossEl = document.getElementById('macdCross');
  const barsEl  = document.getElementById('macdHistBars');
  if (!trendEl) return;
  const trend = m.trend || 'neutral';
  trendEl.textContent = trend.charAt(0).toUpperCase() + trend.slice(1);
  trendEl.style.color = trend === 'bullish' ? 'var(--bull)' : trend === 'bearish' ? 'var(--bear)' : 'var(--neutral)';

  let crossText = '—', crossColor = 'var(--muted2)';
  if (m.cross === 'bullish' || m.zero_cross === 'bullish') {
    crossText  = '▲ Bullish cross — momentum turning up';
    crossColor = 'var(--bull)';
  } else if (m.cross === 'bearish' || m.zero_cross === 'bearish') {
    crossText  = '▼ Bearish cross — momentum turning down';
    crossColor = 'var(--bear)';
  } else if (m.histogram != null) {
    const sign = m.histogram > 0 ? '+' : '';
    crossText = `Histogram ${sign}${Number(m.histogram).toFixed(5)}`;
    crossColor = m.histogram > 0 ? 'var(--bull)' : 'var(--bear)';
  }
  crossEl.textContent  = crossText;
  crossEl.style.color  = crossColor;

  if (barsEl) {
    const series = (m.histogram_series || []).filter(v => v != null && isFinite(v));
    barsEl.classList.toggle('has-series', series.length >= 2);
    if (series.length >= 2) {
      barsEl.innerHTML = macdHistogramSvg(series);
    } else if (m.histogram != null) {
      // Older cached payloads carry only the latest value — show that one bar.
      const h = m.histogram;
      barsEl.innerHTML = `<div class="macd-hist-bar ${h >= 0 ? 'bull' : 'bear'}" style="height:24px"></div>`;
    } else {
      barsEl.innerHTML = '';
    }
  }

  // When the MACD line last crossed its signal line, and what before.
  const flipEl = document.getElementById('macdFlip');
  if (flipEl) {
    const fh = flipHistoryRows(m, { bull: trend === 'bullish', rowClass: 'st-row',
      labelClass: 'st-label', verb: 'Crossed' });
    flipEl.innerHTML = fh.html;
    const card = document.getElementById('macdCard');
    if (card) card.classList.toggle('st-fresh-flip', fh.recent);
  }
}

// MACD histogram as bars around a zero line (oldest → newest). Bright bars mean
// momentum is growing in that direction; faded bars mean it is fading.
function macdHistogramSvg(series) {
  const W = 200, H = 64, pad = 2;
  const maxAbs = Math.max(...series.map(v => Math.abs(v))) || 1;
  const mid = H / 2;
  const half = mid - pad;
  const step = W / series.length;
  const bw = Math.max(step * 0.7, 1);
  const fmt = v => (v > 0 ? '+' : '') + Number(v).toPrecision(3);
  const n = series.length;
  const bars = series.map((v, i) => {
    const hgt = Math.max(Math.abs(v) / maxAbs * half, 0.75);
    const y = v >= 0 ? mid - hgt : mid;
    const prev = i > 0 ? series[i - 1] : v;
    const growing = Math.abs(v) >= Math.abs(prev);
    const cls = `${v >= 0 ? 'bull' : 'bear'}${growing ? '' : ' fade'}`;
    return `<rect class="macd-h ${cls}" x="${(i * step + (step - bw) / 2).toFixed(2)}" y="${y.toFixed(2)}"` +
           ` width="${bw.toFixed(2)}" height="${hgt.toFixed(2)}"><title>${n - 1 - i === 0 ? 'Now' : `${n - 1 - i} bars ago`}: ${fmt(v)}</title></rect>`;
  }).join('');
  return `<svg class="macd-hist-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img"` +
         ` aria-label="MACD histogram, last ${n} bars">` +
         `<line class="macd-zero" x1="0" x2="${W}" y1="${mid}" y2="${mid}"/>${bars}</svg>` +
         `<div class="macd-hist-cap"><span>${n - 1} bars ago</span><span>Now ${fmt(series[n - 1])}</span></div>`;
}

function renderEMACard(ema, maCross, tf) {
  if (!ema) return;
  const trendEl = document.getElementById('emaTrendVal');
  const rowsEl  = document.getElementById('emaRows');
  if (!trendEl) return;
  const trend  = ema.trend || 'neutral';
  const labels = { bullish: 'Uptrend', bearish: 'Downtrend', mixed_bullish: 'Mixed ↑', mixed_bearish: 'Mixed ↓', neutral: 'Neutral' };
  trendEl.textContent = labels[trend] || trend;
  trendEl.style.color = trend.includes('bull') ? 'var(--bull)' : trend.includes('bear') ? 'var(--bear)' : 'var(--neutral)';

  const above = ema.above || [];
  const fmt   = n => n != null ? `$${Number(n).toLocaleString('en-US', { maximumFractionDigits: 6 })}` : 'N/A';
  const rows  = [{ p: 20, v: ema.ema20 }, { p: 50, v: ema.ema50 }, { p: 200, v: ema.ema200 }].filter(r => r.v != null);
  let rowsHtml = rows.map(r => {
    const up  = (ema.price != null && r.v != null) ? Number(ema.price) > Number(r.v) : above.includes(r.p);
    const cls = up ? 'bull' : 'bear';
    return `<div class="ema-row"><span class="ema-label">EMA${r.p}</span><span class="${cls}">${up ? '▲' : '▼'} ${fmt(r.v)}</span></div>`;
  }).join('');

  // SMA 100 / 200: where price sits against the simple averages, and whether
  // it is right on one (within 0.3%: "testing" the level).
  for (const p of [100, 200]) {
    const v = ema[`sma${p}`], d = ema[`sma${p}_dist_pct`];
    if (v == null || d == null) continue;
    const cls = d >= 0 ? 'bull' : 'bear';
    const test = Math.abs(d) <= 0.3 ? ' · testing' : '';
    rowsHtml += `<div class="ema-row"><span class="ema-label">SMA${p}</span><span class="${cls}">`
      + `${d >= 0 ? '▲' : '▼'} ${fmt(v)} <small>(${d >= 0 ? '+' : ''}${d.toFixed(2)}%${test})</small></span></div>`;
  }

  // SMA 50 vs SMA 200: golden / death cross - which side now, and the last cross.
  if (maCross && maCross.state) {
    const up = maCross.state === 'above';
    const last = maCross.last;
    const unit = { '1D': 'd', '1W': 'w', '1M': 'mo', 'BW': 'w' }[tf] || ' bars';
    const when = last ? ` · ${last.type === 'golden' ? 'golden' : 'death'} cross ${last.bars_ago}${unit} ago`
      + ` (${new Date(+last.timestamp).toLocaleDateString([], { month: 'short', day: 'numeric', year: '2-digit' })})` : '';
    rowsHtml += `<div class="ema-row"><span class="ema-label">50 / 200</span><span class="${up ? 'bull' : 'bear'}">`
      + `${up ? '▲ 50 above 200' : '▼ 50 below 200'} <small>(${maCross.gap_pct >= 0 ? '+' : ''}${maCross.gap_pct}%${when})</small>`
      + `</span></div>`;
  }

  // When price last crossed the 50 EMA — the flip that turns the headline.
  const fh = flipHistoryRows(ema, { bull: trend.includes('bull'), rowClass: 'ema-row',
    labelClass: 'ema-label', verb: 'Turned' });
  rowsHtml += fh.html;
  rowsEl.innerHTML = rowsHtml;
  const card = document.getElementById('emaTrendCard');
  if (card) card.classList.toggle('st-fresh-flip', fh.recent);
}

function renderSupertrendCard(st) {
  const dirEl = document.getElementById('stDirection');
  const sigEl = document.getElementById('stSignal');
  const valEl = document.getElementById('stValueRow');
  if (!dirEl) return;
  if (!st || st.direction == null) {
    dirEl.textContent = '—'; sigEl.textContent = '—'; valEl.innerHTML = '';
    return;
  }
  const bull = st.direction === 'bullish';
  dirEl.textContent = bull ? '▲ Bullish' : '▼ Bearish';
  dirEl.style.color = bull ? 'var(--bull)' : 'var(--bear)';

  // A flip within the last 3 CANDLE CLOSES is a fresh trend the reader should
  // not miss. Counted in bars, not wall-clock, so it means the same thing on
  // every timeframe — the last three closes, whether that is 6 hours on 2H or
  // 12 on 4H. bars_ago 0/1/2 are the three most recent closes.
  const trendCol = bull ? 'var(--bull)' : 'var(--bear)';
  const recentFlip = st.flipped_bars_ago != null &&
    st.flipped_bars_ago >= 0 && st.flipped_bars_ago < ST_RECENT_FLIP_BARS;

  const card = dirEl.closest('.card, .metric-card');
  if (card) card.classList.toggle('st-fresh-flip', recentFlip);

  if (st.flipped && st.signal) {
    sigEl.textContent = `🔔 New ${st.signal} signal`;
    sigEl.style.color = trendCol;
  } else if (recentFlip) {
    // Flipped in the last 3 closes, but not on the very last candle — the "New
    // signal" bell above only fires on bars_ago 0, so this covers 1 and 2.
    const n = st.flipped_bars_ago;
    sigEl.textContent = `🔔 Flipped ${bull ? 'bullish' : 'bearish'} · ${n} bar${n === 1 ? '' : 's'} ago`;
    sigEl.style.color = trendCol;
  } else {
    sigEl.textContent = 'No flip on last candle';
    sigEl.style.color = 'var(--muted)';
  }

  const fmt = v => v != null ? `$${Number(v).toLocaleString('en-US', { maximumFractionDigits: 4 })}` : '—';
  const row = (label, value, valueCls) =>
    `<div class="st-row"><span class="st-label">${label}</span>` +
    `<span class="${valueCls}">${value}</span></div>`;

  let html = row(bull ? 'Support' : 'Resistance', fmt(st.value), bull ? 'bull' : 'bear');

  // Flip history: WHEN the current trend began (close time of the flip candle)
  // and what it was before. Timestamps are epoch-ms close times from the
  // backend; _stFlipWhen formats them and appends how long ago. A recent flip
  // gets a highlighted "Turned" row so the emphasis matches the bell above.
  if (st.flipped_ts) {
    const dot = recentFlip ? '● ' : '';
    const cls = (bull ? 'bull' : 'bear') + (recentFlip ? ' st-flip-hi' : '');
    html += row(`${dot}Turned ${bull ? 'bullish' : 'bearish'}`,
                _stFlipWhen(st.flipped_ts, st.flipped_bars_ago), cls);
    if (st.previous_direction) {
      const pb = st.previous_direction === 'bullish';
      const prev = st.previous_flipped_ts
        ? _stFlipWhen(st.previous_flipped_ts, st.previous_bars_ago) : 'earlier';
      html += row(`Was ${st.previous_direction}`, `since ${prev}`,
                  (pb ? 'bull' : 'bear') + ' st-flip-prev');
    }
  }
  valEl.innerHTML = html;
}

// A flip counts as "fresh" for the last 3 candle closes — bars_ago 0, 1 and 2,
// so the condition is `< 3`. Bars, not time, so it means the same on every
// timeframe. Shared by SuperTrend, MACD, EMA and Ichimoku.
const ST_RECENT_FLIP_BARS = 3;

// The flip-history rows shared by the indicator cards. `o` carries flipped_ts /
// flipped_bars_ago / previous_direction / previous_flipped_ts /
// previous_bars_ago; `bull` is the CURRENT direction. Returns {recent, html} —
// html is one or two rows in the caller's row style, and recent drives the
// last-3-candles highlight. Empty html when there is no captured flip.
function flipHistoryRows(o, { bull, rowClass, labelClass, verb }) {
  const recent = o && o.flipped_bars_ago != null &&
    o.flipped_bars_ago >= 0 && o.flipped_bars_ago < ST_RECENT_FLIP_BARS;
  if (!o || o.flipped_ts == null) return { recent: false, html: '' };
  const dot = recent ? '● ' : '';
  const cls = (bull ? 'bull' : 'bear') + (recent ? ' st-flip-hi' : '');
  let html = `<div class="${rowClass}"><span class="${labelClass}">${dot}${verb} ${bull ? 'bullish' : 'bearish'}</span>` +
    `<span class="${cls}">${_stFlipWhen(o.flipped_ts, o.flipped_bars_ago)}</span></div>`;
  if (o.previous_direction) {
    const pb = o.previous_direction === 'bullish';
    const prev = o.previous_flipped_ts
      ? _stFlipWhen(o.previous_flipped_ts, o.previous_bars_ago) : 'earlier';
    html += `<div class="${rowClass}"><span class="${labelClass}">Was ${o.previous_direction}</span>` +
      `<span class="${pb ? 'bull' : 'bear'} st-flip-prev">since ${prev}</span></div>`;
  }
  return { recent, html };
}

// A flip time as "Aug 5, 14:00 (3 bars ago)" — date, HH:MM, and the bar count
// so a reader can place it without doing timeframe arithmetic in their head.
function _stFlipWhen(ms, barsAgo) {
  const d = new Date(Number(ms));
  const when = d.toLocaleString('en-US', {
    month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
    hour12: false });
  const ago = (barsAgo != null)
    ? ` · ${barsAgo} bar${barsAgo === 1 ? '' : 's'} ago` : '';
  return `${when}${ago}`;
}

function renderIchimokuCard(ichi) {
  const cloudEl = document.getElementById('ichiCloud');
  const posEl   = document.getElementById('ichiPricePos');
  const rowsEl  = document.getElementById('ichiRows');
  if (!cloudEl) return;
  if (!ichi || ichi.cloud_color == null) {
    cloudEl.textContent = '—'; posEl.textContent = '—'; rowsEl.innerHTML = '';
    return;
  }

  const green = ichi.cloud_color === 'green';
  cloudEl.textContent = green ? '☁ Bullish Cloud' : '☁ Bearish Cloud';
  cloudEl.style.color = green ? 'var(--bull)' : 'var(--bear)';

  const posLabels = { above: '▲ Price above cloud', inside: '◆ Price inside cloud', below: '▼ Price below cloud' };
  const posColors = { above: 'var(--bull)', inside: 'var(--neutral)', below: 'var(--bear)' };
  posEl.textContent = posLabels[ichi.price_vs_cloud] || '—';
  posEl.style.color = posColors[ichi.price_vs_cloud] || 'var(--muted)';

  const fmt = v => v != null ? `$${Number(v).toLocaleString('en-US', { maximumFractionDigits: 4 })}` : '—';
  const tkColor = ichi.tk_cross === 'bullish' ? 'var(--bull)' : ichi.tk_cross === 'bearish' ? 'var(--bear)' : 'var(--muted)';
  const tkLabel = ichi.tk_cross === 'bullish' ? '🔼 TK Bullish Cross' : ichi.tk_cross === 'bearish' ? '🔽 TK Bearish Cross' : 'No TK cross';

  // TK-cross flip history. Current direction is Tenkan's side of Kijun; the
  // backend fields carry the tk_ prefix, so map them onto the shared shape.
  const tkBull = ichi.tenkan != null && ichi.kijun != null && ichi.tenkan > ichi.kijun;
  const fh = flipHistoryRows({
    flipped_ts: ichi.tk_flipped_ts, flipped_bars_ago: ichi.tk_flipped_bars_ago,
    previous_direction: ichi.tk_previous_direction,
    previous_flipped_ts: ichi.tk_previous_flipped_ts,
    previous_bars_ago: ichi.tk_previous_bars_ago,
  }, { bull: tkBull, rowClass: 'ichi-row', labelClass: 'ichi-label', verb: 'Crossed' });

  rowsEl.innerHTML = `
    <div class="ichi-row"><span class="ichi-label">Tenkan</span><span>${fmt(ichi.tenkan)}</span></div>
    <div class="ichi-row"><span class="ichi-label">Kijun</span><span>${fmt(ichi.kijun)}</span></div>
    <div class="ichi-row"><span class="ichi-label">Span A</span><span>${fmt(ichi.span_a)}</span></div>
    <div class="ichi-row"><span class="ichi-label">Span B</span><span>${fmt(ichi.span_b)}</span></div>
    <div class="ichi-row ichi-tk"><span class="ichi-label">TK Cross</span><span style="color:${tkColor}">${tkLabel}</span></div>` +
    fh.html;
  const card = document.getElementById('ichimokuCard') || cloudEl.closest('.card, .metric-card');
  if (card) card.classList.toggle('st-fresh-flip', fh.recent);
}

function renderBollingerCard(bb) {
  const statusEl  = document.getElementById('bbStatus');
  const squeezeEl = document.getElementById('bbSqueeze');
  const rowsEl    = document.getElementById('bbRows');
  if (!statusEl) return;
  if (!bb || bb.upper == null) {
    statusEl.textContent = '—'; squeezeEl.textContent = '—'; rowsEl.innerHTML = '';
    return;
  }
  const fmt = v => v != null ? `$${Number(v).toLocaleString('en-US', { maximumFractionDigits: 6 })}` : '—';

  const bo = bb.breakout;
  // A squeeze breakout is judged like the score: a break of the PREVIOUS
  // window's band after it was squeezed (breakout_after_squeeze).
  const bas = bb.breakout_after_squeeze;
  if (bas === 'bullish') {
    statusEl.textContent = '💥 Squeeze Breakout ↑';
    statusEl.style.color = 'var(--bull)';
  } else if (bas === 'bearish') {
    statusEl.textContent = '💥 Squeeze Breakdown ↓';
    statusEl.style.color = 'var(--bear)';
  } else if (bb.squeeze) {
    statusEl.textContent = '🔄 Squeeze Active';
    statusEl.style.color = 'var(--neutral)';
  } else if (bo === 'bullish') {
    statusEl.textContent = '▲ Above Upper Band';
    statusEl.style.color = 'var(--bull)';
  } else if (bo === 'bearish') {
    statusEl.textContent = '▼ Below Lower Band';
    statusEl.style.color = 'var(--bear)';
  } else {
    statusEl.textContent = 'Inside Bands';
    statusEl.style.color = 'var(--muted)';
  }

  const pctB = bb.pct_b != null ? (bb.pct_b * 100).toFixed(1) : '—';
  squeezeEl.textContent = `%B: ${pctB}% · BW: ${bb.bandwidth != null ? (bb.bandwidth * 100).toFixed(2) : '—'}%`;
  squeezeEl.style.color = 'var(--muted2)';

  rowsEl.innerHTML = `
    <div class="bb-row"><span class="bb-label">Upper</span><span class="bull">${fmt(bb.upper)}</span></div>
    <div class="bb-row"><span class="bb-label">Middle</span><span>${fmt(bb.middle)}</span></div>
    <div class="bb-row"><span class="bb-label">Lower</span><span class="bear">${fmt(bb.lower)}</span></div>`;
}

/* ─── Divergence, drawn full-size ────────────────────────────────────────────
   The card could only ASSERT "bullish divergence — price lower low but RSI
   rising". Whether that is true had to be taken on trust unless you went and
   looked at a chart yourself, which is the one thing a dashboard should save
   you.

   Two stacked panels sharing one time axis: price on top, RSI beneath. The two
   pivots the detector actually used are marked on each and joined by a dashed
   line. Those lines sloping OPPOSITE ways is the divergence — and both ends
   carry their real value, so the picture is readable as numbers rather than
   just a shape.

   Inline SVG, not another chart instance: no library and no CDN, it scales to
   whatever width the card gets, and it is the one chart here that can be
   verified in a browser without network access. */
const DVP = { W: 1000, H: 368, L: 78, R: 76, T: 30, B: 34 };

/* A "nice" step for roughly `target` gridlines.

   Picking the first candidate >= the raw step always rounds UP, and one step up
   halves the gridline count: a $22 range wanting ~4 lines computes a raw step of
   5.66, jumps to 10, and draws two. Choosing the candidate whose tick COUNT is
   closest to the target keeps 5 and draws five. */
function _dvStep(span, target) {
  const raw = span / Math.max(1, target);
  const mag = Math.pow(10, Math.floor(Math.log10(raw || 1)));
  let best = mag, bestErr = Infinity;
  for (const m of [1, 2, 2.5, 5, 10]) {
    const step = m * mag;
    const err = Math.abs(span / step - target);
    if (err < bestErr) { bestErr = err; best = step; }
  }
  return best;
}

/* Ticks across a domain SNAPPED OUTWARD to whole steps.

   Snapping is what puts gridlines above and below the data instead of only
   between the extremes — without it the lowest line sat above the lowest point
   and the chart had nothing to read the bottom of the move against. */
function _dvTicks(lo, hi, target = 5) {
  const step = _dvStep(hi - lo, target);
  const a = Math.floor(lo / step) * step;
  const b = Math.ceil(hi / step) * step;
  const out = [];
  for (let v = a; v <= b + step * 1e-6; v += step) {
    out.push(Number(v.toPrecision(12)));           // kill float dust like 189.99999
  }
  return out;
}

/* Decimals for AXIS TICKS come from the tick STEP, not the range. Ticks are
   round numbers by construction, so a $10 step needs none — "$190.0" is a
   decimal place spent saying nothing. */
function _dvTickFmt(step) {
  const d = step >= 1 ? 0 : Math.min(8, Math.ceil(-Math.log10(step)));
  return v => '$' + Number(v).toLocaleString('en-US',
    { minimumFractionDigits: d, maximumFractionDigits: d });
}

/* Decimals for a PIVOT VALUE come from its magnitude. A tick may round to $190;
   the pivot it marks is $188.40 and must say so, or the label contradicts the
   point it is attached to. */
function _dvValFmt(v) {
  const n = Math.abs(v);
  const d = n >= 1000 ? 2 : n >= 1 ? 2 : n >= 0.1 ? 4 : n >= 0.01 ? 5 : 8;
  return '$' + Number(v).toLocaleString('en-US',
    { minimumFractionDigits: d, maximumFractionDigits: d });
}

/* Evenly spaced dates across the window, snapped to candles that exist.
   Choosing "nice" numbers in epoch MILLISECONDS is meaningless — a round number
   of milliseconds is not a round date. */
function _dvDateTicks(times, count = 5) {
  if (times.length <= count) return times.slice();
  const out = [];
  for (let i = 0; i < count; i++) {
    out.push(times[Math.round(i * (times.length - 1) / (count - 1))]);
  }
  return [...new Set(out)];
}

function _dvScale(vals, top, height, opts = {}) {
  let lo = Math.min(...vals), hi = Math.max(...vals);
  if (!(hi > lo)) { hi = lo + 1; lo -= 1; }        // a flat series still draws
  const pad = (hi - lo) * (opts.pad ?? 0.14);
  lo -= pad; hi += pad;
  let ticks = null;
  if (opts.ticks) {
    // Snap the domain to whole steps so the axis both STARTS and ENDS on a
    // labelled line — otherwise the top and bottom of the chart are unreadable.
    ticks = _dvTicks(lo, hi, opts.ticks);
    lo = ticks[0];
    hi = ticks[ticks.length - 1];
  }
  return { y: v => top + height - ((v - lo) / (hi - lo)) * height, lo, hi, ticks, top, height };
}

function _dvPath(pts, x, y) {
  return pts.map((p, i) => `${i ? 'L' : 'M'}${x(p.t).toFixed(1)},${y(p.v).toFixed(1)}`).join(' ');
}

function _dvDate(ts, withYear) {
  return new Date(ts).toLocaleDateString('en-GB',
    withYear ? { day: '2-digit', month: 'short', year: '2-digit' }
             : { day: '2-digit', month: 'short' });
}

/* ─── Divergence, drawn full-size ────────────────────────────────────────────
   The card could only ASSERT "bullish divergence — price lower low but RSI
   rising". Whether that is true had to be taken on trust unless you went and
   looked at a chart yourself, which is the one thing a dashboard should save
   you.

   Two stacked panels sharing one time axis: price on top, RSI beneath. The two
   pivots the detector actually used are marked on each and joined by a dashed
   line. Those lines sloping OPPOSITE ways is the divergence — and each carries
   its real value and date, plus the move between them, so the picture reads as
   numbers rather than only as a shape.

   Inline SVG, not another chart instance: no library and no CDN, it scales to
   whatever width the card gets, and it is the one chart here that can be
   verified in a browser without network access. */
function buildDivergencePanel(div, candles, rsiSeries, now) {
  const p = div?.points;
  if (!p?.prev || !p?.curr || !candles?.length || !rsiSeries?.length) return '';
  if (!Number.isFinite(p.prev.timestamp) || !Number.isFinite(p.curr.timestamp)) return '';

  const tPivot = Math.min(p.prev.timestamp, p.curr.timestamp);
  const tEnd = candles[candles.length - 1].timestamp;
  const start = tPivot - Math.max(1, tEnd - tPivot) * 0.18;

  const px = candles.filter(c => c.timestamp >= start).map(c => ({ t: c.timestamp, v: c.close }));
  const rs = rsiSeries.filter(r => r.timestamp >= start && r.rsi != null)
                      .map(r => ({ t: r.timestamp, v: r.rsi }));
  if (px.length < 2 || rs.length < 2) return '';

  const innerW = DVP.W - DVP.L - DVP.R;
  const x = t => DVP.L + ((t - start) / Math.max(1, tEnd - start)) * innerW;

  const pTop = DVP.T + 12, pH = 158;
  const rTop = pTop + pH + 52, rH = 74;
  const axisY = rTop + rH + 26;

  // The CURRENT values, from the analysis rather than the last drawn point:
  // live_price is the still-forming candle, and a.rsi is the latest reading.
  // Falling back to the last plotted point keeps the lines present when the
  // caller passes nothing.
  const nowPrice = Number.isFinite(+now?.price) ? +now.price : px[px.length - 1].v;
  const nowRsi = Number.isFinite(+now?.rsi) ? +now.rsi : rs[rs.length - 1].v;

  const P = _dvScale([...px.map(d => d.v), p.prev.price, p.curr.price, nowPrice], pTop, pH,
                     { ticks: 5, pad: 0.10 });
  const R = _dvScale([...rs.map(d => d.v), p.prev.rsi, p.curr.rsi, nowRsi, 30, 70], rTop, rH);


  const bull = div.type === 'bullish' || div.type === 'hidden_bullish';
  const accent = bull ? '#34d399' : '#f87171';
  const dash = div.status === 'played_out' ? '7 4'      // solid: the turn confirmed
             : div.forming ? '5 5' : div.status === 'expired' ? '2 5' : '7 4';
  // Faded, because it is history: the turn it called either happened or did not.
  const liveOp = div.status === 'expired' ? '0.45' : '1';
  const uid = `dv${Math.abs((p.curr.timestamp | 0)).toString(36)}`;

  const grid = (y, label, cls) => `
    <line x1="${DVP.L}" y1="${y.toFixed(1)}" x2="${DVP.W - DVP.R}" y2="${y.toFixed(1)}"
          stroke="#1b2942" stroke-width="1"/>
    <text x="${(DVP.L - 10).toFixed(1)}" y="${(y + 3.5).toFixed(1)}" class="dvp-tick ${cls || ''}">${label}</text>`;

  /* The CURRENT level, carried across the panel to a badge on the right.
     Without it the chart shows where price was at the two pivots and leaves
     "so where is it now?" unanswered — which is the first thing anyone asks of
     a reversal setup. Drawn in the series' own colour so it reads as an
     extension of that line, never as part of the divergence. */
  const nowLine = (y, label, color, top, height) => {
    const yy = Math.max(top + 7, Math.min(top + height - 2, y));
    const w = Math.max(46, label.length * 7.2 + 12);
    return `
      <line x1="${DVP.L}" y1="${yy.toFixed(1)}" x2="${(DVP.W - DVP.R + 4).toFixed(1)}" y2="${yy.toFixed(1)}"
            stroke="${color}" stroke-width="1.25" stroke-dasharray="1 4" opacity="0.75"/>
      <rect x="${(DVP.W - DVP.R + 6).toFixed(1)}" y="${(yy - 9).toFixed(1)}"
            width="${w.toFixed(1)}" height="18" rx="4" fill="${color}" opacity="0.16"/>
      <text x="${(DVP.W - DVP.R + 6 + w / 2).toFixed(1)}" y="${(yy + 4).toFixed(1)}"
            text-anchor="middle" class="dvp-now" fill="${color}">${label}</text>`;
  };

  // The window the divergence spans — shaded so the eye goes there first.
  const xa = Math.min(x(p.prev.timestamp), x(p.curr.timestamp));
  const xb = Math.max(x(p.prev.timestamp), x(p.curr.timestamp));
  const band = `<rect x="${xa.toFixed(1)}" y="${pTop.toFixed(1)}"
      width="${(xb - xa).toFixed(1)}" height="${(rTop + rH - pTop).toFixed(1)}"
      fill="${accent}" opacity="0.045"/>`;

  // Verticals through BOTH panels: they are what shows the price pivot and the
  // RSI pivot are the same instant, which is the entire claim.
  const stem = t => `<line x1="${x(t).toFixed(1)}" y1="${pTop.toFixed(1)}"
      x2="${x(t).toFixed(1)}" y2="${(rTop + rH).toFixed(1)}"
      stroke="${accent}" stroke-width="1" stroke-dasharray="2 4" opacity="0.5"/>`;

  const marker = (t, y, value, sub, side) => {
    const cx = x(t), anchor = side === 'left' ? 'start' : 'end';
    const tx = side === 'left' ? cx + 11 : cx - 11;
    return `
      <circle cx="${cx.toFixed(1)}" cy="${y.toFixed(1)}" r="5" fill="${accent}" stroke="#0d1b2e" stroke-width="2"/>
      <text x="${tx.toFixed(1)}" y="${(y - 11).toFixed(1)}" text-anchor="${anchor}" class="dvp-val">${value}</text>
      ${sub ? `<text x="${tx.toFixed(1)}" y="${(y + 17).toFixed(1)}" text-anchor="${anchor}" class="dvp-sub">${sub}</text>` : ''}`;
  };

  const connector = (y1, y2) => `
    <line x1="${x(p.prev.timestamp).toFixed(1)}" y1="${y1.toFixed(1)}"
          x2="${x(p.curr.timestamp).toFixed(1)}" y2="${y2.toFixed(1)}"
          class="dvp-conn" opacity="${liveOp}" stroke="${accent}" stroke-width="2.25" stroke-dasharray="${dash}" stroke-linecap="round"/>`;

  // The move each leg made — the divergence stated as two numbers.
  const dPct = (p.curr.price - p.prev.price) / (p.prev.price || 1) * 100;
  const dRsi = p.curr.rsi - p.prev.rsi;
  const midX = (xa + xb) / 2;
  const tag = (y, text, dy) => `
    <text x="${midX.toFixed(1)}" y="${(y + dy).toFixed(1)}" text-anchor="middle" class="dvp-tag">${text}</text>`;

  const firstIsPrev = p.prev.timestamp <= p.curr.timestamp;
  const sideA = firstIsPrev ? 'left' : 'right';
  const sideB = firstIsPrev ? 'right' : 'left';

  const dateTicks = _dvDateTicks(px.map(d => d.t), 5)
    .map(t => `<text x="${x(t).toFixed(1)}" y="${axisY}" text-anchor="middle" class="dvp-date">${_dvDate(t)}</text>`)
    .join('');

  return `<svg viewBox="0 0 ${DVP.W} ${DVP.H}" width="100%" preserveAspectRatio="xMidYMid meet"
       role="img" aria-label="${bull ? 'Bullish' : 'Bearish'} RSI divergence: price ${_dvValFmt(p.prev.price)} to ${_dvValFmt(p.curr.price)} against RSI ${p.prev.rsi.toFixed(1)} to ${p.curr.rsi.toFixed(1)}">
    <defs>
      <linearGradient id="${uid}" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="#7c8ba1" stop-opacity="0.20"/>
        <stop offset="100%" stop-color="#7c8ba1" stop-opacity="0"/>
      </linearGradient>
    </defs>
    ${band}
    <text x="${DVP.L}" y="${(DVP.T - 6).toFixed(1)}" class="dvp-cap">PRICE</text>
    ${(() => { const t = P.ticks; const f = _dvTickFmt(t.length > 1 ? t[1] - t[0] : 1); return t.map(v => grid(P.y(v), f(v))).join(''); })()}
    <path d="${_dvPath(px, x, P.y)} L${x(px[px.length - 1].t).toFixed(1)},${(pTop + pH).toFixed(1)} L${x(px[0].t).toFixed(1)},${(pTop + pH).toFixed(1)} Z"
          fill="url(#${uid})" stroke="none"/>
    <path d="${_dvPath(px, x, P.y)}" fill="none" stroke="#94a3b8" stroke-width="1.8"
          stroke-linejoin="round" stroke-linecap="round"/>
    ${stem(p.prev.timestamp)}${stem(p.curr.timestamp)}
    ${connector(P.y(p.prev.price), P.y(p.curr.price))}
    ${tag(Math.min(P.y(p.prev.price), P.y(p.curr.price)), `${dPct >= 0 ? '+' : ''}${dPct.toFixed(2)}% price`, -14)}
    ${marker(p.prev.timestamp, P.y(p.prev.price), _dvValFmt(p.prev.price), _dvDate(p.prev.timestamp), sideA)}
    ${marker(p.curr.timestamp, P.y(p.curr.price), _dvValFmt(p.curr.price), _dvDate(p.curr.timestamp), sideB)}

    <text x="${DVP.L}" y="${(rTop - 14).toFixed(1)}" class="dvp-cap">RSI (14)</text>
    ${grid(R.y(70), '70', 'ob')}${grid(R.y(50), '50', 'mid')}${grid(R.y(30), '30', 'os')}
    <path d="${_dvPath(rs, x, R.y)}" fill="none" stroke="#f59e0b" stroke-width="1.8"
          stroke-linejoin="round" stroke-linecap="round"/>
    ${connector(R.y(p.prev.rsi), R.y(p.curr.rsi))}
    ${tag(Math.min(R.y(p.prev.rsi), R.y(p.curr.rsi)), `${dRsi >= 0 ? '+' : ''}${dRsi.toFixed(1)} pts RSI`, -12)}
    ${marker(p.prev.timestamp, R.y(p.prev.rsi), p.prev.rsi.toFixed(1), '', sideA)}
    ${marker(p.curr.timestamp, R.y(p.curr.rsi), p.curr.rsi.toFixed(1), '', sideB)}
    ${nowLine(P.y(nowPrice), _dvValFmt(nowPrice), '#cbd5e1', pTop, pH)}
    ${nowLine(R.y(nowRsi), nowRsi.toFixed(1), '#f59e0b', rTop, rH)}
    <text x="${(DVP.W - DVP.R + 6).toFixed(1)}" y="${(pTop - 8).toFixed(1)}" class="dvp-cap">NOW</text>
    ${dateTicks}
  </svg>`;
}

/* ─── RSI reversal marker, drawn full-size ───────────────────────────────────
   The RSI chart circles an oversold bottom / overbought top; this panel draws
   the price action AROUND that swing at a size you can read prices off — the
   same two-panel language as the divergence card, but for a single momentum
   turning point plus the move it made since. */
function buildRsiSwingPanel(m, candles, rsiSeries, now) {
  if (!m || !Number.isFinite(+m.timestamp) || !candles?.length || !rsiSeries?.length) return '';
  const tPivot = +m.timestamp;
  const tEnd = candles[candles.length - 1].timestamp;
  // Show context on BOTH sides of the swing so the bottom/top reads as a turn.
  const span = Math.max(1, tEnd - tPivot);
  const start = tPivot - span * 0.6;

  const px = candles.filter(c => c.timestamp >= start).map(c => ({ t: c.timestamp, v: c.close }));
  const rs = rsiSeries.filter(r => r.timestamp >= start && r.rsi != null)
                      .map(r => ({ t: r.timestamp, v: r.rsi }));
  if (px.length < 2 || rs.length < 2) return '';

  const innerW = DVP.W - DVP.L - DVP.R;
  const x = t => DVP.L + ((t - start) / Math.max(1, tEnd - start)) * innerW;
  const pTop = DVP.T + 12, pH = 158;
  const rTop = pTop + pH + 52, rH = 74;
  const axisY = rTop + rH + 26;

  const nowPrice = Number.isFinite(+now?.price) ? +now.price : px[px.length - 1].v;
  const nowRsi = Number.isFinite(+now?.rsi) ? +now.rsi : rs[rs.length - 1].v;
  const mPrice = Number.isFinite(+m.price) ? +m.price : px[0].v;
  const mRsi = Number.isFinite(+m.rsi) ? +m.rsi : null;

  const P = _dvScale([...px.map(d => d.v), mPrice, nowPrice], pTop, pH, { ticks: 5, pad: 0.10 });
  const R = _dvScale([...rs.map(d => d.v), mRsi, nowRsi, 30, 70].filter(v => v != null), rTop, rH);

  const os = m.kind === 'oversold_bottom';
  const accent = os ? '#34d399' : '#f87171';
  const uid = `rs${Math.abs((tPivot | 0)).toString(36)}`;

  const grid = (y, label, cls) => `
    <line x1="${DVP.L}" y1="${y.toFixed(1)}" x2="${DVP.W - DVP.R}" y2="${y.toFixed(1)}"
          stroke="#1b2942" stroke-width="1"/>
    <text x="${(DVP.L - 10).toFixed(1)}" y="${(y + 3.5).toFixed(1)}" class="dvp-tick ${cls || ''}">${label}</text>`;

  const nowLine = (y, label, color, top, height) => {
    const yy = Math.max(top + 7, Math.min(top + height - 2, y));
    const w = Math.max(46, label.length * 7.2 + 12);
    return `
      <line x1="${DVP.L}" y1="${yy.toFixed(1)}" x2="${(DVP.W - DVP.R + 4).toFixed(1)}" y2="${yy.toFixed(1)}"
            stroke="${color}" stroke-width="1.25" stroke-dasharray="1 4" opacity="0.75"/>
      <rect x="${(DVP.W - DVP.R + 6).toFixed(1)}" y="${(yy - 9).toFixed(1)}"
            width="${w.toFixed(1)}" height="18" rx="4" fill="${color}" opacity="0.16"/>
      <text x="${(DVP.W - DVP.R + 6 + w / 2).toFixed(1)}" y="${(yy + 4).toFixed(1)}"
            text-anchor="middle" class="dvp-now" fill="${color}">${label}</text>`;
  };

  // Shade from the swing to now — the "since the signal" window.
  const xs = x(tPivot), xe = x(tEnd);
  const band = `<rect x="${xs.toFixed(1)}" y="${pTop.toFixed(1)}"
      width="${(xe - xs).toFixed(1)}" height="${(rTop + rH - pTop).toFixed(1)}"
      fill="${accent}" opacity="0.05"/>`;
  const stem = `<line x1="${xs.toFixed(1)}" y1="${pTop.toFixed(1)}"
      x2="${xs.toFixed(1)}" y2="${(rTop + rH).toFixed(1)}"
      stroke="${accent}" stroke-width="1" stroke-dasharray="2 4" opacity="0.55"/>`;

  const dot = (cx, cy, r = 5) =>
    `<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${r}" fill="${accent}" stroke="#0d1b2e" stroke-width="2"/>`;

  // The move since the swing — the payoff a reader wants ("bottomed here, now?").
  const dPct = (nowPrice - mPrice) / (mPrice || 1) * 100;
  const since = `<line x1="${xs.toFixed(1)}" y1="${P.y(mPrice).toFixed(1)}"
      x2="${x(tEnd).toFixed(1)}" y2="${P.y(nowPrice).toFixed(1)}"
      stroke="${accent}" stroke-width="2.25" stroke-dasharray="7 4" stroke-linecap="round" opacity="0.9"/>`;
  const sinceTag = `<text x="${((xs + x(tEnd)) / 2).toFixed(1)}"
      y="${(Math.min(P.y(mPrice), P.y(nowPrice)) - 12).toFixed(1)}"
      text-anchor="middle" class="dvp-tag">${dPct >= 0 ? '+' : ''}${dPct.toFixed(2)}% since</text>`;

  const dateTicks = _dvDateTicks(px.map(d => d.t), 5)
    .map(t => `<text x="${x(t).toFixed(1)}" y="${axisY}" text-anchor="middle" class="dvp-date">${_dvDate(t)}</text>`)
    .join('');

  const pMarkLbl = `<text x="${(xs + 11).toFixed(1)}" y="${(P.y(mPrice) - 11).toFixed(1)}"
      text-anchor="start" class="dvp-val">${_dvValFmt(mPrice)}</text>
    <text x="${(xs + 11).toFixed(1)}" y="${(P.y(mPrice) + 17).toFixed(1)}"
      text-anchor="start" class="dvp-sub">${_dvDate(tPivot)}</text>`;

  return `<svg viewBox="0 0 ${DVP.W} ${DVP.H}" width="100%" preserveAspectRatio="xMidYMid meet"
       role="img" aria-label="RSI ${os ? 'oversold bottom' : 'overbought top'}: price ${_dvValFmt(mPrice)} at RSI ${mRsi != null ? mRsi.toFixed(1) : ''}, now ${_dvValFmt(nowPrice)}">
    <defs>
      <linearGradient id="${uid}" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="#7c8ba1" stop-opacity="0.20"/>
        <stop offset="100%" stop-color="#7c8ba1" stop-opacity="0"/>
      </linearGradient>
    </defs>
    ${band}
    <text x="${DVP.L}" y="${(DVP.T - 6).toFixed(1)}" class="dvp-cap">PRICE</text>
    ${(() => { const t = P.ticks; const f = _dvTickFmt(t.length > 1 ? t[1] - t[0] : 1); return t.map(v => grid(P.y(v), f(v))).join(''); })()}
    <path d="${_dvPath(px, x, P.y)} L${x(px[px.length - 1].t).toFixed(1)},${(pTop + pH).toFixed(1)} L${x(px[0].t).toFixed(1)},${(pTop + pH).toFixed(1)} Z"
          fill="url(#${uid})" stroke="none"/>
    <path d="${_dvPath(px, x, P.y)}" fill="none" stroke="#94a3b8" stroke-width="1.8"
          stroke-linejoin="round" stroke-linecap="round"/>
    ${stem}${since}${sinceTag}
    ${dot(xs, P.y(mPrice))}${pMarkLbl}

    <text x="${DVP.L}" y="${(rTop - 14).toFixed(1)}" class="dvp-cap">RSI (14)</text>
    ${grid(R.y(70), '70', 'ob')}${grid(R.y(50), '50', 'mid')}${grid(R.y(30), '30', 'os')}
    <path d="${_dvPath(rs, x, R.y)}" fill="none" stroke="#f59e0b" stroke-width="1.8"
          stroke-linejoin="round" stroke-linecap="round"/>
    ${mRsi != null ? dot(xs, R.y(mRsi)) : ''}
    ${mRsi != null ? `<text x="${(xs + 11).toFixed(1)}" y="${(R.y(mRsi) - 9).toFixed(1)}" text-anchor="start" class="dvp-val">${mRsi.toFixed(1)}</text>` : ''}
    ${nowLine(P.y(nowPrice), _dvValFmt(nowPrice), '#cbd5e1', pTop, pH)}
    ${nowLine(R.y(nowRsi), nowRsi.toFixed(1), '#f59e0b', rTop, rH)}
    <text x="${(DVP.W - DVP.R + 6).toFixed(1)}" y="${(pTop - 8).toFixed(1)}" class="dvp-cap">NOW</text>
    ${dateTicks}
  </svg>`;
}

/* Newest RSI swing marker, drawn full-size. Hidden when there is none. */
function renderRsiSwingPanel(markers, candles, rsiSeries, now) {
  const sec = document.getElementById('rsiSwingSection');
  const box = document.getElementById('rsiSwingPanel');
  if (!sec || !box) return;
  const m = (markers || []).filter(Boolean).slice(-1)[0];   // most recent
  const svg = m ? buildRsiSwingPanel(m, candles, rsiSeries, now) : '';
  if (!svg) { box.innerHTML = ''; sec.style.display = 'none'; return; }
  box.innerHTML = svg;
  sec.style.display = '';
  const os = m.kind === 'oversold_bottom';
  const t = document.getElementById('rsiSwingTitle');
  const sub = document.getElementById('rsiSwingSub');
  if (t) {
    t.textContent = `RSI Reversal — ${os ? 'Oversold Bottom' : 'Overbought Top'}`;
    t.style.color = os ? 'var(--bull)' : 'var(--bear)';
  }
  if (sub) {
    const ago = _barsAgoLabel(m.timestamp, candles);
    sub.textContent = `RSI ${m.rsi != null ? (+m.rsi).toFixed(1) : ''} at a swing ${os ? 'low' : 'high'}`
      + (ago ? ` · ${ago}` : '');
  }
}

/* Price back at the oversold-bottom low: how RSI compares with the bottom, and
   (daily) how often such a low broke historically. Hidden when not retesting. */
function renderRsiRetestNote(rt) {
  const el = document.getElementById('rsiRetestNote');
  if (!el) return;
  if (!rt || !rt.note) { el.style.display = 'none'; el.innerHTML = ''; return; }
  const color = rt.kind === 'weaker' ? 'var(--bear)'
    : rt.kind === 'stronger' ? 'var(--bull)' : 'var(--muted)';
  const esc = s => String(s).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
  el.innerHTML = `<strong style="color:${color}">${rt.kind === 'weaker' ? '⚠️ ' : ''}${esc(rt.headline)}</strong>`
    + ` <span>${esc(rt.note)}</span>`;
  el.style.display = '';
}

/* "N bars ago" from a timestamp against the candle set (0 = the last bar). */
function _barsAgoLabel(ts, candles) {
  if (ts == null || !candles?.length) return '';
  const i = candles.findIndex(c => c.timestamp === ts);
  if (i < 0) return '';
  const n = (candles.length - 1) - i;
  return n <= 0 ? 'this bar' : `${n} bar${n === 1 ? '' : 's'} ago`;
}

function renderRsiDivCard(div, candles, rsiSeries, now) {
  const typeEl = document.getElementById('rsiDivType');
  const descEl = document.getElementById('rsiDivDesc');
  if (!typeEl) return;
  if (!div || !div.type) {
    typeEl.textContent = 'No divergence';
    typeEl.style.color = 'var(--muted)';
    descEl.textContent = 'Price and RSI moving in sync';
    descEl.style.color = 'var(--muted2)';
    renderDivergencePanel(null);           // never leave the last one drawn
    return;
  }
  // Four types: regular bullish/bearish (reversal) + hidden bullish/bearish
  // (trend continuation). Colour by direction; label distinguishes reversal vs
  // continuation so a hidden bearish (downtrend continuation) reads clearly.
  const LABELS = {
    bullish:        '🔼 Bullish Divergence',
    bearish:        '🔽 Bearish Divergence',
    hidden_bullish: '🔼 Hidden Bullish · continuation',
    hidden_bearish: '🔽 Hidden Bearish · continuation',
  };
  const isBull = div.type === 'bullish' || div.type === 'hidden_bullish';
  let label = LABELS[div.type] || (isBull ? '🔼 Bullish Divergence' : '🔽 Bearish Divergence');
  if (div.status === 'played_out') label = label.replace('Divergence', 'Div. · played out ✓');
  else if (div.forming) label = label.replace('Divergence', 'Div. · forming ⏳');
  else if (div.status === 'expired') label = label.replace('Divergence', 'Div. · expired');
  typeEl.textContent = label;
  typeEl.style.color = isBull ? 'var(--bull)' : 'var(--bear)';
  typeEl.style.opacity = (div.forming && div.status !== 'played_out') ? '0.85' : '';
  descEl.textContent = div.description || '';
  descEl.style.color = 'var(--muted2)';
  renderDivergencePanel(div, candles, rsiSeries, now);
}

/* The dedicated panel. Hidden entirely when there is nothing to draw — an empty
   chart frame reads as "no data" when the truth is "no divergence", and a stale
   one reads as a live signal. */
/* Live RSI divergence WATCH (live_divergence): the divergence a trader would
   draw on the still-forming candle. Unconfirmed - it can vanish before the
   close - and never scored. */
function renderDivWatch(w, tf, a) {
  const sec = document.getElementById('divWatchSection');
  const body = document.getElementById('divWatchBody');
  const chart = document.getElementById('divWatchChart');
  if (!sec || !body) return;
  if (!w) { body.innerHTML = ''; if (chart) chart.innerHTML = ''; sec.style.display = 'none'; return; }
  // Drawn with the divergence panel's own chart (dashed = unconfirmed). The
  // live kind's second point is the still-forming candle, so it is appended.
  if (chart && a) {
    const live = w.kind !== 'forming' && a.live_candle;
    const candles = live ? [...(a.candles || []), a.live_candle] : (a.candles || []);
    const rsi = live ? [...(a.rsi_series || []), { timestamp: a.live_candle.timestamp, rsi: w.live_rsi }]
                     : (a.rsi_series || []);
    const curTs = w.kind === 'forming' ? w.live_ts : (a.live_candle && a.live_candle.timestamp);
    const div = { type: w.type, forming: true,
      points: { prev: { timestamp: w.prev_ts, price: w.prev_price, rsi: w.prev_rsi },
                curr: { timestamp: curTs, price: w.live_price, rsi: w.live_rsi } } };
    let svg = '';
    try { svg = buildDivergencePanel(div, candles, rsi, { price: a.live_price ?? a.signal_price, rsi: a.rsi }); }
    catch (_) { svg = ''; }
    chart.innerHTML = svg;
  }
  const bull = w.type === 'bullish';
  const px = v => `$${Number(v).toLocaleString('en-US', { maximumFractionDigits: 4 })}`;
  const when = w.prev_ts ? new Date(w.prev_ts).toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' }) : '';
  const t = document.getElementById('divWatchTitle');
  const closedKind = w.kind === 'forming';
  const sub = document.getElementById('divWatchSub');
  if (sub) sub.textContent = closedKind
    ? 'unconfirmed swing · closed candles · not scored'
    : 'unconfirmed · forming candle · not scored';
  const whenNow = w.live_ts ? new Date(w.live_ts).toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' }) : 'now';
  if (t) t.textContent = closedKind
    ? `⏳ Forming — ${bull ? 'bullish' : 'bearish'} divergence on closed candles${tf ? ` (${tf})` : ''}`
    : `🔴 Live watch — ${bull ? 'bullish' : 'bearish'} divergence forming${tf ? ` (${tf})` : ''}`;
  body.innerHTML =
    `<div class="${bull ? 'bullish' : 'bearish'}">Price ${bull ? 'lower low' : 'higher high'}: ` +
    `${px(w.live_price)} (${closedKind ? whenNow : 'now'}) vs ${px(w.prev_price)} (${when}) · RSI ` +
    `${bull ? 'higher low' : 'lower high'}: ${w.live_rsi} vs ${w.prev_rsi}</div>` +
    `<div style="font-size:12px;opacity:.75;margin-top:4px">` +
    (closedKind
      ? `On closed candles, from the older swing with the biggest RSI gap (as traders draw it). Unconfirmed ` +
        `until the ${bull ? 'low' : 'high'} holds for ${w.closes_to_confirm} more close(s). `
      : `Drawn on the candle that is still forming, as on TradingView. It can vanish before the close. `) +
    `The scored divergence card only uses the latest confirmed swing. Display only, not scored — RSI ` +
    `divergences tested as a coin flip on 1D.</div>`;
  sec.style.display = '';
}

function renderDivergencePanel(div, candles, rsiSeries, now) {
  const sec = document.getElementById('divPanelSection');
  const box = document.getElementById('divPanel');
  if (!sec || !box) return;
  const svg = div ? buildDivergencePanel(div, candles, rsiSeries, now) : '';
  if (!svg) {
    box.innerHTML = '';
    sec.style.display = 'none';
    return;
  }
  const bull = div.type === 'bullish' || div.type === 'hidden_bullish';
  const hidden = div.type === 'hidden_bullish' || div.type === 'hidden_bearish';
  // The dots sit on the candles' extremes, the line on the closes - say so.
  box.innerHTML = svg + `<div style="font-size:11px;opacity:.65;margin-top:4px">Dots = the candles' ` +
    `${bull ? 'lows' : 'highs'} (where a divergence is measured); line = the closes.</div>`;
  sec.style.display = '';
  // Display only (Nov 2026): a CONFIRMED divergence whose move has already run
  // - price 3%+ beyond its pivot in the called direction and RSI back across
  // 50 - is labelled played out, as the forming ones already are. The score
  // is unchanged (it decays confirmed divergences by age).
  let ranPct = null;
  const piv = div.points && div.points.curr;
  const nowPx = Number(now && now.price), nowRsi = Number(now && now.rsi);
  if (!div.forming && div.status !== 'played_out' && piv && Number.isFinite(nowPx) && Number.isFinite(nowRsi)) {
    const move = nowPx / Number(piv.price) - 1;
    if (bull ? (move > 0.03 && nowRsi >= 50) : (move < -0.03 && nowRsi <= 50)) ranPct = move * 100;
  }
  const t = document.getElementById('divPanelTitle');
  const sub = document.getElementById('divPanelSub');
  if (t) {
    t.textContent = `RSI Divergence — ${bull ? 'Bullish' : 'Bearish'}`
      + (hidden ? ' (hidden · continuation)' : '')
      + (div.status === 'played_out' ? ' · played out ✓'
         : ranPct != null ? ` · played out ✓ (${ranPct > 0 ? '+' : ''}${ranPct.toFixed(0)}% since)`
         : div.forming ? ' · forming ⏳' : '');
    t.style.color = bull ? 'var(--bull)' : 'var(--bear)';
  }
  if (sub) {
    // Age is the answer to "is this still worth acting on", so it belongs next
    // to the reading rather than buried in the description.
    const age = Number.isFinite(+div.age_candles)
      ? ` · ${div.age_candles === 0 ? 'this candle'
          : div.age_candles === 1 ? '1 candle ago' : `${div.age_candles} candles ago`}` : '';
    const fade = div.status === 'expired'
      ? ` · past its ${div.fresh_bars}-candle window` : '';
    sub.textContent = `${S.symbol} · ${S.timeframe} · ${div.strength} pt RSI gap${age}${fade}`;
  }
}

function renderVwapCard(vwap) {
  const posEl   = document.getElementById('vwapPos');
  const slopeEl = document.getElementById('vwapSlope');
  const rowsEl  = document.getElementById('vwapRows');
  if (!posEl) return;
  if (!vwap || vwap.vwap == null) {
    posEl.textContent = '—'; slopeEl.textContent = '—'; rowsEl.innerHTML = '';
    return;
  }
  const above = vwap.price_vs_vwap === 'above';
  const cross = vwap.vwap_cross;
  if (cross === 'bullish') {
    posEl.textContent = '🔀 Bullish Cross';
    posEl.style.color = 'var(--bull)';
  } else if (cross === 'bearish') {
    posEl.textContent = '🔀 Bearish Cross';
    posEl.style.color = 'var(--bear)';
  } else {
    posEl.textContent = above ? '▲ Above VWAP' : '▼ Below VWAP';
    posEl.style.color = above ? 'var(--bull)' : 'var(--bear)';
  }
  const slopeIcon = vwap.slope === 'rising' ? '↗' : vwap.slope === 'falling' ? '↘' : '→';
  slopeEl.textContent = `Slope: ${slopeIcon} ${vwap.slope || '—'}`;
  slopeEl.style.color = 'var(--muted2)';
  const fmt = v => v != null ? `$${Number(v).toLocaleString('en-US', { maximumFractionDigits: 6 })}` : '—';
  rowsEl.innerHTML = `<div class="vwap-row"><span class="vwap-label">VWAP</span><span>${fmt(vwap.vwap)}</span></div>`;
}

function renderStochRsiCard(srsi) {
  const sigEl  = document.getElementById('srsiSignal');
  const zoneEl = document.getElementById('srsiZone');
  const rowsEl = document.getElementById('srsiRows');
  if (!sigEl) return;
  if (!srsi || srsi.k == null) {
    sigEl.textContent = '—'; zoneEl.textContent = '—'; rowsEl.innerHTML = '';
    return;
  }
  const SIG_LABELS = {
    bull_cross_oversold:  ['🔼 Bull Cross (Oversold)', 'var(--bull)'],
    oversold:             ['⬇ Oversold',               'var(--bull)'],
    near_oversold:        ['↓ Near Oversold',           'var(--bull)'],
    bear_cross_overbought:['🔽 Bear Cross (Overbought)','var(--bear)'],
    overbought:           ['⬆ Overbought',              'var(--bear)'],
    near_overbought:      ['↑ Near Overbought',         'var(--bear)'],
    bull_surge:           ['🚀 Momentum Surge (into overbought)', 'var(--bull)'],
    bear_collapse:        ['💥 Momentum Collapse (into oversold)', 'var(--bear)'],
    neutral:              ['◆ Neutral',                 'var(--muted)'],
  };
  const [label, color] = SIG_LABELS[srsi.signal] || ['—', 'var(--muted)'];
  sigEl.textContent = label;
  sigEl.style.color = color;
  const zone = srsi.zone || 'neutral';
  zoneEl.textContent = `Zone: ${zone.charAt(0).toUpperCase() + zone.slice(1)}`;
  zoneEl.style.color = zone === 'oversold' ? 'var(--bull)' : zone === 'overbought' ? 'var(--bear)' : 'var(--muted2)';
  rowsEl.innerHTML = `
    <div class="srsi-row"><span class="srsi-label">K</span><span>${srsi.k ?? '—'}</span></div>
    <div class="srsi-row"><span class="srsi-label">D</span><span>${srsi.d ?? '—'}</span></div>
    ${_stochSvg(srsi)}
    <div class="pattern-record">🧪 Tested on 1D (Nov 2026, 47 coins, 2 periods, 1:1 trades):
      <b>bull cross</b> — no edge, buying it won 45–50%, so not a buy signal on its own;
      <b>bear cross</b> — shorting it leaned positive (53–56%), but not yet proven.</div>`;
}

// Mini chart for the Stoch RSI card: the last 40 candles of K (blue) and D
// (orange), the oversold (< 20, green) and overbought (> 80, red) zones, and a
// marker at every K/D cross inside a zone - ▲ bull cross in oversold, ▼ bear
// cross in overbought (the crosses the card's signal names).
function _stochSvg(srsi) {
  const k = (srsi.k_series || []).map(Number), d = (srsi.d_series || []).map(Number);
  if (k.length < 3) return '';
  const W = 260, H = 96, n = k.length;
  const dk = d.slice(-n), off = n - dk.length;             // align D's end to K's end
  const x = i => (i / (n - 1)) * (W - 8) + 4;
  const y = v => 4 + (1 - Math.max(0, Math.min(100, v)) / 100) * (H - 8);
  const line = (arr, o) => arr.map((v, i) => `${i ? 'L' : 'M'}${x(i + o).toFixed(1)},${y(v).toFixed(1)}`).join('');
  const marks = [];
  for (let i = Math.max(1, off + 1); i < n; i++) {
    const kd = k[i] - dk[i - off], kdp = k[i - 1] - dk[i - 1 - off];
    // A real cross only: K turning by more than 2 points (flat lines hugging
    // 0 or 100 flip-flop by fractions and would litter the chart).
    if (kdp <= 0 && kd > 0 && Math.min(k[i], k[i - 1]) <= 20 && k[i] - k[i - 1] > 2) {
      marks.push(`<path d="M${x(i) - 5},${y(k[i]) - 3} L${x(i) + 5},${y(k[i]) - 3} L${x(i)},${y(k[i]) - 11} Z" fill="#22c55e"/>`);
    } else if (kdp >= 0 && kd < 0 && Math.max(k[i], k[i - 1]) >= 80 && k[i - 1] - k[i] > 2) {
      marks.push(`<path d="M${x(i) - 5},${y(k[i]) - 11} L${x(i) + 5},${y(k[i]) - 11} L${x(i)},${y(k[i]) - 3} Z" fill="#ef4444"/>`);
    }
  }
  return `<div class="srsi-chart" title="Stoch RSI: K (blue) and D (orange), last ${n} candles. Green zone = oversold (below 20), red zone = overbought (above 80). ▲ = K crossed above D in oversold (bull cross), ▼ = K crossed below D in overbought (bear cross).">
    <svg viewBox="0 0 ${W} ${H}" width="100%" height="${H}" preserveAspectRatio="none" role="img" aria-label="Stoch RSI K and D lines">
      <rect x="0" y="${y(100)}" width="${W}" height="${y(80) - y(100)}" fill="rgba(239,68,68,.10)"/>
      <rect x="0" y="${y(20)}" width="${W}" height="${y(0) - y(20)}" fill="rgba(34,197,94,.12)"/>
      <line x1="0" x2="${W}" y1="${y(80)}" y2="${y(80)}" stroke="rgba(239,68,68,.5)" stroke-dasharray="3 3"/>
      <line x1="0" x2="${W}" y1="${y(20)}" y2="${y(20)}" stroke="rgba(34,197,94,.5)" stroke-dasharray="3 3"/>
      <path d="${line(dk, off)}" fill="none" stroke="#f59e0b" stroke-width="1.6"/>
      <path d="${line(k, 0)}" fill="none" stroke="#60a5fa" stroke-width="1.8"/>
      ${marks.join('')}
    </svg>
    <div class="srsi-legend"><span style="color:#60a5fa">━ K</span> <span style="color:#f59e0b">━ D</span>
      <span>▲ bull cross in oversold · ▼ bear cross in overbought · last ${n} candles</span></div>
  </div>`;
}

function renderVolSignalCard(vol) {
  const dirEl  = document.getElementById('volSigDir');
  const descEl = document.getElementById('volSigDesc');
  if (!dirEl) return;
  if (!vol || !vol.signal) {
    dirEl.textContent  = 'No signal';
    dirEl.style.color  = 'var(--muted)';
    descEl.textContent = 'Volume within normal range';
    descEl.style.color = 'var(--muted2)';
    return;
  }
  const bull = vol.signal === 'bullish';
  dirEl.textContent = bull ? `▲ Bullish ${vol.ratio}×` : `▼ Bearish ${vol.ratio}×`;
  dirEl.style.color = bull ? 'var(--bull)' : 'var(--bear)';
  descEl.textContent = vol.description || '';
  descEl.style.color = 'var(--muted2)';
}

/* On-chain state-transition strips — "bullish today; last bearish N ago". */
function _fmtDays(d) {
  if (d == null) return '—';
  if (d >= 365) return (d / 365).toFixed(1) + 'y';
  if (d >= 30)  return Math.round(d / 30) + 'mo';
  return Math.round(d) + 'd';
}
function _prettyState(s) { return String(s || '').replace(/_/g, ' '); }
function histStrip(h, pretty) {
  if (!h || !h.current_state) return '';
  pretty = pretty || _prettyState;
  let s = `${pretty(h.current_state)} · ${_fmtDays(h.days_in_state)} in state`;
  if (h.previous) {
    const ago = h.last_seen ? h.last_seen[h.previous.state] : null;
    s += ` · last <b>${pretty(h.previous.state)}</b>` +
         (ago != null ? ` ${_fmtDays(ago)} ago` : '') +
         ` (held ${_fmtDays(h.previous.days)})`;
  }
  const flips = h.flips ? h.flips.length : 0;
  return `<div class="btcm-hist">🕑 ${s}${flips ? ` · ${flips} flips` : ''}</div>`;
}
function diffHistStrip(dh) {
  if (!dh || !dh.streak || !dh.streak.current_state) return '';
  const st = dh.streak;
  const recent = (dh.adjustments || []).slice(-5).map(a =>
    `<span class="${a.change_pct >= 0 ? 'bull' : 'bear'}">${a.change_pct >= 0 ? '+' : ''}${a.change_pct}%</span>`
  ).join(' ');
  return `<div class="btcm-hist">🕑 ${st.current_state} ${_fmtDays(st.days_in_state)}` +
         `${recent ? ` · recent: ${recent}` : ''}</div>`;
}

function renderBtcMiningCard(mining, symbol) {
  const card = document.getElementById('btcMiningCard');
  const rows = document.getElementById('btcMiningRows');
  if (!card || !rows) return;

  if (symbol !== 'BTC' || !mining) {
    card.style.display = 'none';
    return;
  }
  card.style.display = '';

  const ribbon = mining.hash_ribbon || 'neutral';
  const ribbonMeta = {
    buy:          { cls: 'bull', icon: '▲', label: 'Buy Signal',     desc: '30d MA crossed above 60d — miner recovery confirmed' },
    bull:         { cls: 'bull', icon: '▲', label: 'Bullish',        desc: '30d MA above 60d — miners recovering' },
    bear:         { cls: 'bear', icon: '▼', label: 'Bearish',        desc: '30d MA below 60d — miner sell pressure' },
    capitulation: { cls: 'bear', icon: '▼', label: 'Capitulation',   desc: '30d MA crossed below 60d — miner stress peak' },
    neutral:      { cls: '',     icon: '—', label: 'Neutral',        desc: 'Insufficient data' },
  };
  const rm = ribbonMeta[ribbon] || ribbonMeta.neutral;

  const phaseMeta = {
    early: { cls: 'bull', label: 'Early (0–6 mo)',   desc: 'Post-halving consolidation / accumulation' },
    mid:   { cls: 'bull', label: 'Mid (6–18 mo)',    desc: 'Historical bull run window — strongest phase' },
    late:  { cls: 'bear', label: 'Late (18–36 mo)',  desc: 'Late cycle — watch for distribution' },
    pre:   { cls: '',     label: 'Pre-halving',      desc: 'Accumulation ahead of next halving' },
  };
  const phase  = mining.halving_phase || 'pre';
  const pm     = phaseMeta[phase] || phaseMeta.pre;
  const months = mining.halving_months_since != null ? `${mining.halving_months_since} mo` : '—';
  const daysUntil = mining.halving_days_until != null ? `${mining.halving_days_until.toLocaleString()} days` : '—';

  const prof = mining.profitability_ratio;         // vs efficient (power) break-even
  const profAvg = mining.profitability_ratio_avg;  // vs blended-fleet (power) break-even

  const diff        = mining.difficulty_change;
  const diffLast    = mining.difficulty_last_change;
  const diffBlocks  = mining.difficulty_remaining_blocks;
  const diffTimeSec = mining.difficulty_remaining_time;
  const diffPct     = mining.difficulty_progress_pct;

  const fmtDiff = v => v != null ? (v >= 0 ? `+${v.toFixed(1)}%` : `${v.toFixed(1)}%`) : '—';
  const diffCls     = diff == null     ? '' : diff     >= 3 ? 'bear' : diff     <= -3 ? 'bull' : '';
  const diffLastCls = diffLast == null ? '' : diffLast >= 3 ? 'bear' : diffLast <= -3 ? 'bull' : '';
  const diffStr     = fmtDiff(diff);
  const diffLastStr = fmtDiff(diffLast);

  let diffTimeStr = '';
  if (diffTimeSec != null) {
    const totalSec = diffTimeSec / 1000;  // API returns milliseconds
    const hrs  = Math.floor(totalSec / 3600);
    const days = Math.floor(hrs / 24);
    diffTimeStr = days > 0 ? `~${days}d ${hrs % 24}h` : `~${hrs}h`;
  }
  const diffProgressStr = diffPct != null ? `${diffPct.toFixed(0)}% through epoch` : '';
  const diffBlocksStr   = diffBlocks != null ? `${diffBlocks.toLocaleString()} blocks remaining` : '';

  // ── Miner economics as a scannable Efficient vs Avg-fleet table ───────────
  const be = mining.break_even_usd;                          // power, efficient
  const beAvg = mining.break_even_average_usd;               // power, avg fleet
  const aiEff = mining.break_even_allin_efficient_usd;       // all-in, efficient
  const aiAvg = mining.break_even_allin_average_usd;         // all-in, avg fleet
  const _beK = v => v != null ? '$' + (v / 1000).toFixed(0) + 'K' : '—';
  // Profit cell: ✅ above cost / 🔴 underwater / ⚠️ right at break-even.
  const _profCell = r => {
    if (r == null) return '<td class="mt-c">—</td>';
    const cls  = r >= 1.05 ? 'bull' : r < 1.0 ? 'bear' : '';
    const icon = r >= 1.05 ? '✅' : r < 1.0 ? '🔴' : '⚠️';
    return `<td class="mt-c ${cls}">${icon} ${r}×</td>`;
  };
  const _btcPx = mining.btc_price_usd;
  const _pxTag = _btcPx ? `<span class="miner-price">BTC $${(_btcPx / 1000).toFixed(1)}K</span>` : '';
  const minerTable = (prof != null || be != null) ? `
    <div class="btcm-row" style="margin-bottom:4px">
      <span class="btcm-label">Miner Profitability</span>${_pxTag}
    </div>
    <table class="miner-tbl">
      <tr><th></th><th>Efficient</th><th>Avg fleet</th></tr>
      <tr><td>Profit vs power</td>${_profCell(prof)}${_profCell(profAvg)}</tr>
      <tr><td>⚡ Power cost / BTC</td><td class="mt-c">${_beK(be)}</td><td class="mt-c">${_beK(beAvg)}</td></tr>
      <tr><td>🏭 All-in cost / BTC</td><td class="mt-c">${_beK(aiEff)}</td><td class="mt-c">${_beK(aiAvg)}</td></tr>
    </table>
    <div class="btcm-sub">Profit = BTC price ÷ cost · &gt;1× = above cost (mining at a profit), &lt;1× = underwater · <b>Power</b> = electricity only · <b>All-in</b> = + hardware &amp; overhead</div>` : '';

  const rev = mining.miner_revenue_usd;
  const revStr = rev != null ? `$${(rev / 1e6).toFixed(1)}M / day` : '—';

  // Reward per TH/day
  const fmtSats = v => v != null ? `${(v * 1e8).toFixed(2)} sats` : '—';
  const fmtUsd  = v => v != null ? `$${v.toFixed(4)}` : '—';
  const rwBtc   = mining.reward_per_th_btc;
  const rwUsd   = mining.reward_per_th_usd;
  const rwAfter = mining.reward_per_th_after_adj;
  let rewardRow = '';
  if (rwBtc != null) {
    const nowStr  = `${fmtSats(rwBtc)} (${fmtUsd(rwUsd)})`;
    let afterStr  = '';
    if (rwAfter != null && diff != null) {
      const pctChange = ((rwAfter - rwBtc) / rwBtc * 100);
      const sign      = pctChange >= 0 ? '+' : '';
      const adjCls    = pctChange >= 1 ? 'bull' : pctChange <= -1 ? 'bear' : '';
      afterStr = `<span class="btcm-val ${adjCls}" style="font-size:0.78rem">${sign}${pctChange.toFixed(1)}% after adj</span>`;
    }
    rewardRow = `
    <div class="btcm-row"><span class="btcm-label">Reward / TH / Day</span><span class="btcm-val">${nowStr}</span></div>
    <div class="btcm-sub">Gross BTC reward at current network hashrate ${afterStr}</div>
    <div id="rptHist"></div>`;
  }

  // MVRV Score (90d SMA)
  const mvrv    = mining.mvrv;
  const btcPriceUsd = mining.btc_price_usd || null;
  const fmtK = v => v >= 1000 ? '$' + (v / 1000).toFixed(1) + 'K' : '$' + Number(v).toFixed(0);
  const mvrvRow = mvrv ? (() => {
    const score = mvrv.score != null ? mvrv.score.toFixed(2) : '—';
    const sma   = mvrv.sma90 != null ? mvrv.sma90.toFixed(2) : '—';
    const cls   = mvrv.cls  || '';
    const lbl   = mvrv.label || '—';
    const desc  = mvrv.desc  || '';
    const priceStr    = btcPriceUsd ? `BTC ${fmtK(btcPriceUsd)}` : '';
    const realizedStr = mvrv.realized_price ? `· Realized ~${fmtK(mvrv.realized_price)}` : '';
    const priceLine   = (priceStr || realizedStr)
      ? `<div class="btcm-sub btcm-price-ctx">${priceStr} ${realizedStr}</div>`
      : '';
    return `
    <div class="btcm-row"><span class="btcm-label">MVRV Score</span><span class="btcm-val ${cls}">${score} <small>(90d SMA: ${sma})</small></span></div>
    <div class="btcm-sub">${lbl} — ${desc}</div>
    ${priceLine}`;
  })() : '';

  // SOPR row
  const soprData = mining.sopr;
  const soprRow = soprData ? (() => {
    const cls = soprData.cls || '';
    return `
    <div class="btcm-row"><span class="btcm-label">SOPR</span><span class="btcm-val ${cls}">${soprData.value?.toFixed(4) || '—'} <small>(7d avg: ${soprData.sma7?.toFixed(4) || '—'})</small></span></div>
    <div class="btcm-sub">${soprData.label} — &lt;1 = selling at loss (buy signal) · &gt;1 = taking profits · &gt;1.1 = euphoric top</div>`;
  })() : '';

  // Puell Multiple row
  const puellData = mining.puell_multiple;
  const puellRow = puellData ? (() => {
    const cls = puellData.cls || '';
    const rev = puellData.daily_rev_usd ? ` · daily rev $${(puellData.daily_rev_usd/1e6).toFixed(1)}M` : '';
    return `
    <div class="btcm-row"><span class="btcm-label">Puell Multiple</span><span class="btcm-val ${cls}">${puellData.value?.toFixed(2) || '—'}</span></div>
    <div class="btcm-sub">${puellData.label}${rev} — &lt;0.5 miner capitulation (buy) · &gt;2.5 peak revenue (sell)</div>`;
  })() : '';

  // LTH / STH supply cohorts (real supply-age data)
  const lthData = mining.lth_sth;
  const lthRow = lthData ? (() => {
    const cls = lthData.cls || '';
    const chg = lthData.change_30d_pp;
    const chgStr = chg != null
      ? ` <small>(30d ${chg >= 0 ? '+' : ''}${chg}pp)</small>` : '';
    const lth = lthData.lth_supply_pct != null ? lthData.lth_supply_pct.toFixed(1) : '—';
    const sth = lthData.sth_supply_pct != null ? lthData.sth_supply_pct.toFixed(1) : '—';
    return `
    <div class="btcm-row"><span class="btcm-label">LTH / STH Supply</span><span class="btcm-val ${cls}">${lth}% / ${sth}%${chgStr}</span></div>
    <div class="btcm-sub">${lthData.label} · held ${lthData.window} = LTH · rising held = accumulation, falling = distribution</div>`;
  })() : '';

  // Realized Price row
  const realizedPrice = mining.realized_price;
  const ptr = mining.price_to_realized;
  const realizedRow = realizedPrice ? (() => {
    const cls = ptr < 1.0 ? 'bull' : ptr < 1.3 ? 'bull' : ptr > 3.5 ? 'bear' : '';
    const label = ptr < 1.0 ? 'Below Realized — deep value' : ptr < 1.3 ? 'Near Realized — strong support' : ptr > 3.5 ? 'Far above Realized — stretched' : 'Above Realized — normal bull';
    return `
    <div class="btcm-row"><span class="btcm-label">Realized Price</span><span class="btcm-val ${cls}">${fmtK(realizedPrice)} <small>(${ptr?.toFixed(2) || '—'}×)</small></span></div>
    <div class="btcm-sub">${label} · avg cost basis of all BTC ever moved</div>`;
  })() : '';

  // On-chain composite score
  const oc    = mining.onchain_score || {};
  const ocScore = oc.score != null ? oc.score : null;
  const ocCls   = oc.cls   || '';
  const ocLabel = oc.label || '—';
  const ocBar   = ocScore != null
    ? `<div class="btcm-oc-bar"><div class="btcm-oc-fill ${ocCls}" style="width:${ocScore}%"></div></div>`
    : '';
  // LTH supply tilt applied to the composite (±8): show it when non-zero.
  const ocLthAdj = oc.lth_adjustment || 0;
  const ocLthNote = ocLthAdj > 0 ? ` <span class="bull">(LTH accumulation +${ocLthAdj})</span>`
                  : ocLthAdj < 0 ? ` <span class="bear">(LTH distribution ${ocLthAdj})</span>` : '';
  const ocRow = ocScore != null ? `
    <div class="btcm-oc-header">
      <span class="btcm-oc-title">On-Chain Score</span>
      <span class="btcm-oc-score ${ocCls}">${ocScore}<span style="opacity:.5;font-size:.8em">/100</span></span>
    </div>
    ${ocBar}
    <div class="btcm-sub" style="margin-bottom:10px">${ocLabel} — Hash Ribbon + Halving + Profitability + MVRV + SOPR + Puell + Difficulty + LTH${ocLthNote}</div>
    <hr class="btcm-divider">` : '';

  rows.innerHTML = `
    ${ocRow}
    <div class="btcm-row"><span class="btcm-label">Hash Ribbon</span><span class="btcm-val ${rm.cls}">${rm.icon} ${rm.label}</span></div>
    <div class="btcm-sub">${rm.desc}</div>
    ${histStrip(mining.hash_ribbon_history)}
    <div class="btcm-row"><span class="btcm-label">Halving Phase</span><span class="btcm-val ${pm.cls}">${pm.label}</span></div>
    <div class="btcm-sub">${months} since halving · ${daysUntil} until next · ${pm.desc}</div>
    ${minerTable}
    <div class="btcm-sub">Network revenue ${revStr}</div>
    ${rewardRow}
    <div class="btcm-row"><span class="btcm-label">Last Difficulty Adj</span><span class="btcm-val ${diffLastCls}">${diffLastStr}</span></div>
    <div class="btcm-sub">Completed at last epoch — directly set current reward per TH</div>
    <div class="btcm-row"><span class="btcm-label">Next Difficulty Adj</span><span class="btcm-val ${diffCls}">${diffStr} <small style="opacity:.6">${diffTimeStr}</small></span></div>
    <div class="btcm-sub">${diffProgressStr} · ${diffBlocksStr} · rising = more competition · falling = fewer miners</div>
    ${diffHistStrip(mining.difficulty_history)}
    ${mvrvRow}
    ${mvrv && mvrv.history ? histStrip(mvrv.history) : ''}
    ${realizedRow}
    ${soprRow}
    ${soprData && soprData.history ? histStrip(soprData.history) : ''}
    ${puellRow}
    ${puellData && puellData.history ? histStrip(puellData.history) : ''}
    ${lthRow}
    ${lthData && lthData.history ? histStrip(lthData.history) : ''}
  `;

  // Recorded reward/TH history from our own market_metric_daily (BTC only) —
  // fetched lazily so the card paints first; empty until snapshots accumulate.
  if (symbol === 'BTC') _renderRewardHistory();
}

// Sparkline of recorded reward/TH (sats) from /api/market-metrics. Builds its
// own history one snapshot a day, so it fills in over time rather than backfilling.
function _renderRewardHistory() {
  const el = document.getElementById('rptHist');
  if (!el) return;
  el.innerHTML = '';
  fetch(`${API}/market-metrics?scope=BTC&metric=reward_per_th_sats&days=120`)
    .then(r => r.ok ? r.json() : null)
    .then(h => {
      const pts = ((h && h.series && h.series.points) || [])
        .map(p => ({ d: p.date, v: p.value }))
        .filter(p => p.v != null)
        .sort((a, b) => a.d < b.d ? -1 : 1);          // oldest → newest
      if (pts.length < 2) return;                     // need a couple of days

      const vals = pts.map(p => p.v);
      const lo = Math.min(...vals), hi = Math.max(...vals), cur = vals[vals.length - 1];
      const span = (hi - lo) || 1;
      const W = 180, H = 34;
      const step = pts.length > 1 ? W / (pts.length - 1) : W;
      const path = pts.map((p, i) =>
        `${i ? 'L' : 'M'}${(i * step).toFixed(1)},${(H - 2 - ((p.v - lo) / span) * (H - 4)).toFixed(1)}`
      ).join(' ');
      const up = cur >= vals[0];
      const stroke = up ? '#22c55e' : '#ef4444';
      el.innerHTML = `
        <div style="margin-top:8px;display:flex;align-items:center;gap:10px">
          <svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" style="flex:none">
            <path d="${path}" fill="none" stroke="${stroke}" stroke-width="1.6"
                  stroke-linejoin="round" stroke-linecap="round"/>
          </svg>
          <div style="font-size:11px;opacity:.7;line-height:1.4">
            <div>recorded reward/TH · ${pts.length}d</div>
            <div>now <b>${cur.toFixed(2)}</b> · range ${lo.toFixed(2)}–${hi.toFixed(2)} sats</div>
          </div>
        </div>`;
    })
    .catch(() => {});
}

async function loadHlStatus() {
  const sec  = document.getElementById('hlStatusCard');
  const body = document.getElementById('hlStatusBody');
  const meta = document.getElementById('hlStatusMeta');
  if (!sec || !body) return;
  try {
    const r = await fetch(`${API}/hl/status`);
    if (!r.ok) { sec.style.display = 'none'; return; }
    const s = await r.json();
    if (!s.configured) { sec.style.display = 'none'; return; }   // not set up yet
    sec.style.display = '';
    const isTest = s.env !== 'mainnet';
    if (meta) meta.textContent = `${s.env || ''} · read-only`;
    if (!s.connected) {
      body.innerHTML = `<div style="color:#ef4444;font-size:13px">⚠️ Not connected —
        could not read <b>${s.address || 'account'}</b>. Check HYPERLIQUID_ENV /
        address and that the account is funded on ${isTest ? 'testnet' : 'mainnet'}.</div>`;
      return;
    }
    const fmt = v => (v != null) ? `$${Number(v).toFixed(2)}` : '—';
    const perps = (s.account_value_usd != null) ? fmt(s.account_value_usd)
                : (s.perps_funded ? 'funded' : '$0.00');
    const spot  = (s.spot_usdc_usd != null) ? fmt(s.spot_usdc_usd)
                : (s.spot_funded ? 'funded' : '$0.00');
    const dot = s.funded ? '🟢' : '🟡';
    const hint = s.needs_spot_to_perp_transfer
      ? `<div style="color:#f59e0b;font-size:12px;margin-top:5px">⚠️ Funds are in
         <b>Spot</b> — transfer USDC <b>Spot → Perps</b> to trade perps.</div>`
      : '';
    body.innerHTML = `<div style="font-size:13px;line-height:1.8">
      ${dot} <b>Connected</b> · <span style="opacity:.7">${s.address}</span>
      <span style="opacity:.55">(${isTest ? 'testnet' : 'mainnet'})</span><br>
      Perps: <b>${perps}</b> &nbsp;·&nbsp; Spot: <b>${spot}</b>
      &nbsp;·&nbsp; Open positions: <b>${s.open_position_count}</b>
      ${hint}
      <div style="font-size:11px;opacity:.55;margin-top:4px">Read-only — no orders, no signing.</div>
    </div>`;
    loadHlPositions();
  } catch (_) { sec.style.display = 'none'; }
}
// Hyperliquid open positions as a table: entry, live mark, P&L, stop-loss,
// take-profit, R:R and liquidation. Admin-only endpoint — a non-admin session
// gets 401/403 and the table simply stays hidden.
// Fixed decimals by magnitude so entry / mark / SL / TP line up ($0.6000, not $0.6).
const _hlPx = v => {
  if (v == null) return '—';
  const a = Math.abs(v), d = a >= 1000 ? 2 : a >= 1 ? 3 : a >= 0.01 ? 4 : 6;
  return '$' + Number(v).toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d });
};
const _hlUsd = v => v == null ? '—' : (v < 0 ? '−$' : '$') + Math.abs(v).toFixed(2);
const _hlPct = v => v == null ? '' : `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(v).toFixed(2)}%`;
const _hlCls = v => v > 0 ? 'bull' : v < 0 ? 'bear' : '';

/* ─── Closed-trade periods (shared by the HL and the published lists) ──────
   Today / Yesterday are calendar days in the viewer's own time zone; Week and
   Month are the last 7 / 30 days; Custom is a from-to date range (up to a year
   back). On screen: the totals only. The trade-by-trade detail is a CSV
   download (opens in Excel). */
const _PERIODS = [['today', 'Today'], ['yesterday', 'Yesterday'], ['week', 'Week'],
                  ['month', 'Month'], ['custom', 'Custom']];
const _DAY = 86_400_000;
const _MAX_DAYS = 365;
const _periodState = (() => {
  try { return JSON.parse(localStorage.getItem('cm_close_period') || '{}') || {}; }
  catch (_) { return {}; }
})();
const _periodOf = scope => _periodState[scope] || 'yesterday';
const _ymd = ms => { const d = new Date(ms); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`; };
const _localDay = ymd => { const [y, m, d] = String(ymd).split('-').map(Number); return new Date(y, m - 1, d).getTime(); };

function _customRange(scope) {
  const today = _localDay(_ymd(Date.now()));
  let from = _periodState[scope + '_from'] ? _localDay(_periodState[scope + '_from']) : today - 30 * _DAY;
  let to = _periodState[scope + '_to'] ? _localDay(_periodState[scope + '_to']) : today;
  if (Number.isNaN(from)) from = today - 30 * _DAY;
  if (Number.isNaN(to)) to = today;
  if (to < from) [from, to] = [to, from];
  return [Math.max(from, today - _MAX_DAYS * _DAY), to + _DAY];
}

function _periodRange(key, scope) {
  const now = Date.now();
  const sod = _localDay(_ymd(now));
  if (key === 'today') return [sod, Infinity];
  if (key === 'yesterday') return [sod - _DAY, sod];
  if (key === 'week') return [now - 7 * _DAY, Infinity];
  if (key === 'custom') return _customRange(scope);
  return [now - 30 * _DAY, Infinity];
}

function _inPeriod(ms, key, scope) {
  if (ms == null || Number.isNaN(ms)) return false;
  const [a, b] = _periodRange(key, scope);
  return ms >= a && ms < b;
}

// How many days back a scope's data must reach for its chosen period.
function _daysNeeded(scope) {
  if (_periodOf(scope) !== 'custom') return 31;
  const [from] = _customRange(scope);
  return Math.min(_MAX_DAYS, Math.max(31, Math.ceil((Date.now() - from) / _DAY) + 1));
}

function _periodLabel(scope) {
  const key = _periodOf(scope);
  if (key !== 'custom') return Object.fromEntries(_PERIODS)[key];
  const [a, b] = _customRange(scope);
  return `${_ymd(a)} → ${_ymd(b - _DAY)}`;
}

function _periodTabs(scope) {
  const cur = _periodOf(scope);
  const tabs = `<span class="per-tabs" role="tablist">${_PERIODS.map(([k, label]) =>
    `<button type="button" class="per-tab${k === cur ? ' on' : ''}" role="tab"
       aria-selected="${k === cur}" data-scope="${scope}" data-period="${k}">${label}</button>`).join('')}</span>`;
  if (cur !== 'custom') return tabs;
  const [a, b] = _customRange(scope);
  const min = _ymd(Date.now() - _MAX_DAYS * _DAY), max = _ymd(Date.now());
  return tabs + `<span class="per-range">
    <label>From <input type="date" class="per-date" data-scope="${scope}" data-edge="from"
      value="${_ymd(a)}" min="${min}" max="${max}"></label>
    <label>To <input type="date" class="per-date" data-scope="${scope}" data-edge="to"
      value="${_ymd(b - _DAY)}" min="${min}" max="${max}"></label></span>`;
}

// Per scope: re-render from loaded data, reload for a longer range, and the
// rows of the current period (what the download writes).
const _periodRender = {}, _periodReload = {}, _periodLoaded = {}, _periodRows = {};

function _periodChanged(scope) {
  try { localStorage.setItem('cm_close_period', JSON.stringify(_periodState)); } catch (_) {}
  if (_daysNeeded(scope) > (_periodLoaded[scope] || 31) && _periodReload[scope]) _periodReload[scope]();
  else (_periodRender[scope] || (() => {}))();
}

document.addEventListener('click', e => {
  const btn = e.target.closest('.per-tab');
  if (btn) {
    e.stopPropagation();
    _periodState[btn.dataset.scope] = btn.dataset.period;
    _periodChanged(btn.dataset.scope);
    return;
  }
  const dl = e.target.closest('.per-dl');
  if (dl) { e.stopPropagation(); _periodDownload(dl.dataset.scope); }
});
document.addEventListener('change', e => {
  const inp = e.target.closest('.per-date');
  if (!inp || !inp.value) return;
  _periodState[`${inp.dataset.scope}_${inp.dataset.edge}`] = inp.value;
  _periodChanged(inp.dataset.scope);
});

function _periodStats(scope, { n, wins, losses, realized, avg, unit, note }) {
  const fmt = v => unit === '$' ? _hlUsd(+v.toFixed(2)) : _hlPct(v) || '0.00%';
  const decided = wins + losses;
  const stat = (label, val, cls = '') => `<div class="per-stat"><span>${label}</span><b class="${cls}">${val}</b></div>`;
  return `<div class="per-stats">
      ${stat('Trades', n)}
      ${stat('Wins', wins, 'bull')}
      ${stat('Losses', losses, 'bear')}
      ${stat('Win rate', decided ? Math.round(wins / decided * 100) + '%' : '—')}
      ${stat(unit === '$' ? 'Realized' : 'Total return', n ? fmt(realized) : '—', _hlCls(realized))}
      ${stat('Avg / trade', n ? fmt(avg) : '—', _hlCls(avg))}
    </div>
    <div class="per-foot"><button type="button" class="per-dl" data-scope="${scope}" ${n ? '' : 'disabled'}>
      ⬇ Download CSV${n ? ` (${n} trade${n === 1 ? '' : 's'})` : ''}</button>
      <span class="per-note">${_periodLabel(scope)}${note ? ' · ' + note : ''} · opens in Excel</span></div>`;
}

const _csvCell = v => {
  if (v == null) return '';
  const t = String(v);
  return /[",\n\r]/.test(t) ? `"${t.replace(/"/g, '""')}"` : t;
};
const _isoLocal = ms => (ms ? new Date(ms).toLocaleString('sv-SE').replace(' ', ' ') : '');

const _CSV = {
  hl: {
    name: 'hyperliquid-trades',
    head: ['Coin', 'Side', 'Book', 'Exit reason', 'Opened', 'Closed', 'Held (min)', 'Entry', 'Exit',
           'Exits', 'Size', 'Notional USD', 'Gross P&L USD', 'Fees USD', 'Net P&L USD', 'P&L %', 'Result'],
    row: t => [t.coin, t.side, t.book, t.exit_reason, _isoLocal(t.opened_at), _isoLocal(t.closed_at),
               t.opened_at && t.closed_at ? Math.round((t.closed_at - t.opened_at) / 60000) : '',
               t.entry_px, t.exit_px, t.exits, t.size,
               t.entry_px ? +(t.entry_px * t.size).toFixed(2) : '', t.gross_pnl_usd, t.fees_usd,
               t.pnl_usd, t.pnl_pct, t.result],
  },
  pub: {
    name: 'published-signals',
    head: ['Symbol', 'Timeframe', 'Side', 'Status', 'Result', 'Strength', 'Published', 'Closed',
           'Entry', 'Filled at', 'Stop', 'Original stop', 'Targets', 'Targets hit', 'Exit',
           'Close reason', 'Return %', 'R multiple', 'Best %', 'Worst %'],
    row: r => [r.symbol, r.timeframe, r.direction, r.status, _tkResult(r)[0], r.confidence,
               _isoLocal(_tkMs(r.opened_at)), _isoLocal(_tkMs(r.closed_at)), r.entry,
               r.entry_fill_price, r.stop_loss, r.original_stop,
               (r.targets || []).map(t => t.price).join(' / '), (r.targets_hit || []).length,
               r.close_price, r.close_reason, r.realized_return_pct ?? r.move_pct,
               r.r_multiple, r.mfe_pct, r.mae_pct],
  },
};

function _periodDownload(scope) {
  const spec = _CSV[scope], rows = _periodRows[scope] || [];
  if (!spec || !rows.length) return;
  const lines = [spec.head, ...rows.map(spec.row)].map(r => r.map(_csvCell).join(','));
  // The BOM makes Excel read it as UTF-8 (arrows, accents) instead of guessing.
  const blob = new Blob(['﻿' + lines.join('\r\n')], { type: 'text/csv;charset=utf-8' });
  const [a, b] = _periodRange(_periodOf(scope), scope);
  const to = Number.isFinite(b) ? b - 1 : Date.now();
  const link = document.createElement('a');
  link.href = URL.createObjectURL(blob);
  link.download = `${spec.name}_${_ymd(a)}_${_ymd(to)}.csv`;
  document.body.appendChild(link);
  link.click();
  setTimeout(() => { URL.revokeObjectURL(link.href); link.remove(); }, 1000);
}

function _hlPositionRow(p) {
  const side = (p.side || '').toUpperCase();
  const lev  = p.leverage ? `${Number(p.leverage).toFixed(0)}×` : '';
  const more = (p.tp_all_px || []).length > 1 ? ` · +${p.tp_all_px.length - 1} more` : '';
  const atEntry = p.sl_px != null && p.entry_px && Math.abs(p.sl_px - p.entry_px) <= p.entry_px * 0.0005;
  const sl = atEntry
    ? `<b>${_hlPx(p.sl_px)}</b><small class="bull">at entry · risk-free</small>`
    : p.sl_px != null
    ? `<b>${_hlPx(p.sl_px)}</b><small>${_hlPct(p.sl_dist_pct)} away</small>`
    : `<b class="bear">⚠ None</b><small>unprotected</small>`;
  const tp = p.tp_px != null
    ? `<b>${_hlPx(p.tp_px)}</b><small>${_hlPct(p.tp_dist_pct)} away${more}</small>`
    : `<b class="muted">—</b><small>no target</small>`;
  const rr = p.rr != null
    ? `<b>${p.rr.toFixed(2)}</b><small>${_hlUsd(-p.risk_usd)} / ${_hlUsd(p.reward_usd)}</small>`
    : '<b class="muted">—</b>';
  return `<tr>
    <td class="hlp-coin" data-label="Coin"><b>${p.coin}</b><span class="hlp-side ${p.side === 'long' ? 'bull' : 'bear'}">${side} ${lev}</span></td>
    <td data-label="Size"><b>${Number(p.size).toLocaleString('en-US', { maximumFractionDigits: 6 })}</b><small>${_hlUsd(p.position_value_usd)}</small></td>
    <td data-label="Entry"><b>${_hlPx(p.entry_px)}</b></td>
    <td data-label="Mark"><b>${_hlPx(p.mark_px)}</b><small class="${_hlCls(p.move_pct)}">${_hlPct(p.move_pct)}</small></td>
    <td data-label="P&amp;L"><b class="${_hlCls(p.unrealized_pnl_usd)}">${_hlUsd(p.unrealized_pnl_usd)}</b><small class="${_hlCls(p.roe_pct)}">ROE ${_hlPct(p.roe_pct) || '—'}</small></td>
    <td data-label="Stop-loss">${sl}</td>
    <td data-label="Take-profit">${tp}</td>
    <td data-label="R:R">${rr}</td>
    <td data-label="Liq."><b>${_hlPx(p.liquidation_px)}</b><small>${_hlPct(p.liq_dist_pct)}</small></td>
  </tr>`;
}

const _hlWhen = ms => {
  if (!ms) return '—';
  const d = new Date(ms);
  return d.toLocaleDateString('en-US', { month: 'short', day: 'numeric' }) + ' ' +
         d.toLocaleTimeString('en-US', { hour: '2-digit', minute: '2-digit', hour12: false });
};
const _hlDur = (a, b) => {
  if (!a || !b) return '';
  const m = Math.round((b - a) / 60000);
  return m < 60 ? `${m}m` : m < 1440 ? `${Math.floor(m / 60)}h ${m % 60}m` : `${Math.floor(m / 1440)}d ${Math.floor(m % 1440 / 60)}h`;
};
const _HL_RESULT = { win: ['WIN', 'bull'], loss: ['LOSS', 'bear'], breakeven: ['BREAK-EVEN', 'muted'] };

// Collapsed state per section ('open' / 'closed'); per-viewer convenience, so
// it survives the 30s re-render and reloads. Storage may be unavailable.
const _hlCollapsed = (() => {
  try { return JSON.parse(localStorage.getItem('cm_hlp_collapsed') || '{}') || {}; }
  catch (_) { return {}; }
})();

function _hlSection(key, headInner, bodyHtml, extraCls = '') {
  const closed = !!_hlCollapsed[key];
  return `<div class="hlp-sec${closed ? ' collapsed' : ''}" data-sec="${key}">
    <button type="button" class="hlp-head hlp-toggle ${extraCls}" aria-expanded="${!closed}">
      <span class="hlp-chev" aria-hidden="true">▾</span>${headInner}
    </button>
    <div class="hlp-body">${bodyHtml}</div>
  </div>`;
}

function _hlClosedHtml(all) {
  const key = _periodOf('hl');
  const closed = all.filter(t => _inPeriod(t.closed_at, key, 'hl'));
  _periodRows.hl = closed;
  const realized = closed.reduce((a, t) => a + (t.pnl_usd || 0), 0);
  const wins = closed.filter(t => t.result === 'win').length;
  const losses = closed.filter(t => t.result === 'loss').length;
  const even = closed.length - wins - losses;
  return _hlSection('closed',
    `<span class="hlp-title">Closed <b>${closed.length}</b></span>
     ${closed.length ? `<span>Realized <b class="${_hlCls(realized)}">${_hlUsd(+realized.toFixed(2))}</b></span>` : ''}`,
    `<div class="per-bar">${_periodTabs('hl')}</div>` +
    _periodStats('hl', { n: closed.length, wins, losses, realized,
      avg: closed.length ? realized / closed.length : 0, unit: '$',
      note: even ? `${even} break-even` : '' }),
    'hlp-head-closed');
}

function _hlRenderClosed(box, all) {
  const el = box.querySelector('#hlClosedBox');
  if (el) el.innerHTML = _hlClosedHtml(all);
}

function _hlBindToggle(box) {
  if (box.dataset.toggleBound) return;
  box.dataset.toggleBound = '1';
  box.addEventListener('click', e => {
    const btn = e.target.closest('.hlp-toggle');
    if (!btn) return;
    const sec = btn.closest('.hlp-sec');
    const key = sec.dataset.sec;
    _hlCollapsed[key] = !_hlCollapsed[key];
    sec.classList.toggle('collapsed', _hlCollapsed[key]);
    btn.setAttribute('aria-expanded', String(!_hlCollapsed[key]));
    try { localStorage.setItem('cm_hlp_collapsed', JSON.stringify(_hlCollapsed)); } catch (_) {}
  });
}

async function loadHlPositions() {
  const box = document.getElementById('hlPositions');
  if (!box) return;
  try {
    const days = _daysNeeded('hl');
    const r = await fetch(`${API}/hl/positions?days=${days}`);
    if (!r.ok) { box.style.display = 'none'; return; }
    const d = await r.json();
    const rows = d.positions || [];
    const closed = d.closed_trades || [];
    box.style.display = '';
    const partial = (d.partial || []).length
      ? `<span class="bear"> · ${d.partial.map(x => ({ orders: 'SL/TP', mids: 'live price', fills: 'closed trades' })[x] || x).join(', ')} unavailable this refresh</span>` : '';

    const openHtml = _hlSection('open',
      `<span class="hlp-title">Open positions <b>${rows.length}</b></span>
       ${rows.length ? `<span>Unrealized <b class="${_hlCls(d.unrealized_pnl_usd)}">${_hlUsd(d.unrealized_pnl_usd)}</b></span>` : ''}`,
      rows.length ? `<div class="hlp-wrap"><table class="hlp-table">
        <thead><tr><th>Coin</th><th>Size</th><th>Entry</th><th>Mark</th><th>P&amp;L</th>
          <th>Stop-loss</th><th>Take-profit</th><th>R:R</th><th>Liq.</th></tr></thead>
        <tbody>${rows.map(_hlPositionRow).join('')}</tbody>
      </table></div>` : `<div class="hlp-empty">No open positions.</div>`);

    _periodLoaded.hl = days;
    _periodRender.hl = () => _hlRenderClosed(box, closed);
    _periodReload.hl = loadHlPositions;
    const closedHtml = `<div id="hlClosedBox">${_hlClosedHtml(closed)}</div>`;

    _hlBindToggle(box);
    box.innerHTML = openHtml + closedHtml +
      `<div class="hlp-foot">Updated ${new Date().toLocaleTimeString()} · refreshes every 30s · read-only${partial}</div>`;
  } catch (_) { /* keep the last table on a transient error */ }
}

function renderOnchainMetrics(mining, symbol, lth) {
  const section = document.getElementById('onchainMetricsSection');
  const grid    = document.getElementById('ocmGrid');
  if (!section || !grid) return;
  if (symbol !== 'BTC' || !mining) { section.style.display = 'none'; return; }
  section.style.display = '';

  const fmtK = v => v >= 1_000_000 ? '$' + (v/1_000_000).toFixed(2)+'M'
                  : v >= 1_000     ? '$' + (v/1_000).toFixed(1)+'K'
                  : '$' + Number(v).toFixed(2);

  const tiles = [];

  // ── MVRV ──────────────────────────────────────────────────────────────────
  const mvrv = mining.mvrv;
  if (mvrv) {
    const score = mvrv.score?.toFixed(2) ?? '—';
    const sma   = mvrv.sma90?.toFixed(2)  ?? '—';
    const rp    = mvrv.realized_price ? fmtK(mvrv.realized_price) : null;
    tiles.push(`
      <div class="ocm-tile ${mvrv.cls || ''}">
        <div class="ocm-name">MVRV Ratio</div>
        <div class="ocm-value">${score}</div>
        <div class="ocm-zone ${mvrv.cls || ''}">${(mvrv.zone||'').replace(/_/g,' ')}</div>
        <div class="ocm-desc">${mvrv.label || ''}</div>
        <div class="ocm-sub">90d avg ${sma}${rp ? ' · Realized '+rp : ''}</div>
      </div>`);
  }

  // ── SOPR ──────────────────────────────────────────────────────────────────
  const sopr = mining.sopr;
  if (sopr) {
    const SOPR_DESC = {
      capitulation: 'Panic selling at loss — strongest buy signal',
      loss:         'Selling below cost basis — accumulation zone',
      neutral:      'Holders at breakeven — no strong signal',
      profit:       'Taking profits — watch for distribution',
      euphoria:     'Euphoric profit taking — cycle top signal',
    };
    const soprName = sopr.metric_name || 'SOPR';
    const soprSub  = soprName === 'NUPL'
      ? `Net Unrealized P/L · <0 = all underwater · >0.75 = euphoria`
      : `7d avg ${sopr.sma7?.toFixed(4) ?? '—'} · ${SOPR_DESC[sopr.zone] || ''}`;
    tiles.push(`
      <div class="ocm-tile ${sopr.cls || ''}">
        <div class="ocm-name">${soprName}</div>
        <div class="ocm-value">${sopr.value?.toFixed(soprName === 'NUPL' ? 3 : 4) ?? '—'}</div>
        <div class="ocm-zone ${sopr.cls || ''}">${(sopr.zone||'').replace(/_/g,' ')}</div>
        <div class="ocm-desc">${sopr.label || ''}</div>
        <div class="ocm-sub">${soprSub}</div>
      </div>`);
  }

  // ── Puell Multiple ────────────────────────────────────────────────────────
  const puell = mining.puell_multiple;
  // Guard: a Puell < 0.15 or missing revenue is broken data, not capitulation —
  // never render a "STRONG BUY" from it (belt-and-suspenders with the backend).
  if (puell && puell.value != null && puell.value >= 0.15 &&
      (puell.daily_rev_usd == null || puell.daily_rev_usd >= 1_000_000)) {
    const PUELL_DESC = {
      deep_undervalued: 'Miner capitulation — historical buy zone',
      undervalued:      'Revenue below avg — good accumulation',
      fair:             'Revenue near average — neutral',
      elevated:         'Miners incentivised to sell BTC',
      extreme:          'Peak revenue — historical cycle top',
    };
    const rev = puell.daily_rev_usd ? '$' + (puell.daily_rev_usd/1e6).toFixed(1) + 'M/day' : '';
    const puellEst = puell.estimated ? ' (est)' : '';
    tiles.push(`
      <div class="ocm-tile ${puell.cls || ''}">
        <div class="ocm-name">Puell Multiple${puellEst}</div>
        <div class="ocm-value">${puell.value?.toFixed(2) ?? '—'}</div>
        <div class="ocm-zone ${puell.cls || ''}">${(puell.zone||'').replace(/_/g,' ')}</div>
        <div class="ocm-desc">${puell.label || ''}</div>
        <div class="ocm-sub">${rev ? 'Miner rev '+rev+' · ' : ''}${PUELL_DESC[puell.zone] || ''}</div>
      </div>`);
  }

  // ── Realized Price ────────────────────────────────────────────────────────
  const rp  = mining.realized_price || mining.mvrv?.realized_price;
  const ptr = mining.price_to_realized || (rp && btcPriceUsd ? btcPriceUsd / rp : null);
  const bp  = mining.btc_price_usd;
  if (rp) {
    const rpCls   = ptr < 1.0 ? 'bull' : ptr < 1.3 ? 'bull' : ptr > 3.5 ? 'bear' : '';
    const rpZone  = ptr < 1.0 ? 'below realized' : ptr < 1.3 ? 'near realized' : ptr > 3.5 ? 'far above' : 'above realized';
    const rpLabel = ptr < 1.0 ? 'Every holder underwater — deep value'
                  : ptr < 1.3 ? 'Near cost basis — strong support zone'
                  : ptr > 3.5 ? 'Stretched valuation — distribution risk'
                  : 'Normal bull market premium';
    tiles.push(`
      <div class="ocm-tile ${rpCls}">
        <div class="ocm-name">Realized Price</div>
        <div class="ocm-value">${fmtK(rp)}</div>
        <div class="ocm-zone ${rpCls}">${rpZone} · ${ptr?.toFixed(2) ?? '—'}×</div>
        <div class="ocm-desc">${rpLabel}</div>
        <div class="ocm-sub">${bp ? 'BTC '+fmtK(bp)+' vs avg cost basis '+fmtK(rp) : 'Average cost basis of all BTC ever moved'}</div>
      </div>`);
  }

  // ── Cycle-Top Signals — the ceiling mirror of the realized-price floor ────
  const top = mining.top_signals;
  if (top) {
    const zCls  = top.zone === 'top-zone' ? 'bear' : top.zone === 'warming' ? '' : 'bull';
    // Only mention indicators that have real values — no dangling dashes
    const descParts = [];
    if (top.pi_crossed) descParts.push('Pi Cycle FIRED ⚠');
    else if (top.pi_ratio != null) descParts.push(`Pi Cycle ${(top.pi_ratio * 100).toFixed(0)}% of trigger`);
    if (top.mayer != null) descParts.push(`Mayer ${top.mayer}${top.mayer >= 2.4 ? ' ⚠' : ''}`);
    const subParts = ['MVRV 3.5× band'];
    if (top.top_band_dist_pct != null) {
      subParts.push(top.top_band_dist_pct <= 0 ? 'price ABOVE top band'
                                               : `${top.top_band_dist_pct}% below top band`);
    }
    if (top.pi_target) subParts.push(`Pi fires near ${fmtK(top.pi_target)}`);
    tiles.push(`
      <div class="ocm-tile ${zCls}">
        <div class="ocm-name">Cycle Top Watch</div>
        <div class="ocm-value">${top.top_band ? fmtK(top.top_band) : '—'}</div>
        <div class="ocm-zone ${zCls}">${top.zone.replace('-', ' ')} · heat ${top.heat}/6</div>
        <div class="ocm-desc">${descParts.join(' · ') || 'Building indicator history…'}</div>
        <div class="ocm-sub">${subParts.join(' · ')}</div>
      </div>`);
  }

  // ── Long-Term Holder Supply ──────────────────────────────────────────────
  if (lth) {
    if (lth.source === 'coinglass') {
      const chg   = lth.change_30d_pct;
      const cls   = chg > 0.5 ? 'bull' : chg < -0.5 ? 'bear' : '';
      const chgTx = chg != null ? `${chg > 0 ? '+' : ''}${chg}%` : '—';
      tiles.push(`
        <div class="ocm-tile ${cls}">
          <div class="ocm-name">LTH Supply</div>
          <div class="ocm-value">${lth.current_btc?.toLocaleString() ?? '—'} BTC</div>
          <div class="ocm-zone ${cls}">${lth.trend || ''}</div>
          <div class="ocm-desc">Held 155+ days</div>
          <div class="ocm-sub">30d change ${chgTx}</div>
        </div>`);
    } else if (lth.is_proxy) {
      const cls = lth.cls || '';
      tiles.push(`
        <div class="ocm-tile ${cls}">
          <div class="ocm-name">LTH Supply (est)</div>
          <div class="ocm-value">${lth.score ?? '—'}</div>
          <div class="ocm-zone ${cls}">${(lth.zone||'').replace(/_/g,' ')}</div>
          <div class="ocm-desc">${lth.label || ''}</div>
          <div class="ocm-sub">${(lth.reasons||[]).join(' · ') || 'Estimated from netflow + SOPR/MVRV'}</div>
        </div>`);
    }
  }

  grid.innerHTML = tiles.join('') || '<p style="color:var(--muted);padding:16px">Loading on-chain data…</p>';
}

/* ─── GoMining Strategy Advisor ───────────────────────────────────────────── */
function renderGoMiningAdvisor(strategy, symbol, gmTokenSignal) {
  const section = document.getElementById('gominingSection');
  if (!section) return;

  if (symbol !== 'BTC' || !strategy) {
    section.style.display = 'none';
    return;
  }
  section.style.display = '';

  const { phase_label, phase_cls, phase_icon, phase_desc,
          maintenance_on, reward_protection, reinvestment, reinvest_to, reinvest_reason,
          reasons = [], watch_for = [], metrics = {} } = strategy;

  // Phase banner
  document.getElementById('gominingPhase').className = `gm-phase ${phase_cls}`;
  document.getElementById('gominingPhase').innerHTML = `
    <div><span class="gm-phase-icon">${phase_icon}</span><span class="gm-phase-label">${phase_label}</span></div>
    <div class="gm-phase-desc">${phase_desc}</div>
  `;

  // Maintenance toggle — always ON
  document.getElementById('gmToggleMaintenance').className = 'gm-toggle on';
  document.getElementById('gmToggleMaintenance').textContent = 'ON ✓';

  // Reward Protection toggle
  const protEl = document.getElementById('gmToggleProtection');
  const protReason = document.getElementById('gmReasonProtection');
  if (reward_protection) {
    protEl.className = 'gm-toggle on';
    protEl.textContent = 'ON ✓';
    const prof = metrics.profitability || 1;
    protReason.textContent = prof < 1.0
      ? `Mining below break-even ($${(metrics.breakeven || 0).toLocaleString()}) — essential protection`
      : `Near break-even (${prof.toFixed(2)}×) — keep protection active`;
  } else {
    protEl.className = 'gm-toggle off';
    protEl.textContent = 'OFF';
    protReason.textContent = `Mining profitable at ${(metrics.profitability || 0).toFixed(2)}× — protection optional`;
  }

  // Reinvestment toggle — buy GOMINING tokens (Greedy Machine converts to TH)
  const reinvEl = document.getElementById('gmToggleReinvest');
  const reinvReason = document.getElementById('gmReasonReinvest');
  const gmDir = gmTokenSignal?.direction || 'NEUTRAL';
  const gmStr = gmTokenSignal?.strength || 0;
  const gmPrice = gmTokenSignal?.price;
  const gm30d = gmTokenSignal?.change_30d_pct;
  const priceNote = gmPrice ? ` · $${Number(gmPrice).toFixed(4)}` : '';
  const chgNote = gm30d != null ? ` (${gm30d > 0 ? '+' : ''}${gm30d}% 30d)` : '';

  if (reinvestment) {
    // Target is the LAGGARD of BTC vs GOMINING (buy what's fallen behind).
    reinvEl.className = 'gm-toggle on';
    reinvEl.textContent = reinvest_to === 'btc' ? 'ON → BTC / TH ✓' : 'ON → GOMINING tokens ✓';
    reinvReason.textContent = reinvest_reason
      || `Mining profitable + Hash Ribbon bullish + GOMINING ${gmDir} ${gmStr}%${priceNote}${chgNote} — Greedy Machine auto-converts tokens → TH`;
  } else if (phase_cls === 'gold') {
    reinvEl.className = 'gm-toggle warn';
    reinvEl.textContent = 'OFF ⚠';
    reinvReason.textContent = 'Late cycle — collect BTC rewards, do not buy GOMINING tokens at high valuations';
  } else if (gmDir === 'SHORT') {
    reinvEl.className = 'gm-toggle off';
    reinvEl.textContent = 'OFF ⚠ token SHORT';
    reinvReason.textContent = `GOMINING token in downtrend${priceNote}${chgNote} — wait for signal to turn LONG before buying tokens`;
  } else {
    reinvEl.className = 'gm-toggle off';
    reinvEl.textContent = 'OFF';
    reinvReason.textContent = 'Accumulate real BTC now — wait for Hash Ribbon + profitability before buying GOMINING tokens';
  }

  // Reward payout currency — take mining rewards in BTC or GOMINING
  const ccyEl = document.getElementById('gmToggleRewardCcy');
  const ccyReason = document.getElementById('gmReasonRewardCcy');
  const rc = strategy.reward_currency;
  if (ccyEl && rc) {
    const take = rc.take || 'BTC';
    ccyEl.className = 'gm-toggle ' + (take === 'GOMINING' ? 'on' : take === 'SPLIT' ? 'warn' : 'off');
    ccyEl.textContent = take === 'GOMINING' ? 'GOMINING ✓' : take === 'SPLIT' ? 'SPLIT ⚖' : 'BTC ✓';
    if (ccyReason) ccyReason.textContent = rc.reasoning || '';
  }

  // TH purchase advisor — is hashpower cheap or expensive right now?
  const thEl = document.getElementById('gmToggleTh');
  const thReason = document.getElementById('gmReasonTh');
  const th = strategy.th_purchase;
  if (thEl && th) {
    thEl.className = 'gm-toggle ' + (th.signal === 'buy_now' ? 'on' : th.signal === 'ok' ? 'warn' : 'off');
    thEl.textContent = th.icon + ' ' + (th.signal === 'buy_now' ? 'BUY NOW' : th.signal === 'ok' ? 'OK TO BUY' : 'WAIT');
    if (thReason) thReason.textContent = th.reasoning || '';
  }

  // Sell radars — graduated pre-indicators for TH and GOMINING peaks
  const radar = (t, sig, elId, reasonId) => {
    const el = document.getElementById(elId);
    const re = document.getElementById(reasonId);
    if (!el || !t) return;
    const cls = t.signal === 'sell_now' ? 'off' : t.signal === 'approaching' ? 'warn' : 'on';
    el.className = 'gm-toggle ' + cls;
    el.textContent = `${t.icon} ${t.label.split(' — ')[0]}`;
    if (re) re.textContent = t.reasoning || '';
  };
  radar(strategy.th_sell, 'th', 'gmToggleThSell', 'gmReasonThSell');
  radar(strategy.gm_sell, 'gm', 'gmToggleGmSell', 'gmReasonGmSell');

  // BTC Harvest Timer
  const harvestEl = document.getElementById('gmHarvestBanner');
  if (harvestEl && strategy.harvest) {
    const h = strategy.harvest;
    const pctLine = h.sell_pct > 0
      ? `<div class="gm-harvest-pct">Suggested: sell ~${h.sell_pct}% of your BTC rewards</div>`
      : `<div class="gm-harvest-pct">Keep 100% of BTC rewards — do not sell yet</div>`;
    // Metric chips
    const chips = [];
    if (h.mvrv)    chips.push(`MVRV ${Number(h.mvrv).toFixed(2)} <span class="gm-chip-zone">${(h.mvrv_zone||'').replace(/_/g,' ')}</span>`);
    if (h.sopr)    chips.push(`SOPR ${Number(h.sopr).toFixed(4)} <span class="gm-chip-zone">${(h.sopr_zone||'').replace(/_/g,' ')}</span>`);
    if (h.puell)   chips.push(`Puell ${Number(h.puell).toFixed(2)} <span class="gm-chip-zone">${(h.puell_zone||'').replace(/_/g,' ')}</span>`);
    if (h.realized_price) chips.push(`Realized $${Number(h.realized_price).toLocaleString()} · ${h.price_to_realized ? Number(h.price_to_realized).toFixed(2)+'×' : ''}`);
    harvestEl.className = `gm-harvest ${h.cls}`;
    harvestEl.innerHTML = `
      <div class="gm-harvest-icon">${h.icon}</div>
      <div class="gm-harvest-body">
        <div class="gm-harvest-label">${h.label}</div>
        ${pctLine}
        <div class="gm-harvest-reason">${h.reasoning}</div>
        ${chips.length ? `<div class="gm-harvest-chips">${chips.map(c=>`<span class="gm-chip">${c}</span>`).join('')}</div>` : ''}
      </div>`;
  }

  // Reasons list
  document.getElementById('gmReasonsList').innerHTML =
    reasons.map(r => `<li>${r}</li>`).join('') ||
    '<li>Loading on-chain data…</li>';

  // Watch for list
  document.getElementById('gmWatchList').innerHTML =
    watch_for.map(w => `<li>${w}</li>`).join('') ||
    '<li>No specific triggers — maintain current settings</li>';
}

function renderWhaleActivity(events) {
  const el = document.getElementById('whaleActivity');
  if (!el) return;
  if (!events || !events.length) {
    el.innerHTML = '<p class="whale-empty">No large trade detected in last 5 candles.</p>';
    return;
  }

  const DIR_META = {
    bullish:            { icon: '🐋', label: 'Bullish Whale',          cls: 'bull', desc: 'Aggressive buying — large long entry' },
    bearish:            { icon: '🐻', label: 'Bearish Whale',          cls: 'bear', desc: 'Aggressive selling — large short entry' },
    absorption_bull:    { icon: '🛡️', label: 'Bull Absorption',        cls: 'bull', desc: 'Heavy buying absorbed at resistance — price held up' },
    absorption_bear:    { icon: '🛡️', label: 'Bear Absorption',        cls: 'bear', desc: 'Heavy selling absorbed at support — price defended' },
    bullish_absorption: { icon: '💪', label: 'Bullish (Bears Failed)', cls: 'bull', desc: 'Large sell into buyers — sellers failed, bullish signal' },
    bearish_rejection:  { icon: '❌', label: 'Bearish Rejection',      cls: 'bear', desc: 'Large buy rejected — failed breakout, bearish signal' },
  };

  el.innerHTML = events.map(e => {
    const m    = DIR_META[e.direction] || { icon: '❓', label: e.direction, cls: '', desc: '' };
    const when = e.candles_ago === 1 ? 'Last candle' : `${e.candles_ago} candles ago`;
    return `<div class="whale-event whale-${m.cls}">
      <div class="whale-event-top">
        <span class="whale-icon">${m.icon}</span>
        <span class="whale-label ${m.cls}">${m.label}</span>
        <span class="whale-ago">${when}</span>
      </div>
      <div class="whale-stats">
        <span class="whale-stat">Vol <strong>${e.vol_multiple}×</strong> avg</span>
        <span class="whale-stat">Taker Buy <strong>${e.taker_ratio}%</strong></span>
        <span class="whale-stat">Body <strong>${e.body_pct > 0 ? '+' : ''}${e.body_pct}%</strong></span>
      </div>
      <div class="whale-desc">${m.desc}</div>
    </div>`;
  }).join('');
}

function renderArkhamPanel(ws) {
  const section = document.getElementById('arkhamSection');
  const tbody   = document.getElementById('arkhamBody');
  const summary = document.getElementById('arkhamSummary');
  const sub     = document.getElementById('arkhamSub');
  if (!section || !tbody) return;

  // Hide when CoinGlass not configured or no data (only BTC/ETH)
  if (!ws || !ws.source) {
    section.style.display = 'none';
    return;
  }

  section.style.display = '';

  const pressure = ws.pressure || 'neutral';
  const netflow  = ws.netflow  || 0;
  const inflow   = ws.inflow   || 0;
  const outflow  = ws.outflow  || 0;
  const pts      = ws.signal_pts || 0;
  const sym      = ws.symbol || '';

  const PRESSURE_META = {
    high:         { cls: 'high',   icon: '🔴', label: 'HIGH SELL PRESSURE'  },
    medium:       { cls: 'medium', icon: '🟠', label: 'MEDIUM SELL PRESSURE' },
    low:          { cls: 'low',    icon: '🟡', label: 'LIGHT SELL FLOW'      },
    neutral:      { cls: 'none',   icon: '⚪', label: 'BALANCED FLOW'        },
    withdrawal:   { cls: 'none',   icon: '🟢', label: 'EXCHANGE WITHDRAWAL'  },
    accumulation: { cls: 'none',   icon: '💚', label: 'STRONG ACCUMULATION'  },
  };
  const meta = PRESSURE_META[pressure] || PRESSURE_META.neutral;

  const sign = netflow >= 0 ? '+' : '';
  const ptsLabel = pts > 0
    ? `<span class="arkham-pts" style="color:var(--bull)">+${pts} signal pts</span>`
    : pts < 0 ? `<span class="arkham-pts">${pts} signal pts</span>` : '';

  summary.innerHTML = `
    <span class="arkham-pressure ${meta.cls}">${meta.icon} ${meta.label}</span>
    <span class="arkham-total">Netflow: <strong>${sign}${Number(netflow).toLocaleString('en-US', {maximumFractionDigits: 1})} ${sym}</strong></span>
    <span class="arkham-total" style="font-size:.68rem">↑ ${Number(inflow).toLocaleString('en-US', {maximumFractionDigits:1})} in · ↓ ${Number(outflow).toLocaleString('en-US', {maximumFractionDigits:1})} out</span>
    ${ptsLabel}
  `;

  if (sub) sub.textContent = `CoinGlass exchange netflow · last ${ws.window || '8h'}`;

  // History table — one row per 8h period
  const history = ws.history || [];
  if (!history.length) {
    tbody.innerHTML = `<tr><td colspan="5" class="arkham-empty">No netflow data available</td></tr>`;
    return;
  }

  // Replace table headers for netflow view
  const thead = tbody.closest('table')?.querySelector('thead tr');
  if (thead) {
    thead.innerHTML = `
      <th>Period</th>
      <th style="text-align:right">Netflow (${sym})</th>
      <th style="text-align:right">Signal</th>
    `;
  }

  tbody.innerHTML = [...history].reverse().map(h => {
    const nf  = h.netflow || 0;
    const cls = nf > 0 ? 'arkham-usd' : nf < 0 ? 'arkham-to' : '';
    // Same thresholds as the score (coinglass.py): BTC 1k / 300 coins, ETH 10k / 3k.
    const bigT = sym === 'BTC' ? 1000 : 10000, midT = sym === 'BTC' ? 300 : 3000;
    const lbl = nf > bigT ? '🔴 heavy sell' : nf > midT ? '🟠 sell' : nf > 0 ? '⚠ mild sell'
              : nf < -bigT ? '💚 accumulate' : nf < -midT ? '🟢 withdraw' : nf < 0 ? '◽ mild withdraw' : '⚪ neutral';
    const dt  = h.timestamp ? new Date(h.timestamp * 1000).toLocaleString('en-US', {month:'short', day:'numeric', hour:'2-digit', minute:'2-digit'}) : '—';
    return `<tr>
      <td class="arkham-ago">${dt}</td>
      <td class="${cls}" style="text-align:right;font-weight:600">${nf >= 0 ? '+' : ''}${Number(nf).toLocaleString('en-US', {maximumFractionDigits:1})}</td>
      <td style="text-align:right;font-size:.68rem">${lbl}</td>
    </tr>`;
  }).join('');
}

function renderLSCard(ls) {
  const el    = document.getElementById('lsRatio');
  const sigEl = document.getElementById('lsSignal');
  const lpEl  = document.getElementById('lsLongPct');
  const spEl  = document.getElementById('lsShortPct');
  const barEl = document.getElementById('lsLongBar');
  if (!el) return;
  if (!ls || !ls.ratio) {
    el.textContent  = 'N/A';
    if (sigEl) sigEl.textContent = 'Unavailable for this pair';
    return;
  }
  const { ratio, long_pct, short_pct } = ls;
  el.textContent = ratio.toFixed(2);
  let sig = 'Neutral positioning', sigColor = 'var(--muted2)';
  if      (ratio < 0.65) { sig = 'Crowd max short — contrarian LONG signal';  sigColor = 'var(--bull)'; }
  else if (ratio < 0.85) { sig = 'Moderate short bias — lean long';            sigColor = 'var(--bull)'; }
  else if (ratio > 2.5)  { sig = 'Crowd max long — contrarian SHORT signal';   sigColor = 'var(--bear)'; }
  else if (ratio > 1.5)  { sig = 'Crowd long-heavy — late-cycle caution';      sigColor = 'var(--bear)'; }
  if (sigEl) { sigEl.textContent = sig; sigEl.style.color = sigColor; }
  if (lpEl)  lpEl.textContent = `Long ${long_pct.toFixed(1)}%`;
  if (spEl)  spEl.textContent = `Short ${short_pct.toFixed(1)}%`;
  if (barEl) barEl.style.width = `${long_pct}%`;
}

/* ─── ETF Flows ───────────────────────────────────────────────────────────── */
function renderEtfFlows(etf, symbol) {
  const sec  = document.getElementById('etfFlowsSection');
  const grid = document.getElementById('etfFlowGrid');
  if (!sec || !grid) return;

  const ETF_SYMBOLS = ['BTC', 'ETH', 'SOL', 'XRP', 'HBAR', 'LTC', 'DOGE', 'LINK', 'AVAX', 'DOT'];
  if (!ETF_SYMBOLS.includes(symbol)) {
    sec.style.display = 'none';
    return;
  }
  sec.style.display = '';

  if (!etf) {
    grid.innerHTML = `<div class="etf-unavailable">ETF flow data unavailable — data source
      unreachable, retrying automatically</div>`;
    const sub = document.getElementById('etfFlowsSub');
    if (sub) sub.textContent = 'Institutional inflow / outflow';
    return;
  }

  const sub = document.getElementById('etfFlowsSub');
  if (sub) {
    const src = etf.source === 'sosovalue' ? 'SoSoValue' : etf.source === 'coinglass' ? 'CoinGlass'
      : etf.source === 'recorded' ? 'our saved record (live source down)' : etf.source || '';
    // Flag if the latest available day is >2 days old (weekend/holiday is
    // normal; older than that suggests the feed itself is behind).
    let asOf = '';
    if (etf.as_of) {
      const ageDays = Math.floor((Date.now() - new Date(etf.as_of + 'T00:00:00Z').getTime()) / 86400000);
      asOf = ` · as of ${etf.as_of}${ageDays >= 3 ? ` (${ageDays}d old)` : ''}`;
    }
    sub.textContent = `Institutional inflow / outflow${src ? ' · ' + src : ''}${asOf}`;
  }

  const fmtM = v => {
    if (v == null) return '—';
    const s = v > 0 ? '+' : v < 0 ? '−' : '';
    return `${s}$${Math.abs(v).toFixed(0)}M`;
  };

  const trendCls = etf.trend === 'inflow' ? 'bull' : etf.trend === 'outflow' ? 'bear' : '';
  const trendLbl = etf.trend === 'inflow' ? '▲ Inflow' : etf.trend === 'outflow' ? '▼ Outflow' : '— Neutral';

  const vsBadge = (vs, win) => {
    if (!vs) return '';
    const map = {
      highest:   [`🔺 Highest in ${win}`, 'etf-hi'],
      lowest:    [`🔻 Lowest in ${win}`,  'etf-lo'],
      above_avg: ['↑ Above avg',           'etf-above'],
      below_avg: ['↓ Below avg',           'etf-below'],
      normal:    ['— Normal',              'etf-normal'],
    };
    const [label, cls] = map[vs] || ['—', ''];
    return `<span class="etf-badge ${cls}">${label}</span>`;
  };

  // Mini bar chart from recent_days
  const days = etf.recent_days || [];
  const bars = days.map(d => {
    const v   = d.m || 0;
    const pct = days.length ? Math.abs(v) / (Math.max(...days.map(x => Math.abs(x.m || 0))) || 1) * 100 : 0;
    const cls = v >= 0 ? 'etf-bar-in' : 'etf-bar-out';
    return `<div class="etf-bar-wrap" title="${fmtM(v)}">
      <div class="etf-bar ${cls}" style="height:${Math.max(4, pct)}%"></div>
    </div>`;
  }).join('');

  // "Today" is misleading when the latest available day is 1-3d back — label
  // it with the actual weekday, or "Today"/"Yesterday" when it truly is.
  const _etfDayLabel = (iso) => {
    const d = Math.floor((Date.now() - new Date(iso + 'T00:00:00Z').getTime()) / 86400000);
    if (d <= 0) return 'Today';
    if (d === 1) return 'Yesterday';
    return new Date(iso + 'T00:00:00Z').toLocaleDateString([], { weekday: 'short', month: 'short', day: 'numeric' });
  };

  grid.innerHTML = `
    <div class="etf-summary">
      <div class="etf-today">
        <div class="etf-today-val ${trendCls}">${fmtM(etf.today_m)}</div>
        <div class="etf-today-lbl">${etf.as_of ? _etfDayLabel(etf.as_of) : 'Latest'}</div>
        <div class="etf-trend-badge ${trendCls}">${trendLbl}</div>
      </div>
      <div class="etf-stats">
        <div class="etf-stat"><span class="etf-stat-lbl">7d total</span><span class="etf-stat-val ${etf.week_total_m >= 0 ? 'bull' : 'bear'}">${fmtM(etf.week_total_m)}</span></div>
        <div class="etf-stat"><span class="etf-stat-lbl">30d total</span><span class="etf-stat-val ${etf.month_total_m >= 0 ? 'bull' : 'bear'}">${fmtM(etf.month_total_m)}</span></div>
        <div class="etf-stat"><span class="etf-stat-lbl">7d avg/day</span><span class="etf-stat-val ${etf.week_avg_m >= 0 ? 'bull' : 'bear'}">${fmtM(etf.week_avg_m)}</span></div>
        <div class="etf-stat"><span class="etf-stat-lbl">30d avg/day</span><span class="etf-stat-val ${etf.month_avg_m >= 0 ? 'bull' : 'bear'}">${fmtM(etf.month_avg_m)}</span></div>
      </div>
      <div class="etf-significance">
        <div class="etf-sig-row">vs 7d: ${vsBadge(etf.vs_week, '7d')}</div>
        <div class="etf-sig-row">vs 30d: ${vsBadge(etf.vs_month, '30d')}</div>
      </div>
    </div>
    ${bars.length ? `<div class="etf-barchart">${bars}</div>
    <div class="etf-bar-legend"><span>← ${days.length}d ago</span><span>Today →</span></div>` : ''}
    <div class="etf-recorded" id="etfRecorded"></div>
  `;

  // 6-month / 1-year cumulative totals from our OWN recorded history
  // (etf_flow_daily), fetched lazily so the live card paints first. Only BTC/ETH
  // are recorded; the block stays empty for the rest, or until migration 007 has
  // run and the first snapshot lands.
  _renderEtfRecorded(symbol);
}

function _renderEtfRecorded(symbol) {
  const el = document.getElementById('etfRecorded');
  if (!el) return;
  el.innerHTML = '';
  if (!['BTC', 'ETH'].includes(symbol)) return;

  const fmtBig = m => {
    if (m == null) return '—';
    const s = m > 0 ? '+' : m < 0 ? '−' : '';
    const a = Math.abs(m);
    return a >= 1000 ? `${s}$${(a / 1000).toFixed(2)}B` : `${s}$${a.toFixed(0)}M`;
  };
  const cls = m => (m == null ? '' : m >= 0 ? 'bull' : 'bear');
  const col = (label, w) => !w ? '' : `
    <div style="flex:1;min-width:0">
      <div style="font-size:12px;font-weight:600;margin-bottom:5px;opacity:.85">${label}</div>
      <div class="etf-stat"><span class="etf-stat-lbl">Bought</span><span class="etf-stat-val bull">${fmtBig(w.inflow_m)}</span></div>
      <div class="etf-stat"><span class="etf-stat-lbl">Sold</span><span class="etf-stat-val bear">${fmtBig(w.outflow_m)}</span></div>
      <div class="etf-stat"><span class="etf-stat-lbl">Net</span><span class="etf-stat-val ${cls(w.net_m)}">${fmtBig(w.net_m)}</span></div>
    </div>`;

  fetch(`${API}/etf/history?symbol=${symbol}`)
    .then(r => r.ok ? r.json() : null)
    .then(h => {
      const sum = h && h.summary;
      const w = sum && sum.windows;
      if (!w || !sum.days_recorded) return;             // nothing recorded yet
      el.innerHTML = `
        <div style="font-size:11px;opacity:.6;margin:12px 0 6px;text-transform:uppercase;letter-spacing:.04em">
          Cumulative · own record (${sum.days_recorded}d)</div>
        <div style="display:flex;gap:16px">
          ${col('6 months', w['180d'])}
          ${col('1 year', w['365d'])}
        </div>`;
    })
    .catch(() => {});
}

function renderFib(f) {
  const sec = document.getElementById('fibSection');
  const body = document.getElementById('fibBody');
  if (!sec || !body) return;
  if (!f) { sec.style.display = 'none'; return; }
  sec.style.display = '';

  const inZone = f.in_golden_pocket || f.in_entry_zone;
  const cls = !inZone ? '' : f.bias === 'long' ? 'bull' : 'bear';
  const STAT = {
    golden_pocket: '🎯 In golden pocket',
    entry_zone: '◆ In entry zone',
    retracing: '↩ Retracing',
    extended: '↗ Extended (no pullback)',
    void: '✕ Invalidated',
  };
  const label = STAT[f.status] || f.status;
  // Tiny prices (BONK-style) need many decimals; big ones don't.
  const fmt = v => {
    if (v == null) return '—';
    const a = Math.abs(v);
    const dp = a === 0 ? 2 : a < 0.01 ? 8 : a < 1 ? 5 : a < 1000 ? 2 : 0;
    return '$' + Number(v).toLocaleString('en-US', { maximumFractionDigits: dp });
  };
  const row = (lbl, val) => `<div style="display:flex;justify-content:space-between">
      <span style="opacity:.6">${lbl}</span><strong>${val}</strong></div>`;
  const gp = f.golden_pocket || [], ez = f.entry_zone || [];
  const up = f.direction === 'up_leg';
  const L = f.levels || {};
  const zoneStr = `${fmt(ez[0])}–${fmt(ez[1])}`;
  // Which end is the buy side and which is the sell side flips with the leg.
  const buyLine = up
    ? `🟢 <b>BUY zone</b> — dip likely bounces here: <b>${zoneStr}</b>`
    : `🟢 <b>BUY support</b> — where the drop bounced from: <b>${fmt(f.swing_low)}</b>`;
  const sellLine = up
    ? `🔴 <b>SELL resistance</b> — top of the run: <b>${fmt(f.swing_high)}</b>`
    : `🔴 <b>SELL zone</b> — bounce likely stalls here: <b>${zoneStr}</b>`;
  const primary = up ? buyLine : sellLine;      // the side this leg favours
  const secondary = up ? sellLine : buyLine;
  const pBg = up ? 'rgba(16,185,129,.13)' : 'rgba(239,68,68,.13)';
  const sBg = up ? 'rgba(239,68,68,.10)'  : 'rgba(16,185,129,.10)';

  body.innerHTML = `
    <div style="margin-bottom:10px">
      <span class="${cls}" style="font-size:15px;font-weight:700">${label}</span>
      <span style="opacity:.65;font-size:12px;margin-left:6px">
        ${up ? 'up-leg · buyers’ setup' : 'down-leg · sellers’ setup'}</span>
    </div>
    <div style="display:flex;flex-direction:column;gap:6px;font-size:13px;margin-bottom:9px">
      <div style="padding:6px 9px;border-radius:8px;background:${pBg}">${primary}</div>
      <div style="padding:6px 9px;border-radius:8px;background:${sBg}">${secondary}</div>
      <div style="opacity:.7;font-size:12px">⚖️ Halfway line <b>${fmt(L['0.500'])}</b> — above it buyers lead, below it sellers lead</div>
    </div>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:5px 16px;font-size:12px;opacity:.72">
      ${row('Price now', fmt(f.price))}
      ${row('Swing range', `${fmt(f.swing_low)}–${fmt(f.swing_high)}`)}
      ${row('Golden pocket', `${fmt(gp[0])}–${fmt(gp[1])}`)}
      ${row('Full zone', zoneStr)}
    </div>
    <div style="margin-top:8px;font-size:12px;opacity:.7">${f.note || ''}</div>
    <details style="margin-top:8px">
      <summary style="cursor:pointer;font-size:12px;opacity:.7;list-style:none">ℹ️ How to read (plain English)</summary>
      <div style="font-size:12px;opacity:.8;margin-top:6px;line-height:1.6">
        <p style="margin:0 0 7px">${f.direction === 'up_leg'
          ? 'Price ran <b>up</b>, and is now dipping back. These lines mark where the dip is likely to find a floor and turn back up — a <b>cheaper spot to buy</b>. The <b>golden pocket</b> is the sweet spot buyers watch most.'
          : 'Price <b>dropped</b>, and is now bouncing up. These lines mark where the bounce is likely to run out of steam and turn back down — a <b>spot to sell</b>. The <b>golden pocket</b> is where sellers watch most.'}</p>
        <p style="margin:0 0 7px">The <b>0.5 line</b> is the halfway mark: above it buyers have the edge, below it sellers do.</p>
        <p style="margin:0 0 7px"><b>Don't act just because price touches a line.</b> Wait for it to actually turn there, and check it lines up with other support/resistance. Always set a <b>stop-loss</b> just past the zone.</p>
        <p style="margin:0;opacity:.6">A guide to likely turning points — not a buy or sell command.</p>
      </div>
    </details>`;
}

function renderBmsb(b) {
  const sec = document.getElementById('bmsbSection');
  const body = document.getElementById('bmsbBody');
  if (!sec || !body) return;
  if (!b) { sec.style.display = 'none'; return; }         // weekly view only
  sec.style.display = '';

  const stCls = s => s === 'above' ? 'bull' : s === 'below' ? 'bear' : '';
  const stLbl = s => s === 'above' ? '▲ Above band'
                   : s === 'below' ? '▼ Below band' : '◆ Testing band';
  const dist = (b.distance_pct == null || b.status === 'inside')
    ? '' : ` (${b.distance_pct >= 0 ? '+' : ''}${b.distance_pct}%)`;
  const fmt = v => v == null ? '—'
    : '$' + Number(v).toLocaleString('en-US', { maximumFractionDigits: 0 });
  const row = (lbl, val, extra) => `<div style="display:flex;justify-content:space-between">
      <span style="opacity:.6">${lbl}</span><strong>${val}${extra || ''}</strong></div>`;

  // The confirmed weekly close, shown with its own colour when it disagrees.
  const closeTag = (b.last_close != null && b.close_status)
    ? ` <span class="${stCls(b.close_status)}" style="font-weight:500;font-size:11px">(${b.close_status})</span>`
    : '';
  const pending = b.weekly_close_pending
    ? `<span style="display:inline-block;margin-left:8px;font-size:11px;font-weight:600;
         padding:1px 7px;border-radius:10px;background:rgba(245,158,11,.15);color:#f59e0b">
         ⏳ weekly close pending</span>` : '';

  body.innerHTML = `
    <div style="margin-bottom:8px">
      <span class="${stCls(b.status)}" style="font-size:15px;font-weight:700">
        ${stLbl(b.status)}<span style="opacity:.7;font-weight:500">${dist}</span></span>
      ${pending}
    </div>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:6px 16px;font-size:13px">
      ${row('Price (live)', fmt(b.price))}
      ${row('Last wk close', fmt(b.last_close), closeTag)}
      ${row('Band', `${fmt(b.band_low)}–${fmt(b.band_high)}`)}
      ${row('20W SMA', fmt(b.sma_20w))}
      ${row('21W EMA', fmt(b.ema_21w))}
    </div>
    <div style="margin-top:8px;font-size:12px;opacity:.7">${b.note || ''}</div>`;
}

function renderFNGCard(fg) {
  const valEl = document.getElementById('fngValue');
  const lblEl = document.getElementById('fngLabel');
  if (!valEl) return;
  if (!fg || fg.value == null) { valEl.textContent = '—'; return; }
  const val = fg.value;
  valEl.textContent = val;
  if (lblEl) lblEl.textContent = fg.label || '';
  let color = '#6366f1';
  if      (val <= 25) color = '#10b981';
  else if (val <= 45) color = '#f59e0b';
  else if (val <= 55) color = '#6366f1';
  else if (val <= 75) color = '#f59e0b';
  else                color = '#ef4444';
  valEl.style.color = color;

  const canvas = document.getElementById('fngGauge');
  if (!canvas) return;
  const ctx = canvas.getContext('2d');
  const W = Math.min(120, canvas.parentElement.clientWidth - 8);
  const H = Math.round(W * 70 / 120);
  canvas.width = W; canvas.height = H;
  ctx.clearRect(0, 0, W, H);
  const cx = W / 2, cy = H - 8, r = Math.min(W, H * 2) / 2 - 6;
  ctx.beginPath(); ctx.arc(cx, cy, r, Math.PI, 0);
  ctx.strokeStyle = '#1e293b'; ctx.lineWidth = 10; ctx.stroke();
  const frac  = val / 100;
  ctx.beginPath(); ctx.arc(cx, cy, r, Math.PI, Math.PI + frac * Math.PI);
  ctx.strokeStyle = color; ctx.lineWidth = 10; ctx.stroke();
  const angle = Math.PI + frac * Math.PI;
  ctx.beginPath();
  ctx.moveTo(cx, cy);
  ctx.lineTo(cx + (r - 4) * Math.cos(angle), cy + (r - 4) * Math.sin(angle));
  ctx.strokeStyle = '#fff'; ctx.lineWidth = 2; ctx.stroke();
}

function renderNewsCard(news) {
  const card    = document.getElementById('newsCard');
  const badge   = document.getElementById('newsSignalBadge');
  const counts  = document.getElementById('newsCounts');
  const list    = document.getElementById('newsList');
  const srcEl   = document.getElementById('newsSource');
  if (!card || !news) return;

  const signal = news.signal || 'neutral';
  const sigLabels = { bullish: 'Bullish', bearish: 'Bearish', neutral: 'Neutral' };
  const sigCls    = { bullish: 'bull',    bearish: 'bear',    neutral: 'muted2' };
  badge.textContent = sigLabels[signal] || 'Neutral';
  badge.className   = `news-signal-badge news-sig-${signal}`;

  const b = news.bullish || 0, bear = news.bearish || 0, n = news.neutral || 0;
  counts.textContent = `${b} bullish · ${bear} bearish · ${n} neutral (last 48h)`;

  if (srcEl) {
    srcEl.textContent = news.source === 'cryptopanic' ? 'CryptoPanic' : news.source === 'rss' ? 'RSS' : '';
  }

  const articles = news.articles || [];
  if (!articles.length) {
    list.innerHTML = '<div class="news-empty">No recent news found for this coin.</div>';
    return;
  }

  const timeAgo = (iso) => {
    try {
      const diff = (Date.now() - new Date(iso).getTime()) / 60000;
      if (!isFinite(diff)) return 'recent';
      if (diff < 60)   return `${Math.round(diff)}m ago`;
      if (diff < 1440) return `${Math.round(diff / 60)}h ago`;
      return `${Math.round(diff / 1440)}d ago`;
    } catch { return ''; }
  };

  const item = a => {
    const sc  = a.sentiment === 'bullish' ? 'bull' : a.sentiment === 'bearish' ? 'bear' : 'muted2';
    const dot = a.sentiment === 'bullish' ? '▲' : a.sentiment === 'bearish' ? '▼' : '·';
    const src = (a.source || '').replace('www.', '');
    const href = a.url ? `href="${a.url}" target="_blank" rel="noopener"` : '';
    return `<div class="news-item">
      <span class="news-dot ${sc}">${dot}</span>
      <div class="news-body">
        <a class="news-title ${href ? '' : 'no-link'}" ${href}>${a.title}</a>
        <span class="news-meta">${src} · ${timeAgo(a.published_at)}</span>
      </div>
    </div>`;
  };
  const head = articles.slice(0, 6).map(item).join('');
  const rest = articles.slice(6).map(item).join('');
  list.innerHTML = head +
    (rest ? `<div id="newsRest" style="display:none">${rest}</div>
      <button class="sn-showall" onclick="const r=document.getElementById('newsRest');
        const open=r.style.display==='none'; r.style.display=open?'':'none';
        this.textContent=open?'Show less':'Show all ${articles.length} articles ▾';">
        Show all ${articles.length} articles ▾</button>` : '');
}

function renderCVDPanel(id, cvd, series, valId, trendId) {
  if (!cvd) return;
  const el = document.getElementById(valId);
  const isFlat = !cvd.series?.some(d => Math.abs(Number(d.cvd || 0)) > 0);
  el.textContent = isFlat ? 'Estimated' : Number(cvd.current).toLocaleString('en-US', { maximumFractionDigits: 2 });
  el.style.color = cvd.trend === 'bullish' ? 'var(--bull)' : cvd.trend === 'bearish' ? 'var(--bear)' : 'var(--neutral)';
  // The big number is the CUMULATIVE total over the visible window (its sign
  // depends on where the window starts); the badge/colour reflect the RECENT
  // flow — surface that recent net so a negative total with a green "bullish"
  // badge isn't confusing.
  const d5 = (cvd.series || []).slice(-5).reduce((a, d) => a + Number(d.delta || 0), 0);
  el.title = `Cumulative net taker flow over the visible window — the sign depends on the window start.\n` +
             `Badge = direction of the RECENT flow (last 5 candles: ${d5 >= 0 ? '+' : ''}${d5.toLocaleString('en-US', { maximumFractionDigits: 0 })}).`;

  // Show how many exchanges contributed to the aggregated spot CVD
  if (id === 'spot' && cvd.label === 'spot_aggregated') {
    const lbl = document.getElementById('spotCvdSourceLabel');
    if (lbl) lbl.textContent = cvd.n_sources > 1 ? `Agg. (${cvd.n_sources} ex.)` : 'Aggregated';
  }

  // Reflect the real futures data source in the "Auto" dropdown option so the
  // user can confirm whether CoinGlass (multi-exchange) or the free aggregation
  // is actually powering the panel.
  if (id === 'fut') {
    const sel = document.getElementById('futCvdSource');
    const auto = sel && sel.querySelector('option[value="auto"]');
    if (auto) {
      const srcLabel = cvd.source === 'coinglass' ? 'Auto · CoinGlass'
                     : cvd.source === 'aggregated' ? `Auto · Agg${cvd.n_sources ? `(${cvd.n_sources})` : ''}`
                     : 'Auto';
      auto.textContent = srcLabel;
    }
  }

  const tEl = document.getElementById(trendId);
  tEl.textContent = isFlat ? 'unavailable' : (cvd.trend || 'neutral');
  tEl.className = `cvd-trend ${cvd.trend || 'neutral'}`;

  if (series && cvd.series?.length) {
    const data = cvd.series
      .filter(d => d.cvd != null)
      .map(d => ({ time: Math.floor(d.timestamp / 1000), value: d.cvd }));
    const unique = [...new Map(data.map(d => [d.time, d])).values()].sort((a, b) => a.time - b.time);
    if (unique.length >= 2) {
      const color = cvd.trend === 'bullish' ? '#10b981' : cvd.trend === 'bearish' ? '#ef4444' : '#6366f1';
      series.applyOptions({ lineColor: color, topColor: color + '33', bottomColor: color + '00' });
      series.setData(unique);
    }
  }
}

/* ─── FVG Table ───────────────────────────────────────────────────────────── */
function renderFVGTable(fvgs) {
  const tbody = document.getElementById('fvgBody');
  const unfilled = (fvgs || []).filter(f => !f.filled);
  document.getElementById('fvgCount').textContent = unfilled.length;

  if (!unfilled.length) {
    tbody.innerHTML = '<tr><td colspan="6" class="empty">No unfilled FVGs detected</td></tr>';
    return;
  }

  tbody.innerHTML = unfilled.slice(0, 12).map(f => {
    const cls    = f.type === 'bullish' ? 'bull' : 'bear';
    const isBag  = f.gap_type === 'bag';
    const typeLabel = isBag
      ? `<span class="tag ${cls} tag-bag">BAG</span>`
      : `<span class="tag ${cls}">FVG</span>`;
    const dirLabel = `<span class="tag ${cls}">${f.type}</span>`;
    return `<tr${isBag ? ' class="fvg-bag-row"' : ''}>
      <td>${typeLabel}</td>
      <td>$${Number(f.top).toLocaleString('en-US', { maximumFractionDigits: 4 })}</td>
      <td>$${Number(f.bottom).toLocaleString('en-US', { maximumFractionDigits: 4 })}</td>
      <td>${f.size_pct.toFixed(3)}%</td>
      <td class="${Number(f.distance_pct) >= 0 ? 'bull' : 'bear'}">${pct(f.distance_pct)}</td>
      <td>${dirLabel}</td>
    </tr>`;
  }).join('');
}

/* ─── Active Trade Monitor ────────────────────────────────────────────────── */
function renderActiveTrade(a, t) {
  const isLong  = t.direction === 'LONG';
  const cur     = a.candles?.length ? a.candles[a.candles.length - 1].close : null;
  const fmt     = fmtPrice;
  const days    = Math.floor((Date.now() - t.timestamp) / 86400000);
  const dated   = new Date(t.timestamp).toLocaleDateString('en-US', { month:'short', day:'numeric', year:'numeric' });

  // Live P&L
  let pnlHtml = '<span class="tm-pnl muted">—</span>';
  if (cur) {
    const pnl = isLong ? (cur - t.entry) / t.entry * 100 : (t.entry - cur) / t.entry * 100;
    const cls = pnl >= 0 ? 'bull' : 'bear';
    pnlHtml = `<span class="tm-pnl ${cls}">${pnl >= 0 ? '+' : ''}${pnl.toFixed(2)}%</span>`;
  }

  // Level status: hit / approaching / open
  function levelStatus(target, label) {
    if (!cur || !target) return { cls: '', badge: '' };
    const dist = isLong ? (target - cur) / cur * 100 : (cur - target) / cur * 100;
    if (label === 'SL') {
      // SL is bad when hit (for longs: cur < sl)
      const hit = isLong ? cur <= target : cur >= target;
      if (hit) return { cls: 'bear', badge: '<span class="tm-lvl-badge hit-sl">⚠ Hit</span>' };
      if (Math.abs(dist) < 3) return { cls: 'bear', badge: '<span class="tm-lvl-badge near-sl">Near</span>' };
      return { cls: 'bear', badge: `<span class="tm-lvl-badge">${Math.abs(dist).toFixed(1)}% away</span>` };
    } else {
      // TP is good when hit (for longs: cur >= tp)
      const hit = isLong ? cur >= target : cur <= target;
      if (hit) return { cls: 'bull', badge: '<span class="tm-lvl-badge hit-tp">✓ Hit</span>' };
      if (Math.abs(dist) < 3) return { cls: 'bull', badge: '<span class="tm-lvl-badge near-tp">Close</span>' };
      return { cls: 'bull', badge: `<span class="tm-lvl-badge">${Math.abs(dist).toFixed(1)}% away</span>` };
    }
  }

  const sl  = levelStatus(t.sl,  'SL');
  const tp1 = levelStatus(t.tp1, 'TP1');
  const tp2 = levelStatus(t.tp2, 'TP2');
  const tp3 = levelStatus(t.tp3, 'TP3');

  // Signal change indicator
  const curDir = a.signal?.direction || 'NEUTRAL';
  const curStr = a.signal?.strength  || 0;
  const sigChanged = curDir !== t.direction;
  const sigCls  = curDir === 'LONG' ? 'bull' : curDir === 'SHORT' ? 'bear' : 'muted';
  const sigHtml = sigChanged
    ? `<span class="tm-sig-warn">⚠ Signal now <span class="${sigCls}">${curDir} (${curStr}/100)</span> — was ${t.direction} (${t.strength}/100) when entered</span>`
    : `<span class="tm-sig-ok">✓ Signal still ${curDir} (${curStr}/100)</span>`;

  // Exit rules from snapshot
  const er = t.exit_rules || {};
  const exitRulesHtml = er.rule1 ? `
    <details class="tm-er-details">
      <summary>Your Exit Rules</summary>
      <ol class="tm-er-list">
        <li>${er.rule1}</li>
        <li>${er.rule2}</li>
        <li>${er.rule3}</li>
        <li>${er.rule4}</li>
      </ol>
      <div class="tm-er-timing">
        <span>⏱ ${er.timing}</span>
        <span>📅 ${er.hold}</span>
      </div>
    </details>` : '';

  return `
    <div class="tm-active-banner">
      <span class="tm-active-label">📌 Active Trade</span>
      <span class="tm-active-meta">Entered ${dated} · ${days} day${days !== 1 ? 's' : ''} open</span>
      ${pnlHtml}
    </div>
    <div class="tm-sig-row">${sigHtml}</div>
    <div class="tm-active-grid">
      <div class="tm-col">
        <div class="tm-section-title">Your Levels</div>
        <div class="tm-row">
          <span class="tm-label">Entry</span>
          <span class="tm-val">${fmt(t.entry)}</span>
        </div>
        ${cur ? `<div class="tm-row">
          <span class="tm-label">Current Price</span>
          <span class="tm-val">${fmt(cur)}</span>
        </div>` : ''}
        <div class="tm-divider"></div>
        <div class="tm-row">
          <span class="tm-label">Stop Loss</span>
          <span class="tm-val ${sl.cls}">${fmt(t.sl)} ${sl.badge}</span>
        </div>
        <div class="tm-row">
          <span class="tm-label">TP 1 <span style="color:var(--muted);font-size:.68rem">50%</span></span>
          <span class="tm-val ${tp1.cls}">${fmt(t.tp1)} ${tp1.badge}</span>
        </div>
        <div class="tm-row">
          <span class="tm-label">TP 2 <span style="color:var(--muted);font-size:.68rem">30%</span></span>
          <span class="tm-val ${tp2.cls}">${fmt(t.tp2)} ${tp2.badge}</span>
        </div>
        <div class="tm-row">
          <span class="tm-label">TP 3 <span style="color:var(--muted);font-size:.68rem">20%</span></span>
          <span class="tm-val ${tp3.cls}">${fmt(t.tp3)} ${tp3.badge}</span>
        </div>
        ${t.rr ? `<div class="tm-divider"></div>
        <div class="tm-row"><span class="tm-label">R/R at entry</span><span class="tm-val">${t.rr}:1</span></div>` : ''}
      </div>
      <div class="tm-col">
        ${exitRulesHtml}
        <div class="tm-active-actions">
          <button class="btn-tc btn-tc-close" onclick="showCloseForm('${t.id}');renderMyTrades()">Close Trade</button>
          <div id="cf-tm-${t.id}" class="tc-close-form" style="display:none">
            <input id="cp-tm-${t.id}" class="tc-price-input" type="number" placeholder="Exit price" step="any"/>
            <button class="btn-tc btn-tc-confirm" onclick="confirmCloseTM('${t.id}')">Confirm</button>
            <button class="btn-tc" onclick="document.getElementById('cf-tm-${t.id}').style.display='none'">Cancel</button>
          </div>
        </div>
      </div>
    </div>`;
}

/* ─── Trade Management ────────────────────────────────────────────────────── */
const TF_CLOSE_RULES = {
  // candle       : close-trigger candle label
  // hold         : expected trade duration
  // check        : how often to review
  // trail        : swing unit for trailing SL after TP2
  // be1          : breakeven note after TP1
  // sidewaysCount: consecutive sideways candles before escalating
  // sidewaysDesc : human label for that count
  // checkTF      : next higher timeframe to consult when sideways
  '15M': { candle: '15m candle',     hold: '1 – 12 hours',   check: 'every 15 min',     trail: '15m swing',     be1: 'move SL to entry at 1R — scalp; protect fast',       sidewaysCount: 4, sidewaysDesc: '4 consecutive sideways 15m candles (= 1 hour)',          checkTF: '1H'  },
  '1H':  { candle: '1H candle',      hold: '4 – 24 hours',   check: 'every 1 h',        trail: '1H swing',      be1: 'move SL to entry quickly — intraday trade',          sidewaysCount: 4, sidewaysDesc: '4 consecutive sideways 1H candles (= 4 hours)',          checkTF: '4H'  },
  '2H':  { candle: '2H candle',      hold: '8 – 48 hours',   check: 'every 2 h',        trail: '2H swing',      be1: 'move SL to entry — short-term trade; protect quickly',sidewaysCount: 3, sidewaysDesc: '3 consecutive sideways 2H candles (= 6 hours)',          checkTF: '4H'  },
  '4H':  { candle: '4H candle',      hold: '1 – 5 days',     check: 'every 4 h',        trail: '4H swing',      be1: 'move SL to entry — short TF; protect quickly',       sidewaysCount: 3, sidewaysDesc: '3 consecutive sideways 4H candles (= 1 12H candle)', checkTF: '12H' },
  '8H':  { candle: '8H candle',      hold: '3 – 10 days',    check: 'every 8 h',        trail: '8H swing',      be1: 'move SL to entry (breakeven)',                        sidewaysCount: 3, sidewaysDesc: '3 consecutive sideways 8H candles (= 1 day)',        checkTF: '1D'  },
  '12H': { candle: '12H candle',     hold: '5 – 14 days',    check: 'twice daily',      trail: '12H swing',     be1: 'move SL to entry (breakeven)',                        sidewaysCount: 2, sidewaysDesc: '2 consecutive sideways 12H candles (= 1 day)',       checkTF: '1D'  },
  '1D':  { candle: 'daily candle',   hold: '1 – 4 weeks',    check: 'daily at close',   trail: 'daily candle',  be1: 'move SL to entry (breakeven)',                        sidewaysCount: 3, sidewaysDesc: '3 consecutive sideways daily candles (= 3 days)',    checkTF: '1W'  },
  '1W':  { candle: 'weekly candle',  hold: '1 – 3 months',   check: 'weekly at close',  trail: 'weekly candle', be1: 'move SL to entry (breakeven)',                        sidewaysCount: 2, sidewaysDesc: '2 consecutive sideways weekly candles (= 2 weeks)',  checkTF: '1M'  },
  '2W':  { candle: '2W candle',      hold: '2 – 6 months',   check: 'every 2 weeks',    trail: '2W candle',     be1: 'move SL to entry — wide TF; be patient',              sidewaysCount: 2, sidewaysDesc: '2 consecutive sideways 2W candles (= 1 month)',      checkTF: '1M'  },
  '3W':  { candle: '3W candle',      hold: '2 – 6 months',   check: 'every 3 weeks',    trail: '3W candle',     be1: 'move SL to entry — wide TF; be patient',              sidewaysCount: 2, sidewaysDesc: '2 consecutive sideways 3W candles (= 6 weeks)',      checkTF: '1M'  },
  '1M':  { candle: 'monthly candle', hold: '3 – 12 months',  check: 'monthly at close', trail: 'monthly candle',be1: 'move SL to entry — macro trade; hold conviction',     sidewaysCount: 2, sidewaysDesc: '2 consecutive sideways monthly candles (= 2 months)', checkTF: 'Quarterly' },
};

function renderTradeManagement(a) {
  const body  = document.getElementById('tradeMgmtBody');
  const dirEl = document.getElementById('tradeMgmtDir');
  const tfEl  = document.getElementById('tradeMgmtTf');
  const logBtn = document.getElementById('logTradeBtn');
  if (!body) return;

  const sig = a.signal || {};
  const tf  = a.timeframe || '1W';

  // ── Check for an open logged trade for this symbol + timeframe ─────────────
  const activeTrade = getTrades().find(t =>
    t.status === 'open' && t.symbol === a.symbol && t.timeframe === tf
  );

  if (activeTrade) {
    // Active trade monitor mode
    dirEl.textContent = activeTrade.direction;
    dirEl.className   = 'trade-mgmt-dir ' + activeTrade.direction.toLowerCase();
    tfEl.textContent  = tf;
    if (logBtn) logBtn.style.display = 'none';
    body.innerHTML = renderActiveTrade(a, activeTrade);
    return;
  }

  // ── No active trade — show fresh signal ────────────────────────────────────
  const dir  = sig.direction || 'NEUTRAL';
  const rule = TF_CLOSE_RULES[tf] || TF_CLOSE_RULES['1W'];

  dirEl.textContent = dir;
  dirEl.className   = 'trade-mgmt-dir ' + dir.toLowerCase();
  tfEl.textContent  = tf;
  if (logBtn) logBtn.style.display = (dir === 'NEUTRAL' || !sig.entry) ? 'none' : '';

  if (dir === 'NEUTRAL' || !sig.entry) {
    body.innerHTML = '<p class="empty">No directional signal — wait for confirmation before entering</p>';
    return;
  }

  const isLong   = dir === 'LONG';
  const entry    = sig.entry;
  const sl       = sig.sl;
  const tps      = sig.tp_targets || [];
  const rr       = sig.rr_ratio;
  const slPct    = sig.sl_pct;
  const tpPcts   = sig.tp_pcts || [];
  const volTier  = sig.vol_tier_label || '';
  const lev      = sig.leverage;

  // Best active flag for this direction
  const matchFlag = (a.flags || []).find(f =>
    f.is_active && f.direction === (isLong ? 'bullish' : 'bearish')
  );

  const p  = fmtPrice;
  const pct = (a, b)    => b ? ((a - b) / b * 100).toFixed(1) + '%' : '';
  const pctHtml = (v, ref, good) => {
    const s = pct(v, ref);
    const cls = good ? 'bull' : 'bear';
    return s ? `<span class="tm-pct ${cls}">${s}</span>` : '';
  };

  // Close-trigger price: whichever hits first (closer to entry wins)
  // For LONG: stop fires when price drops — use the higher of flag_low vs SL
  // For SHORT: stop fires when price rises — use the lower of flag_high vs SL
  const triggerPrice = isLong
    ? (matchFlag ? Math.max(matchFlag.flag_low, sl)  : sl)
    : (matchFlag ? Math.min(matchFlag.flag_high, sl) : sl);

  const flagTarget = matchFlag ? matchFlag.target : null;

  const pctTag = (v, good) => v != null
    ? `<span class="tm-pct ${good ? 'bull' : 'bear'}">${good ? '+' : '-'}${v}%</span>` : '';

  const levelsHTML = `
    <div class="tm-col">
      <div class="tm-section-title">
        Levels
        ${volTier ? `<span class="vol-tier-badge">${volTier}</span>` : ''}
      </div>
      <div class="tm-row">
        <span class="tm-label">Entry</span>
        <span class="tm-val">${p(entry)}</span>
      </div>
      <div class="tm-row">
        <span class="tm-label">Stop Loss</span>
        <span class="tm-val bear">${p(sl)} ${pctTag(slPct, false)}</span>
      </div>
      <div class="tm-divider"></div>
      <div class="tm-row">
        <span class="tm-label">TP 1 <span style="color:var(--muted);font-size:.68rem">— sell 50%</span></span>
        <span class="tm-val bull">${tps[0] != null ? p(tps[0]) : '<span class="muted">N/A</span>'} ${pctTag(tpPcts[0], true)}</span>
      </div>
      <div class="tm-row">
        <span class="tm-label">TP 2 <span style="color:var(--muted);font-size:.68rem">— sell 30%</span></span>
        <span class="tm-val bull">${tps[1] != null ? p(tps[1]) : '<span class="muted">N/A</span>'} ${pctTag(tpPcts[1], true)}</span>
      </div>
      <div class="tm-row">
        <span class="tm-label">TP 3 <span style="color:var(--muted);font-size:.68rem">— sell 20%</span></span>
        <span class="tm-val bull">${tps[2] != null ? p(tps[2]) : '<span class="muted">N/A</span>'} ${pctTag(tpPcts[2], true)}</span>
      </div>
      ${flagTarget ? `
      <div class="tm-row">
        <span class="tm-label">Flag Target</span>
        <span class="tm-val gold">${p(flagTarget)} ${pctHtml(flagTarget, entry, isLong)}</span>
      </div>` : ''}
      ${rr ? `
      <div class="tm-divider"></div>
      <div class="tm-row">
        <span class="tm-label">R / R Ratio</span>
        <span class="tm-val ${rr >= 2 ? 'bull' : rr >= 1.5 ? '' : 'bear'}">${rr} : 1</span>
      </div>` : ''}
      ${lev ? `
      <div class="tm-row">
        <span class="tm-label">Suggested Leverage <span style="color:var(--muted);font-size:.68rem">2% risk</span></span>
        <span class="tm-val ${lev >= 5 ? 'bull' : lev >= 3 ? '' : 'bear'}">${lev}×</span>
      </div>` : ''}
    </div>`;

  const rulesHTML = `
    <div class="tm-col">
      <div class="tm-section-title">Exit Rules</div>
      <div class="tm-rules">
        <div class="tm-rule active">
          <span class="tm-rule-icon">1.</span>
          <span>Hit TP1 → close 50%, ${rule.be1} at <strong>${p(entry)}</strong></span>
        </div>
        <div class="tm-rule active">
          <span class="tm-rule-icon">2.</span>
          <span>Hit TP2 → close 30%, trail remaining SL ${isLong ? 'below each new higher' : 'above each new lower'} <strong>${rule.trail} ${isLong ? 'low' : 'high'}</strong></span>
        </div>
        <div class="tm-rule active">
          <span class="tm-rule-icon">3.</span>
          <span><strong>${rule.candle}</strong> closes ${isLong ? 'below' : 'above'} <strong>${p(triggerPrice)}</strong>${(() => {
              if (!matchFlag) return ' (stop loss)';
              const slIsCloser = isLong ? sl >= matchFlag.flag_low : sl <= matchFlag.flag_high;
              return slIsCloser ? ' (stop loss)' : ' (back inside flag)';
            })()} → full exit</span>
        </div>
        <div class="tm-rule active">
          <span class="tm-rule-icon">4.</span>
          <span>${matchFlag
            ? `Flag ${isLong ? 'breakout' : 'breakdown'} fails after ${matchFlag.consolidation_bars + 3}+ ${tf} bars → re-evaluate, reduce size by 50%`
            : `${rule.sidewaysDesc} with no follow-through → check ${rule.checkTF} chart; if ${rule.checkTF} also sideways or ${isLong ? 'bearish' : 'bullish'} → reduce size by 50% or exit`}</span>
        </div>
        <div class="tm-divider"></div>
        <div class="tm-section-title" style="margin-top:4px">Timing</div>
        <div class="tm-rule active">
          <span class="tm-rule-icon">⏱</span>
          <span>Review position <strong>${rule.check}</strong> — only act on closed ${rule.candle}s</span>
        </div>
        <div class="tm-rule active">
          <span class="tm-rule-icon">📅</span>
          <span>Expected hold: <strong>${rule.hold}</strong></span>
        </div>
        <div class="tm-rule" style="margin-top:6px; font-size:.68rem; color:var(--muted); font-style:italic">
          <span class="tm-rule-icon"></span>
          <span>Never close mid-candle on wicks — wait for the ${rule.candle} to fully close before acting</span>
        </div>
      </div>
    </div>`;

  body.innerHTML = levelsHTML + rulesHTML;
}

/* ─── Flag Patterns ───────────────────────────────────────────────────────── */
// Inline SVG schematic of a flag pattern: pole → descending/ascending channel →
// breakout projection to target, drawn to real price proportions.
function flagSvg(f) {
  const W = 320, H = 130, pad = 14;
  const isBull = f.direction === 'bullish';
  const bars   = Math.max(1, f.consolidation_bars || 6);
  const slope  = (f.slope_pct_per_bar || 0) / 100;
  const ps = f.pole_start_price, pe = f.pole_end_price;
  const fh = f.flag_high, fl = f.flag_low, tg = f.target;
  if ([ps, pe, fh, fl, tg].some(v => v == null || v <= 0)) return '';
  const fhE = fh * (1 + slope * bars);   // channel bounds at flag end
  const flE = fl * (1 + slope * bars);
  const all = [ps, pe, fh, fl, tg, fhE, flE];
  const lo = Math.min(...all), hi = Math.max(...all), rng = (hi - lo) || 1;
  const y = v => pad + (H - 2 * pad) * (1 - (v - lo) / rng);
  const xP0 = pad, xPE = W * 0.30, xFE = W * 0.66, xT = W - pad - 2;
  const col = isBull ? '#22c55e' : '#ef4444';
  const dim = isBull ? 'rgba(34,197,94,.55)' : 'rgba(239,68,68,.55)';
  const brk = isBull ? y(fhE) : y(flE);      // breakout point
  const money = v => '$' + Number(v).toLocaleString('en-US', { maximumFractionDigits: v < 1 ? 5 : 2 });
  const confirmed = f.confirmed;
  return `<svg viewBox="0 0 ${W} ${H}" class="flag-svg" preserveAspectRatio="none" role="img" aria-label="flag pattern">
    <polygon points="${xPE},${y(fh)} ${xFE},${y(fhE)} ${xFE},${y(flE)} ${xPE},${y(fl)}" fill="${dim}" opacity=".12"/>
    <line x1="${xPE}" y1="${y(tg)}" x2="${xT}" y2="${y(tg)}" stroke="${col}" stroke-width="1" opacity=".35" stroke-dasharray="1 4"/>
    <line x1="${xP0}" y1="${y(ps)}" x2="${xPE}" y2="${y(pe)}" stroke="${col}" stroke-width="2.6"/>
    <line x1="${xPE}" y1="${y(fh)}" x2="${xFE}" y2="${y(fhE)}" stroke="${dim}" stroke-width="1.6" stroke-dasharray="5 3"/>
    <line x1="${xPE}" y1="${y(fl)}" x2="${xFE}" y2="${y(flE)}" stroke="${dim}" stroke-width="1.6" stroke-dasharray="5 3"/>
    <line x1="${xFE}" y1="${brk}" x2="${xT}" y2="${y(tg)}" stroke="${col}" stroke-width="${confirmed ? 2.4 : 1.8}" ${confirmed ? '' : 'stroke-dasharray="2 3"'}/>
    <circle cx="${xFE}" cy="${brk}" r="3" fill="${col}"/>
    <text x="${xT}" y="${y(tg) + (isBull ? -4 : 11)}" fill="${col}" font-size="10" font-weight="600" text-anchor="end">🎯 ${money(tg)}</text>
    <text x="${xP0}" y="${H - 3}" fill="var(--muted2,#94a3b8)" font-size="8.5">pole ${isBull ? '+' : ''}${f.pole_pct}%</text>
    <text x="${(xPE + xFE) / 2}" y="${H - 3}" fill="var(--muted2,#94a3b8)" font-size="8.5" text-anchor="middle">flag ${bars} bars</text>
  </svg>`;
}

// Series primitive that marks the trend regime with a translucent band hugging
// the SuperTrend line — green reaching up while bullish, red reaching down while
// bearish. A BAND, not a pane fill: it shows which side of the line the regime
// sits on without washing the candles out. Drawn at the BOTTOM so candles stay
// crisp. Used ONLY on the dedicated structure chart, so the main chart stays
// clean.
class RegimeShade {
  // How far the fade reaches past the SuperTrend line, in px. A band, not a
  // pane fill — the colour marks the side of the line, it doesn't flood it.
  static BAND_PX = 60;
  constructor(chart, series) { this._chart = chart; this._series = series; this._segs = []; }
  setData(segs) { this._segs = segs || []; }
  updateAllViews() {}
  paneViews() {
    const self = this;
    return [{
      zOrder: () => 'bottom',
      renderer: () => ({
        draw: (target) => {
          target.useMediaCoordinateSpace((scope) => {
            const ctx = scope.context;
            const H = scope.mediaSize.height;
            const tx = t => self._chart.timeScale().timeToCoordinate(t);
            const py = p => self._series.priceToCoordinate(p);
            self._segs.forEach(sg => {
              const x0 = tx(sg.t0), x1 = tx(sg.t1);
              if (x0 == null || x1 == null) return;
              const xa = Math.min(x0, x1), w = Math.max(1, Math.abs(x1 - x0));
              const rgb = sg.bullish ? '34,197,94' : '239,68,68';
              // The SuperTrend line is the boundary. A BUY leg fills UPWARD from
              // the line (green above it, line acting as support under price); a
              // SELL leg fills DOWNWARD (red below it, line as resistance over
              // price). Colour is densest right at the line and dissolves away
              // from it, so the line reads as the edge of the regime.
              //
              // The edge follows the line bar by bar rather than sitting at one
              // flat level, so the fill hugs the SuperTrend staircase.
              const pts = (sg.pts || []).map(p => ({ x: tx(p.t), y: py(p.v) }))
                                        .filter(p => p.x != null && p.y != null);
              if (!pts.length) return;

              // Only a BAND hugging the line, not a fill out to the pane edge —
              // enough to read which side the regime is on without washing the
              // candles out. Scales with pane height so it holds on any device.
              const depth = Math.max(28, Math.min(RegimeShade.BAND_PX, H * 0.16));
              const dir   = sg.bullish ? -1 : 1;      // up for green, down for red

              // Stepped polyline along the line, then back along it offset by
              // `depth` — a ribbon that follows the SuperTrend staircase.
              const edge = [];
              pts.forEach((p, i) => {
                if (i) edge.push({ x: p.x, y: pts[i - 1].y });   // step across…
                edge.push({ x: p.x, y: p.y });                   // …then to the new level
              });
              edge.push({ x: xa + w, y: pts[pts.length - 1].y });

              const ys = edge.map(p => p.y);
              const yMin = Math.min(...ys), yMax = Math.max(...ys);
              const gTop = sg.bullish ? yMin - depth : yMin;
              const gBot = sg.bullish ? yMax : yMax + depth;
              const g = ctx.createLinearGradient(0, gTop, 0, Math.max(gBot, gTop + 1));
              if (sg.bullish) {            // densest at the line (bottom), fades up
                g.addColorStop(0, `rgba(${rgb},0)`);
                g.addColorStop(1, `rgba(${rgb},.30)`);
              } else {                      // densest at the line (top), fades down
                g.addColorStop(0, `rgba(${rgb},.30)`);
                g.addColorStop(1, `rgba(${rgb},0)`);
              }

              ctx.save();
              ctx.beginPath();
              ctx.rect(xa, 0, w, H);        // keep the leg inside its own span
              ctx.clip();
              ctx.beginPath();
              ctx.moveTo(edge[0].x, edge[0].y);
              for (let i = 1; i < edge.length; i++) ctx.lineTo(edge[i].x, edge[i].y);
              for (let i = edge.length - 1; i >= 0; i--) {
                ctx.lineTo(edge[i].x, edge[i].y + dir * depth);
              }
              ctx.closePath();
              ctx.fillStyle = g;
              ctx.fill();
              ctx.restore();
            });
          });
        },
      }),
    }];
  }
}

// Collapse a SuperTrend series into contiguous same-regime segments, and pick out
// the FLIP bars — those are the BUY / SELL signals.
function _regimeSegmentsAndFlips(stSeries) {
  const segs = [], flips = [];
  if (!stSeries || !stSeries.length) return { segs, flips };
  const sec = p => Math.floor(p.timestamp / 1000);
  const interval = stSeries.length > 1 ? (sec(stSeries[1]) - sec(stSeries[0])) : 86400;
  let cur = null, prevTrend = null;
  stSeries.forEach(p => {
    const bullish = p.trend === 'bullish';
    const t = sec(p);
    if (prevTrend !== null && bullish !== prevTrend) {
      flips.push({ time: t, bullish, value: +p.value });
    }
    prevTrend = bullish;
    if (!cur || cur.bullish !== bullish) {
      if (cur) segs.push(cur);
      cur = { t0: t, t1: t, bullish, level: +p.value, pts: [{ t, v: +p.value }] };
    } else { cur.t1 = t; cur.level = +p.value; cur.pts.push({ t, v: +p.value }); }
  });
  if (cur) segs.push(cur);
  for (let i = 0; i < segs.length; i++) {
    segs[i].t1 = (i < segs.length - 1) ? segs[i + 1].t0 : segs[i].t1 + interval;
  }
  return { segs, flips };
}

// Dedicated market-structure chart: candles + session boxes + liquidity pools +
// structure high/low + CHoCH/BOS markers. Kept SEPARATE from the main chart so
// these structural levels are readable instead of buried under 18 overlays.
// Which liquidity pools belong on the chart. Pure — candles and pools in,
// pools out, in draw order. Tested in tests/test_liquidity_pool_display.py.
//
// LIVE pools are never filtered. An untouched pool is a target no matter how
// far away it sits, and the distant one is often the whole point: a chart whose
// only live pool is 23% overhead is telling you the nearby liquidity is gone.
//
// SWEPT pools are spent — the stops there have been taken — and left unchecked
// they pile up until their forming pivots age out, which buries the live ones.
// What decides whether one still matters is DISTANCE, not age. A level swept
// thirty bars ago half a percent away still gets traded against; one swept two
// bars ago twenty percent away is noise. A flat "hide after N candles" rule
// filters on the wrong variable: on a real BTC chart it would have kept a level
// 25% away while being just as likely to drop the useful cluster 2% overhead.
//
// So a swept pool is drawn only if it is still inside the current structure
// range, and then only the nearest few.
const SWEPT_POOL_MAX = 3;
const STRUCTURE_WINDOW = 30;

function _visiblePools(pools, rows, max) {
  const all = pools || [];
  const live = all.filter(p => !p.swept);
  const swept = all.filter(p => p.swept);
  if (!swept.length) return live;

  const win = (rows || []).slice(-STRUCTURE_WINDOW);
  if (!win.length) return live;          // no candles to judge against
  const hi = Math.max(...win.map(c => +c.high));
  const lo = Math.min(...win.map(c => +c.low));
  const last = +win[win.length - 1].close;

  const near = swept
    .filter(p => +p.price <= hi && +p.price >= lo)
    .sort((x, y) => Math.abs(+x.price - last) - Math.abs(+y.price - last))
    .slice(0, max == null ? SWEPT_POOL_MAX : max);

  return [...live, ...near];
}

function renderStructureChart(a) {
  const el = document.getElementById('structureChart');
  if (!el) return;
  try { if (S.structChart) { S.structChart.remove(); S.structChart = null; } } catch (_) {}
  el.innerHTML = '';
  // Prefer the deeper structure window so past liquidity is visible.
  const candles = (a && (a.structure_candles || a.candles));
  if (!candles || !candles.length || !window.LightweightCharts) {
    el.innerHTML = '<p class="empty">Chart unavailable</p>';
    return;
  }
  const t = ts => Math.floor(ts / 1000);
  const rows = _withLiveCandle(candles)
    .map(c => ({ time: t(c.timestamp), open: +c.open, high: +c.high, low: +c.low, close: +c.close }))
    .sort((x, y) => x.time - y.time)
    .filter((v, i, arr) => i === 0 || v.time > arr[i - 1].time);
  if (rows.length < 3) { el.innerHTML = '<p class="empty">Not enough candles</p>'; return; }

  const px = rows[rows.length - 1].close;
  const prec = px >= 1000 ? 2 : px >= 1 ? 4 : 6;
  const chart = LightweightCharts.createChart(el, {
    ...CHART_OPTS,
    layout: { ...CHART_OPTS.layout, fontSize: 11 },
    width: el.clientWidth || 320,
    height: 380,
    handleScroll: { mouseWheel: true, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: true },
    handleScale:  { mouseWheel: true, pinch: true, axisPressedMouseMove: true, axisDoubleClickReset: true },
    rightPriceScale: { ...CHART_OPTS.rightPriceScale, entireTextOnly: true, scaleMargins: { top: 0.1, bottom: 0.1 } },
    // Room right of the last candle so its marker text ("② Deviation ✓")
    // is not cut off by the price axis.
    timeScale: { ...CHART_OPTS.timeScale, rightOffset: 8 },
  });
  const cs = chart.addCandlestickSeries({
    upColor: '#10b981', downColor: '#ef4444', borderUpColor: '#10b981',
    borderDownColor: '#ef4444', wickUpColor: '#10b981', wickDownColor: '#ef4444',
    priceFormat: { type: 'price', precision: prec, minMove: Math.pow(10, -prec) },
  });
  cs.setData(rows);

  // Session boxes (intraday only — backend returns [] on daily+).
  const sess = (a.session_ranges || []);
  if (sess.length) {
    const SC = { ASIA: '#38bdf8', LONDON: '#a855f7', US: '#22c55e' };
    const shade = new SessionShade(chart, cs);
    shade.setData(sess.map(b => {
      const c = SC[b.session] || '#94a3b8';
      return { t0: t(b.start_ts), t1: t(b.end_ts), high: +b.high, low: +b.low,
               label: b.session, fill: c + '18', stroke: c + '77' };
    }));
    try { cs.attachPrimitive(shade); } catch (_) {}
  }

  // Range boxes (ranges.py): where price went sideways - "the box" traders
  // draw by hand. The range itself is shaded amber; a finished range is
  // extended faintly to the right so you can see price coming back to it.
  // The box helper draws only at real candle times, so ends snap to candles.
  const rbx = (a.range_boxes || []);
  const _snap = ts => {
    const s = t(ts); let best = rows[0].time;
    for (const r of rows) { if (r.time <= s) best = r.time; else break; }
    return best;
  };
  if (rbx.length) {
    const lastT = rows[rows.length - 1].time;
    const fmtP = v => (+v).toLocaleString('en-US', { maximumSignificantDigits: 6 });
    const data = [];
    rbx.forEach((b, i) => {
      const t0 = _snap(b.start_ts), t1 = _snap(b.end_ts - 1);
      if (!(t1 >= t0)) return;
      const RC = _rangeColor(i), n = _rangeNum(i);
      data.push({ t0, t1, high: +b.top, low: +b.bottom,
                  label: `${n} Range ${fmtP(b.bottom)}–${fmtP(b.top)}`, fill: RC + '1f', stroke: RC });
      if (!b.current && lastT > t1) {
        // After it ended: dashed, named again at its right end so a range
        // that started off-screen can still be told apart.
        data.push({ t0: t1, t1: lastT, high: +b.top, low: +b.bottom, label: '',
                    labelRight: n, fill: RC + '0a', stroke: RC + '88', dash: [4, 3] });
      }
    });
    const rshade = new SessionShade(chart, cs, { top: true, width: 1.5 });
    rshade.setData(data);
    try { cs.attachPrimitive(rshade); } catch (_) {}
  }
  _renderRangeNotes(rbx);

  // Liquidity pools (equal highs/lows = resting stops) — the yellow levels.
  const pools = (a.liquidity_pools || []);
  if (pools.length) {
    // The whole ladder of resting-stop levels. Weight tracks touch count, so the
    // most-defended pools read strongest and weaker ones stay faint.
    // A SWEPT pool is spent liquidity: price already traded through it and
    // took the stops resting there. It stays on the chart because where the
    // stops were is worth seeing — but drawn identically to a live pool it
    // reads as a target that is still ahead, which is the opposite of true.
    // Greyed and labelled, same treatment as a broken trendline below.
    //
    // Which swept levels are worth drawing is _visiblePools' problem.
    _visiblePools(pools, rows).forEach(pl => {
      const strong = (pl.touches || 0) >= 3;
      const swept  = !!pl.swept;
      cs.createPriceLine({
        price: +pl.price,
        color: swept ? '#94a3b8aa' : (strong ? '#eab308' : '#eab30877'),
        lineWidth: swept ? 1 : (strong ? 2 : 1),
        lineStyle: swept ? 2 : (strong ? 0 : 2),
        axisLabelVisible: true,
        title: swept
          ? `Liq swept (${pl.touches}x)`
          : `Liq ${pl.side === 'above' ? '↑' : '↓'} (${pl.touches}x)` });
    });
  } else {
    const eq = a.equal_levels || {};
    [['eqh', 'Liquidity ↑'], ['eql', 'Liquidity ↓']].forEach(([k, title]) => {
      const lv = eq[k];
      if (lv && lv.price) {
        cs.createPriceLine({ price: +lv.price, color: '#eab308', lineWidth: 2, lineStyle: 0,
          axisLabelVisible: true, title: `${title} (${lv.touches || 0}x)` });
      }
    });
  }

  // Rising support trendline(s) — the diagonal floor price keeps defending.
  // Drawn from the deeper structure-window trendline so a support that has been
  // running longer than the main chart's 60 bars still shows. A line with only
  // its two anchor touches is still FORMING and is drawn dashed; three or more
  // touches is an established line and goes solid. A broken one stays on the
  // chart, greyed, because where support failed is worth seeing.
  const _tl = a.structure_trendline || a.trendline || {};
  ['macro', 'local'].forEach(scale => {
    const ln = _tl[scale];
    if (!ln || ln.type !== 'support' || !ln.anchor || !ln.end) return;
    const t0 = t(ln.anchor.timestamp), t1 = t(ln.end.timestamp);
    if (!(t1 > t0)) return;
    const touches = ln.touches || 2;
    const broken  = ln.broken === 'down';
    const forming = touches < 3;
    const color   = broken ? '#94a3b8' : (scale === 'macro' ? '#14b8a6' : '#22c55e');
    chart.addLineSeries({
      color, lineWidth: scale === 'macro' ? 2 : 3,
      lineStyle: broken ? 3 : (forming ? 2 : 0),   // dashed while forming
      priceLineVisible: false, crosshairMarkerVisible: false,
      lastValueVisible: true, autoscaleInfoProvider: () => null,
      title: `${scale === 'macro' ? 'Macro' : 'Local'} support${broken ? ' (broken)' : forming ? ' (forming)' : ''} ${touches}x`,
    }).setData([{ time: t0, value: +ln.anchor.value }, { time: t1, value: +ln.end.value }]);
  });

  // Structure envelope + the level of the last BOS.
  const win = rows.slice(-30);
  const sHi = Math.max(...win.map(c => c.high));
  const sLo = Math.min(...win.map(c => c.low));
  cs.createPriceLine({ price: sHi, color: '#94a3b8aa', lineWidth: 1, lineStyle: 3,
    axisLabelVisible: true, title: 'Structure High' });
  cs.createPriceLine({ price: sLo, color: '#94a3b8aa', lineWidth: 1, lineStyle: 3,
    axisLabelVisible: true, title: 'Structure Low' });

  // Trend regime shading + BUY/SELL flips from SuperTrend.
  // Prefer the deep SuperTrend series — the main chart's is trimmed to 60 bars
  // and would leave the older part of this chart unshaded.
  const _stSeries = (a.structure_supertrend && a.structure_supertrend.length)
    ? a.structure_supertrend
    : ((a.supertrend || {}).series || []);
  const _rowT0 = rows[0].time, _rowT1 = rows[rows.length - 1].time;
  const { segs: _segs, flips: _flips } = _regimeSegmentsAndFlips(_stSeries);
  if (_segs.length) {
    const rs = new RegimeShade(chart, cs);
    rs.setData(_segs);
    try { cs.attachPrimitive(rs); } catch (_) {}

    // The SuperTrend line itself — the boundary the fade hangs off. ONE SERIES
    // PER LEG, each holding only its own points. When the trend flips, that
    // leg's line ends there and the opposite colour starts: the old band has
    // been overtaken and must not run on. Whitespace gaps inside a single
    // two-colour pair did NOT achieve this — the series drew straight through
    // the gap, joining a leg to its next same-colour leg across the flip.
    const _stOpts = { lineWidth: 2, priceLineVisible: false, lastValueVisible: false,
                      crosshairMarkerVisible: false, autoscaleInfoProvider: () => null };
    _segs.forEach(sg => {
      const data = (sg.pts || [])
        .filter(p => p.t >= _rowT0 && p.t <= _rowT1)
        .map(p => ({ time: p.t, value: p.v }));
      if (!data.length) return;
      const line = chart.addLineSeries({ ..._stOpts, color: sg.bullish ? '#22c55e' : '#ef4444' });
      line.setData(data);
    });
  }

  // BUY / SELL are the ones worth spotting instantly, so they alone get the
  // chip treatment: the arrow stays a built-in marker and the label is drawn as
  // a badge. CHoCH and BOS keep the ordinary marker text they always had —
  // badging every event turned the chart into a wall of boxes.
  const markers = [], chips = [];
  const byTime = new Map(rows.map(r => [r.time, r]));

  // BUY / SELL where the trend regime flipped.
  _flips.filter(f => f.time >= _rowT0 && f.time <= _rowT1).forEach(f => {
    const bar = byTime.get(f.time);
    if (!bar) return;
    const bull = f.bullish;
    const color = bull ? '#22c55e' : '#ef4444';
    markers.push({ time: f.time, position: bull ? 'belowBar' : 'aboveBar', color,
                   shape: bull ? 'arrowUp' : 'arrowDown', size: 2 });
    chips.push({ time: f.time, price: bull ? bar.low : bar.high, above: !bull,
                 text: bull ? 'BUY' : 'SELL', color });
  });
  const ch = a.choch || {};
  if (ch.signal === 'bullish' || ch.signal === 'bearish') {
    const bull = ch.signal === 'bullish';
    const ago = ch.candles_ago;
    const idx = (ago != null && rows.length - 1 - ago >= 0) ? rows.length - 1 - ago : rows.length - 1;
    markers.push({ time: rows[idx].time, position: bull ? 'belowBar' : 'aboveBar',
                   color: bull ? '#22c55e' : '#ef4444',
                   shape: bull ? 'arrowUp' : 'arrowDown', text: 'CHoCH' });
  }
  const bos = a.bos_streak || {};
  if (bos.last_ts && bos.direction) {
    const bt = t(bos.last_ts);
    if (byTime.has(bt)) {
      const bull = bos.direction === 'bullish';
      markers.push({ time: bt, position: bull ? 'belowBar' : 'aboveBar',
                     color: bull ? '#22c55e' : '#ef4444', shape: 'circle',
                     text: `BOS ×${bos.count || 1}` });
    }
  }
  // Range events: a confirmed deviation (failed break) or a range break,
  // marked on the candle where it happened.
  rbx.forEach((b, i) => {
    if (!b.event || !b.event_ts) return;
    const et = _snap(b.event_ts + 1);
    const dev = b.event.startsWith('deviation');
    const up = b.event === 'deviation_below' || b.event === 'broke_above';
    const label = dev ? 'Deviation ✓' : (b.event === 'back_inside' ? 'Back in range'
                  : (up ? 'Range break ↑' : 'Range break ↓'));
    // Numbered like its box: which range the event belongs to.
    markers.push({ time: et, position: up ? 'belowBar' : 'aboveBar',
                   color: _rangeColor(i), shape: up ? 'arrowUp' : 'arrowDown',
                   text: `${_rangeNum(i)} ${label}` });
  });
  if (markers.length) cs.setMarkers(markers.sort((x, y) => x.time - y.time));
  if (chips.length) {
    const cl = new ChipLabels(chart, cs);
    cl.setData(chips.sort((x, y) => x.time - y.time));
    try { cs.attachPrimitive(cl); } catch (_) {}
  }

  // ── Fibonacci golden pocket — 0.5 equilibrium / 0.618 / 0.786 ──
  // Moved here from the main chart (which was overcrowded). Same "where does
  // price want to pull back to" read as the liquidity levels above. Amber,
  // brightest on the 0.618 and brighter still when price is inside the zone.
  const fib = a.fib;
  if (fib) {
    const L = fib.levels || {};
    const inZone = fib.in_golden_pocket || fib.in_entry_zone;
    const gold = 'rgba(245,158,11,0.9)', goldDim = 'rgba(245,158,11,0.35)';
    const fibLine = (price, color, title, bold) => {
      if (price == null) return;
      cs.createPriceLine({
        price: +price, color, lineWidth: bold ? 2 : 1, lineStyle: bold ? 0 : 2,
        axisLabelVisible: true, title });
    };
    // Make the golden-pocket line say the buy-vs-sell intent, so it doesn't have
    // to be inferred from which end the levels sit on. An up-leg's pocket is a
    // DISCOUNT (long); a down-leg's is a PREMIUM (short). A `void` leg means
    // price broke the far end — the Fib is invalidated, so claim no side.
    const bias = fib.bias === 'short' ? 'short' : 'long';
    const zoneWord = bias === 'long' ? 'discount' : 'premium';
    const gpTitle = fib.status === 'void'
      ? 'Golden 0.618 · invalidated'
      : `Golden 0.618 · ${zoneWord} (${bias})${inZone ? ' • IN' : ''}`;
    fibLine(L['0.500'], 'rgba(148,163,184,0.55)', 'Fib 0.5', false);
    fibLine(L['0.786'], goldDim, 'Fib 0.786', false);
    fibLine(L['0.618'], gold, gpTitle, true);
  }

  chart.timeScale().fitContent();
  S.structChart = chart;
}

// Dense market-structure status panel — trend, structure and liquidity in one
// table (our native equivalent of a pinned TradingView status widget).
function renderStructurePanel(panel) {
  const el = document.getElementById('structurePanel');
  if (!el) return;
  const rows = (panel && panel.rows) || [];
  if (!rows.length) { el.innerHTML = '<p class="empty">No structure data</p>'; return; }
  el.innerHTML = `<table class="struct-tbl">${rows.map(r => `
    <tr>
      <td class="sp-label">${r.label}</td>
      <td class="sp-val ${r.tone || 'neutral'}">${r.value}</td>
      <td class="sp-detail">${r.detail || ''}</td>
    </tr>`).join('')}</table>`;
}

// Volume confirmation badge for a confirmed breakout. `bv` = {ratio, level} from
// the backend (null when the data source carries no usable volume — then we say
// nothing rather than imply weakness).
function _volTag(bv) {
  if (!bv || bv.ratio == null) return '';
  const m = { strong: ['🔊', 'strong volume', 'vol-strong'],
              normal: ['🔉', 'normal volume', 'vol-normal'],
              weak:   ['🔈', 'weak volume — suspect', 'vol-weak'] }[bv.level]
          || ['🔉', 'volume', 'vol-normal'];
  return ` · <span class="${m[2]}">${m[0]} ${m[1]} (${bv.ratio}× avg)</span>`;
}

// Retest badge for a confirmed breakout. A retest that HOLDS is the highest-
// quality confirmation (broken resistance becoming support); one in progress is
// the level to watch right now.
function _retestTag(rt) {
  if (!rt || !rt.status) return '';
  const m = {
    retesting: ['🔄', 'retesting the level — must hold', 'retest-now'],
    held:      ['✅', 'retest held — breakout validated', 'retest-held'],
    extended:  ['🚀', 'extended — no retest yet', 'retest-ext'],
  }[rt.status];
  if (!m) return '';
  return ` · <span class="${m[2]}" title="${(rt.note || '').replace(/"/g, '')}">${m[0]} ${m[1]}</span>`;
}

// "failed on <date>" trace — which candle invalidated the pattern.
function _failedWhen(ts) {
  if (!ts) return '';
  const d = new Date(+ts);
  if (isNaN(d)) return '';
  return ` · on ${d.toLocaleDateString('en-US', { month: 'short', day: 'numeric' })} candle`;
}

// Two independent textbook dates for a tracked breakout, shown side by side:
//   • target_eta_ts — the measured move is "expected by" roughly the time the
//     pattern took to form (breakout + formation width).
//   • expiry_ts (the apex) — the structure is void if it converges unresolved.
// Neither caps the other; the pattern is held until WHICHEVER COMES FIRST, so
// the earlier date is flagged as when tracking ends.
function _targetWhen(t) {
  const fmt = ms => {
    const d = new Date(+ms);
    if (isNaN(d)) return null;
    // The year only when it isn't this year (a weekly pattern's ETA can be
    // months out: "~May 17" read as this year when it meant 2027).
    const opts = { month: 'short', day: 'numeric' };
    if (d.getFullYear() !== new Date().getFullYear()) opts.year = 'numeric';
    return d.toLocaleDateString('en-US', opts);
  };
  const eta = t.target_eta_ts ? fmt(t.target_eta_ts) : null;
  const apex = t.expiry_ts ? fmt(t.expiry_ts) : null;
  if (eta && apex && eta !== apex) {
    // Earlier of the two ends it — mark it.
    const etaFirst = +t.target_eta_ts <= +t.expiry_ts;
    return etaFirst
      ? ` by ~${eta} · void by ${apex}`
      : ` by ~${eta} · void by ${apex} (whichever first)`;
  }
  if (eta) return ` by ~${eta}`;
  if (apex) return ` · void by ${apex}`;
  return '';
}

// Live warning: the still-open candle is already past the level that would
// kill a pattern. Nothing changes until that candle CLOSES (the detectors
// read closed candles only) - this only says so early.
//   kind 'flag' | 'rev' | 'tri'; returns null when there is nothing to warn.
function _liveRisk(pat, kind) {
  const lc = S.analysis && S.analysis.live_candle;
  if (!pat || !lc || lc.close == null || pat.status === 'failed'
      || pat.status === 'invalidated' || pat.status === 'conflicted') return null;
  if (pat.direction !== 'bullish' && pat.direction !== 'bearish') return null;
  const px = +lc.close, bull = pat.direction === 'bullish';
  let lvl = null, what = '', verb = '';
  if (kind === 'flag') {
    if (pat.confirmed) {
      lvl = bull ? pat.flag_low : pat.flag_high;
      what = bull ? 'the flag low' : 'the flag high'; verb = 'fail';
    } else {
      lvl = bull ? (pat.break_low ?? pat.flag_low) : (pat.break_high ?? pat.flag_high);
      what = bull ? "the flag's lower rail" : "the flag's upper rail"; verb = 'be invalidated';
    }
  } else if (kind === 'rev') {
    if (pat.confirmed) {
      lvl = pat.neckline; what = 'the neckline'; verb = 'fail';
    } else {
      lvl = pat.head_level != null ? pat.head_level : pat.peak_level;
      what = pat.head_level != null ? 'the head' : (bull ? 'the bottoms' : 'the tops');
      verb = 'be invalidated';
    }
  } else if (kind === 'tri' && !pat.confirmed) {
    lvl = bull ? pat.lower_now : pat.upper_now;
    what = bull ? 'the lower rail' : 'the upper rail'; verb = 'be invalidated';
  }
  if (lvl == null || !isFinite(+lvl) || +lvl <= 0) return null;
  const beyond = bull ? px < +lvl : px > +lvl;
  if (!beyond) return null;
  return { px, lvl: +lvl, what, verb, side: bull ? 'below' : 'above',
           pct: Math.abs(px - lvl) / lvl * 100 };
}

function _liveWarn(pat, kind, barMs) {
  const r = _liveRisk(pat, kind);
  if (!r) return '';
  const lc = S.analysis.live_candle;
  const p = v => Number(v).toLocaleString('en-US', { maximumFractionDigits: 4 });
  let when = '';
  if (lc.timestamp && barMs) {
    const d = new Date(+lc.timestamp + barMs);
    if (!isNaN(d)) when = ` (this candle closes ${d.toLocaleString('en-US',
      { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })})`;
  }
  return `<div class="pattern-live-warn">⚠️ <b>Live price $${p(r.px)} is ${r.side} ${r.what}</b>
    ($${p(r.lvl)}, ${r.pct.toFixed(1)}% past it). This pattern will <b>${r.verb}</b> if the
    candle closes here${when}. Until then it still shows as ${pat.confirmed ? 'confirmed' : 'forming'}.</div>`;
}

// ── Pattern track record ─────────────────────────────────────────────────────
// From the pattern-outcomes study (backend/pattern_outcome_study.py, run
// Nov 15 2026): every CONFIRMED breakout the live detectors found on 48 coins
// (4H over 720 days, 1D / 1W over 2000 days), entry at the breakout close,
// stop where the pattern is wrong, at most 50 candles. "Chance" = how often a
// random price path would reach the target before the stop, given where the
// target and stop sit - a pattern only has an edge above that.
// key 'type|tf' -> [breakouts, hit %, chance %, avg R, z]
const PATTERN_RECORD = {
  'bear_flag|4H': [5944, 40.6, 36.4, 0.07, 7.51],
  'bull_flag|4H': [5420, 34.6, 35.7, -0.08, -1.76],
  'bear_flag|1D': [2715, 30.7, 28.4, 0.16, 2.66],
  'bull_flag|1D': [2139, 26.3, 26.1, -0.03, 0.23],
  'triple_top|4H': [1534, 64.7, 59.7, 0.06, 3.98],
  'falling_wedge|4H': [1440, 17.7, 24.1, -0.16, -5.27],
  'triple_bottom|4H': [1358, 59.9, 60.3, -0.03, -0.29],
  'symmetrical_triangle|4H': [1332, 10.8, 17.4, -0.03, -5.47],
  'symmetrical_triangle|1D': [1002, 14.6, 20.2, 0.13, -3.84],
  'double_top|4H': [895, 62.3, 59.5, 0.02, 1.64],
  'rising_wedge|4H': [849, 25.8, 27.7, 0.17, -1.07],
  'falling_wedge|1D': [847, 21.7, 22.5, 0.14, -0.5],
  'double_bottom|4H': [701, 57.1, 60.5, -0.09, -1.82],
  'descending_triangle|4H': [669, 25.6, 31.4, 0.04, -2.71],
  'ascending_triangle|4H': [432, 26.4, 32.9, -0.19, -2.69],
  'double_top|1D': [355, 70.1, 60.7, 0.14, 3.59],
  'rising_wedge|1D': [317, 28.8, 29.2, 0.25, -0.14],
  'bear_flag|1W': [314, 19.9, 33.5, -0.47, -5.28],
  'double_bottom|1D': [301, 61.1, 61.1, -0.01, 0.03],
  'triple_top|1D': [229, 65.0, 60.7, 0.06, 1.32],
  'triple_bottom|1D': [202, 66.7, 61.6, 0.06, 1.5],
  'head_shoulders|4H': [197, 64.8, 55.3, 0.13, 2.18],
  'bull_flag|1W': [171, 28.8, 23.9, 0.36, 1.61],
  'descending_triangle|1D': [143, 29.7, 34.1, 0.07, -0.96],
  'symmetrical_triangle|1W': [132, 22.7, 28.6, 0.21, -1.54],
  'head_shoulders|1D': [119, 50.5, 55.5, -0.09, -0.95],
  'inverse_head_shoulders|4H': [117, 61.8, 59.1, 0.0, 0.54],
  'falling_wedge|1W': [105, 32.6, 16.7, 1.30, 4.27],
  'ascending_triangle|1D': [93, 30.7, 35.8, -0.15, -1.03],
  'inverse_head_shoulders|1D': [79, 50.8, 56.5, -0.12, -0.93],
  'double_bottom|1W': [18, 61.1, 62.6, -0.02, -0.13],
  'rising_wedge|1W': [16, 14.3, 36.8, -0.40, -1.81],
  'double_top|1W': [16, 33.3, 60.0, -0.39, -2.16],
  'inverse_head_shoulders|1W': [7, 83.3, 59.9, 0.37, 1.19],
  'descending_triangle|1W': [5, 0.0, 41.3, -0.78, -1.72],
};
const PATTERN_RECORD_NOTE = 'pattern-outcomes study, Nov 2026 · 48 coins';

// 'worse' = clearly below chance (edge <= -3 pts and z <= -2),
// 'better' = clearly above (edge >= +3, z >= 2), 'few' = under 30 breakouts.
function _patternRecord(type, tf) {
  const r = PATTERN_RECORD[`${type}|${tf}`];
  if (!r) return null;
  const [n, hit, chance, avgR, z] = r;
  const edge = hit - chance;
  const verdict = n < 30 ? 'few'
    : (edge <= -3 && z <= -2) ? 'worse'
    : (edge >= 3 && z >= 2) ? 'better' : 'chance';
  return { n, hit, chance, avgR, z, edge, verdict };
}

// Which patterns count as HIGH CHANCE (shown by default; the rest sit behind
// "show more"): a 1D reversal pattern - the one family that beat the opposite
// trade in two tests (reversal_1d_test, reversal_factors_1d: 55-60% on a
// 1.5 x ATR 1:1 trade) - or a pattern whose track record beat chance.
const TESTED_1D_REVERSALS = ['double_top', 'double_bottom', 'triple_top', 'triple_bottom',
                             'head_shoulders', 'inverse_head_shoulders'];
function _patternChance(pat, kind) {
  if (kind === 'rev' && pat.timeframe === '1D' && TESTED_1D_REVERSALS.includes(pat.type)) return 'high';
  const r = _patternRecord(_recordKey(pat, kind), pat.timeframe);
  if (!r) return 'unknown';
  return r.verdict === 'better' ? 'high' : r.verdict === 'worse' ? 'low' : 'chance';
}

function _showAllPatterns() {
  try { return localStorage.getItem('patterns_show_all') === '1'; } catch (_) { return false; }
}

function _splitByChance(list, kind) {
  const all = (list || []).filter(Boolean);
  if (_showAllPatterns()) return { shown: all, hidden: [] };
  return { shown: all.filter(p => _patternChance(p, kind) === 'high'),
           hidden: all.filter(p => _patternChance(p, kind) !== 'high') };
}

// The "N more hidden" line under a pattern list, with the show / hide toggle.
function _hiddenNote(listId, hiddenCount) {
  const el = document.getElementById(listId);
  if (!el) return;
  const all = _showAllPatterns();
  if (!all && !hiddenCount) return;
  const empty = el.querySelector('p.empty');
  if (empty && !all) empty.textContent = 'No high-chance patterns right now';
  const p = document.createElement('div');
  p.className = 'pattern-hidden-note';
  const b = document.createElement('button');
  b.type = 'button';
  b.className = 'pattern-toggle';
  b.textContent = all ? 'Show only high-chance patterns' : `Show ${hiddenCount} more`;
  b.addEventListener('click', () => {
    try { localStorage.setItem('patterns_show_all', all ? '0' : '1'); } catch (_) {}
    _renderPatternLists();
  });
  p.appendChild(document.createTextNode(all
    ? 'Showing every pattern, including the low-chance ones. '
    : `${hiddenCount} lower-chance pattern${hiddenCount > 1 ? 's' : ''} hidden ` +
      '(about chance, worse than random, or no track record). '));
  p.appendChild(b);
  el.appendChild(p);
}

function _renderPatternLists() {
  const a = S._patArgs;
  if (!a) return;
  const f = _splitByChance(a.flags, 'flag');
  const r = _splitByChance(a.rev, 'rev');
  const t = _splitByChance(a.tri, 'tri');
  renderFlags(f.shown, a.candles, a.signal, a.diag);
  _hiddenNote('flagList', f.hidden.length);
  renderReversals(r.shown, a.candles);
  _hiddenNote('revList', r.hidden.length);
  renderTriangles(t.shown, a.candles);
  _hiddenNote('triList', t.hidden.length);
}

function _recordKey(pat, kind) {
  if (kind === 'flag') return pat.direction === 'bullish' ? 'bull_flag' : 'bear_flag';
  return pat.type || '';
}

function _recordLine(pat, kind) {
  const r = _patternRecord(_recordKey(pat, kind), pat.timeframe);
  // The family-level "Tested edge" note (a different test: 1:1 at 1.5 × the daily
  // range) is hidden when this pattern's OWN record is at chance or worse, so the
  // card never shows "✓ Tested edge" next to "≈ About chance" (owner, Nov 29 2026).
  const ownSaysNo = r && (r.verdict === 'chance' || r.verdict === 'worse');
  const tested = (kind === 'rev' && pat.timeframe === '1D' && TESTED_1D_REVERSALS.includes(pat.type)
                  && !pat.target_reached && pat.status !== 'failed' && !ownSaysNo)
    ? '<div class="pattern-record"><span class="rec-tag rec-better">✓ Tested edge</span> On 1D, ' +
      'trading these patterns won 55–60% in two separate tests (stop and target 1.5 × the daily ' +
      'range, up to 20 days), against 39–45% for the opposite trade. Being paper-tested live now.</div>'
    : '';
  if (!r) return tested;
  const tag = {
    worse:  '<span class="rec-tag rec-worse">⚠ Worse than random</span>',
    better: '<span class="rec-tag rec-better">▲ Beat chance</span>',
    chance: '<span class="rec-tag rec-chance">≈ About chance</span>',
    few:    '<span class="rec-tag rec-chance">Too few cases</span>',
  }[r.verdict];
  const tip = 'Every confirmed breakout of this pattern on this chart, 48 coins, replayed: ' +
    'entry at the breakout close, stop where the pattern is wrong. "Chance" is how often ' +
    'random price moves would reach the target first, given where target and stop sit. ' +
    'Coins move together and the last year was a falling market, so treat small edges with care.';
  return tested + `<div class="pattern-record" title="${tip}">📊 Track record with the pattern's own target (${pat.timeframe}, ` +
    `${r.n.toLocaleString('en-US')} breakouts): hit target <b>${r.hit}%</b> vs ` +
    `${r.chance}% by chance · avg ${r.avgR >= 0 ? '+' : ''}${r.avgR.toFixed(2)}R per trade ${tag}</div>`;
}

function _barMs(candles) {
  const ts = (candles || []).map(c => +c.timestamp).filter(Boolean).sort((a, b) => a - b);
  return ts.length > 1 ? ts[ts.length - 1] - ts[ts.length - 2] : 0;
}

function renderFlags(flags, candles, signal, diagnostics) {
  const el    = document.getElementById('flagList');
  const badge = document.getElementById('flagCount');
  // tear down any charts from the previous render (avoid leaks)
  (S.flagCharts || []).forEach(c => { try { c.remove(); } catch (_) {} });
  S.flagCharts = [];
  const p = (v, d = 4) => Number(v).toLocaleString('en-US', { maximumFractionDigits: d });
  const wantDir = signal?.direction === 'LONG' ? 'bullish'
                : signal?.direction === 'SHORT' ? 'bearish' : null;
  const cts    = (candles || []).map(c => +c.timestamp).filter(Boolean).sort((a, b) => a - b);
  const lastTs = cts.length ? cts[cts.length - 1] : 0;
  const barMs  = cts.length > 1 ? (cts[1] - cts[0]) : 6048e5;
  const ageBars = f => { const e = f.flag_end_ts || f.pole_start_ts || lastTs; return barMs ? (lastTs - e) / barMs : 0; };
  const isFresh = f => f.is_active || ageBars(f) <= (f.consolidation_bars || 6) + 3;

  // Only show LIVE flags — hide resolved / stale patterns that already played out
  // months ago (they were only useful as history and clutter the card otherwise).
  const flagsAll = flags || [];
  flags = flagsAll.filter(isFresh);
  badge.textContent = flags.length;
  if (!flags.length) {
    const hadStale = flagsAll.length > 0;
    // Explain WHY a pattern is absent when the backend rejected a near-miss —
    // e.g. "retraced 80% of the pole (max 62%)" — so an empty card isn't a mystery.
    const diag = (diagnostics || []).filter(d => d && d.message);
    const why = diag.length
      ? `<ul class="flag-why">${diag.map(d =>
          `<li>${d.message.replace(/</g, '&lt;')}</li>`).join('')}</ul>`
      : '';
    el.innerHTML = `<p class="empty">${hadStale ? 'No active flag patterns (older ones already resolved)' : 'No flag patterns detected'}</p>${why}`;
    return;
  }
  // Chart only ONE flag: the direction-aligned one first (so a short shows the
  // bearish flag), then dominant, then strength. All candidates are already live.
  let bestIdx = 0, bestScore = -Infinity;
  flags.forEach((f, i) => {
    let s = (f.dominant ? 1e3 : 0) + (f.strength || 0);
    if (wantDir && f.direction === wantDir) s += 1e4;   // direction alignment
    if (s > bestScore) { bestScore = s; bestIdx = i; }
  });
  const best        = flags[bestIdx];
  const bestAligned = wantDir && best.direction === wantDir;
  // Lifecycle status (from the backend's chronological breakout resolution):
  // confirmed = the breakout candle closed beyond the boundary and is marked on
  // the chart; forming = still consolidating, and it scores ZERO signal points
  // until it breaks — so say what to watch for.
  // The actionable break level is the DIAGONAL rail for a sloped flag (rises for
  // an ascending bear flag, falls for a descending bull flag) and the flat
  // high/low for a neutral one. `break_level` already encodes that per pattern;
  // fall back to the flat boundary for older payloads that predate the field.
  const brkLvl = f => (f.break_level != null ? f.break_level
                      : (f.direction === 'bullish' ? f.flag_high : f.flag_low));
  // If the CURRENT (still-forming) candle is already beyond the rail, say so —
  // it confirms only once it CLOSES there (a candle can poke past then fall back,
  // which is exactly why we wait for the close, not the intrabar touch).
  const _lc = S.analysis && S.analysis.live_candle;
  const _bl = brkLvl(best);
  const _liveBeyond = !best.confirmed && _lc && _lc.close != null &&
    (best.direction === 'bullish' ? +_lc.close > _bl : +_lc.close < _bl);
  const bestStatus = best.confirmed
    ? `✅ breakout confirmed${_volTag(best.breakout_volume)}${_retestTag(best.retest)}`
    : `⏳ forming — awaiting a close ${best.direction === 'bullish' ? 'above' : 'below'} $${p(_bl)}${best.rail_break ? ' (rail)' : ''}`
      + (_liveBeyond ? ` · ⚡ current candle is ${best.direction === 'bullish' ? 'above' : 'below'} the rail — confirms if it CLOSES there`
                     : '');
  const bestNote = (bestAligned
    ? `aligned with the ${signal.direction} signal`
    : (wantDir ? `active pattern · note: your signal is ${signal.direction}` : 'strongest active pattern'))
    + ` · ${bestStatus}`;
  // When the live flag DISAGREES with the trade signal, show both and explain the
  // conflict rather than hiding one side — the market is genuinely mixed here.
  const conflictNote = (wantDir && !bestAligned && signal)
    ? `<div class="flag-conflict">⚠ <b>Mixed signal.</b> The flag structure is <b>${best.direction}</b> (target $${p(best.target)} ${best.direction === 'bullish' ? 'up' : 'down'}), but the current trade signal is <b>${signal.direction}</b> — usually from lower-timeframe weakness. They disagree, so treat the flag as <b>unconfirmed</b>: wait for a decisive ${best.direction === 'bullish' ? 'breakout <b>above</b> the channel to confirm the flag' : 'breakdown <b>below</b> the channel to confirm the flag'}, or a ${signal.direction === 'LONG' ? 'hold above' : 'close below'} the flag zone to confirm the ${signal.direction}.</div>`
    : '';
  el.innerHTML = flags.map((f, idx) => {
    const flagFailed = f.status === 'failed';
    const cls        = f.direction === 'bullish' ? 'bull' : 'bear';
    const domCls     = f.dominant ? ' dominant' : '';
    const isBull     = f.direction === 'bullish';
    const icon       = isBull ? '▲' : '▼';

    // Flag type label includes slope when present
    const slopeWord  = f.flag_slope === 'ascending'  ? ' Ascending'
                     : f.flag_slope === 'descending' ? ' Descending' : '';
    const flagLabel  = `${isBull ? 'Bullish' : 'Bearish'}${slopeWord} Flag`;

    const activeBadge = f.is_active
      ? '<span class="flag-active">Active</span>' : '';
    const domBadge   = f.dominant
      ? '<span class="flag-active" style="background:rgba(245,158,11,.15);color:var(--gold)">Dominant</span>' : '';
    const confirmBadge = flagFailed
      ? '<span class="flag-failed-badge">✕ Failed</span>'
      : f.confirmed
        ? `<span class="flag-confirmed">${f.breakout_dir === 'up' ? '↑' : '↓'} Confirmed</span>` : '';

    const slopeIcon  = f.flag_slope === 'ascending'  ? '↗'
                     : f.flag_slope === 'descending' ? '↘' : '→';
    const slopeCls   = f.flag_slope === 'ascending'  ? 'bull'
                     : f.flag_slope === 'descending' ? 'bear' : '';
    const slopeStat  = f.flag_slope && f.flag_slope !== 'neutral'
      ? `<span class="flag-stat">Channel <span class="${slopeCls}">${slopeIcon} ${f.flag_slope} (${f.slope_pct_per_bar > 0 ? '+' : ''}${f.slope_pct_per_bar}%/bar)</span></span>` : '';

    return `<div class="flag-item ${flagFailed ? 'pattern-failed' : cls + domCls}">
      <div class="flag-top">
        <span class="flag-name ${cls}">${icon} ${flagLabel}</span>
        <span class="flag-tf">${f.timeframe}</span>
        ${activeBadge}${domBadge}${confirmBadge}
      </div>
      <div class="flag-stats">
        <span class="flag-stat">Pole <span>${isBull ? '+' : ''}${f.pole_pct}%</span></span>
        <span class="flag-stat">Retrace <span>${f.retrace_pct}%</span></span>
        <span class="flag-stat">Bars <span>${f.consolidation_bars}</span></span>
        <span class="flag-stat">Strength <span>${f.strength}</span></span>
        ${slopeStat}
      </div>
      <div class="flag-target">${flagFailed
        ? `❌ FAILED${f.failure_reason ? ` — ${f.failure_reason}` : ''}${_failedWhen(f.failed_ts)}`
        : `Target: <span>$${p(f.target)}</span>`}
        &nbsp;·&nbsp; Flag zone $${p(f.flag_low)} – $${p(f.flag_high)}
        ${f.rail_break ? `&nbsp;·&nbsp; Break ${isBull ? 'above' : 'below'} <span>$${p(brkLvl(f))}</span> <span class="flag-rail-tag">rail</span>` : ''}
      </div>
      ${_liveWarn(f, 'flag', _barMs(candles))}
      ${_recordLine(f, 'flag')}
      ${idx === bestIdx ? `<div class="flag-chart-cap">📊 ${isBull ? 'Bullish' : 'Bearish'}${slopeWord} Flag · ${bestNote}</div>
      ${conflictNote}
      <div class="flag-chart" id="flagChart_${idx}"></div>` : ''}
    </div>`;
  }).join('');

  // One clear candlestick chart for the best flag only. Overlay the trade's
  // Entry/Stop ONLY when the flag AGREES with the trade direction — a bullish
  // flag (target up) with a short's Stop/Entry (levels down) on the same chart
  // is contradictory, so drop them when they disagree.
  const overlaySignal = (!wantDir || bestAligned) ? signal : null;
  renderFlagCharts([flags[bestIdx]], candles, [bestIdx], overlaySignal);
}

// Reversal patterns (Double Top/Bottom, Head & Shoulders) — a compact list that
// mirrors the flag card's lifecycle language: forming → confirmed → invalidated.
function renderReversals(patterns, candles) {
  const el    = document.getElementById('revList');
  const badge = document.getElementById('revCount');
  if (!el || !badge) return;
  const p = (v, d = 4) => Number(v).toLocaleString('en-US', { maximumFractionDigits: d });
  const list = (patterns || []).filter(Boolean);
  badge.textContent = list.length;
  if (!list.length) {
    (S.revCharts || []).forEach(c => { try { c.remove(); } catch (_) {} });
    S.revCharts = [];
    el.innerHTML = '<p class="empty">No reversal patterns detected</p>';
    return;
  }
  el.innerHTML = list.map((r, idx) => {
    const isBull = r.direction === 'bullish';
    const cls    = isBull ? 'bull' : 'bear';
    const icon   = isBull ? '▲' : '▼';
    const revFailed = r.status === 'failed';
    const revHit = !revFailed && r.target_reached;
    const statusTxt = revFailed
      ? `❌ FAILED${r.failure_reason ? ` — ${r.failure_reason}` : ''}${_failedWhen(r.failed_ts)}`
      : revHit
        ? `🎯 TARGET REACHED${_failedWhen(r.target_hit_ts)} — the measured move to $${p(r.target)} has ` +
          `played out; this pattern is no longer a live setup`
      : r.confirmed
        ? `✅ confirmed — closed ${isBull ? 'above' : 'below'} the neckline${_volTag(r.breakout_volume)}${_retestTag(r.retest)}`
        : `⏳ forming — awaiting a close ${isBull ? 'above' : 'below'} $${p(r.neckline)}`;
    const anchorLbl = r.head_level != null ? 'Head' : 'Peaks';
    const anchorVal = r.head_level != null ? r.head_level : r.peak_level;
    return `<div class="flag-item ${revFailed ? 'pattern-failed' : cls}">
      <div class="flag-top">
        <span class="flag-name ${revFailed ? '' : cls}">${icon} ${r.label}</span>
        <span class="flag-tf">${r.timeframe}</span>
        ${revFailed ? '<span class="flag-failed-badge">✕ Failed</span>'
          : revHit ? '<span class="flag-confirmed">🎯 Target hit</span>'
          : r.confirmed ? `<span class="flag-confirmed">${isBull ? '↑' : '↓'} Confirmed</span>`
                        : '<span class="flag-active">Forming</span>'}
      </div>
      <div class="flag-stats">
        <span class="flag-stat">${anchorLbl} <span>$${p(anchorVal)}</span></span>
        <span class="flag-stat">Neckline <span>$${p(r.neckline)}</span></span>
        <span class="flag-stat">Height <span>${r.height_pct}%</span></span>
      </div>
      <div class="flag-target">Target: <span>$${p(r.target)}</span>
        &nbsp;·&nbsp; ${statusTxt}
      </div>
      ${_liveWarn(r, 'rev', _barMs(candles))}
      ${_recordLine(r, 'rev')}
      <div class="pattern-chart" id="revChart_${idx}"></div>
    </div>`;
  }).join('');
  renderPatternMiniCharts(list, candles, 'rev', 'revCharts');
}

// Triangles & Wedges (converging-trendline patterns) — same compact card style.
function renderTriangles(patterns, candles) {
  const el    = document.getElementById('triList');
  const badge = document.getElementById('triCount');
  if (!el || !badge) return;
  const p = (v, d = 4) => v == null ? '—' : Number(v).toLocaleString('en-US', { maximumFractionDigits: d });
  const list = (patterns || []).filter(Boolean);
  badge.textContent = list.length;
  if (!list.length) {
    (S.triCharts || []).forEach(c => { try { c.remove(); } catch (_) {} });
    S.triCharts = [];
    el.innerHTML = '<p class="empty">No triangle/wedge patterns detected</p>';
    return;
  }
  el.innerHTML = list.map((t, idx) => {
    const dir  = t.direction;                         // bullish | bearish | neutral
    const cls  = dir === 'bullish' ? 'bull' : dir === 'bearish' ? 'bear' : '';
    const icon = dir === 'bullish' ? '▲' : dir === 'bearish' ? '▼' : '◆';
    // A wedge broken the wrong way is INVALIDATED — it never confirmed in the
    // direction it was drawn for. Same treatment as a failed breakout, because
    // both are "this is over"; only the wording differs.
    const isVoid   = t.status === 'invalidated';
    // Two fits of the same candles confirmed in opposite directions. Showing
    // both as confident contradictions is worse than saying the chart is
    // unreadable, which is itself a tradeable fact — stand aside.
    const isClash  = t.status === 'conflicted';
    const isFailed = t.status === 'failed' || isVoid || isClash;
    // A tracked breakout that reached its measured-move target — the happy exit.
    const isHit    = t.status === 'target_hit' || t.target_reached;
    const statusTxt = isClash
      ? `⚠️ AMBIGUOUS — a ${t.conflict?.label || 'competing structure'} on the same candles ` +
        `broke ${t.conflict?.breakout_dir === 'up' ? 'up' : 'down'}. The structure has not ` +
        `resolved, so this is not a signal either way`
      : isHit
      ? `🎯 TARGET REACHED — the measured move to $${p(t.target)} played out`
      : isFailed
      ? `❌ ${isVoid ? 'INVALIDATED' : 'FAILED'}${t.failure_reason ? ` — ${t.failure_reason}` : ''}${_failedWhen(t.failed_ts)}`
      : t.confirmed
        ? `✅ confirmed — broke ${t.breakout_dir === 'up' ? 'up' : 'down'}${_volTag(t.breakout_volume)}${_retestTag(t.retest)}` +
          `${t.tracked ? ' · tracked until target or invalidation' : ''}` +
          (t.back_inside
            ? `<br><span class="pattern-back-inside">⚠️ back inside — price is ${t.breakout_dir === 'up' ? 'below' : 'above'} ` +
              `the $${p(t.break_level)} it broke; the breakout is being tested. The track record was measured ` +
              `from the breakout close, not from here</span>`
            : '')
        // A single close through the WRONG rail that was reclaimed is a spring
        // (below support) or an upthrust (above resistance) — a stop-run, and
        // classically a point FOR the pattern rather than against it.
        : t.sweep
          ? `⚡ ${t.sweep.type === 'spring' ? 'SPRING' : 'UPTHRUST'} — price swept ` +
            `${t.sweep.type === 'spring' ? 'below' : 'above'} ${p(t.sweep.level)} and reclaimed it; ` +
            `the rail held and stops went with it`
        : dir === 'neutral'
          ? '⏳ forming — awaiting a break either way'
          : `⏳ forming — awaiting a ${dir === 'bullish' ? 'break above' : 'break below'} the rail`;
    // No target on an ambiguous or ended structure — a measured move nobody
    // should act on reads as a price forecast.
    const tgt = (t.target != null && !isFailed && !isHit)
      ? `Target: <span>$${p(t.target)}</span>${_targetWhen(t)} &nbsp;·&nbsp; ` : '';
    return `<div class="flag-item ${isFailed ? 'pattern-failed' : (isHit ? 'bull' : cls)}">
      <div class="flag-top">
        <span class="flag-name ${isFailed ? '' : cls}">${icon} ${t.label}</span>
        <span class="flag-tf">${t.timeframe}</span>
        ${isFailed ? `<span class="flag-failed-badge">${isClash ? '⚠ Ambiguous' : `✕ ${isVoid ? 'Invalidated' : 'Failed'}`}</span>`
          : isHit ? '<span class="flag-confirmed">🎯 Target hit</span>'
          : t.confirmed ? `<span class="flag-confirmed">${t.breakout_dir === 'up' ? '↑' : '↓'} Confirmed</span>`
          : t.sweep ? `<span class="flag-confirmed">⚡ ${t.sweep.type === 'spring' ? 'Spring' : 'Upthrust'}</span>`
                        : '<span class="flag-active">Forming</span>'}
      </div>
      <div class="flag-stats">
        <span class="flag-stat">Upper <span>$${p(t.upper_now)}</span></span>
        <span class="flag-stat">Lower <span>$${p(t.lower_now)}</span></span>
        <span class="flag-stat">Converged <span>${t.converge_pct}%</span></span>
      </div>
      <div class="flag-target">${tgt}${statusTxt}</div>
      ${_liveWarn(t, 'tri', _barMs(candles))}
      ${_recordLine(t, 'tri')}
      <div class="pattern-chart" id="triChart_${idx}"></div>
    </div>`;
  }).join('');
  renderPatternMiniCharts(list, candles, 'tri', 'triCharts');
}

// Draw ONE pattern's own mini candlestick chart in `el`: the token's candles over
// the pattern window, with the structure overlaid — a neckline + labelled pivots
// for a reversal, or the two converging rails for a triangle/wedge — plus the
// measured-move target line. Kept OFF the main chart so it never overcrowds it.
// Returns the chart handle (for teardown) or null.
function drawPatternMiniChart(el, pat, rows, interval) {
  if (!el || !window.LightweightCharts || !rows || rows.length < 3) {
    if (el) el.innerHTML = '<p class="empty" style="padding:8px 0">Chart unavailable</p>';
    return null;
  }
  const t   = ts => Math.floor(ts / 1000);
  const dir = pat.direction;
  const col = dir === 'bullish' ? '#22c55e' : dir === 'bearish' ? '#ef4444' : '#94a3b8';
  const uniq = arr => arr.filter((v, i, a) => i === 0 || v.time > a[i - 1].time);

  const anchorTs = pat.upper_line ? t(pat.upper_line[0].timestamp)
                 : (pat.points && pat.points.length ? t(pat.points[0].timestamp) : rows[0].time);
  const lastRowT = rows[rows.length - 1].time;
  const win = rows.filter(c => c.time >= anchorTs - 2 * interval && c.time <= lastRowT);
  if (win.length < 3) {
    el.innerHTML = '<p class="empty" style="padding:8px 0">Pattern extends beyond the chart window</p>';
    return null;
  }
  const prec = (pat.target != null && pat.target < 1) ? 5 : 2;

  const chart = LightweightCharts.createChart(el, {
    ...CHART_OPTS,
    layout: { ...CHART_OPTS.layout, fontSize: 11 },
    width: el.clientWidth || 320,
    height: 300,
    handleScroll: { mouseWheel: true, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: true },
    handleScale:  { mouseWheel: true, pinch: true, axisPressedMouseMove: true, axisDoubleClickReset: true },
    rightPriceScale: { ...CHART_OPTS.rightPriceScale, entireTextOnly: true, scaleMargins: { top: 0.12, bottom: 0.12 } },
  });
  const cs = chart.addCandlestickSeries({
    upColor: '#10b981', downColor: '#ef4444', borderUpColor: '#10b981',
    borderDownColor: '#ef4444', wickUpColor: '#10b981', wickDownColor: '#ef4444',
    priceFormat: { type: 'price', precision: prec, minMove: prec === 5 ? 0.00001 : 0.01 },
  });
  cs.setData(win);
  const ov = { priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false, autoscaleInfoProvider: () => null };
  const markers = [];

  if (pat.upper_line && pat.lower_line) {                       // triangle / wedge — two rails
    // Extend each rail FORWARD along its slope to the current candle so the
    // channel covers the most recent bars (otherwise the last few candles sit
    // outside the drawn lines).
    const extend = (arr) => {
      const p0 = arr[0], p1 = arr[arr.length - 1];
      const t0 = t(p0.timestamp), t1 = t(p1.timestamp), v0 = +p0.price, v1 = +p1.price;
      if (t1 <= t0 || lastRowT <= t1) return uniq(arr.map(p => ({ time: t(p.timestamp), value: +p.price })));
      const slope = (v1 - v0) / (t1 - t0);
      return [{ time: t0, value: v0 }, { time: lastRowT, value: v0 + slope * (lastRowT - t0) }];
    };
    chart.addLineSeries({ ...ov, color: col, lineWidth: 2, lineStyle: 2 }).setData(extend(pat.upper_line));
    chart.addLineSeries({ ...ov, color: col, lineWidth: 2, lineStyle: 2 }).setData(extend(pat.lower_line));
  } else if (pat.neckline != null) {                            // reversal — neckline + pivots
    const nlStart = pat.points && pat.points.length ? t(pat.points[0].timestamp) : win[0].time;
    if (nlStart < lastRowT) {
      chart.addLineSeries({ ...ov, color: col, lineWidth: 2, lineStyle: 2 })
        .setData([{ time: nlStart, value: +pat.neckline }, { time: lastRowT, value: +pat.neckline }]);
    }
    if (pat.points && pat.points.length) {
      const LBL = { left_shoulder: 'LS', head: 'H', right_shoulder: 'RS',
                    peak1: '1', peak2: '2', trough1: '1', trough2: '2' };
      const isTop = dir === 'bearish';
      const pts = uniq(pat.points.filter(p => p.role !== 'neckline')
                                 .map(p => ({ ...p, time: t(p.timestamp) }))
                                 .sort((a, b) => a.time - b.time));
      // Tops / bottoms are numbered in time order (a triple shows 1, 2, 3).
      let k = 0;
      pts.forEach(p => markers.push({
        time: p.time, position: isTop ? 'aboveBar' : 'belowBar',
        color: col, shape: 'circle',
        text: /^(peak|trough)\d$/.test(p.role) ? String(++k) : (LBL[p.role] || ''),
      }));
    }
  }

  // Mark the still-forming (live) candle so it's clear which bar is unclosed.
  const _liveC = S.analysis && S.analysis.live_candle;
  if (_liveC && _liveC.timestamp) {
    const _lt = t(_liveC.timestamp);
    if (win.some(c => c.time === _lt)) {
      markers.push({ time: _lt, position: 'aboveBar', color: '#eab308', shape: 'arrowDown', text: 'LIVE' });
    }
  }
  if (markers.length) cs.setMarkers(markers.sort((a, b) => a.time - b.time));

  // Target line — included in autoscale (own last-value label) so it stays visible.
  if (pat.target != null && anchorTs < lastRowT) {
    chart.addLineSeries({ priceLineVisible: false, lastValueVisible: true, crosshairMarkerVisible: false,
      color: col, lineWidth: 1, lineStyle: 1 })
      .setData([{ time: anchorTs, value: +pat.target }, { time: lastRowT, value: +pat.target }]);
  }

  chart.timeScale().fitContent();
  return chart;
}

// Append the live/forming candle so the mini-charts show TODAY's candle too —
// the analysis `candles` are closed-only (for signal integrity), but the chart
// should still display the in-progress bar like an exchange does.
function _withLiveCandle(candles) {
  const lc = S.analysis && S.analysis.live_candle;
  return (lc && lc.timestamp) ? candles.concat([lc]) : candles;
}

// Build the candle rows once and draw a mini chart for EACH pattern into its
// card container (id = `${prefix}Chart_${idx}`). Charts tracked in `bucket` for
// teardown on the next render.
function renderPatternMiniCharts(patterns, candles, prefix, bucket) {
  (S[bucket] || []).forEach(c => { try { c.remove(); } catch (_) {} });
  S[bucket] = [];
  const list = (patterns || []).filter(Boolean);
  if (!list.length || !candles || !candles.length || !window.LightweightCharts) return;
  const rows = _withLiveCandle(candles)
    .map(c => ({ time: Math.floor(c.timestamp / 1000), open: +c.open, high: +c.high, low: +c.low, close: +c.close }))
    .sort((a, b) => a.time - b.time)
    .filter((v, i, a) => i === 0 || v.time > a[i - 1].time);
  const interval = rows.length > 1 ? (rows[1].time - rows[0].time) : 604800;
  list.forEach((pat, idx) => {
    const el = document.getElementById(`${prefix}Chart_${idx}`);
    if (!el) return;
    const chart = drawPatternMiniChart(el, pat, rows, interval);
    if (chart) S[bucket].push(chart);
  });
}

// Series primitive that shades trading-session ranges (Asia / London / US) as
// translucent boxes behind the candles — the session high/low band over the
// hours that session was open. Intraday timeframes only.
// ── Bold label chips ────────────────────────────────────────────────────────
// Thin coloured text on a candle chart is hard to read at a glance. These draw
// the label as a rounded, bold-white-on-colour box instead. Reserved for BUY /
// SELL — the two events worth spotting instantly. Everything else keeps plain
// marker text, since badging every event just crowds the chart.
const CHIP_FONT   = '800 12px ui-sans-serif, -apple-system, system-ui, sans-serif';
const CHIP_H      = 22;   // tall enough to read over candles, not so tall it hides them
const CHIP_PAD_X  = 9;    // per side
const CHIP_BORDER = 2;    // heavy rim so the box holds its edge against wicks
const CHIP_FILL_ALPHA = 0.62;   // candles stay visible through the box

// #rgb / #rrggbb (with or without a trailing alpha pair) → rgba() at `a`.
// Anything already in a functional form is returned untouched.
function _rgba(color, a) {
  const m = /^#([0-9a-f]{3,8})$/i.exec(String(color || '').trim());
  if (!m) return color;
  let h = m[1];
  if (h.length === 3 || h.length === 4) h = h.slice(0, 3).split('').map(c => c + c).join('');
  h = h.slice(0, 6);
  if (h.length !== 6) return color;
  const n = parseInt(h, 16);
  return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${a})`;
}

function _chipSize(ctx, text) {
  ctx.font = CHIP_FONT;
  return { w: Math.ceil(ctx.measureText(text).width) + CHIP_PAD_X * 2, h: CHIP_H };
}

function _drawChipAt(ctx, text, bx, by, bg) {
  const { w, h } = _chipSize(ctx, text);
  const r = 4;
  ctx.beginPath();
  ctx.moveTo(bx + r, by);
  ctx.arcTo(bx + w, by,     bx + w, by + h, r);
  ctx.arcTo(bx + w, by + h, bx,     by + h, r);
  ctx.arcTo(bx,     by + h, bx,     by,     r);
  ctx.arcTo(bx,     by,     bx + w, by,     r);
  ctx.closePath();
  // Translucent fill so a chip sitting over candles lets them read through
  // instead of blanking them out, with a SOLID rim in the same colour to hold
  // the box's edge — transparency alone would let it dissolve into the chart.
  ctx.fillStyle = _rgba(bg, CHIP_FILL_ALPHA);
  ctx.fill();
  ctx.strokeStyle = bg;
  ctx.lineWidth = CHIP_BORDER;
  ctx.stroke();
  const ta = ctx.textAlign, tb = ctx.textBaseline;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.font = CHIP_FONT;
  // Dark halo under the glyphs — with a see-through fill the wording would
  // otherwise have to compete with whatever candle is behind it.
  ctx.lineWidth = 3;
  ctx.strokeStyle = 'rgba(0,0,0,.6)';
  ctx.strokeText(text, bx + w / 2, by + h / 2 + 0.5);
  ctx.fillStyle = '#fff';
  ctx.fillText(text, bx + w / 2, by + h / 2 + 0.5);
  ctx.textAlign = ta;
  ctx.textBaseline = tb;
}

// Series primitive drawing the chips, anchored to a bar and pushed clear of it.
// Chips that would land on top of each other stack outward instead of
// overprinting — several events often share one bar.
class ChipLabels {
  static GAP = 6;
  constructor(chart, series) { this._chart = chart; this._series = series; this._chips = []; }
  setData(chips) { this._chips = chips || []; }
  updateAllViews() {}
  paneViews() {
    const self = this;
    return [{
      zOrder: () => 'top',
      renderer: () => ({
        draw: (target) => {
          target.useMediaCoordinateSpace((scope) => {
            const ctx = scope.context;
            const H = scope.mediaSize.height, W = scope.mediaSize.width;
            const tx = t => self._chart.timeScale().timeToCoordinate(t);
            const py = p => self._series.priceToCoordinate(p);
            const placed = [];
            const hits = (a, b) => a.x < b.x + b.w && a.x + a.w > b.x &&
                                   a.y < b.y + b.h && a.y + a.h > b.y;
            self._chips.forEach(c => {
              const x = tx(c.time), yAnchor = py(c.price);
              if (x == null || yAnchor == null) return;
              const { w, h } = _chipSize(ctx, c.text);
              let bx = Math.round(x - w / 2);
              bx = Math.max(1, Math.min(bx, W - w - 1));   // keep on screen
              let by = c.above ? yAnchor - ChipLabels.GAP - h : yAnchor + ChipLabels.GAP;
              let box = { x: bx, y: by, w, h };
              let guard = 0;
              while (placed.some(p => hits(box, p)) && guard++ < 12) {
                by += (c.above ? -1 : 1) * (h + 3);
                box = { x: bx, y: by, w, h };
              }
              box.y = Math.max(1, Math.min(box.y, H - h - 1));
              placed.push(box);
              _drawChipAt(ctx, c.text, box.x, box.y, c.color);
            });
          });
        },
      }),
    }];
  }
}

class SessionShade {
  // opts.top: draw over the candles (range boxes, which cover the bodies
  // and would be hidden underneath); opts.width: border width.
  constructor(chart, series, opts) {
    this._chart = chart; this._series = series; this._boxes = []; this._opts = opts || {};
  }
  setData(boxes) { this._boxes = boxes || []; }
  updateAllViews() {}
  paneViews() {
    const self = this;
    return [{
      zOrder: () => (self._opts.top ? 'top' : 'bottom'),
      renderer: () => ({
        draw: (target) => {
          target.useMediaCoordinateSpace((scope) => {
            const ctx = scope.context;
            const px = p => self._series.priceToCoordinate(p);
            const tx = t => self._chart.timeScale().timeToCoordinate(t);
            const top = !!self._opts.top;
            self._boxes.forEach(b => {
              const x0 = tx(b.t0), x1 = tx(b.t1);
              const y0 = px(b.high), y1 = px(b.low);
              if (x0 == null || x1 == null || y0 == null || y1 == null) return;
              const w = Math.max(1, Math.abs(x1 - x0));
              ctx.fillStyle = b.fill;
              ctx.fillRect(Math.min(x0, x1), Math.min(y0, y1), w, Math.abs(y1 - y0));
              ctx.strokeStyle = b.stroke;
              ctx.lineWidth = self._opts.width || 1;
              ctx.setLineDash(b.dash || []);
              ctx.strokeRect(Math.min(x0, x1), Math.min(y0, y1), w, Math.abs(y1 - y0));
              ctx.setLineDash([]);
              ctx.fillStyle = b.stroke;
              ctx.font = top ? 'bold 10px sans-serif' : '9px sans-serif';
              const ly = top ? Math.min(y0, y1) - 4 : Math.min(y0, y1) + 10;
              if (b.labelRight) {
                const tw = ctx.measureText(b.labelRight).width;
                ctx.fillText(b.labelRight, Math.max(x0, x1) - tw - 3, ly);
              }
              if (!b.label) return;
              // Range labels sit just above the box, clear of the candles,
              // and stay on screen when the box starts left of the view.
              ctx.fillText(b.label, Math.max(Math.min(x0, x1), 0) + 3, ly);
            });
          });
        },
      }),
    }];
  }
}

// Series primitive (lightweight-charts v4) that shades the flag chart: a
// translucent fill for the channel band (the quad between the two rails) and
// translucent horizontal risk/reward zones (Entry→Target green, Entry→Stop red).
// Drawn on top with low alpha so it tints the candles without hiding them.
class FlagShade {
  constructor(chart, series, data) { this._chart = chart; this._series = series; this._data = data; }
  updateAllViews() {}
  paneViews() {
    const self = this;
    return [{
      zOrder: () => 'top',
      renderer: () => ({
        draw: (target) => {
          target.useMediaCoordinateSpace((scope) => {
            const ctx = scope.context;
            const W   = scope.mediaSize.width;
            const px  = p => self._series.priceToCoordinate(p);
            const tx  = t => self._chart.timeScale().timeToCoordinate(t);
            // full-width horizontal zones (risk / reward)
            (self._data.zones || []).forEach(z => {
              const y1 = px(z.p1), y2 = px(z.p2);
              if (y1 == null || y2 == null) return;
              ctx.fillStyle = z.color;
              ctx.fillRect(0, Math.min(y1, y2), W, Math.abs(y2 - y1));
            });
            // channel band: quad between the up-rail and lo-rail endpoints
            const b = self._data.band;
            if (b) {
              const pts = [b.up[0], b.up[1], b.lo[1], b.lo[0]]
                .map(p => ({ x: tx(p.time), y: px(p.value) }));
              if (pts.every(p => p.x != null && p.y != null)) {
                ctx.beginPath();
                ctx.moveTo(pts[0].x, pts[0].y);
                for (let i = 1; i < pts.length; i++) ctx.lineTo(pts[i].x, pts[i].y);
                ctx.closePath();
                ctx.fillStyle = b.color;
                ctx.fill();
              }
            }
          });
        },
      }),
    }];
  }
}

// One clear candlestick chart for the best flag: the token's actual candles over
// the pole→flag window, with the pole line, the flag channel, and labelled price
// lines for the target and the flag zone. `idxList[k]` is the DOM container index
// for `flagList[k]`.
function renderFlagCharts(flagList, candles, idxList, signal) {
  if (!candles?.length || !window.LightweightCharts) {
    flagList.forEach((f, k) => {
      const el = document.getElementById(`flagChart_${idxList[k]}`);
      if (el) el.innerHTML = flagSvg(f);
    });
    return;
  }
  const rows = _withLiveCandle(candles)
    .map(c => ({ time: Math.floor(c.timestamp / 1000), open: +c.open, high: +c.high, low: +c.low, close: +c.close }))
    .sort((a, b) => a.time - b.time)
    .filter((v, i, a) => i === 0 || v.time > a[i - 1].time);
  const interval = rows.length > 1 ? (rows[1].time - rows[0].time) : 604800;
  const money = v => '$' + Number(v).toLocaleString('en-US', { maximumFractionDigits: v < 1 ? 5 : 2 });

  flagList.forEach((f, k) => {
    const el = document.getElementById(`flagChart_${idxList[k]}`);
    if (!el) return;
    const isBull = f.direction === 'bullish';
    const col    = isBull ? '#22c55e' : '#ef4444';
    let   bandData = null;            // channel-band geometry for the FlagShade primitive
    const zones    = [];             // risk/reward horizontal shading
    const bars   = Math.max(1, f.consolidation_bars || 6);
    const poleStart = Math.floor((f.pole_start_ts || 0) / 1000);
    const flagEnd   = Math.floor((f.flag_end_ts || 0) / 1000);
    const flagStart = flagEnd - bars * interval;

    // Zoom TIGHTLY to the pattern: a bar before the pole through a few bars past
    // the flag/breakout — never the whole history (which buries a stale pattern
    // under months of unrelated candles). projBars leaves room for the breakout.
    const lastRowT = rows[rows.length - 1].time;
    const projBars = Math.max(3, Math.round((f.consolidation_bars || 6) * 0.6));
    const startT = (poleStart || rows[0].time) - 1 * interval;
    // A LIVE flag (not failed) runs to today's candle, so the chart shows what
    // price did after the breakout instead of freezing a few bars past the
    // flag. Capped: a flag more than FLAG_LIVE_MAX_BARS old keeps the tight view.
    const tightEnd = Math.min(lastRowT, (flagEnd || lastRowT) + projBars * interval);
    const liveFlag = f.status !== 'failed' && flagEnd
      && (lastRowT - flagEnd) <= FLAG_LIVE_MAX_BARS * interval;
    const endT   = liveFlag ? lastRowT : tightEnd;
    const win = rows.filter(c => c.time >= startT && c.time <= endT);
    if (win.length < 3) { el.innerHTML = flagSvg(f); return; }
    // Entry/Stop belong to the CURRENT candle — only overlay them if this window
    // actually reaches the present, else they'd float disconnected from an old flag.
    const showsCurrent = endT >= lastRowT - interval;

    const chart = LightweightCharts.createChart(el, {
      ...CHART_OPTS,
      layout: { ...CHART_OPTS.layout, fontSize: 11 },
      width: el.clientWidth || 320,
      height: 440,
      // Let the user pan/zoom this chart (drag to move, pinch/wheel to zoom,
      // drag the price axis to scale vertically). It still opens fitted to the
      // pattern via fitContent() below.
      handleScroll: { mouseWheel: true, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: true },
      handleScale:  { mouseWheel: true, pinch: true, axisPressedMouseMove: true, axisDoubleClickReset: true },
      rightPriceScale: { ...CHART_OPTS.rightPriceScale, entireTextOnly: true, scaleMargins: { top: 0.12, bottom: 0.12 } },
    });
    const cs = chart.addCandlestickSeries({
      upColor: '#10b981', downColor: '#ef4444', borderUpColor: '#10b981',
      borderDownColor: '#ef4444', wickUpColor: '#10b981', wickDownColor: '#ef4444',
      priceFormat: { type: 'price', precision: f.target < 1 ? 5 : 2, minMove: f.target < 1 ? 0.00001 : 0.01 },
    });
    cs.setData(win);

    const ov = { priceLineVisible: false, lastValueVisible: false,
                 crosshairMarkerVisible: false, autoscaleInfoProvider: () => null };

    // Markers accumulate here — setMarkers() REPLACES the whole set, so pole and
    // breakout markers must go through one call (sorted by time) at the end.
    const markers = [];

    // Mark the still-forming (live) candle so it's unmistakable which bar hasn't
    // closed yet — the breakout confirms only when THIS candle closes past the rail
    // (a closed candle above the rail already confirms).
    const _liveC = S.analysis && S.analysis.live_candle;
    if (_liveC && _liveC.timestamp) {
      const _lt = Math.floor(_liveC.timestamp / 1000);
      if (win.some(c => c.time === _lt)) {
        markers.push({ time: _lt, position: 'aboveBar', color: '#eab308', shape: 'arrowDown', text: 'LIVE' });
      }
    }

    // pole (solid, thick) with a start marker
    if (poleStart && f.pole_start_price && f.pole_end_price) {
      chart.addLineSeries({ ...ov, color: col, lineWidth: 3 })
        .setData([{ time: poleStart, value: +f.pole_start_price },
                  { time: Math.max(poleStart + interval, flagStart), value: +f.pole_end_price }]);
      markers.push({ time: poleStart,
        position: isBull ? 'belowBar' : 'aboveBar',
        color: col, shape: isBull ? 'arrowUp' : 'arrowDown', text: 'pole' });
    }

    // Breakout marker — the backend now reports the exact candle whose close
    // broke the flag boundary (breakout_ts). Flag it on the chart so the eye
    // lands on WHERE the pattern triggered, not just the projection line.
    const breakoutT = f.breakout_ts ? Math.floor(f.breakout_ts / 1000) : null;
    if (f.confirmed && breakoutT && win.some(c => c.time === breakoutT)) {
      const up = f.breakout_dir === 'up';
      markers.push({ time: breakoutT,
        position: up ? 'belowBar' : 'aboveBar',
        color: up ? '#10b981' : '#ef4444',
        shape: up ? 'arrowUp' : 'arrowDown', text: 'breakout' });
    }

    // Flag channel FITTED to the actual consolidation candles (least-squares on
    // the highs for the upper line, the lows for the lower line) so it hugs price
    // instead of the flag's absolute extremes diverging into empty space.
    const flagC = win.filter(c => c.time >= flagStart && c.time <= flagEnd);
    const fit = (pts) => {           // pts: [{x, y}] → returns x => y
      const n = pts.length; if (!n) return () => 0;
      let sx = 0, sy = 0, sxx = 0, sxy = 0;
      pts.forEach(p => { sx += p.x; sy += p.y; sxx += p.x * p.x; sxy += p.x * p.y; });
      const den = n * sxx - sx * sx;
      const m = den ? (n * sxy - sx * sy) / den : 0;
      const b = (sy - m * sx) / n;
      return x => m * x + b;
    };
    // Build a PARALLEL regression channel that ENVELOPES the candles: one shared
    // slope (fit through the bar midpoints = the channel's drift), then offset the
    // two rails so the upper touches the highest high and the lower touches the
    // lowest low. A plain best-fit line through highs/lows runs through the middle
    // of the points, leaving ~half the candles poking out on each side — this
    // instead bounds every candle inside the channel.
    let upLine = null, loLine = null;
    if (flagC.length >= 2) {
      const midFit = fit(flagC.map((c, i) => ({ x: i, y: (c.high + c.low) / 2 })));
      const slope  = midFit(1) - midFit(0);
      let upB = -Infinity, loB = Infinity;
      flagC.forEach((c, i) => {
        upB = Math.max(upB, c.high - slope * i);
        loB = Math.min(loB, c.low  - slope * i);
      });
      upLine = i => slope * i + upB;
      loLine = i => slope * i + loB;
      const n = flagC.length - 1;
      // Extend both rails forward along their slope to the current candle so the
      // channel reaches the live price on the right instead of stopping at the
      // end of the consolidation.
      const lastT     = win[win.length - 1].time;
      const extraBars = interval ? Math.max(0, Math.round((lastT - flagC[n].time) / interval)) : 0;
      const endIdx    = n + extraBars;
      // Textbook flag channel: two STRICTLY PARALLEL straight rails (one shared
      // slope), each an envelope over the consolidation highs/lows, extended to
      // the current candle. They are NOT clamped to the flag zone — a parallel
      // sloped channel anchored to the swing highs/lows will naturally sit a hair
      // outside the flat flag_high/flag_low lines at the ends, which is correct.
      // The dotted flag_high/flag_low lines remain the actual break levels.
      const rail = (line) => [
        { time: flagC[0].time, value: line(0) },
        { time: lastT,         value: line(endIdx) },
      ];
      const upRail = rail(upLine), loRail = rail(loLine);
      chart.addLineSeries({ ...ov, color: col, lineWidth: 2, lineStyle: 2 }).setData(upRail);
      chart.addLineSeries({ ...ov, color: col, lineWidth: 2, lineStyle: 2 }).setData(loRail);
      bandData = { up: upRail, lo: loRail,
        color: isBull ? 'rgba(34,197,94,.09)' : 'rgba(239,68,68,.09)' };
    }

    // Flag ZONE boundaries — the highest high / lowest low the flag traded to
    // (flat horizontal levels). Drawn as muted dotted context lines showing the
    // extent of the consolidation box.
    if (f.flag_low)  cs.createPriceLine({ price: +f.flag_low,  color: 'rgba(148,163,184,.45)',
      lineWidth: 1, lineStyle: 3, axisLabelVisible: true, title: 'Flag low' });
    if (f.flag_high) cs.createPriceLine({ price: +f.flag_high, color: 'rgba(148,163,184,.45)',
      lineWidth: 1, lineStyle: 3, axisLabelVisible: true, title: 'Flag high' });

    // BREAK level — the boundary the next close is actually judged against. For a
    // SLOPED flag that's the projected DIAGONAL rail (the sloping channel line
    // already drawn above), so mark its current value with a solid coloured line
    // labelled "Break": a rising bear-flag lower rail triggers the breakdown
    // sooner (higher) than the flat flag_low. Neutral flags break at the flat
    // boundary, which the zone line already shows — no separate line needed.
    if (f.rail_break && f.break_level) {
      cs.createPriceLine({ price: +f.break_level, color: col, lineWidth: 1, lineStyle: 2,
        axisLabelVisible: true, title: 'Break' });
    }

    // target — labelled horizontal line, always on the price axis.
    cs.createPriceLine({ price: +f.target, color: col, lineWidth: 2, lineStyle: 0,
      axisLabelVisible: true, title: '🎯 Target' });
    // Only PULL the y-axis out to the target when it is reasonably close. A
    // measured move can sit ~50% away (e.g. a 1W pole), and anchoring to it
    // stretched the scale so far that the candles collapsed into a thin band
    // with huge empty space above and below. Beyond the cap the target still
    // shows as an axis label — the price action stays readable instead.
    const _lastPx  = win[win.length - 1].close;
    const _tgtDist = Math.abs(+f.target - _lastPx) / (_lastPx || 1);
    if (_tgtDist <= TARGET_ANCHOR_MAX_PCT) {
      chart.addLineSeries({ color: 'rgba(0,0,0,0)', lineWidth: 1, priceLineVisible: false,
        lastValueVisible: false, crosshairMarkerVisible: false })
        .setData([{ time: win[0].time, value: +f.target },
                  { time: win[win.length - 1].time, value: +f.target }]);
    }

    // Breakout projection: a dashed arrow-line from the flag's breakout edge to
    // the target, drawn only once the flag is CONFIRMED (an idealised path, not a
    // claim price will go there). Extends a few bars past the last candle.
    if (f.confirmed && flagC.length >= 2) {
      const up = f.breakout_dir === 'up';
      const n  = flagC.length - 1;
      // Start the breakout from the boundary it broke through — the diagonal rail
      // break level for a sloped flag (where the eye sees the rail), else the flat
      // flag boundary. That's where the arrow should leave from.
      const edge = f.rail_break && f.break_level != null
        ? +f.break_level
        : (up
            ? (f.flag_high != null ? +f.flag_high : (upLine ? upLine(n) : 0))
            : (f.flag_low  != null ? +f.flag_low  : (loLine ? loLine(n) : 0)));
      // Project into empty space to the RIGHT of the last candle so the descent
      // has room to actually reach the target level instead of clipping the edge.
      const tgtT = Math.max(flagC[n].time, win[win.length - 1].time) + Math.max(projBars, 3) * interval;
      chart.addLineSeries({ ...ov, color: col, lineWidth: 2, lineStyle: 2 })
        .setData([{ time: flagC[n].time, value: edge },
                  { time: tgtT, value: +f.target }]);
    }

    // Trade levels from the actual signal — Entry (gold) + Stop (red), labelled.
    // Overlaid so the flag chart doubles as the trade plan. Drive autoscale so
    // both are always visible.
    if (showsCurrent && signal && signal.entry) {
      cs.createPriceLine({ price: +signal.entry, color: '#eab308', lineWidth: 1, lineStyle: 2,
        axisLabelVisible: true, title: 'Entry' });
      if (signal.sl) {
        cs.createPriceLine({ price: +signal.sl, color: '#ef4444', lineWidth: 1, lineStyle: 2,
          axisLabelVisible: true, title: 'Stop' });
        zones.push({ p1: +signal.entry, p2: +signal.sl, color: 'rgba(239,68,68,.08)' });  // risk
      }
      if (f.target != null) {
        zones.push({ p1: +signal.entry, p2: +f.target, color: 'rgba(34,197,94,.08)' });   // reward
      }
    }

    // Shade the channel band + risk/reward zones over the candles.
    if (bandData || zones.length) {
      try { cs.attachPrimitive(new FlagShade(chart, cs, { band: bandData, zones })); }
      catch (_) { /* older lib without primitives — lines/zones just won't shade */ }
    }

    if (markers.length) cs.setMarkers(markers.sort((a, b) => a.time - b.time));

    chart.timeScale().fitContent();
    S.flagCharts.push(chart);
  });
}

/* ─── My Trades ───────────────────────────────────────────────────────────── */
const TRADES_KEY = 'cryptobadshah_trades';

function getTrades() {
  try { return JSON.parse(localStorage.getItem(TRADES_KEY) || '[]'); }
  catch { return []; }
}
function saveTrades(trades) {
  localStorage.setItem(TRADES_KEY, JSON.stringify(trades));
}

function logTrade() {
  const a = S.analysis;
  if (!a?.signal || a.signal.direction === 'NEUTRAL' || !a.signal.entry) return;
  const sig    = a.signal;
  const tf     = a.timeframe;
  const isLong = sig.direction === 'LONG';
  const rule   = TF_CLOSE_RULES[tf] || TF_CLOSE_RULES['1W'];
  const fp     = fmtPrice;

  // Active flag matching the signal direction — same logic as renderTradeManagement
  const matchFlag = (a.flags || []).find(f =>
    f.is_active && f.direction === (isLong ? 'bullish' : 'bearish')
  );
  const triggerPrice = isLong
    ? (matchFlag ? Math.max(matchFlag.flag_low, sig.sl)  : sig.sl)
    : (matchFlag ? Math.min(matchFlag.flag_high, sig.sl) : sig.sl);

  const exit_rules = {
    rule1: `Hit TP1 → close 50%, ${rule.be1} at ${fp(sig.entry)}`,
    rule2: `Hit TP2 → close 30%, trail remaining SL ${isLong ? 'below each new higher' : 'above each new lower'} ${rule.trail} ${isLong ? 'low' : 'high'}`,
    rule3: `${rule.candle} closes ${isLong ? 'below' : 'above'} ${fp(triggerPrice)}${(() => { if (!matchFlag) return ' (stop loss)'; const slIsCloser = isLong ? sig.sl >= matchFlag.flag_low : sig.sl <= matchFlag.flag_high; return slIsCloser ? ' (stop loss)' : ' (back inside flag)'; })()} → full exit`,
    rule4: matchFlag
      ? `Flag ${isLong ? 'breakout' : 'breakdown'} fails after ${matchFlag.consolidation_bars + 3}+ ${tf} bars → re-evaluate, reduce size by 50%`
      : `${rule.sidewaysDesc} with no follow-through → check ${rule.checkTF} chart; if ${rule.checkTF} also sideways or ${isLong ? 'bearish' : 'bullish'} → reduce size by 50% or exit`,
    timing: `Review position ${rule.check} — only act on closed ${rule.candle}s`,
    hold:   `Expected hold: ${rule.hold}`,
    reminder: `Never close mid-candle on wicks — wait for the ${rule.candle} to fully close`,
  };

  const trade = {
    id: `${a.symbol}-${a.timeframe}-${Date.now()}`,
    timestamp: Date.now(),
    symbol: a.symbol,
    timeframe: a.timeframe,
    direction: sig.direction,
    entry:  sig.entry,
    sl:     sig.sl,
    tp1:    sig.tp_targets?.[0] ?? null,
    tp2:    sig.tp_targets?.[1] ?? null,
    tp3:    sig.tp_targets?.[2] ?? null,
    rr:     sig.rr_ratio,
    strength:     sig.strength,
    bull_reasons: sig.bullish_reasons || [],
    bear_reasons: sig.bearish_reasons || [],
    exit_rules,
    status:         'open',
    exit_price:     null,
    exit_timestamp: null,
  };
  const trades = getTrades();
  trades.unshift(trade);
  saveTrades(trades);
  renderMyTrades();
  const btn = document.getElementById('logTradeBtn');
  if (btn) { btn.textContent = '✓ Logged!'; btn.disabled = true;
    setTimeout(() => { btn.textContent = '📌 Log Trade'; btn.disabled = false; }, 2000); }
}

function deleteTrade(id) {
  if (!confirm('Delete this trade log?')) return;
  saveTrades(getTrades().filter(t => t.id !== id));
  renderMyTrades();
}

function clearClosedTrades() {
  saveTrades(getTrades().filter(t => t.status === 'open'));
  renderMyTrades();
}

function showCloseForm(id) {
  const f = document.getElementById('cf-' + id);
  if (f) f.style.display = f.style.display === 'none' ? 'flex' : 'none';
}

function _doClose(id, inputId) {
  const input = document.getElementById(inputId);
  const price = parseFloat(input?.value);
  if (!price || price <= 0) { if (input) input.style.outline = '1px solid var(--bear)'; return; }
  const trades = getTrades();
  const t = trades.find(t => t.id === id);
  if (!t) return;
  t.status = 'closed';
  t.exit_price = price;
  t.exit_timestamp = Date.now();
  saveTrades(trades);
  renderMyTrades();
  // Re-render trade management so it switches back to fresh signal view
  if (S.analysis) renderTradeManagement(S.analysis);
}

function confirmClose(id)   { _doClose(id, 'cp-'    + id); }
function confirmCloseTM(id) {
  _doClose(id, 'cp-tm-' + id);
  // Toggle the TM close form visibility after closing
  const f = document.getElementById('cf-tm-' + id);
  if (f) f.style.display = 'none';
}

function renderMyTrades() {
  const el    = document.getElementById('tradesList');
  const badge = document.getElementById('tradesCount');
  if (!el) return;
  const trades = getTrades();
  badge.textContent = trades.length;
  if (!trades.length) {
    el.innerHTML = '<p class="empty">No trades logged yet — load a signal and click 📌 Log Trade in the Trade Management card</p>';
    return;
  }

  // Current price for the loaded symbol (for live P&L)
  const curPrices = {};
  if (S.analysis?.candles?.length) {
    const c = S.analysis.candles;
    curPrices[S.analysis.symbol] = c[c.length - 1].close;
  }

  const fmt  = fmtPrice;
  const fmtPct = (v, ref, isLong) => {
    if (v == null || ref == null) return '';
    const pct = isLong ? (v - ref) / ref * 100 : (ref - v) / ref * 100;
    const cls = pct >= 0 ? 'bull' : 'bear';
    return `<span class="${cls}" style="font-size:.7rem">${pct >= 0 ? '+' : ''}${pct.toFixed(1)}%</span>`;
  };

  el.innerHTML = trades.map(t => {
    const isLong  = t.direction === 'LONG';
    const dCls    = isLong ? 'bull' : 'bear';
    const cur     = curPrices[t.symbol];
    const days    = Math.floor((Date.now() - t.timestamp) / 86400000);
    const dated   = new Date(t.timestamp).toLocaleDateString('en-US', { month:'short', day:'numeric', year:'numeric' });

    // Live P&L
    let pnlHtml = '';
    if (t.status === 'open' && cur) {
      const pnl = isLong ? (cur - t.entry) / t.entry * 100 : (t.entry - cur) / t.entry * 100;
      const pc  = pnl >= 0 ? 'bull' : 'bear';
      pnlHtml = `<span class="trade-pnl ${pc}">${pnl >= 0 ? '+' : ''}${pnl.toFixed(2)}% live</span>`;
    } else if (t.status === 'closed' && t.exit_price) {
      const pnl = isLong ? (t.exit_price - t.entry) / t.entry * 100 : (t.entry - t.exit_price) / t.entry * 100;
      const pc  = pnl >= 0 ? 'bull' : 'bear';
      pnlHtml = `<span class="trade-pnl ${pc}">${pnl >= 0 ? '+' : ''}${pnl.toFixed(2)}% (exit ${fmt(t.exit_price)})</span>`;
    } else if (t.status === 'open') {
      pnlHtml = `<span class="trade-pnl muted">Load ${t.symbol} to see P&L</span>`;
    }

    // TP progress
    const tpRows = [
      { label:'Entry', val:t.entry,  cls:'' },
      { label:'SL',    val:t.sl,     cls:'bear' },
      { label:'TP1',   val:t.tp1,    cls:'bull' },
      { label:'TP2',   val:t.tp2,    cls:'bull' },
      { label:'TP3',   val:t.tp3,    cls:'bull' },
    ].map(r => `<div class="tl-item">
        <span class="tl-label">${r.label}</span>
        <span class="tl-val ${r.cls}">${fmt(r.val)} ${r.cls ? fmtPct(r.val, t.entry, isLong) : ''}</span>
      </div>`).join('');

    // Original signal reasons
    const reasons = [
      ...(t.bull_reasons || []).map(r => `<li class="bull">▲ ${r}</li>`),
      ...(t.bear_reasons || []).map(r => `<li class="bear">▼ ${r}</li>`),
    ].join('');

    return `<div class="trade-card ${dCls}" id="trade-${t.id}">
      <div class="tc-header">
        <div class="tc-title">
          <span class="tc-symbol">${t.symbol}</span>
          <span class="tc-tf">${t.timeframe}</span>
          <span class="tc-dir ${dCls}">${t.direction}</span>
          <span class="tc-status ${t.status}">${t.status}</span>
          <span class="tc-strength">Signal ${t.strength}/100</span>
        </div>
        <div class="tc-actions">
          ${t.status === 'open' ? `<button class="btn-tc btn-tc-close" onclick="showCloseForm('${t.id}')">Close Trade</button>` : ''}
          <button class="btn-tc btn-tc-del" onclick="deleteTrade('${t.id}')">✕</button>
        </div>
      </div>
      <div class="tc-meta">
        <span>📅 ${dated}</span>
        <span>⏱ ${days} day${days !== 1 ? 's' : ''} ${t.status === 'open' ? 'open' : 'held'}</span>
        ${pnlHtml}
      </div>
      <div class="tc-levels">${tpRows}</div>
      ${t.rr ? `<div class="tc-rr">R/R at entry: <strong>${t.rr}:1</strong></div>` : ''}
      ${reasons ? `<details class="tc-context"><summary>Signal Context</summary><ul class="tc-reasons">${reasons}</ul></details>` : ''}
      ${t.exit_rules ? `<details class="tc-context">
        <summary>Exit Rules (at entry)</summary>
        <ol class="tc-exit-rules">
          <li>${t.exit_rules.rule1}</li>
          <li>${t.exit_rules.rule2}</li>
          <li>${t.exit_rules.rule3}</li>
          <li>${t.exit_rules.rule4}</li>
        </ol>
        <div class="tc-exit-timing">
          <span>⏱ ${t.exit_rules.timing}</span>
          <span>📅 ${t.exit_rules.hold}</span>
          <em>${t.exit_rules.reminder}</em>
        </div>
      </details>` : ''}
      <div id="cf-${t.id}" class="tc-close-form" style="display:none">
        <input id="cp-${t.id}" class="tc-price-input" type="number" placeholder="Exit price" step="any" />
        <button class="btn-tc btn-tc-confirm" onclick="confirmClose('${t.id}')">Confirm Close</button>
        <button class="btn-tc" onclick="showCloseForm('${t.id}')">Cancel</button>
      </div>
    </div>`;
  }).join('');
}

/* ─── Engulfing Patterns ──────────────────────────────────────────────────── */
function engulfNearMissHtml(nm) {
  // Why the newest closed candle was NOT an engulfing (when it nearly was).
  if (!nm || !Array.isArray(nm.misses) || !nm.misses.length) return '';
  const e = s => String(s).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
  const kind = nm.direction === 'bullish' ? 'bullish' : 'bearish';
  return `<p class="empty" style="margin-top:6px">Newest candle: not a ${kind} engulfing — ` +
    `${nm.misses.map(e).join('; ')} (prev ${e(fmtPrice(nm.prev_open))} → ${e(fmtPrice(nm.prev_close))}, ` +
    `this ${e(fmtPrice(nm.open))} → ${e(fmtPrice(nm.close))}).</p>`;
}

function renderEngulfing(patterns, timeframe, nearMiss) {
  const section = document.getElementById('engulfingSection');
  const el      = document.getElementById('engulfList');
  const badge   = document.getElementById('engulfCount');
  section.style.display = '';

  if (!patterns?.length) {
    el.innerHTML = '<p class="empty">No confirmed engulfing patterns in the last 4 closed candles</p>' +
      engulfNearMissHtml(nearMiss);
    badge.textContent = '0';
    return;
  }

  badge.textContent = patterns.length;
  const fmt = fmtPrice;

  el.innerHTML = patterns.map(p => {
    const isBull  = p.direction === 'bullish';
    const cls     = isBull ? 'bull' : 'bear';
    const icon    = isBull ? '▲' : '▼';
    const label   = isBull ? 'Bullish Engulfing' : 'Bearish Engulfing';
    const agoText = p.candles_ago === 1 ? 'Most recent candle' : `${p.candles_ago} candles ago`;
    const fresh   = p.candles_ago <= 1;
    return `<div class="engulf-item ${cls}${fresh ? ' engulf-fresh' : ''}">
      <div class="engulf-top">
        <span class="engulf-name ${cls}">${icon} ${label}</span>
        <span class="engulf-badge">✓ Confirmed</span>
        ${fresh ? '<span class="engulf-badge engulf-new">Latest</span>' : ''}
      </div>
      <div class="engulf-stats">
        <span class="engulf-stat">Prev candle <span>${fmtPrice(p.prev_open)} → ${fmtPrice(p.prev_close)}</span></span>
        <span class="engulf-stat">Engulf candle <span>${fmtPrice(p.engulf_open)} → ${fmtPrice(p.engulf_close)}</span></span>
        <span class="engulf-stat">Body ratio <span>${p.body_ratio}×</span></span>
        <span class="engulf-stat">When <span>${agoText}</span></span>
      </div>
      <div class="engulf-note ${cls}">
        ${isBull
          ? `Bearish candle fully engulfed — potential reversal to the upside`
          : `Bullish candle fully engulfed — potential reversal to the downside`}
        ${p.candles_ago > 1 ? ' · shown for context; the score counts only the newest candle' : ''}
      </div>
    </div>`;
  }).join('') + (patterns.some(p => p.candles_ago === 1) ? '' : engulfNearMissHtml(nearMiss));
}

/* ─── Elliott Wave ────────────────────────────────────────────────────────── */
function renderElliottWave(e) {
  if (!e) return;
  document.getElementById('waveLabel').textContent = e.wave_count || '—';
  document.getElementById('waveDesc').textContent  = e.description || '';

  const tEl  = document.getElementById('waveTargets');
  const bias = e.bias || 'neutral';
  const targets = e.targets || [];
  if (!targets.length) {
    tEl.innerHTML = `<span style="color:var(--muted);font-size:.82rem">No targets ahead of current price</span>`;
  } else {
    tEl.innerHTML = targets.map((t, i) =>
      `<div class="wave-target ${bias}">T${i + 1}: $${Number(t).toLocaleString('en-US', { maximumFractionDigits: 4 })}</div>`
    ).join('');
  }

  // ── Wave markers on the main candlestick chart ──────────────────────────
  if (!S.candleSeries || !e.pivots?.length) return;

  // Wave label sequence: 1 2 3 4 5 A B C cycling every 8 swings.
  // The last pivot corresponds to the current wave position (e.current_wave).
  const WAVE_NAMES = ['1','2','3','4','5','A','B','C'];
  const pivots   = e.pivots;
  const n        = pivots.length;
  const curIdx   = ((e.current_wave || 1) - 1 + 8) % 8;  // 0-based index in WAVE_NAMES

  const markers = pivots.map((p, i) => {
    // Walk backwards from the current wave label for older pivots
    const labelIdx = ((curIdx - (n - 1 - i)) % 8 + 8) % 8;
    const label    = WAVE_NAMES[labelIdx];
    const isHigh   = p.type === 'H';

    // Impulse waves (1,3,5,B) get gold; corrective (2,4,A,C) get muted purple
    const impulse  = ['1','3','5','B'].includes(label);
    const color    = isHigh
      ? (impulse ? '#ef4444' : '#f59e0b')
      : (impulse ? '#10b981' : '#6366f1');

    return {
      time:     Math.floor(p.time / 1000),
      position: isHigh ? 'aboveBar' : 'belowBar',
      color,
      shape:    isHigh ? 'arrowDown' : 'arrowUp',
      text:     label,
      size:     1,
    };
  }).sort((a, b) => a.time - b.time);

  // Deduplicate by time (LightweightCharts requires unique timestamps per series)
  const unique = [...new Map(markers.map(m => [m.time, m])).values()];
  S.candleSeries.setMarkers(unique);
}

/* ─── HTF Confluence card ─────────────────────────────────────────────────── */
function renderHtfConfluence(a) {
  const section = document.getElementById('htfSection');
  const card    = document.getElementById('htfConfluence');
  if (!section || !card) return;

  const htf = a.htf_confluence;
  if (!htf || !htf.deps || Object.keys(htf.deps).length === 0) {
    section.style.display = 'none';
    return;
  }
  section.style.display = '';

  const icon = d => d === 'LONG' ? '▲' : d === 'SHORT' ? '▼' : '—';
  const mainDir = htf.main_dir;

  const items = Object.entries(htf.deps).map(([tf, dir]) => {
    const cls = dir === mainDir ? 'htf-aligned'
              : dir === 'NEUTRAL' ? 'htf-neutral'
              : 'htf-against';
    return `<span class="htf-item ${cls}">${tf} ${icon(dir)}</span>`;
  }).join('');

  const alignedCount = htf.aligned.length;
  const totalDeps    = Object.keys(htf.deps).length;

  let badge = '';
  if (htf.confirmed) {
    badge = `<span class="htf-badge htf-badge-confirm">✓ HTF Confirmed (${alignedCount}/${totalDeps} aligned)</span>`;
  } else if (htf.warning) {
    badge = `<span class="htf-badge htf-badge-warn">⚠ Counter-trend on ${htf.against.join(', ')} — possible reversal or fakeout</span>`;
  } else {
    badge = `<span class="htf-badge htf-badge-neutral">${alignedCount}/${totalDeps} HTFs aligned</span>`;
  }

  card.innerHTML = `
    <div class="htf-header">
      <span class="card-title" style="margin:0">Higher Timeframe Confluence</span>
      <span class="htf-main-dir htf-${mainDir.toLowerCase()}">${icon(mainDir)} ${mainDir} on ${a.timeframe}</span>
    </div>
    <div class="htf-items">${items}</div>
    <div class="htf-footer">${badge}</div>`;
}

/* ─── BTC Market Context banner ──────────────────────────────────────────── */
function renderBtcContext(a) {
  const el = document.getElementById('btcContextBanner');
  if (!el) return;
  const ctx = a.btc_context;
  if (!ctx || ctx.direction === 'NEUTRAL' || a.symbol === 'BTC') {
    el.style.display = 'none';
    return;
  }
  el.style.display = '';
  const icon   = ctx.direction === 'LONG' ? '▲' : '▼';
  const corPct = Math.round((ctx.corr_factor || 1) * 100);
  if (ctx.aligned) {
    el.className = 'btc-ctx-banner btc-ctx-aligned';
    el.innerHTML = `<strong>✓ BTC ${icon} ${ctx.direction}</strong> — aligns with this signal · ${corPct}% BTC-correlated`;
  } else {
    el.className = 'btc-ctx-banner btc-ctx-conflict';
    el.innerHTML = `<strong>⚠ BTC ${icon} ${ctx.direction}</strong> — opposes this signal · ${corPct}% BTC-correlated · watch for reversal / fakeout`;
  }
}

/* ─── Confluence lists ────────────────────────────────────────────────────── */
function renderConfluence(s) {
  if (!s) return;
  const bullEl  = document.getElementById('bullList');
  const bearEl  = document.getElementById('bearList');
  const labelEl = document.getElementById('confluenceTfLabel');

  // Show which TF this confluence is computed from
  if (labelEl) labelEl.textContent = `· ${S.symbol} ${S.timeframe}`;

  // Split intraday-relevant reasons from daily+ cycle context (tagged 🗓️ by
  // the backend on low timeframes). Show live signals first, then the cycle
  // context dimmed under its own subheader so 1H/2H reads aren't cluttered by
  // multi-week/month signals that can't move an intraday candle.
  const li = (txt) => `<li>${txt}</li>`;
  const isHtf = (r) => r.includes('🗓️') || r.includes('daily+ context');
  const build = (reasons, emptyMsg) => {
    const list = reasons?.length ? reasons : [emptyMsg];
    const live = list.filter(r => !isHtf(r));
    const htf  = list.filter(isHtf);
    let html = (live.length ? live : [emptyMsg]).map(li).join('');
    if (htf.length) {
      html += `<li class="conf-htf-head">🗓️ Higher-timeframe context (daily+ · down-weighted on ${S.timeframe})</li>`;
      html += htf.map(r => `<li class="conf-htf">${r}</li>`).join('');
    }
    return html;
  };
  bullEl.innerHTML = build(s.bullish_reasons, 'No bullish confluence');
  bearEl.innerHTML = build(s.bearish_reasons, 'No bearish confluence');
}

/* ─── Copy signal as a blog/post write-up ─────────────────────────────────────
 * Turns the terse confluence factors into clean, full-sentence prose the user
 * can paste straight into a blog or post. Cosmetic-only: strips the dashboard's
 * arrows/emoji/abbreviations and adds authored framing — it never changes the
 * underlying signal.                                                            */
function _cleanFactor(t) {
  let s = String(t || '').trim();
  // strip decorative emoji/symbols anywhere in the line
  s = s.replace(/[⚡🗓️▲▼⚖️🔄🌡️⏳✅🟢🔴📋💤🎯]/g, ' ');
  // drop a leading symbol / bullet
  s = s.replace(/^[^A-Za-z0-9$(]+/, '').trim();
  // numeric arrow (e.g. +49→+48) reads as "to"; causal arrows as a connector
  s = s.replace(/([+\-]?\d[\d,.]*)\s*→\s*([+\-]?\d)/g, '$1 to $2');
  s = s.replace(/\s*→\s*/g, ', which points to ');
  // em/en dash used as "subject — explanation" → a colon on the first, comma after
  s = s.replace(/\s+[—–]\s+/, ': ').replace(/\s+[—–]\s+/g, ', ');
  // expand the common shorthand
  const abbr = [
    [/\bFVGs?\b/g, 'fair-value gap'], [/\bHTF\b/g, 'higher-timeframe'],
    [/\bliq\.\s*/gi, 'liquidity '], [/\bL\/S\b/g, 'long/short'],
    [/\bOI\b/g, 'open interest'], [/\bavg\b/gi, 'average'],
    [/\bpct\b/gi, 'percent'], [/\bmkt\b/gi, 'market'],
  ];
  abbr.forEach(([re, rep]) => { s = s.replace(re, rep); });
  s = s.replace(/\s{2,}/g, ' ').trim();
  if (s) s = s.charAt(0).toUpperCase() + s.slice(1);
  if (s && !/[.!?]$/.test(s)) s += '.';
  return s;
}

/* ── Blog write-up ──────────────────────────────────────────────────────────
 * A full article rather than a bullet list: what the read is, which way it
 * leans and how strongly, then every piece of evidence the dashboard already
 * holds, then the plan and what would kill it.
 *
 * Two rules, because this text gets published under the reader's name:
 *
 *   1. EVERY section is conditional on its data existing. A missing indicator
 *      produces no sentence — never a hedge, a zero or an "N/A". A write-up
 *      that quietly asserts "funding is neutral" when funding was unavailable
 *      is worse than one that does not mention funding.
 *   2. Nothing is computed here that the signal did not already decide.
 *      This is presentation of an existing verdict, so it cannot drift from
 *      what the cards, the tracker and the database say.
 */
function _pNum(v) {
  if (v === null || v === undefined || v === '') return null;
  const n = +v;
  return Number.isFinite(n) ? n : null;
}

function _pMoney(v) {
  const n = _pNum(v);
  if (n == null) return null;
  // Sub-dollar altcoins need the decimals a large cap does not.
  const dp = Math.abs(n) >= 100 ? 2 : Math.abs(n) >= 1 ? 4 : 8;
  // A published price with one decimal ("$63,266.5") reads like a typo, but so
  // does "$63,400.00" for a round number. Pad to two only when there are
  // actually decimals to show.
  const pad = (Math.abs(n) >= 100 && n % 1 !== 0) ? 2 : 0;
  return '$' + n.toLocaleString(undefined,
    { maximumFractionDigits: dp, minimumFractionDigits: pad });
}

function _pPct(v, dp = 2) {
  const n = _pNum(v);
  return n == null ? null : `${n >= 0 ? '+' : ''}${n.toFixed(dp)}%`;
}

function _pOrdinal(v) {
  const n = _pNum(v);
  if (n == null) return null;
  const i = Math.round(n), t10 = i % 10, t100 = i % 100;
  // 11th, 12th and 13th break the pattern the last digit would suggest.
  const suffix = (t100 >= 11 && t100 <= 13) ? 'th'
               : t10 === 1 ? 'st' : t10 === 2 ? 'nd' : t10 === 3 ? 'rd' : 'th';
  return `${i}${suffix}`;
}

function _pConviction(strength) {
  const n = _pNum(strength);
  if (n == null) return null;
  return n >= 70 ? 'high' : n >= 50 ? 'moderate' : n >= 30 ? 'low' : 'minimal';
}

function _pRsiWord(rsi) {
  const n = _pNum(rsi);
  if (n == null) return null;
  return n >= 70 ? 'overbought territory'
       : n <= 30 ? 'oversold territory'
       : n >= 55 ? 'the bullish half of its range'
       : n <= 45 ? 'the bearish half of its range'
       : 'the middle of its range';
}

function _pHeadline(title) {
  // Feeds hand back whole blurbs, already cut off mid-word with an ellipsis.
  // Quoting that verbatim ends a sentence on "Even...", which reads broken.
  // Take the first sentence — that is the headline; the rest is body text.
  let t = String(title || '').replace(/\s+/g, ' ').trim();
  t = t.replace(/(\u2026|\.\.\.)\s*$/, '').trim();
  const first = t.match(/^(.{20,}?[.!?])(?:\s|$)/);
  if (first) t = first[1];
  if (t.length > 120) t = t.slice(0, 117).replace(/\s+\S*$/, '') + '\u2026';
  return t.replace(/[\s.,;:]+$/, '');
}

function _pSeed(a) {
  // Stable per post, different between posts. Keyed on the symbol, timeframe
  // and the candle the read was made on, so re-copying the same analysis gives
  // the same words (nothing shifts under the reader) while tomorrow's post on
  // the same symbol reads differently.
  const key = `${(a || {}).symbol || ''}|${(a || {}).timeframe || ''}|` +
              `${(a || {}).signal_candle_closed_at || (a || {}).generated_at || ''}`;
  let h = 5381;
  for (let i = 0; i < key.length; i++) h = ((h * 33) ^ key.charCodeAt(i)) >>> 0;
  // Consecutive candle timestamps differ in only a few low bits, and djb2
  // modulo a small variant count inherits that: one phrasing was winning 11
  // times in 20. The murmur3 finaliser spreads those bits across the word.
  h ^= h >>> 16; h = Math.imul(h, 2246822507) >>> 0;
  h ^= h >>> 13; h = Math.imul(h, 3266489909) >>> 0;
  return (h ^ (h >>> 16)) >>> 0;
}

function _pPick(variants, seed, salt) {
  const v = variants || [];
  if (!v.length) return '';
  // A different salt per clause, or every line in a post would rotate together
  // and the whole thing would still read as one template.
  return v[((seed >>> 0) + (salt || 0) * 2654435761) % v.length];
}

function _pList(items, sep) {
  const a = (items || []).filter(Boolean);
  if (!a.length) return '';
  if (a.length === 1) return a[0];
  // Items that already contain commas need a stronger separator, or the list
  // and the item run together into one unreadable clause.
  const s = sep || (a.some(t => String(t).includes(',')) ? '; ' : ', ');
  return a.slice(0, -1).join(s) + (s === '; ' ? '; and ' : ' and ') + a[a.length - 1];
}

// Engine diagnostics that explain HOW the score was reached. Useful in the
// dashboard, meaningless in a post — "raw trend score 40 capped at 35" tells a
// reader nothing about the market.
const _POST_INTERNAL = /capped at|triple-count|raw trend score|amplifier|weighting|score cap/i;

function buildSignalPost(a) {
  a = a || {};
  const s = a.signal;
  if (!s) return '';

  const sym = String(a.symbol || '').toUpperCase();
  const tick = sym ? '$' + sym : 'this token';
  const tf = a.timeframe || '';
  const dir = String(s.direction || 'NEUTRAL').toUpperCase();
  const lean = dir === 'LONG' ? 'bullish' : dir === 'SHORT' ? 'bearish' : 'neutral';

  const reasons = (list) => (list || [])
    .map(_cleanFactor).filter(Boolean)
    .filter(r => !_POST_INTERNAL.test(r))
    // Lowercasing the first letter reads naturally mid-sentence, but "RSI"
    // must not become "rSI" — leave anything that starts with an acronym or a
    // proper noun alone.
    .map(r => r.replace(/\.$/, ''))
    .map(r => /^[A-Z]{2,}|^[A-Z][a-z]+\s[A-Z]/.test(r) ? r : r.replace(/^./, c => c.toLowerCase()))
    .filter((r, i, all) => all.indexOf(r) === i);
  const bull = reasons(s.bullish_reasons);
  const bear = reasons(s.bearish_reasons);
  const nBull = (s.bullish_reasons || []).length;
  const nBear = (s.bearish_reasons || []).length;

  const seed = _pSeed(a);
  const pick = (variants, salt) => _pPick(variants, seed, salt);

  const P = [];                       // paragraphs, plain prose, no markup
  const push = (parts) => {
    const t = (Array.isArray(parts) ? parts : [parts]).filter(Boolean).join(' ').replace(/\s{2,}/g, ' ').trim();
    if (t) P.push(t);
  };

  // ── Opening: the lean, in the first sentence ─────────────────────────────
  const price = _pMoney(a.live_price != null ? a.live_price : a.signal_price);
  const conviction = _pConviction(s.strength);
  const open = [];
  open.push(`${tick} on the ${tf} chart${price ? `, trading at ${price}` : ''}.`);
  // The raw score is a diagnostic, not something a reader can act on — and
  // "0 out of 100, minimal conviction" says the same thing twice, badly. The
  // conviction word carries it in English.
  open.push(`The read is ${lean}${conviction ? `, ${conviction} conviction` : ''}.`);
  if (nBull || nBear) {
    // Never name the machine. "The engine counted" tells the reader this was
    // generated, which is the one thing the writing has to avoid.
    open.push(`${nBull} factor${nBull === 1 ? '' : 's'} line${nBull === 1 ? 's' : ''} up behind a move and ${nBear} against it` +
      (dir === 'NEUTRAL' ? ', so neither side wins and there is nothing here worth forcing.'
       : nBear >= nBull ? ', so this is a lean rather than a conviction call.' : '.'));
  }
  const htf = a.htf_confluence;
  if (htf && htf.deps && Object.keys(htf.deps).length) {
    const tfs = _pList(Object.entries(htf.deps).map(([k, v]) => `${k} ${String(v).toLowerCase()}`));
    open.push(htf.confirmed ? `Higher timeframes agree, with ${tfs}.`
      : htf.warning ? `Higher timeframes are not helping — ${tfs}.`
      : `Higher up, ${tfs}.`);
  }
  const ctx = a.btc_context;
  if (ctx && ctx.direction && ctx.direction !== 'NEUTRAL' && sym !== 'BTC') {
    const corr = _pNum(ctx.corr_factor);
    open.push(ctx.aligned
      ? `Bitcoin is pointing the same way, which helps${corr != null ? ` — ${tick} tracks it about ${Math.round(corr * 100)}% of the time` : ''}.`
      : `Bitcoin is pointing the other way, which is the main risk here${corr != null ? `, and ${tick} tracks it about ${Math.round(corr * 100)}% of the time` : ''}.`);
  }
  // Only degraded or invalid data is worth warning about. "good" and "clean"
  // are the healthy states, and warning on them made every post cry wolf.
  if (a.data_quality === 'degraded' || a.data_quality === 'invalid') {
    const why = (a.data_quality_reasons || []).filter(r => typeof r === 'string');
    open.push(`One caveat: the underlying data is ${a.data_quality}${why.length ? ` (${_pList(why)})` : ''}, so take the numbers below with more salt than usual.`);
  }
  push(open);

  // ── Catalysts, before the chart ──────────────────────────────────────────
  const macro = a.macro || {};
  const macroEvents = (macro.events || []);
  const imminent = macroEvents.filter(e => e && e.imminent);
  const soon = macroEvents.filter(e => e && !e.imminent && _pNum(e.days_to_next) != null && e.days_to_next <= 7).slice(0, 3);
  const etf = a.etf_flows || {};
  const opts = a.options_expiry || {};
  const oNext = opts.next_expiry || {}, oBias = opts.bias || {};
  // A mock liquidation estimate is not evidence: leave it out of the story.
  const liq = (a.liquidations && a.liquidations.source !== 'mock') ? a.liquidations : {};
  const lLong = _pNum(liq.longs_liquidated), lShort = _pNum(liq.shorts_liquidated);
  const nws = a.news || {};

  const ahead = [], behind = [];
  if (imminent.length) {
    ahead.push(`A scheduled release lands within a day — ${_pList(imminent.slice(0, 3).map(e => e.label))}` +
      `. That close to the print, it moves crypto regardless of what the chart says, so size before it rather than after.`);
  }
  if (soon.length) {
    ahead.push(`${imminent.length ? 'Also due' : 'Due'} this week: ` +
      `${_pList(soon.map(e => `${e.label} in ${e.days_to_next} day${e.days_to_next === 1 ? '' : 's'}`))}.`);
  }
  // macro.summary is not always a string — a raw object here printed
  // "[object Object]" into a published post.
  if (typeof macro.summary === 'string' && macro.summary.trim()) behind.push(macro.summary.trim());

  const day = _pNum(etf.today_m), wk = _pNum(etf.week_total_m);
  if (day != null || wk != null) {
    const amt = (v) => `$${Math.abs(v).toFixed(0)}M ${v >= 0 ? 'in' : 'out'}`;
    behind.push(`Spot ETF flows have been ${etf.trend === 'inflow' ? 'positive' : etf.trend === 'outflow' ? 'negative' : 'mixed'}` +
      `${day != null ? `, ${amt(day)} on the latest day` : ''}${wk != null ? ` and ${amt(wk)} across the week` : ''}. ` +
      pick([
        'Institutional money is the most patient bid in this market, so a run of it says more than any single session.',
        'That kind of money moves in weeks rather than candles, which is why the streak matters more than the day.',
        'ETF flow is slow to turn, so the direction of the run counts for more than any one print.',
        'Flows like that tend to persist, and persistence is what separates a drift from a trend.',
      ], 1));
  }
  const dte = _pNum(oNext.days_to_expiry), etype = oNext.type || 'weekly';
  if (dte != null && (etype !== 'weekly' || dte <= 3)) {
    ahead.push(`A ${etype} options expiry is ${dte === 0 ? 'today' : `${dte} day${dte === 1 ? '' : 's'} out`}` +
      `${_pNum(oBias.max_pain) != null ? `, with max pain at ${_pMoney(oBias.max_pain)}` : ''}` +
      `${oBias.in_window && oBias.bias && oBias.bias !== 'neutral' ? `, and price tends to get dragged ${oBias.bias === 'bullish' ? 'up' : 'down'} toward it into the event` : ''}.`);
  }
  if (lLong != null && lShort != null && (lLong + lShort) > 0) {
    const heavier = lLong > lShort ? 'Longs' : 'Shorts';
    const ratio = Math.max(lLong, lShort) / Math.max(1, Math.min(lLong, lShort));
    behind.push(`${heavier} have been taking the damage in recent liquidations${ratio >= 2 ? `, by roughly ${ratio.toFixed(1)} to one` : ''}. ` +
      pick([
        'Forced selling is what turns an ordinary move into a cascade.',
        'Once positions start being closed for you, moves stop being orderly.',
        'That is usually where the quickest part of a move comes from.',
        'Liquidations feed on themselves, which is why they rarely stop at fair value.',
      ], 2));
  }
  const arts = (nws.articles || []).slice(0, 2).map(n => _pHeadline(n.title)).filter(t => t.length > 3);
  if (arts.length) {
    behind.push(`Headlines over the last two days lean ${nws.signal || 'neutral'}, ${nws.bullish || 0} bullish against ${nws.bearish || 0} bearish, with ${_pList(arts.map(t => `"${t}"`))}.`);
  }
  const hol = (a.upcoming_holidays || [])[0];
  if (hol && hol.name) ahead.push(`${hol.name} is coming up, and thinner books around a holiday exaggerate moves both ways.`);

  const cat = ahead.concat(behind);
  if (cat.length) {
    // Does the backdrop agree with the chart? A tally of reads the app already
    // made — never a new opinion, and it touches no score.
    let cb = 0, cs2 = 0;
    const vote = v => { if (v === 'bullish') cb++; else if (v === 'bearish') cs2++; };
    vote(nws.signal);
    imminent.forEach(e => vote(e && e.impact));
    if (etf.trend === 'inflow') cb++; else if (etf.trend === 'outflow') cs2++;
    if (oBias.in_window) vote(oBias.bias);
    if (lLong != null && lShort != null && (lLong + lShort) > 0) {
      if (lLong > lShort * 2) cs2++; else if (lShort > lLong * 2) cb++;
    }
    const catLean = cb > cs2 ? 'bullish' : cs2 > cb ? 'bearish' : null;
    const head = [];
    if (catLean && lean !== 'neutral' && catLean !== lean) {
      head.push(`Before the chart, the backdrop. It disagrees: the technical read is ${lean} but the news, flow and calendar picture leans ${catLean}. ` +
        `That does not make the setup wrong, but a stop here is more likely to be taken out by an event than by price action.`);
    } else if (catLean && lean !== 'neutral' && catLean === lean) {
      head.push(`The backdrop agrees with the chart — news, flow and calendar all lean ${catLean} alongside it, which is the alignment worth waiting for.`);
    }
    // No lead-in when there is no verdict to give — "Worth knowing:" followed
    // by "Due this week:" is two throat-clears before a single fact.
    //
    // What is still to come and what has already happened get their own
    // paragraphs. Sharing one made "Due this week: … Spot ETF flows have been
    // negative" read as though the flows were also ahead of us.
    const first = ahead.length ? ahead : behind;
    push(head.concat(first));
    if (ahead.length && behind.length) push(behind);
  }

  // ── The chart ────────────────────────────────────────────────────────────
  const mom = [];
  const rsiWord = _pRsiWord(a.rsi);
  if (rsiWord) {
    mom.push(`RSI is at ${_pNum(a.rsi).toFixed(1)}` +
      `${_pNum(a.rsi_slope) != null ? ` and ${_pNum(a.rsi_slope) >= 0 ? 'rising' : 'falling'}` : ''}, in ${rsiWord}.`);
  }
  const macd = a.macd || {}, st = a.supertrend || {};
  if (macd.trend && st.direction && macd.trend !== st.direction) {
    mom.push(`MACD reads ${macd.trend} while SuperTrend is still ${st.direction}${_pMoney(st.value) ? `, its line at ${_pMoney(st.value)}` : ''} — ` +
      pick([
        'the two disagree, which is what an early turn tends to look like.',
        'momentum and trend are not on the same page yet.',
        'one has turned and the other has not, which is the usual shape of a transition.',
        'a split like that resolves one way or the other, rarely by staying split.',
      ], 3));
  } else {
    if (macd.trend) mom.push(`MACD is ${macd.trend}${macd.cross ? ` on a ${macd.cross} cross` : ''}.`);
    if (st.direction) mom.push(`SuperTrend is ${st.direction}${_pMoney(st.value) ? `, its line at ${_pMoney(st.value)}` : ''}.`);
  }
  const obv = a.obv || {};
  if (obv.divergence) {
    mom.push(obv.divergence === 'bullish'
      ? 'On-balance volume is climbing while price makes lower lows, which is what quiet accumulation looks like.'
      : 'On-balance volume is falling while price makes higher highs, which is what distribution into strength looks like.');
  } else if (obv.trend && obv.trend !== 'flat') {
    mom.push(`On-balance volume is ${obv.trend}, so volume is ${obv.trend === 'rising' ? 'backing' : 'leaking out of'} the move.`);
  }
  const stoch = _pNum((a.stoch_rsi || {}).k);
  if (stoch != null) mom.push(`Stochastic RSI reads ${stoch.toFixed(1)}.`);
  const vr = a.vol_regime || {};
  if (vr.zone) {
    const advice = String(vr.note || '').split(/\s+[—–]\s+/)[1];
    mom.push(`Volatility is ${vr.zone}${_pOrdinal(vr.percentile) ? `, ${_pOrdinal(vr.percentile)} percentile for ${tick}` : ''}` +
      `${advice ? ` — ${advice.charAt(0).toLowerCase()}${advice.slice(1)}` : ''}.`);
  }
  push(mom);

  const div = a.rsi_divergence || {};
  if (div.type) {
    const age = _pNum(div.age_candles);
    const d = [`There is a ${String(div.type).replace(/_/g, ' ')} RSI divergence on the chart` +
      `${div.status === 'confirmed' ? ', confirmed' : div.status === 'forming' ? ', still forming' : div.status === 'expired' ? ', though it has aged out of its window' : ''}` +
      `${age != null ? (age === 0 ? ' on the last close' : ` and ${age} candle${age === 1 ? '' : 's'} old`) : ''}.`];
    if (div.status === 'forming' && _pNum(div.closes_to_confirm) != null) {
      d.push(`It needs ${div.closes_to_confirm} more close${div.closes_to_confirm === 1 ? '' : 's'} before it counts for anything.`);
    } else if (_pNum(div.freshness) != null && div.freshness < 1) {
      d.push(`Its weight in the score is discounted to ${Math.round(div.freshness * 100)}% because of that age.`);
    }
    push(d);
  }

  const str = [];
  const sr = a.sr_zones || {};
  const sup = _pMoney((sr.support || {}).price), res = _pMoney((sr.resistance || {}).price);
  if (sup && res) str.push(`Support sits at ${sup} and resistance at ${res}.`);
  else if (sup) str.push(`Support sits at ${sup}.`);
  else if (res) str.push(`Resistance sits at ${res}.`);
  const bos = a.bos_streak || {};
  const bn = _pNum(bos.count);
  if (bos.direction && bn) {
    str.push(`Structure has broken ${bos.direction === 'bullish' ? 'up' : 'down'} ` +
      `${bn === 1 ? 'once.' : bn === 2 ? 'twice in a row.' : `${bn} times in a row.`}`);
  }
  const pools = (a.liquidity_pools || []);
  const livePools = pools.filter(p => !p.swept), swept = pools.filter(p => p.swept);
  if (livePools.length) {
    str.push(`Untouched liquidity — ` + pick([
      'the resting stops price tends to reach for',
      'stops that have not been taken yet',
      'the orders still sitting there waiting',
      'where the unfilled stops are stacked',
    ], 4) + ` — sits at ${_pList(livePools.slice(0, 3).map(p => _pMoney(p.price)))}.`);
  }
  if (swept.length) str.push(`Another ${swept.length} pool${swept.length === 1 ? ' has' : 's have'} already been swept, so that liquidity is spent.`);
  const pats = [];
  [].concat(a.flags || [], a.reversal_patterns || [], a.triangle_patterns || []).slice(0, 3).forEach(p => {
    if (!p) return;
    const label = p.label || p.type;
    const confirmed = p.status === 'confirmed' || p.confirmed;
    if (!label) return;
    // A measured target only means something once the pattern has confirmed.
    pats.push(`${label.toLowerCase()} (${confirmed ? 'confirmed' : p.status || 'forming'}` +
      `${confirmed && _pMoney(p.target) ? `, target ${_pMoney(p.target)}` : ''})`);
  });
  if (pats.length) str.push(`On patterns: ${_pList(pats)}.`);
  push(str);

  // ── Flow ─────────────────────────────────────────────────────────────────
  const flow = [];
  const f = _pNum((a.funding_rate || {}).current);
  if (f != null) {
    flow.push(`Funding is at ${f.toFixed(4)}%, ${f > 0.02 ? 'so longs are paying and the trade is getting crowded'
      : f < -0.01 ? 'so shorts are paying, which often precedes a squeeze higher' : 'near enough to neutral'}.`);
  }
  const oiChg = _pNum((a.open_interest || {}).change_pct);
  if (oiChg != null) flow.push(`Open interest has moved ${_pPct(oiChg)}.`);
  const lp = _pNum((a.long_short || {}).long_pct);
  if (lp != null) flow.push(`Positioning is ${lp.toFixed(1)}% long.`);
  const scvd = (a.spot_cvd || {}).trend, fcvd = (a.futures_cvd || {}).trend;
  if (scvd && fcvd && scvd !== fcvd) flow.push(`Spot CVD is ${scvd} while futures CVD is ${fcvd} — spot and leverage are pulling against each other.`);
  else if (scvd) flow.push(`Spot CVD is ${scvd}.`);
  const vs = a.vol_signal || {};
  if (vs.signal) flow.push(`Volume is ${vs.signal}${_pNum(vs.ratio) != null ? ` at ${_pNum(vs.ratio).toFixed(2)} times its average` : ''}.`);
  const fg = _pNum((a.fear_greed || {}).value);
  if (fg != null) flow.push(`Fear and Greed sits at ${fg}${(a.fear_greed || {}).label ? `, ${String(a.fear_greed.label).toLowerCase()}` : ''}.`);
  push(flow);

  // ── The evidence, trimmed to what a reader can hold ──────────────────────
  const ev = [];
  if (bull.length) ev.push(`Supporting the case: ${_pList(bull.slice(0, 3), '; ')}.`);
  if (bear.length) ev.push(`Against it: ${_pList(bear.slice(0, 3), '; ')}.`);
  push(ev);

  // ── The plan ─────────────────────────────────────────────────────────────
  if (dir !== 'NEUTRAL' && (_pNum(s.entry) != null || (s.tp_targets || []).length)) {
    const plan = [];
    const entry = _pMoney(s.entry), stop = _pMoney(s.sl);
    if (entry && stop) {
      plan.push(`The plan is to enter around ${entry} with the stop at ${stop}` +
        `${_pNum(s.sl_pct) != null ? `, risking ${Math.abs(_pNum(s.sl_pct)).toFixed(2)}%` : ''}.`);
    } else if (entry) plan.push(`Entry is around ${entry}.`);
    const tps = (s.tp_targets || []);
    if (tps.length) {
      const shares = [50, 30, 20];
      const legs = tps.map((tp, i) => {
        const pct = _pNum((s.tp_pcts || [])[i]);
        return `${_pMoney(tp)}${pct != null ? ` (${_pPct(pct)})` : ''}${shares[i] ? ` for ${shares[i]}% of the position` : ''}`;
      });
      plan.push(`Targets are ${_pList(legs)}.`);
    }
    if (_pNum(s.rr_ratio) != null) plan.push(`That is ${s.rr_ratio} to one on reward against risk.`);
    if (s.leverage) plan.push(`Suggested leverage ${s.leverage}.`);
    plan.push(pick([
      'Once the first target fills, the stop moves to entry and the remainder rides risk-free.',
      'First target filled, stop to entry — from there the position is playing with house money.',
      'After the first target is banked the stop comes up to entry, so the rest costs nothing to hold.',
      'The moment the first target hits, move the stop to entry; the remainder is then free to run.',
    ], 5));
    push(plan);
    if (stop) {
      const pivot = dir === 'LONG' ? 'higher low' : 'lower high';
      push(pick([
        `A close beyond ${stop} breaks the idea. At that point it is wrong rather than early, because the ${pivot} the whole case rests on no longer exists.`,
        `Below ${stop} on a close, the setup is simply invalid — the ${pivot} it depends on has gone.`,
        `${stop} is the line. Close through it and there is nothing left to be patient about; the ${pivot} the case was built on is broken.`,
        `If price closes beyond ${stop}, walk away. The ${pivot} underneath this read would no longer exist, and waiting would just be hope.`,
      ], 6));
    }
  }

  push('Not financial advice. This is one read of the chart at one moment, and it can be wrong — do your own research and size it so that being wrong is survivable.');
  return P.join('\n\n');
}

async function copySignalPost() {
  const btn = document.getElementById('copyPostBtn');
  const text = buildSignalPost(S.analysis);
  if (!text) { if (btn) btn.textContent = 'No signal yet'; return; }
  let ok = false;
  try {
    await navigator.clipboard.writeText(text);
    ok = true;
  } catch (_) {
    try {
      const ta = document.createElement('textarea');
      ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0';
      document.body.appendChild(ta); ta.select();
      ok = document.execCommand('copy');
      document.body.removeChild(ta);
    } catch (_) { ok = false; }
  }
  if (btn) {
    const original = '📋 Copy for post';
    btn.textContent = ok ? '✅ Copied!' : '⚠️ Copy failed';
    setTimeout(() => { btn.textContent = original; }, 1800);
  }
}

/* ─── X Posts — Signal Confluence ────────────────────────────────────────── */
async function generateXPosts() {
  const btn     = document.getElementById('generateBtn');
  const loading = document.getElementById('journalLoading');
  const output  = document.getElementById('journalOutput');

  btn.disabled = true;
  loading.classList.remove('hidden');
  output.classList.add('hidden');

  try {
    const res = await fetch(`${API}/twitter/posts`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    if (!data.ok) throw new Error(data.error || 'Failed');
    document.getElementById('xPost1').textContent = data.post1;
    document.getElementById('xPost2').textContent = data.post2;
    output.classList.remove('hidden');
  } catch (e) {
    alert('Failed to generate X posts: ' + e.message);
  } finally {
    btn.disabled = false;
    loading.classList.add('hidden');
  }
}

function copyXPost(n) {
  const el  = document.getElementById(`xPost${n}`);
  const btn = el?.closest('.x-post-block')?.querySelector('.copy-btn');
  if (!el || !btn) return;
  navigator.clipboard.writeText(el.textContent).then(() => {
    btn.textContent = '✅ Copied!';
    setTimeout(() => { btn.textContent = `📋 Copy Post ${n}`; }, 2000);
  });
}

/* ─── D-ID Video Generation ──────────────────────────────────────────────── */
async function generateVideo() {
  const scriptEl = document.getElementById('journalScript');
  const script   = scriptEl?.innerText?.trim();
  if (!script) {
    alert('Generate the journal script first, then click Generate Video.');
    return;
  }

  const btn     = document.getElementById('genVideoBtn');
  const status  = document.getElementById('videoStatus');
  const warn    = document.getElementById('videoTruncateWarn');
  const output  = document.getElementById('videoOutput');

  btn.disabled     = true;
  btn.textContent  = '⏳ Submitting…';
  status.textContent = '';
  warn.classList.add('hidden');
  output.classList.add('hidden');
  output.innerHTML = '';

  try {
    const res  = await fetch(`${API}/video/create`, {
      method:  'POST',
      headers: { 'Content-Type': 'application/json' },
      body:    JSON.stringify({ script }),
    });
    const data = await res.json();
    if (data.error) throw new Error(data.error);
    if (data.truncated) warn.classList.remove('hidden');

    btn.textContent = '⏳ Rendering…';
    status.textContent = 'D-ID is rendering your video — usually 1–3 min…';
    await _pollVideo(data.talk_id);
  } catch (e) {
    status.textContent = '❌ ' + e.message;
    btn.disabled    = false;
    btn.textContent = '🎬 Generate Video';
  }
}

async function _pollVideo(talkId) {
  const btn    = document.getElementById('genVideoBtn');
  const status = document.getElementById('videoStatus');
  const output = document.getElementById('videoOutput');
  let   secs   = 0;

  for (let i = 0; i < 72; i++) {   // max 6 min (72 × 5 s)
    await new Promise(r => setTimeout(r, 5000));
    secs += 5;

    const res  = await fetch(`${API}/video/status/${talkId}`);
    const data = await res.json();

    if (data.error && data.status !== 'created' && data.status !== 'started') {
      throw new Error(data.error || 'D-ID rendering failed');
    }

    if (data.status === 'done' && data.result_url) {
      status.textContent = '✅ Video ready!';
      output.classList.remove('hidden');
      output.innerHTML = `
        <video class="did-video" src="${data.result_url}" controls playsinline></video>
        <div class="did-video-actions">
          <a class="btn-outline" href="${data.result_url}" download target="_blank">⬇️ Download MP4</a>
          <button class="btn-outline" onclick="navigator.clipboard.writeText('${data.result_url}').then(()=>this.textContent='✅ Copied!').catch(()=>{})">🔗 Copy URL</button>
        </div>`;
      btn.disabled    = false;
      btn.textContent = '🎬 Generate Video';
      return;
    }

    status.textContent = `Rendering… ${secs}s elapsed (${data.status})`;
  }
  throw new Error('Timed out after 6 min — check your D-ID dashboard for the video');
}

/* ─── UI helpers ──────────────────────────────────────────────────────────── */
function setLoading(on) {
  document.getElementById('loadingOverlay').classList.toggle('hidden', !on);
}

function showError(msg) {
  const el = document.getElementById('priceValue');
  if (el) el.textContent = 'Error: ' + msg;
}

/* ─── CVD source loader ───────────────────────────────────────────────────── */
async function loadCvdFromSource(cvdType) {
  const isSpot   = cvdType === 'spot';
  const source   = isSpot ? S.spotCvdSource : S.futCvdSource;
  const selId    = isSpot ? 'spotCvdSource' : 'futCvdSource';
  const sel      = document.getElementById(selId);
  const series   = isSpot ? S.spotCvdSeries : S.futCvdSeries;
  const valId    = isSpot ? 'spotCvdVal'   : 'futCvdVal';
  const trendId  = isSpot ? 'spotCvdTrend' : 'futCvdTrend';

  if (source === 'auto') {
    // Use data already loaded from the main analysis
    if (S.analysis) {
      const cvd = isSpot ? S.analysis.spot_cvd : (S.analysis.agg_cvd || S.analysis.futures_cvd);
      if (!cvd && !isSpot) {
        // No perp market for this token/timeframe — show a clear N/A instead of
        // leaving a stale "error" badge from a previously-failed source fetch.
        setFutCvdNA();
      } else {
        renderCVDPanel(isSpot ? 'spot' : 'fut', cvd, series, valId, trendId);
      }
    }
    return;
  }

  sel.classList.add('cvd-source-loading');
  try {
    const res = await fetch(
      `${API}/cvd/${S.symbol}?source=${source}&type=${cvdType}&timeframe=${S.timeframe}`
    );
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.error || `HTTP ${res.status}`);
    }
    const cvd = await res.json();
    renderCVDPanel(isSpot ? 'spot' : 'fut', cvd, series, valId, trendId);
  } catch (e) {
    // A specific exchange source has no perp market for this token (common for
    // alts like TAO on some venues) — show "N/A · not on <source>" not "error".
    const tEl = document.getElementById(trendId);
    if (tEl) { tEl.textContent = `not on ${source}`; tEl.className = 'cvd-trend neutral'; }
    const vEl = document.getElementById(valId);
    if (vEl) { vEl.textContent = 'N/A'; vEl.style.color = 'var(--muted)'; }
    if (series) series.setData([]);
    console.warn(`CVD source '${source}' failed:`, e.message);
  } finally {
    sel.classList.remove('cvd-source-loading');
  }
}

// Show a clear "no perpetual market" state on the futures CVD panel.
// Collapse the futures-CVD chart area when there is no perp market. Its
// container is flex:1, so an empty chart otherwise absorbs the whole leftover
// card height and renders as a large blank gap next to the spot card.
function _setFutCvdEmpty(empty) {
  const el = document.getElementById('futCvdChart');
  if (el) el.classList.toggle('mini-chart-empty', !!empty);
}

function setFutCvdNA() {
  const v = document.getElementById('futCvdVal');
  const t = document.getElementById('futCvdTrend');
  if (v) { v.textContent = 'N/A'; v.style.color = 'var(--muted)'; }
  if (t) { t.textContent = 'No perp market'; t.className = 'cvd-trend neutral'; }
  if (S.futCvdSeries) S.futCvdSeries.setData([]);
  _setFutCvdEmpty(true);
  const auto = document.querySelector('#futCvdSource option[value="auto"]');
  if (auto) auto.textContent = 'Auto';
}

/* ─── Selector wiring ─────────────────────────────────────────────────────── */
function wireSelectors() {
  document.getElementById('assetTabs').addEventListener('click', e => {
    const btn = e.target.closest('.asset-tab');
    if (!btn) return;
    document.querySelectorAll('.asset-tab').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    S.symbol = btn.dataset.sym;
    clearRSIChart();          // never show the old symbol's RSI while loading
    loadPatternHistory();
    loadAnalysis();
  });

  document.getElementById('tfTabs').addEventListener('click', e => {
    const btn = e.target.closest('.tf-tab');
    if (!btn) return;
    document.querySelectorAll('.tf-tab').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    S.timeframe = btn.dataset.tf;
    clearRSIChart();          // never show the old timeframe's RSI while loading
    loadAnalysis();
  });

  document.getElementById('futCvdSource').addEventListener('change', e => {
    S.futCvdSource = e.target.value;
    loadCvdFromSource('futures');
  });
}

/* ─── Strength Change Monitor ─────────────────────────────────────────────── */
const ALL_TOKENS = ['BTC','ETH','LINK','SOL','XRP','TAO','HYPE','SUI','KAS','ALGO','XMR','GRAM','ONDO','AAVE','RENDER','BNB','BLUR','ZEC','TRX','ADA','XLM','AVAX','HBAR','QNT','INJ','FET','ICP','ENJ','TNSR'];
const STRENGTH_THRESHOLD = 20;
const _STRENGTH_SNAP_KEY  = 'strength_snap_v1';
const _STRENGTH_SEEN_KEY  = 'strength_seen_v1';
let   _strengthAlerts     = [];
let   _whaleAlerts        = [];

function _getStrengthSnap() {
  try { return JSON.parse(localStorage.getItem(_STRENGTH_SNAP_KEY) || '{}'); }
  catch (_) { return {}; }
}
function _saveStrengthSnap(snap) {
  try { localStorage.setItem(_STRENGTH_SNAP_KEY, JSON.stringify(snap)); }
  catch (_) {}
}
function _getStrengthSeen() {
  try { return JSON.parse(localStorage.getItem(_STRENGTH_SEEN_KEY) || '{}'); }
  catch (_) { return {}; }
}
function _markStrengthSeen(id) {
  const seen = _getStrengthSeen();
  seen[id] = Date.now();
  const cutoff = Date.now() - 7 * 86400 * 1000;
  Object.keys(seen).forEach(k => { if (seen[k] < cutoff) delete seen[k]; });
  localStorage.setItem(_STRENGTH_SEEN_KEY, JSON.stringify(seen));
}

async function checkStrengthChanges() {
  const snap = _getStrengthSnap();
  const newAlerts = [];

  for (const sym of ALL_TOKENS) {
    try {
      const res  = await fetch(`${API}/analysis?symbol=${sym}&timeframe=1H`);
      if (!res.ok) continue;
      const data = await res.json();
      const sig  = data?.signal;
      if (!sig || sig.direction === 'NEUTRAL' || sig.strength == null) continue;

      const key      = `${sym}_1H`;
      const prev     = snap[key];
      const curr     = sig.strength;
      const dir      = sig.direction;
      const now      = Date.now();

      // First run — just snapshot, no alert
      if (prev == null) {
        snap[key] = { strength: curr, dir, ts: now };
        continue;
      }

      const delta = curr - prev.strength;
      if (Math.abs(delta) >= STRENGTH_THRESHOLD) {
        const alertId  = `str_${sym}_${now}`;
        newAlerts.push({
          id:       alertId,
          symbol:   sym,
          dir,
          from:     prev.strength,
          to:       curr,
          delta,
          ts:       now,
        });
        snap[key] = { strength: curr, dir, ts: now };
      } else {
        snap[key] = { strength: curr, dir, ts: now };
      }
    } catch (_) { /* network error for one token — skip */ }
  }

  _saveStrengthSnap(snap);

  if (newAlerts.length) {
    _strengthAlerts = [...newAlerts, ..._strengthAlerts].slice(0, 30);
    _renderNotifList();
    _recomputeBadge();
  }
}

/* ─── Engulfing Alert Notification Panel (1W) ────────────────────────────── */
const _ENGULF_SEEN_KEY = 'engulf_seen_v2';
let   _engulfAlerts    = [];
let   _patternAlerts   = [];    // confirmed chart patterns (Double Top/Bottom, H&S, triangles, flags)

// Notification-bell date-range VIEW filter. 0 = All; otherwise the last N days.
// Default is 5 (today through the last 4 days) — the widest, most useful window
// — and 5 is also the cap. It only hides items in the list; it never marks
// anything seen and does not affect the unseen badge count. Persisted so the
// choice survives reloads: a stored "0" (All) the user picked is respected, and
// only a genuinely absent value falls back to the 5-day default.
const _NOTIF_RANGE_DEFAULT = 5;
const _NOTIF_RANGE_KEY = 'notif_range_days';
let   _notifRangeDays  = (() => {
  try {
    const raw = localStorage.getItem(_NOTIF_RANGE_KEY);
    return raw == null ? _NOTIF_RANGE_DEFAULT : (parseInt(raw, 10) || 0);
  } catch (_) { return _NOTIF_RANGE_DEFAULT; }
})();

function setNotifRange(v) {
  _notifRangeDays = parseInt(v, 10) || 0;
  try { localStorage.setItem(_NOTIF_RANGE_KEY, String(_notifRangeDays)); } catch (_) {}
  _renderNotifList();
}

// Timeframe view filter for the bell. 'all' shows every timeframe; otherwise
// keep only alerts on that exact timeframe. Each alert item carries a `tf`.
const _NOTIF_TF_KEY = 'notif_tf';
let   _notifTf = (() => {
  try { return localStorage.getItem(_NOTIF_TF_KEY) || 'all'; } catch (_) { return 'all'; }
})();

function setNotifTf(v) {
  _notifTf = (v || 'all');
  try { localStorage.setItem(_NOTIF_TF_KEY, _notifTf); } catch (_) {}
  _renderNotifList();
}

// Event-TYPE view filter for the bell. Each alert item carries a `cat`; a
// category chip toggles that category on/off. We persist the OFF set (not the
// ON set) so any category added later defaults to ON without a migration. All
// categories are on by default. Like the date filter this only hides items —
// it never marks anything seen and does not change the unseen badge.
const _NOTIF_CATS_KEY = 'notif_cats_off';
let   _notifCatsOff   = (() => {
  try { return new Set(JSON.parse(localStorage.getItem(_NOTIF_CATS_KEY) || '[]')); }
  catch (_) { return new Set(); }
})();

function _catEnabled(cat) { return !_notifCatsOff.has(cat); }

function toggleNotifCat(cat) {
  if (_notifCatsOff.has(cat)) _notifCatsOff.delete(cat);
  else                        _notifCatsOff.add(cat);
  try { localStorage.setItem(_NOTIF_CATS_KEY, JSON.stringify([..._notifCatsOff])); } catch (_) {}
  _renderNotifList();
}

// Candle timestamps are OPEN times, but an alert is only KNOWN at the candle's
// close. On higher timeframes that gap is large — a 1W candle opens ~7 days
// before it closes — so filtering on the open time would hide a just-confirmed
// weekly alert (its open is already 7 days old). Recency for both the date
// filter and the sort is therefore the candle CLOSE = open + the timeframe's
// span. Strength jumps already carry a detection time, so they pass their own.
const _TF_SPAN_MS = { '1H': 3600000, '4H': 14400000, '1D': 86400000, '1W': 604800000 };
function _alertRecencyTs(openTs, tf) {
  return (openTs || 0) + (_TF_SPAN_MS[tf] || 0);
}

// Stable per-confirmation id for client-side "seen" tracking (in the shared
// strength-seen store, same as whale alerts).
function _patternSeenId(a) {
  // include the event so a later FAILURE of the same pattern is its own alert.
  // `kind` is explicit rather than a fallback for `type`: divergences carry a
  // type of 'bullish'/'bearish', which is not distinctive enough on its own to
  // stay clear of a flag's slope. Mirrors the backend's _pattern_alert_id.
  return `pattern_${a.symbol}_${a.timeframe}_${a.kind}_${a.type || ''}_${a.event || 'confirmed'}_${a.break_ts}`;
}

// Single source of truth for the bell badge: total UNSEEN across every alert type.
function _recomputeBadge() {
  const eSeen = _getSeenAlerts();
  const sSeen = _getStrengthSeen();
  const e = _engulfAlerts.filter(a => !eSeen[`engulf_${a.symbol}_${a.timestamp}`]).length;
  const s = _strengthAlerts.filter(a => !sSeen[a.id]).length;
  const w = _whaleAlerts.filter(a => !sSeen[`whale_${a.symbol}_${a.timestamp}`]).length;
  const p = _patternAlerts.filter(a => !sSeen[_patternSeenId(a)]).length;
  _updateBadge(e + s + w + p);
}

function _getSeenAlerts() {
  try { return JSON.parse(localStorage.getItem(_ENGULF_SEEN_KEY) || '{}'); }
  catch (_) { return {}; }
}
function _markSeen(id) {
  const seen = _getSeenAlerts();
  seen[id] = Date.now();
  const cutoff = Date.now() - 21 * 86400 * 1000;
  Object.keys(seen).forEach(k => { if (seen[k] < cutoff) delete seen[k]; });
  localStorage.setItem(_ENGULF_SEEN_KEY, JSON.stringify(seen));
}

function toggleNotifPanel() {
  const panel   = document.getElementById('notifPanel');
  const overlay = document.getElementById('notifOverlay');
  const bell    = document.getElementById('notifBell');
  if (!panel) return;
  const open = panel.classList.toggle('notif-panel-open');
  panel.classList.toggle('hidden', !open);
  overlay.classList.toggle('hidden', !open);
  if (open) {
    _engulfAlerts.forEach(a => _markSeen(`engulf_${a.symbol}_${a.timestamp}`));
    _strengthAlerts.forEach(a => _markStrengthSeen(a.id));
    _whaleAlerts.forEach(a => _markStrengthSeen(`whale_${a.symbol}_${a.timestamp}`));
    _patternAlerts.forEach(a => _markStrengthSeen(_patternSeenId(a)));
    _updateBadge(0);
  }
}

function clearAllAlerts() {
  _engulfAlerts.forEach(a => _markSeen(`engulf_${a.symbol}_${a.timestamp}`));
  _strengthAlerts.forEach(a => _markStrengthSeen(a.id));
  _whaleAlerts.forEach(a => _markStrengthSeen(`whale_${a.symbol}_${a.timestamp}`));
  _patternAlerts.forEach(a => _markStrengthSeen(_patternSeenId(a)));
  _strengthAlerts = [];
  _whaleAlerts = [];
  _renderNotifList();
  _updateBadge(0);
}

function _updateBadge(count) {
  const badge = document.getElementById('notifBadge');
  const bell  = document.getElementById('notifBell');
  if (!badge) return;
  if (count > 0) {
    badge.textContent = count;
    badge.classList.remove('hidden');
    bell?.classList.add('notif-bell-active');
  } else {
    badge.classList.add('hidden');
    bell?.classList.remove('notif-bell-active');
  }
}

function _renderNotifList() {
  const list = document.getElementById('notifList');
  if (!list) return;

  const engulfSeen   = _getSeenAlerts();
  const strengthSeen = _getStrengthSeen();

  // Build unified items list, newest first
  const items = [];

  _strengthAlerts.forEach(a => {
    const isUp   = a.delta > 0;
    const cls    = isUp ? 'bull' : 'bear';
    const icon   = isUp ? '📈' : '📉';
    const arrow  = isUp ? `+${a.delta}` : `${a.delta}`;
    const dtStr  = new Date(a.ts).toLocaleString('en-US', { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: true });
    const isNew  = !strengthSeen[a.id];
    items.push({ ts: a.ts, cat: 'strength', tf: '1H', html: `<div class="notif-item notif-item-${cls}${isNew ? ' notif-item-new' : ''}">
      <span class="notif-item-icon">${icon}</span>
      <div class="notif-item-body">
        <div class="notif-item-title">Strength Jump — <strong>${a.symbol}/USDT</strong> <span class="notif-dir-tag">${a.dir}</span></div>
        <div class="notif-item-sub">1H · ${a.from} → ${a.to} <span class="notif-delta ${cls}">(${arrow})</span></div>
        <div class="notif-item-time">🕐 Detected: ${dtStr}</div>
      </div>
      <button class="notif-item-view" onclick="jumpTo('${a.symbol}','1H');toggleNotifPanel()">View →</button>
    </div>` });
  });

  _whaleAlerts.forEach(a => {
    const DIR_META = {
      bullish:            { icon: '🐋', label: 'Bullish Whale',          cls: 'bull' },
      bearish:            { icon: '🐻', label: 'Bearish Whale',          cls: 'bear' },
      absorption_bull:    { icon: '🛡️', label: 'Bull Absorption',        cls: 'bull' },
      absorption_bear:    { icon: '🛡️', label: 'Bear Absorption',        cls: 'bear' },
      bullish_absorption: { icon: '💪', label: 'Bullish (Bears Failed)', cls: 'bull' },
      bearish_rejection:  { icon: '❌', label: 'Bearish Rejection',      cls: 'bear' },
    };
    const m    = DIR_META[a.direction] || { icon: '❓', label: a.direction, cls: '' };
    const id   = `whale_${a.symbol}_${a.timestamp}`;
    const seen = _getStrengthSeen();
    const isNew = !seen[id];
    const when  = a.candles_ago === 1 ? 'Last 1H candle' : `${a.candles_ago} candles ago`;
    items.push({ ts: _alertRecencyTs(a.timestamp, '1H'), cat: 'whale', tf: '1H', html: `<div class="notif-item notif-item-${m.cls}${isNew ? ' notif-item-new' : ''}">
      <span class="notif-item-icon">${m.icon}</span>
      <div class="notif-item-body">
        <div class="notif-item-title">${m.label} — <strong>${a.symbol}/USDT</strong></div>
        <div class="notif-item-sub">1H · ${a.vol_multiple}× vol · ${a.taker_ratio}% taker buy · ${when}</div>
        <div class="notif-item-time">🕐 ${a.detected_at || ''}</div>
      </div>
      <button class="notif-item-view" onclick="jumpTo('${a.symbol}','1H');toggleNotifPanel()">View →</button>
    </div>` });
  });

  _engulfAlerts.forEach(a => {
    const isBull = a.direction === 'bullish';
    const cls    = isBull ? 'bull' : 'bear';
    const icon   = isBull ? '🟢' : '🔴';
    const label  = isBull ? 'Bullish Engulfing' : 'Bearish Engulfing';
    const when   = a.candles_ago === 1 ? 'last closed 1W candle' : `${a.candles_ago} closed candles ago`;
    const id     = `engulf_${a.symbol}_${a.timestamp}`;
    const isNew  = !engulfSeen[id];
    items.push({ ts: _alertRecencyTs(a.timestamp, '1W'), cat: 'engulf', tf: '1W', html: `<div class="notif-item notif-item-${cls}${isNew ? ' notif-item-new' : ''}">
      <span class="notif-item-icon">${icon}</span>
      <div class="notif-item-body">
        <div class="notif-item-title">${label} — <strong>${a.symbol}/USDT</strong></div>
        <div class="notif-item-sub">1W confirmed · ${when} · body ${a.body_ratio}×</div>
        <div class="notif-item-msg">${isBull ? 'Potential bullish reversal' : 'Potential bearish reversal'}</div>
        ${a.detected_at ? `<div class="notif-item-time">🕐 Detected: ${a.detected_at}</div>` : ''}
      </div>
      <button class="notif-item-view" onclick="jumpTo('${a.symbol}','1W');toggleNotifPanel()">View →</button>
    </div>` });
  });

  _patternAlerts.forEach(a => {
    const failed = a.event === 'failed';
    // A divergence is momentum disagreeing with price, NOT a level breaking.
    // It has no break direction, level or target, so it needs its own copy —
    // the breakout wording below would claim something that never happened.
    const isDiv = a.kind === 'divergence';
    const isSwing = a.kind === 'rsi_swing';
    // Category for the event-type filter: divergences, flags and RSI swings are
    // their own toggles; every other chart pattern (reversals, triangles/wedges)
    // falls under "Patterns".
    const cat   = a.kind === 'divergence' ? 'divergence'
                : a.kind === 'flag'       ? 'flag'
                : a.kind === 'rsi_swing'  ? 'rsi_swing'
                :                           'pattern';
    const dir   = a.direction;
    const cls   = failed ? 'bear' : dir === 'bullish' ? 'bull' : dir === 'bearish' ? 'bear' : '';
    const icon  = failed ? '❌' : isDiv ? '🔀' : isSwing ? '📊'
                : dir === 'bullish' ? '🟢' : dir === 'bearish' ? '🔴' : '⚪';
    const arrow = a.break_dir === 'up' ? '↑' : a.break_dir === 'down' ? '↓' : '•';
    const tgt   = a.target != null ? ` · 🎯 ${fmtPrice(a.target)}` : '';
    const isNew = !strengthSeen[_patternSeenId(a)];
    const age   = a.age_candles;
    const ageStr = !age ? 'last close' : `${age} candle${age === 1 ? '' : 's'} ago`;
    const gap   = (typeof a.rsi_gap === 'number') ? ` · ${Math.abs(a.rsi_gap).toFixed(1)} RSI pts` : '';
    // Live relevance of an RSI reversal — is it still worth acting on now?
    const SWING_STATUS = {
      active:      { tag: '🟡 active',       note: '' },
      played_out:  { tag: '⚪ played out',    note: ' · the move already happened' },
      invalidated: { tag: '✕ invalidated',   note: ' · extreme broken — void' },
    };
    const st = isSwing ? (SWING_STATUS[a.status] || SWING_STATUS.active) : null;
    const sub   = failed
      ? `${a.timeframe} · pattern FAILED${a.level != null ? ` @ ${fmtPrice(a.level)}` : ''}`
      : isDiv
        ? `${a.timeframe} confirmed${gap} · ${ageStr}`
      : isSwing
        ? `${a.timeframe} · ${ageStr} · ${st.tag}`
        : `${a.timeframe} confirmed · broke ${arrow}${tgt}`;
    const msg   = failed
      ? (a.retest === 'retest_failed'
          ? 'Retest failed — broke back through the level'
          : (a.reason || 'Breakout failed'))
      : isDiv
        ? (dir === 'bullish'
            ? 'Price made a lower low, momentum did not — possible reversal up'
            : 'Price made a higher high, momentum did not — possible reversal down')
      : isSwing
        ? ((dir === 'bullish'
              ? 'RSI oversold at a swing low — momentum bottomed'
              : 'RSI overbought at a swing high — momentum topped') + st.note)
      : dir === 'bullish' ? 'Confirmed bullish break'
      : dir === 'bearish' ? 'Confirmed bearish break' : 'Breakout confirmed';
    items.push({ ts: _alertRecencyTs(a.break_ts, a.timeframe), cat, tf: (a.timeframe||''), html: `<div class="notif-item notif-item-${cls}${isNew ? ' notif-item-new' : ''}">
      <span class="notif-item-icon">${icon}</span>
      <div class="notif-item-body">
        <div class="notif-item-title">${a.label} — <strong>${a.symbol}/USDT</strong></div>
        <div class="notif-item-sub">${sub}</div>
        <div class="notif-item-msg">${msg}</div>
        ${a.detected_at ? `<div class="notif-item-time">🕐 Detected: ${a.detected_at}</div>` : ''}
      </div>
      <button class="notif-item-view" onclick="jumpTo('${a.symbol}','${a.timeframe}');toggleNotifPanel()">View →</button>
    </div>` });
  });

  // Reflect the persisted choices on the controls.
  const sel = document.getElementById('notifRange');
  if (sel && sel.value !== String(_notifRangeDays)) sel.value = String(_notifRangeDays);
  const tfSel = document.getElementById('notifTf');
  if (tfSel && tfSel.value !== _notifTf) tfSel.value = _notifTf;
  document.querySelectorAll('#notifCats .notif-cat').forEach(btn => {
    btn.classList.toggle('notif-cat-on', _catEnabled(btn.dataset.cat));
  });

  // Event-type view filter: drop items whose category chip is toggled off.
  let shown = items.filter(i => _catEnabled(i.cat));

  // Timeframe view filter: keep only alerts on the chosen timeframe ('all' = any).
  if (_notifTf && _notifTf !== 'all') {
    shown = shown.filter(i => (i.tf || '').toUpperCase() === _notifTf.toUpperCase());
  }

  // Date-range view filter: keep items whose recency (candle-close ts, see
  // _alertRecencyTs) is on or after local midnight of (today − (N−1) days), so
  // "Last 5 days" = today + the previous 4. Using close time keeps a
  // just-confirmed weekly alert visible even though its candle opened ~7d ago.
  if (_notifRangeDays > 0) {
    const cut = new Date();
    cut.setHours(0, 0, 0, 0);
    cut.setDate(cut.getDate() - (_notifRangeDays - 1));
    const cutMs = cut.getTime();
    shown = shown.filter(i => (i.ts || 0) >= cutMs);
  }

  if (!shown.length) {
    list.innerHTML = items.length
      ? '<p class="notif-empty">No alerts match the current filters.</p>'
      : '<p class="notif-empty">No alerts yet. Strength checked hourly.</p>';
    return;
  }

  shown.sort((a, b) => b.ts - a.ts);
  list.innerHTML = shown.map(i => i.html).join('');
}

async function loadEngulfAlerts() {
  try {
    const res  = await fetch(`${API}/engulf-alerts`);
    const data = await res.json();
    _engulfAlerts = data.alerts || [];
    _renderNotifList();
    _recomputeBadge();
  } catch (_) {}
}

async function loadWhaleAlerts() {
  try {
    const res  = await fetch(`${API}/whale-alerts`);
    const data = await res.json();
    _whaleAlerts = data.alerts || [];
    _renderNotifList();
    _recomputeBadge();
  } catch (_) {}
}

async function loadPatternAlerts() {
  try {
    const res  = await fetch(`${API}/pattern-alerts`);
    const data = await res.json();
    _patternAlerts = data.alerts || [];
    _renderNotifList();
    _recomputeBadge();
  } catch (_) {}
}

/* ─── Recommended Trades ─────────────────────────────────────────────────── */


async function sendToTelegram() {
  const btn   = document.getElementById('tgSendBtn');
  const icon  = document.getElementById('tgBtnIcon');
  const label = document.getElementById('tgBtnLabel');
  if (!btn || btn.disabled) return;

  btn.disabled = true;
  icon.textContent  = '⏳';
  label.textContent = 'Sending…';

  try {
    const res  = await fetch(`${API}/telegram/send`, { method: 'POST' });
    const data = await res.json();
    if (data.ok) {
      icon.textContent  = '✅';
      label.textContent = 'Sent!';
      setTimeout(() => {
        icon.textContent  = '✈️';
        label.textContent = 'Send to Telegram';
        btn.disabled = false;
      }, 3000);
    } else {
      throw new Error(data.error || 'Failed');
    }
  } catch (e) {
    icon.textContent  = '❌';
    label.textContent = e.message.includes('not configured') ? 'Bot not configured' : 'Failed — check server logs';
    setTimeout(() => {
      icon.textContent  = '✈️';
      label.textContent = 'Send to Telegram';
      btn.disabled = false;
    }, 4000);
  }
}

/* Cache key = the 4H PUBLICATION SLOT, not a wall-clock interval.

   It used to bucket every 30 minutes, which does not divide into the slots: a
   browser holding the 16:00 key kept showing the previous set until 16:30, half
   an hour after a new one had published. Keyed to the slot, the cache expires
   exactly when the thing it is caching is replaced.

   4H boundaries are the same instants in UTC and SGT, so UTC arithmetic here
   lands on the same six slots the server publishes on. */
const REC_SLOT_HOURS = 4;

function _recCacheKey() {
  const now  = new Date();
  const y    = now.getUTCFullYear();
  const m    = String(now.getUTCMonth() + 1).padStart(2, '0');
  const d    = String(now.getUTCDate()).padStart(2, '0');
  const slot = String(Math.floor(now.getUTCHours() / REC_SLOT_HOURS) * REC_SLOT_HOURS)
                 .padStart(2, '0');
  return `rec44_4h_${y}${m}${d}${slot}`;
}

function _recCacheGet() {
  try {
    const raw = localStorage.getItem(_recCacheKey());
    return raw ? JSON.parse(raw) : null;
  } catch (_) { return null; }
}

function _recCacheSet(data) {
  try {
    // Prune any old rec_ / rec2_ / rec3_ keys from previous days
    Object.keys(localStorage)
      .filter(k => /^rec\d*_/.test(k) && k !== _recCacheKey())
      .forEach(k => localStorage.removeItem(k));
    localStorage.setItem(_recCacheKey(), JSON.stringify(data));
  } catch (_) {}
}

function _strengthTier(s) {
  if (s >= 69) return 'str-confirmed';
  if (s >= 51) return 'str-strong';
  if (s >= 33) return 'str-moderate';
  return 'str-weak';
}

function _buildRecCard(r, i) {
  const isLong  = r.direction === 'LONG';
  const dirCls  = isLong ? 'bull' : 'bear';
  const dirIcon = isLong ? '▲' : '▼';
  const tps     = r.tp_targets || [];
  const tpPcts  = r.tp_pcts   || [];

  const strengthBar = `<div class="rec-str-track">
    <div class="rec-str-fill ${dirCls}" style="width:${Math.min(r.display_strength ?? r.h2_strength ?? r.strength, 100)}%"></div>
  </div>`;

  const reasons = (r.reasons || []).slice(0, 2).map(rx => {
    const isBull = rx.startsWith('▲');
    return `<li class="${isBull ? 'bull' : 'bear'}">${rx}</li>`;
  }).join('');

  const tp1  = tps[0]     != null ? fmtPrice(tps[0]) : 'N/A';
  const tp2  = tps[1]     != null ? fmtPrice(tps[1]) : 'N/A';
  const tp1p = tpPcts[0]  != null ? `+${tpPcts[0]}%` : '';
  const tp2p = tpPcts[1]  != null ? `+${tpPcts[1]}%` : '';

  // 1H+2H must agree — levels come from 2H (wider targets suit 4-24h holds)
  const tfAlign = r.aligned_tfs
    ? `<span class="rec-tf-align">✅ ${r.aligned_tfs} aligned · ${r.timeframe} levels</span>` : '';
  const btcAdj = r.btc_adj != null ? Math.abs(r.btc_adj) : '';
  const corrFactor = r.btc_corr != null ? r.btc_corr : 1.0;
  const btcWarn = r.btc_conflict
    ? `<span class="rec-btc-conflict">⚠ vs BTC ${r.btc_consensus} −${btcAdj}${corrFactor <= 0.6 ? ' (partial corr)' : ''}</span>`
    : r.btc_aligned
    ? `<span class="rec-btc-aligned">✅ with BTC ${r.btc_consensus} +${btcAdj}</span>`
    : '';

  // Parse tf labels from aligned_tfs (e.g. "1H·2H" or "2H·4H")
  const [tfLabel1, tfLabel2] = (r.aligned_tfs || '').split('·');
  // The average of the two is the RANKING key — it is what put this trade in
  // the top three — so show it next to the numbers it comes from.
  const avgTf = r.avg_tf_strength != null
    ? `<span>avg <strong>${r.avg_tf_strength}</strong></span>` : '';
  const tfBreakdown = (r.h1_strength != null && tfLabel1 && tfLabel2)
    ? `<div class="rec-tf-breakdown">
        <span>${tfLabel1} <strong>${r.h1_strength}</strong></span>
        <span>${tfLabel2} <strong>${r.h2_strength}</strong></span>
        ${avgTf}
       </div>` : '';

  // Higher-timeframe confluence badge: 1D + 1W + 1M
  const mtfBadge = (() => {
    const dirs  = r.mtf_dirs || {};
    const icons = { LONG: '▲', SHORT: '▼', NEUTRAL: '—' };
    const clses = { LONG: 'bull', SHORT: 'bear', NEUTRAL: 'neutral' };
    const items = ['1D', '1W', '1M'].map(tf => {
      const d = dirs[tf] || 'NEUTRAL';
      return `<span class="mtf-tf ${clses[d]}">${tf}&nbsp;${icons[d]}</span>`;
    }).join('');
    const ct  = r.mtf_aligned ?? 0;
    const adj = r.mtf_adj != null ? (r.mtf_adj >= 0 ? `+${r.mtf_adj}` : `${r.mtf_adj}`) : '';
    const scoreCls = ct >= 2 ? 'bull' : ct === 0 ? 'bear' : 'warn';
    const warn = r.mtf_counter ? `<span class="mtf-counter-warn">⚠ Counter-trend</span>`
               : r.mtf_confirm ? `<span class="mtf-full-confirm">✓ Confirmed</span>` : '';
    return `<div class="rec-mtf-row">
      <div class="mtf-tfs">${items}</div>
      <span class="mtf-score ${scoreCls}">${ct}/3 ${adj}</span>
      ${warn}
    </div>`;
  })();

  // Entry distance from scan-time price — compact format
  const entryDist = (() => {
    if (!r.current_price || !r.entry || r.current_price === r.entry) return '';
    const pct = ((r.entry - r.current_price) / r.current_price * 100);
    return `<span class="rec-entry-dist ${pct > 0 ? 'bear' : 'bull'}">${pct > 0 ? '+' : ''}${pct.toFixed(2)}%</span>`;
  })();
  // Detected timestamp — short format
  const detectedShort = r.detected_at
    ? r.detected_at.replace(/\d{4} · /, '').replace(' SGT', '') : '';

  return `<div class="rec-card rec-card-${dirCls}${r.btc_conflict ? ' rec-card-conflict' : ''}" data-rec-sym="${r.symbol}">
    <div class="rec-card-top">
      <span class="rec-rank">#${i+1}</span>
      <span class="rec-sym">${r.symbol}/USDT</span>
      <span class="rec-dir ${dirCls}">${dirIcon} ${r.direction}</span>
      <span class="rec-strength ${_strengthTier(r.display_strength ?? r.h2_strength)}"
            title="Strength recorded when this set was published on the 4H close.">${r.display_strength ?? r.h2_strength}/100</span>
      <span class="rec-strength-now"></span>
    </div>
    ${tfAlign}
    ${btcWarn}
    ${mtfBadge}
    ${tfBreakdown}
    <div class="rec-meta-row">
      ${detectedShort ? `<span class="rec-detected">🕐 ${detectedShort}</span>` : ''}
      <span class="rec-live-price" data-sym="${r.symbol}">—</span>
    </div>
    ${strengthBar}
    <div class="rec-levels">
      <div class="rec-lvl"><span class="rec-lbl">Entry</span><span class="rec-val">${fmtPrice(r.entry)} ${entryDist}</span></div>
      <div class="rec-lvl"><span class="rec-lbl">Stop Loss</span><span class="rec-val bear">${fmtPrice(r.sl)} ${r.sl_pct ? `<small>-${r.sl_pct}%</small>` : ''}</span></div>
      <div class="rec-lvl"><span class="rec-lbl">TP 1</span><span class="rec-val bull">${tp1} ${tp1p ? `<small>${tp1p}</small>` : ''}</span></div>
      <div class="rec-lvl"><span class="rec-lbl">TP 2</span><span class="rec-val bull">${tp2} ${tp2p ? `<small>${tp2p}</small>` : ''}</span></div>
      ${r.rr_ratio ? `<div class="rec-lvl"><span class="rec-lbl">R/R</span><span class="rec-val">${r.rr_ratio} : 1</span></div>` : ''}
      ${r.leverage  ? `<div class="rec-lvl"><span class="rec-lbl">Leverage</span><span class="rec-val ${r.leverage >= 5 ? 'bull' : ''}">${r.leverage}×</span></div>` : ''}
    </div>
    ${reasons ? `<ul class="rec-reasons">${reasons}</ul>` : ''}
    ${r.vol_tier_label ? `<span class="vol-tier-badge" style="margin-top:4px">${r.vol_tier_label}</span>` : ''}
    <button class="rec-go-btn" onclick="jumpTo('${r.symbol}','${r.view_tf || r.timeframe}')">View Analysis →</button>
  </div>`;
}

/* What to say when a slot holds no cards. The reason matters: "nothing cleared
   the bar" and "the set has not been published yet" are different facts, and
   showing the conviction-threshold copy for a database problem would be a lie. */
function _recEmptyState(data) {
  const next = '8:00 AM SGT daily close';
  const states = {
    NOT_PUBLISHED_YET: ['🗓', 'Trades Publish On The Daily Close',
      'The 4H sets are retired. Trades now publish at 8 AM SGT: the 1D top 5 every day, plus the ' +
      'business week on Saturday and the crypto week on Monday. See Published signals below.'],
    DB_NOT_CONFIGURED: ['🔌', 'Signal Store Not Configured',
      'Recommendations are served from the recorded set, and no database is configured for this deploy.'],
    DB_READ_FAILED: ['⚠️', 'Could Not Read This Slot',
      'The published set could not be read. Nothing is shown rather than showing an unrecorded set.'],
  };
  const [icon, title, desc] = states[data.reason] || ['📉', 'No High-Quality Signals Right Now',
    'All current setups are below the minimum conviction threshold (32/100). ' +
    'Waiting for stronger alignment is the correct decision — a bad trade is worse than no trade.'];
  return `<div class="rec-no-signal">
    <div class="rec-no-signal-icon">${icon}</div>
    <div class="rec-no-signal-title">${title}</div>
    <div class="rec-no-signal-desc">${desc}</div>
    <div class="rec-no-signal-next">Next set: ${next}</div>
  </div>`;
}

async function loadRecommendations() {
  const section = document.getElementById('recSection');
  const cards   = document.getElementById('recCards');
  const dateEl  = document.getElementById('recDateLabel');
  const valEl   = document.getElementById('recValidity');
  if (!section || !cards) return;

  try {
    // The cache holds one slot's published set; it expires with the slot.
    let data = _recCacheGet();
    if (!data) {
      const res = await fetch(`${API}/recommendations`);
      data = await res.json();
      // Never cache an empty slot — the set may land at any moment, and a
      // cached "nothing published" would hide it until the next boundary.
      if (data.recommendations?.length) _recCacheSet(data);
    }
    if (!data.recommendations?.length) {
      // Show section with informative message rather than hiding it
      section.classList.remove('hidden');
      if (dateEl) dateEl.textContent = data.date_label || '';
      cards.innerHTML = _recEmptyState(data);
      return;
    }

    if (dateEl) dateEl.textContent = data.date_label || '';
    if (valEl && data.valid_until_fmt) {
      valEl.textContent = `Valid until ${data.valid_until_fmt}`;
    }
    const genEl = document.getElementById('recGenerated');
    if (genEl && data.generated_fmt) {
      genEl.textContent = `⏱ Generated: ${data.generated_fmt}`;
      genEl.title = 'Rating & strength are a snapshot from this exact moment. Only changes on a 4H close: 12AM / 4AM / 8AM / 12PM / 4PM / 8PM SGT.';
    }

    // Options expiry banner — update with full BTC-priced data from recs endpoint
    if (data.options_expiry) renderOptionsBanner(data.options_expiry);

    // BTC consensus banner (replace if already rendered)
    const btcBanner = (() => {
      const bc = data.btc_consensus;
      const bs = data.btc_strength;
      if (!bc || bc === 'NEUTRAL') {
        return `<div class="btc-banner btc-neutral">⚪ BTC: Neutral — no market bias applied</div>`;
      }
      const cls  = bc === 'LONG' ? 'bull' : 'bear';
      const icon = bc === 'LONG' ? '▲' : '▼';
      return `<div class="btc-banner btc-${cls}">${icon} BTC Signal: <strong>${bc}</strong> (${bs}/100) — altcoins opposing this direction penalised −25 pts</div>`;
    })();
    const existingBanner = cards.parentElement.querySelector('.btc-banner');
    if (existingBanner) existingBanner.remove();
    cards.insertAdjacentHTML('beforebegin', btcBanner);

    const recs = data.recommendations || [];
    cards.innerHTML = recs.length
      ? recs.map(_buildRecCard).join('')
      : '<p class="rec-empty">No signals aligned today.</p>';

    section.classList.remove('hidden');
    // Fire-and-forget: refresh prices and live signal scores (non-blocking)
    _refreshRecPrices();
    _refreshRecScores(recs);
  } catch (_) {}
}

/* Show how the score has moved SINCE publication — without overwriting it.

   This used to replace .rec-strength with a freshly computed number, directly
   under a tooltip promising "a snapshot from this exact moment". The headline
   figure silently stopped being the one the trade was recorded at, and there
   was no way to tell that it had drifted.

   The published strength is the record of the decision and stays put. The live
   score is additive and labelled, so a setup that has decayed since it was
   published is visible as decay rather than quietly rewritten. */
async function _refreshRecScores(recs) {
  if (!recs?.length) return;
  const syms = recs.map(r => r.symbol).join(',');
  const tf   = recs[0]?.timeframe || '2H';
  try {
    const scores = await fetch(`${API}/scores?symbols=${syms}&tf=${tf}`).then(r => r.json());
    recs.forEach(r => {
      const live = scores[r.symbol];
      if (live?.strength == null) return;
      const card = document.querySelector(`.rec-card[data-rec-sym="${r.symbol}"]`);
      if (!card) return;
      const published = Number(r.display_strength ?? r.h2_strength);
      const now = Number(live.strength);
      const el = card.querySelector('.rec-strength-now');
      if (!el) return;
      if (!Number.isFinite(published) || !Number.isFinite(now) || now === published) {
        el.textContent = '';
        return;
      }
      const delta = now - published;
      el.textContent = `now ${now}`;
      el.className = `rec-strength-now ${delta < 0 ? 'weaker' : 'stronger'}`;
      el.title = `Published at ${published}/100 on the 4H close; scores ${now}/100 right now `
               + `(${delta > 0 ? '+' : ''}${delta}). The published figure is what was recorded.`;
    });
  } catch (_) {}
}

async function _refreshRecPrices() {
  const els  = [...document.querySelectorAll('.rec-live-price[data-sym]')];
  if (!els.length) return;
  const syms = [...new Set(els.map(el => el.dataset.sym))].join(',');
  try {
    const prices = await fetch(`${API}/prices?symbols=${syms}`).then(r => r.json());
    els.forEach(el => {
      const p = prices[el.dataset.sym];
      if (p == null) return;
      el.textContent = fmtPrice(p);

      // Stale detection: compare live price against entry price stored on card
      const card = el.closest('.rec-card');
      if (!card) return;
      const entryEl = card.querySelector('.rec-val');   // first rec-val = entry
      const entryText = entryEl?.textContent?.replace(/[$,]/g, '').trim();
      const entry = entryText ? parseFloat(entryText) : null;
      if (!entry || !p || p <= 0) return;

      const drift = Math.abs(p - entry) / entry;
      // Remove any existing stale banner
      card.querySelector('.rec-price-stale')?.remove();

      if (drift >= 0.20) {
        const pct   = (drift * 100).toFixed(0);
        const cls   = drift >= 0.35 ? 'rec-price-stale-critical' : 'rec-price-stale-warn';
        const banner = document.createElement('div');
        banner.className = `rec-price-stale ${cls}`;
        banner.innerHTML = drift >= 0.35
          ? `⛔ Entry ${pct}% from live price — signal is stale, do NOT trade`
          : `⚠️ Entry ${pct}% from live price — verify before trading`;
        card.querySelector('.rec-levels')?.before(banner);
        // Dim the entry/SL/TP levels
        card.querySelector('.rec-levels')?.classList.add('rec-levels-stale');
      } else {
        card.querySelector('.rec-levels')?.classList.remove('rec-levels-stale');
      }
    });
  } catch (_) {}
}

function jumpTo(sym, tf) {
  document.querySelectorAll('.asset-tab').forEach(b => {
    b.classList.toggle('active', b.dataset.sym === sym);
  });
  document.querySelectorAll('.tf-tab').forEach(b => {
    b.classList.toggle('active', b.dataset.tf === tf);
  });
  S.symbol    = sym;
  S.timeframe = tf;
  loadAnalysis();
  window.scrollTo({ top: 0, behavior: 'smooth' });
}

async function refresh() {
  await loadAnalysis();
  await loadTicker();
  await loadLivePrices();          // re-verify now, don't wait for the 45s poll
}

/* ─── Order Book Walls ────────────────────────────────────────────────────── */
function renderOrderBook(ob) {
  const buyEl   = document.getElementById('bigBuyBody');
  const sellEl  = document.getElementById('bigSellBody');
  const buySrc  = document.getElementById('obBuySource');
  const sellSrc = document.getElementById('obSellSource');
  if (!buyEl || !sellEl) return;

  if (!ob || !ob.biggest_bid) {
    const msg = '<p class="empty">Order book data unavailable</p>';
    buyEl.innerHTML = sellEl.innerHTML = msg;
    if (buySrc)  buySrc.textContent = 'Unavailable';
    if (sellSrc) sellSrc.textContent = 'Unavailable';
    return;
  }

  const srcLabel = ob.source ? ob.source.replace('_', ' ').replace(/\b\w/g, c => c.toUpperCase()) : 'Live';
  if (buySrc)  buySrc.textContent = srcLabel;
  if (sellSrc) sellSrc.textContent = srcLabel;

  // ── Imbalance badge ────────────────────────────────────────────────────────
  const ratio = ob.bid_ask_ratio || 1;
  const imb   = ob.imbalance || 'balanced';
  const imbCfg = {
    strong_bid: { color: '#10b981', bg: 'rgba(16,185,129,.15)', label: `▲▲ Strong Buy Pressure  ${ratio.toFixed(2)}×`, icon: '🟢' },
    bid_heavy:  { color: '#34d399', bg: 'rgba(52,211,153,.12)', label: `▲ Bid-Heavy  ${ratio.toFixed(2)}×`,            icon: '🟢' },
    balanced:   { color: 'var(--muted)', bg: 'transparent',    label: `Balanced  ${ratio.toFixed(2)}×`,               icon: '⚪' },
    ask_heavy:  { color: '#f87171', bg: 'rgba(248,113,113,.12)',label: `▼ Ask-Heavy  ${(1/ratio).toFixed(2)}×`,        icon: '🔴' },
    strong_ask: { color: '#ef4444', bg: 'rgba(239,68,68,.15)', label: `▼▼ Strong Sell Pressure  ${(1/ratio).toFixed(2)}×`, icon: '🔴' },
  };
  const ic = imbCfg[imb] || imbCfg.balanced;
  const imbHTML = `<div class="ob-imbalance" style="background:${ic.bg};border-color:${ic.color};color:${ic.color}">
    ${ic.icon} ${ic.label}
    <span class="ob-imb-detail">${fmtK(ob.near_bid_usd)} bid vs ${fmtK(ob.near_ask_usd)} ask within ±2%</span>
  </div>`;

  // ── Wall renderer (depth bars) ─────────────────────────────────────────────
  function wallsHTML(walls, kind) {
    if (!walls || !walls.length) return '<p class="empty">—</p>';
    const maxUsd = walls[0].usd_value;
    return walls.map((w, i) => {
      const barPct  = Math.round(w.usd_value / maxUsd * 100);
      const usdVal  = w.usd_value >= 1e9 ? `$${(w.usd_value/1e9).toFixed(2)}B`
                    : w.usd_value >= 1e6 ? `$${(w.usd_value/1e6).toFixed(2)}M`
                    : `$${(w.usd_value/1e3).toFixed(1)}K`;
      const distAbs = Math.abs(w.distance_pct);
      const distStr = distAbs < 0.01 ? 'at market'
                    : w.distance_pct > 0 ? `+${w.distance_pct.toFixed(2)}% above`
                    :                      `${w.distance_pct.toFixed(2)}% below`;
      const sigColors  = { high: '#10b981', medium: '#f59e0b', low: 'var(--muted2)' };
      const barColor   = kind === 'buy' ? '#10b981' : '#ef4444';
      const sigColor   = sigColors[w.significance] || 'var(--muted2)';
      const dlabColors = { Immediate: '#f59e0b', Near: 'var(--muted2)', Far: 'var(--muted2)' };
      const dlabColor  = dlabColors[w.dist_label] || 'var(--muted2)';
      const mcapStr    = w.mcap_pct != null
        ? `<span style="color:${sigColor}">${w.mcap_pct >= 0.01 ? '⚡' : w.mcap_pct >= 0.001 ? '〰' : '·'} ${w.mcap_pct.toFixed(3)}% mcap</span>` : '';
      const topWall    = i === 0 ? ' ob-wall-top' : '';
      return `<div class="ob-wall${topWall}">
        <div class="ob-wall-header">
          <span class="ob-wall-price">${fmtPrice(w.price)}</span>
          <span class="ob-wall-usd">${usdVal}</span>
          <span class="ob-wall-dlabel" style="color:${dlabColor}">${w.dist_label} · ${distStr}</span>
        </div>
        <div class="ob-bar-track">
          <div class="ob-bar-fill" style="width:${barPct}%;background:${barColor}"></div>
        </div>
        ${mcapStr ? `<div class="ob-wall-mcap">${mcapStr}</div>` : ''}
      </div>`;
    }).join('');
  }

  // ── Air pocket warnings ────────────────────────────────────────────────────
  function airHTML(pocket, side) {
    if (!pocket) return '';
    const dir = side === 'below' ? '📉 below' : '📈 above';
    return `<div class="ob-air-pocket">
      ⚠ Air pocket ${dir}: <strong>${pocket.gap_pct.toFixed(1)}% gap</strong>
      ${fmtPrice(pocket.price_from)} → ${fmtPrice(pocket.price_to)} — thin liquidity, fast move risk
    </div>`;
  }

  buyEl.innerHTML  = imbHTML
    + wallsHTML(ob.top_bids, 'buy')
    + airHTML(ob.air_pocket_below, 'below');
  sellEl.innerHTML = wallsHTML(ob.top_asks, 'sell')
    + airHTML(ob.air_pocket_above, 'above');
}

/* ─── Options Expiry Banner ───────────────────────────────────────────────── */
function renderOptionsBanner(opts) {
  const el = document.getElementById('optionsBanner');
  if (!el) return;
  if (!opts || !opts.next_expiry) { el.classList.add('hidden'); return; }

  const ne      = opts.next_expiry;
  const bias    = opts.bias || {};
  const days    = ne.days_to_expiry;
  const hours   = ne.hours_to_expiry;
  const etype   = ne.type || 'weekly';
  const inWin   = bias.in_window;

  // Only show if quarterly/monthly or within 7 days of weekly
  if (etype === 'weekly' && days > 3) { el.classList.add('hidden'); return; }

  const typeEmoji = { quarterly: '🔴', monthly: '🟡', weekly: '🟢' }[etype] || '📅';
  const typeLabel = { quarterly: 'QUARTERLY', monthly: 'Monthly', weekly: 'Weekly' }[etype] || '';
  const countdown = days === 0 ? `${hours}h left` : `${days}d ${hours}h`;
  const isLive    = opts.data_source === 'deribit';

  // Bias badge
  let biasHtml = '';
  if (bias.bias && bias.bias !== 'neutral') {
    const biasCls  = bias.bias === 'bearish' ? 'opts-bear' : 'opts-bull';
    const biasIcon = bias.bias === 'bearish' ? '▼ Price pinning DOWN' : '▲ Price pinning UP';
    const strLabel = inWin ? ` · signal strength ${bias.strength}/100` : ' (outside pinning window)';
    biasHtml = `<span class="opts-bias-badge ${biasCls}" title="Max pain is ${bias.bias === 'bullish' ? 'above' : 'below'} current price — market makers benefit from price moving ${bias.bias === 'bullish' ? 'up' : 'down'} toward max pain before expiry">${biasIcon}${strLabel}</span>`;
  }

  // Live data row: max pain + put/call + notional
  const fmtN = (v) => {
    if (!v) return null;
    return v >= 1e9 ? `$${(v/1e9).toFixed(1)}B` : `$${(v/1e6).toFixed(0)}M`;
  };
  const maxPain   = bias.max_pain   ? `Max Pain $${Number(bias.max_pain).toLocaleString()}` : null;
  const pc        = bias.put_call_ratio != null ? bias.put_call_ratio : null;
  const pcLabel   = pc != null ? (pc > 1.2 ? 'put-heavy (bearish bets)' : pc < 0.8 ? 'call-heavy (bullish bets)' : 'balanced') : null;
  const pcRatio   = pc != null ? `Put/Call ${pc.toFixed(2)} — ${pcLabel}` : null;
  const notional  = fmtN(ne.notional_usd || opts.total_notional);
  const liveStats = [maxPain, pcRatio, notional].filter(Boolean);
  const liveHtml  = liveStats.length
    ? `<div class="opts-live-stats">${liveStats.map(s => `<span class="opts-stat">${s}</span>`).join('')}${isLive ? '<span class="opts-src">live · Deribit</span>' : ''}</div>`
    : (isLive ? '<div class="opts-live-stats"><span class="opts-src">live · Deribit</span></div>' : '');

  // Upcoming expiries mini-row (show notional if available)
  const upcoming = (opts.upcoming || []).slice(0, 4);
  const upcomingHtml = upcoming.map(u => {
    const cls  = { quarterly: 'opts-q', monthly: 'opts-m', weekly: 'opts-w' }[u.type] || '';
    const pain = u.max_pain ? ` pain $${Number(u.max_pain).toLocaleString()}` : '';
    const not  = u.notional_usd ? ` ${fmtN(u.notional_usd)}` : '';
    return `<span class="opts-cal-pill ${cls}" title="${u.type}${pain}${not}">${u.label} <small>${u.days_to_expiry}d${not}</small></span>`;
  }).join('');

  el.className = `options-banner opts-${etype}${inWin ? ' opts-active' : ''}`;
  el.innerHTML = `
    <div class="opts-main">
      ${typeEmoji} <strong>${typeLabel} Options Expiry</strong>
      <span class="opts-date">${ne.label}</span>
      <span class="opts-countdown">${countdown}</span>
      ${biasHtml}
    </div>
    ${liveHtml}
    ${bias.description ? `<div class="opts-desc">${bias.description}</div>` : ''}
    <div class="opts-cal">${upcomingHtml}</div>
  `;
  el.classList.remove('hidden');
}

/* ─── Holiday Banner ──────────────────────────────────────────────────────── */
function renderHolidayBanner(holidays) {
  const el = document.getElementById('holidayBanner');
  if (!el) return;
  if (!holidays || !holidays.length) {
    el.classList.add('hidden');
    return;
  }

  const pills = holidays.map(h => {
    const when = h.days_away === 0 ? 'Today' :
                 h.days_away === 1 ? 'Tomorrow' :
                 `in ${h.days_away}d`;
    return `<span class="hol-pill impact-${h.impact}" title="${h.region}">
      ${h.name} · ${when}
    </span>`;
  }).join('');

  el.className = 'holiday-banner';
  el.innerHTML = `🔔 <strong>Upcoming Holidays — expect reduced liquidity:</strong>
    <span class="hol-items">${pills}</span>`;
}

/* ─── Bootstrap ───────────────────────────────────────────────────────────── */
async function renderAssetTabs() {
  const container = document.getElementById('assetTabs');
  let symbols = [];
  try {
    const res  = await fetch('/api/market-caps');
    const data = await res.json();           // [{symbol, market_cap}, ...]
    symbols = data.map(d => d.symbol);
  } catch (_) {
    // fallback: use ALL_TOKENS order if endpoint unreachable
    symbols = ALL_TOKENS;
  }
  container.innerHTML = symbols.map((sym, i) =>
    `<button class="asset-tab${i === 0 ? ' active' : ''}" data-sym="${sym}">${sym}</button>`
  ).join('');
  // set active symbol to first in sorted list
  S.symbol = symbols[0] || S.symbol;
}

document.addEventListener('DOMContentLoaded', async () => {
  // Fire the two panels that depend on NOTHING here first, and do not await
  // them. They used to sit behind `await renderAssetTabs()`, so a slow
  // /api/market-caps response held up the recommendations and the tracker even
  // though neither needs the asset tabs — the page looked empty for as long as
  // that one fetch took.
  loadRecommendations();
  loadTracker();
  loadPatternHistory();
  loadHlStatus();
  // Positions table (admin only) — keep entry/mark/P&L/SL/TP current.
  setInterval(() => {
    const sec = document.getElementById('hlStatusCard');
    if (!document.hidden && sec && sec.style.display !== 'none') loadHlPositions();
  }, 30000);

  await renderAssetTabs();   // build tabs sorted by live market cap first
  wireSelectors();
  initCharts();
  initLegendToggles();
  renderMyTrades();
  loadTicker().then(loadLivePrices);   // full baseline, then an immediate live tick
  loadAnalysis();
  loadEngulfAlerts();
  checkStrengthChanges();
  loadWhaleAlerts();
  loadPatternAlerts();
  loadMacro();
  loadCalendar();
  setInterval(loadWhaleAlerts, 5 * 60 * 1000);
  setInterval(loadPatternAlerts, 30 * 60 * 1000);   // matches the endpoint's 30-min cache
  setInterval(loadMacro, 6 * 60 * 60 * 1000);   // macro updates a few times/day at most

  // Ticker: heavy full refresh every 5 min (rebuilds the change baseline), plus
  // a lightweight live-price poll every 45s so the header prices stay current.
  setInterval(() => loadTicker().then(loadLivePrices), 5 * 60 * 1000);
  setInterval(loadLivePrices, 45 * 1000);
  setInterval(renderTicker, 15 * 1000); // age prices even while requests fail
  setInterval(checkStrengthChanges, 60 * 60 * 1000);
  // The monitor only advances signals on CLOSED candles, so polling faster than
  // this would just re-render identical rows.
  setInterval(loadTracker, 5 * 60 * 1000);
});

/* ─── Macro economic events ───────────────────────────────────────────────── */
async function loadMacro() {
  const sec = document.getElementById('macroSection');
  if (!sec) return;
  try {
    const res = await fetch(`${API}/macro`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    renderMacro(data);
  } catch (e) {
    console.warn('Macro load failed:', e.message);
    sec.style.display = 'none';
  }
}

/* ─── GOMINING tokenomics ─────────────────────────────────────────────────── */
function renderGtk(gtk, symbol) {
  const sec  = document.getElementById('gtkSection');
  const grid = document.getElementById('gtkGrid');
  if (!sec || !grid) return;
  if (symbol !== 'GOMINING') { sec.style.display = 'none'; return; }
  sec.style.display = '';
  if (!gtk) {
    // Never hide silently — a transient CoinGecko/Etherscan failure looks
    // identical to "feature missing" otherwise. Data retries within 10 min.
    grid.innerHTML = '<div class="etf-unavailable">Tokenomics data temporarily unavailable — retrying automatically (supply via CoinGecko, burns via Etherscan)</div>';
    return;
  }

  const s = gtk.supply || {};
  const b = gtk.burns;
  const supCls = v => v == null ? '' : v <= -0.1 ? 'bull' : v >= 0.1 ? 'bear' : '';
  const fmtPct = v => v == null ? '—' : `${v > 0 ? '+' : ''}${v}%`;

  const tiles = [];
  tiles.push(`
    <div class="etf-stat"><span class="etf-stat-lbl">Circulating supply</span>
      <span class="etf-stat-val">${s.supply_now_m != null ? s.supply_now_m + 'M' : '—'}</span></div>
    <div class="etf-stat"><span class="etf-stat-lbl">Supply 7d</span>
      <span class="etf-stat-val ${supCls(s.supply_7d_pct)}">${fmtPct(s.supply_7d_pct)}</span></div>
    <div class="etf-stat"><span class="etf-stat-lbl">Supply 30d</span>
      <span class="etf-stat-val ${supCls(s.supply_30d_pct)}">${fmtPct(s.supply_30d_pct)}</span></div>
    <div class="etf-stat"><span class="etf-stat-lbl">Next Burn &amp; Mint</span>
      <span class="etf-stat-val">${gtk.next_epoch || '—'} (${gtk.days_to_epoch}d)</span></div>`);
  if (b) {
    tiles.push(`
      <div class="etf-stat"><span class="etf-stat-lbl">Burned 7d (on-chain)</span>
        <span class="etf-stat-val bull">${(b.burn_7d || 0).toLocaleString()} GOMINING</span></div>
      <div class="etf-stat"><span class="etf-stat-lbl">Burned 35d</span>
        <span class="etf-stat-val bull">${(b.burn_35d || 0).toLocaleString()}</span></div>`);
  }
  const mt = gtk.maintenance;
  if (mt) {
    const wowCls = mt.wow_ratio == null ? '' : mt.wow_ratio >= 1.1 ? 'bull' : mt.wow_ratio <= 0.9 ? 'bear' : '';
    tiles.push(`
      <div class="etf-stat"><span class="etf-stat-lbl">Maintenance paid 7d</span>
        <span class="etf-stat-val">${(mt.maint_7d || 0).toLocaleString()} GMT</span></div>
      <div class="etf-stat"><span class="etf-stat-lbl">Maintenance WoW</span>
        <span class="etf-stat-val ${wowCls}">${mt.wow_ratio != null ? ((mt.wow_ratio-1)*100 >= 0 ? '+' : '') + ((mt.wow_ratio-1)*100).toFixed(0) + '%' : '—'}</span></div>`);
  }
  // Daily maintenance-paid trend (on-chain) — mini bar sparkline
  let dailyHtml = '';
  const dd = mt?.daily;
  if (dd && dd.length >= 3) {
    const mx = Math.max(...dd.map(d => d.amount)) || 1;
    const trendCls = (mt.avg_per_day != null && mt.avg_per_day_prev)
      ? (mt.avg_per_day > mt.avg_per_day_prev * 1.05 ? 'bull'
         : mt.avg_per_day < mt.avg_per_day_prev * 0.95 ? 'bear' : '') : '';
    const bars = dd.map(d => `<div class="gtk-bar-wrap" title="${d.date}: ${d.amount.toLocaleString()} GMT">
        <div class="gtk-bar" style="height:${Math.max(4, d.amount / mx * 100)}%"></div></div>`).join('');
    dailyHtml = `
      <div class="gtk-daily-hdr">Daily maintenance paid (21d, on-chain)
        <span class="${trendCls}">avg ${(mt.avg_per_day||0).toLocaleString()}/d${
          mt.avg_per_day_prev ? ` (${mt.avg_per_day>mt.avg_per_day_prev?'+':''}${Math.round((mt.avg_per_day/mt.avg_per_day_prev-1)*100)}% vs prior 7d)` : ''}</span></div>
      <div class="gtk-barchart">${bars}</div>`;
  }

  // Large GMT movements — trend-setters (locks/unlocks/whales)
  let movesHtml = '';
  const mv = gtk.large_moves;
  if (mv && mv.length) {
    const rows = mv.map(m => {
      const ago = Math.round((Date.now() - m.ts) / 86400000);
      const cls = m.kind.includes('burn') ? 'bull' : m.kind === 'whale transfer' ? '' : 'bear';
      return `<div class="gtk-move-row">
        <span class="gtk-move-amt ${cls}">${(m.amount/1e6).toFixed(2)}M</span>
        <span class="gtk-move-kind">${m.kind}</span>
        <span class="gtk-move-cp">${m.from_lbl} → ${m.to_lbl}</span>
        <span class="gtk-move-age">${ago===0?'today':ago+'d'}</span></div>`;
    }).join('');
    movesHtml = `<div class="gtk-daily-hdr" style="margin-top:10px">Large GMT moves (14d, ≥1M) — potential lock/unlock/whale</div>
      <div class="gtk-moves">${rows}</div>`;
  }

  grid.innerHTML = `
    <div class="etf-stats" style="grid-template-columns:repeat(auto-fit,minmax(160px,1fr))">${tiles.join('')}</div>
    ${dailyHtml}
    ${movesHtml}
    <div class="macro-reason" style="margin-top:8px">${
      [gtk.note, gtk.maint_note, gtk.epoch_note,
       gtk.onchain_ready ? '' : '<em>Add ETHERSCAN_API_KEY to unlock on-chain burn tracking</em>']
        .filter(Boolean).join(' · ')}</div>
    ${_renderGtkManual()}`;
}

/* ─── GoMining manual weekly tokenomics (app-only figures, this device) ─────── */
const GTK_MANUAL_KEY = 'gtk_manual_v1';
const _gtkManual = {
  read()  { try { return JSON.parse(localStorage.getItem(GTK_MANUAL_KEY) || '[]'); } catch (_) { return []; } },
  write(l){ try { localStorage.setItem(GTK_MANUAL_KEY, JSON.stringify(l)); } catch (_) {} },
};

function _renderGtkManual() {
  const log = _gtkManual.read();
  const last = log[log.length - 1];
  const prev = log[log.length - 2];
  const arrow = (cur, pv, goodUp) => {
    if (pv == null || cur == null) return '';
    const up = cur > pv, same = cur === pv;
    const good = same ? '' : (up === goodUp ? 'bull' : 'bear');
    return ` <span class="${good}">${same ? '' : up ? '↑' : '↓'}</span>`;
  };
  let latestHtml = '';
  if (last) {
    // mint ratio <1 = deflationary (good); locked/tvl/apr/maintained rising = good
    latestHtml = `
      <div class="etf-stats" style="grid-template-columns:repeat(auto-fit,minmax(140px,1fr));margin-top:6px">
        <div class="etf-stat"><span class="etf-stat-lbl">Mint ratio</span>
          <span class="etf-stat-val ${last.mint != null && last.mint < 1 ? 'bull' : last.mint > 1 ? 'bear' : ''}">×${last.mint ?? '—'}${arrow(last.mint, prev?.mint, false)}</span></div>
        <div class="etf-stat"><span class="etf-stat-lbl">Total locked</span>
          <span class="etf-stat-val">${last.locked != null ? last.locked + 'M' : '—'}${arrow(last.locked, prev?.locked, true)}</span></div>
        <div class="etf-stat"><span class="etf-stat-lbl">TVL (locked %)</span>
          <span class="etf-stat-val">${last.tvl != null ? last.tvl + '%' : '—'}${arrow(last.tvl, prev?.tvl, true)}</span></div>
        <div class="etf-stat"><span class="etf-stat-lbl">Maintained %</span>
          <span class="etf-stat-val">${last.maint != null ? last.maint + '%' : '—'}${arrow(last.maint, prev?.maint, true)}</span></div>
        <div class="etf-stat"><span class="etf-stat-lbl">veGOMINING APR</span>
          <span class="etf-stat-val">${last.apr != null ? last.apr + '%' : '—'}${arrow(last.apr, prev?.apr, true)}</span></div>
      </div>
      <div class="macro-reason" style="margin-top:4px">Logged ${last.date}${prev ? ` · vs ${prev.date}${_gtkGap(prev.date, last.date)}` : ''} · from GoMining app (not on-chain)</div>`;
  }
  const today = new Date().toISOString().slice(0, 10);
  // Prior entries as a compact history so a backfill is easy to see
  const hist = log.slice(-6).reverse().map(e =>
    `<span class="gtk-hist-chip" title="mint ×${e.mint ?? '—'} · locked ${e.locked ?? '—'}M · TVL ${e.tvl ?? '—'}%">${e.date}</span>`).join('');
  return `
    <details class="gtk-manual">
      <summary>📝 Log weekly tokenomics (mint ratio · locked · TVL · APR — app-only)</summary>
      <div class="gtk-manual-form">
        <label>Week of<input id="gtkDate" type="date" value="${today}" max="${today}"></label>
        <label>Mint ratio ×<input id="gtkMint" type="number" step="0.001" placeholder="0.979"></label>
        <label>Total locked (M)<input id="gtkLocked" type="number" step="0.1" placeholder="245.9"></label>
        <label>TVL locked %<input id="gtkTvl" type="number" step="0.1" placeholder="61"></label>
        <label>Maintained %<input id="gtkMaint" type="number" step="0.1" placeholder="46.18"></label>
        <label>veGOMINING APR %<input id="gtkApr" type="number" step="0.1" placeholder="21.42"></label>
        <button onclick="saveGtkManual()">Save</button>
      </div>
      <div class="gtk-manual-note">Miss a week? Change the date to backfill it — entries auto-sort and the trend always compares your two most recent dates.</div>
      ${hist ? `<div class="gtk-hist">Logged: ${hist}</div>` : ''}
    </details>
    ${latestHtml}`;
}

// Gap note between two ISO dates, e.g. " · 2wk gap" when a week was skipped
function _gtkGap(a, b) {
  const d = Math.round((new Date(b) - new Date(a)) / 86400000);
  if (d >= 10) return ` · ${Math.round(d / 7)}wk gap`;
  return '';
}

function saveGtkManual() {
  const num = id => { const v = parseFloat(document.getElementById(id)?.value); return isFinite(v) ? v : null; };
  const date = document.getElementById('gtkDate')?.value || new Date().toISOString().slice(0, 10);
  const entry = { date,
    mint: num('gtkMint'), locked: num('gtkLocked'), tvl: num('gtkTvl'),
    maint: num('gtkMaint'), apr: num('gtkApr') };
  if (entry.mint == null && entry.locked == null && entry.tvl == null) {
    alert('Enter at least the mint ratio, locked, or TVL from the GoMining app.');
    return;
  }
  const log = _gtkManual.read();
  const i = log.findIndex(e => e.date === entry.date);   // replace same date
  if (i >= 0) log[i] = entry; else log.push(entry);
  log.sort((x, y) => x.date < y.date ? -1 : 1);          // keep chronological
  while (log.length > 60) log.shift();
  _gtkManual.write(log);
  renderGtk(S.analysis?.gomining_tokenomics, S.analysis?.symbol);   // re-render
}

/* ─── Bittensor / TAO ecosystem ───────────────────────────────────────────── */
/* ─── TAO daily pool-flow dashboard (ETF-flow style) ──────────────────────── */
function renderTaoFlowHist(eco, symbol) {
  const sec  = document.getElementById('taoFlowSection');
  const grid = document.getElementById('taoFlowGrid');
  if (!sec || !grid) return;
  const daily = eco?.flow?.daily || [];
  const fc    = eco?.flow_cmp || {};
  if (symbol !== 'TAO' || (!daily.length && fc.today == null)) { sec.style.display = 'none'; return; }
  sec.style.display = '';

  const fmtT = v => v == null ? '—' :
    `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(v) >= 1e6 ? (Math.abs(v)/1e6).toFixed(2)+'M' : Math.abs(v).toLocaleString()} τ`;
  const cls = v => v == null ? '' : v > 0 ? 'bull' : v < 0 ? 'bear' : '';

  // Comparison tiles — today vs prev 24h, vs 7d pace, vs 30d pace
  const tile = (lbl, val, vCls, sub) => `
    <div class="etf-stat tao-stat">
      <span class="etf-stat-lbl">${lbl}</span>
      <span class="etf-stat-val ${vCls || ''}">${val}</span>
      <span class="tao-stat-why">${sub || ''}</span>
    </div>`;
  const tiles = [];
  if (fc.today != null) {
    let sub = '';
    if (fc.prev_24h != null) {
      if (fc.today > 0 && fc.prev_24h > 0)      sub = `×${(fc.today / fc.prev_24h).toFixed(1)} vs prev 24h (${fmtT(fc.prev_24h)})`;
      else if (fc.today > 0 && fc.prev_24h <= 0) sub = `flipped + — prev 24h was ${fmtT(fc.prev_24h)}`;
      else if (fc.today <= 0 && fc.prev_24h > 0) sub = `flipped − — prev 24h was ${fmtT(fc.prev_24h)}`;
      else                                       sub = `prev 24h ${fmtT(fc.prev_24h)}`;
      if (fc.prev_est) sub += ' (est.)';
    }
    tiles.push(tile('Today (24h)', fmtT(fc.today), cls(fc.today), sub));
  }
  if (fc.d7_total != null)
    tiles.push(tile('7 days', fmtT(fc.d7_total), cls(fc.d7_total),
      `avg ${fmtT(fc.d7_daily_avg)}/day${fc.today != null && fc.d7_daily_avg ? ` · today ×${(fc.today / fc.d7_daily_avg).toFixed(1)}` : ''}`));
  if (fc.d30_total != null)
    tiles.push(tile('30 days', fmtT(fc.d30_total), cls(fc.d30_total),
      `avg ${fmtT(fc.d30_daily_avg)}/day`));

  // Daily bars — same visual language as the BTC ETF flow card
  let chart = '';
  if (daily.length >= 2) {
    const mx = Math.max(...daily.map(d => Math.abs(d.net))) || 1;
    const bars = daily.map(d => {
      const h = Math.max(6, Math.round(Math.abs(d.net) / mx * 100));
      return `<div class="etf-bar-wrap" title="${d.date}: ${fmtT(d.net)}">
        <div class="etf-bar ${d.net >= 0 ? 'etf-bar-in' : 'etf-bar-out'}" style="height:${h}%"></div>
      </div>`;
    }).join('');
    chart = `<div class="etf-barchart" style="margin-top:10px">${bars}</div>
      <div class="etf-bar-legend"><span>${daily[0].date}</span>
        <span>net TAO/day · ${daily.length} days of history</span>
        <span>${daily[daily.length - 1].date}</span></div>`;
  } else {
    chart = `<div class="tao-stat-why" style="margin-top:8px">Daily history builds up as Taostats
      snapshots accumulate — bars appear once ≥2 days are available.</div>`;
  }

  grid.innerHTML = `
    <div class="etf-stats" style="grid-template-columns:repeat(auto-fit,minmax(170px,1fr))">${tiles.join('')}</div>
    ${chart}`;
}

function renderTaoEco(eco, symbol) {
  const sec  = document.getElementById('taoEcoSection');
  const grid = document.getElementById('taoEcoGrid');
  if (!sec || !grid) return;
  if (symbol !== 'TAO') { sec.style.display = 'none'; return; }
  sec.style.display = '';
  if (!eco) {
    grid.innerHTML = '<div class="etf-unavailable">Ecosystem data temporarily unavailable — Taostats fetch retrying (rate limit is 5 calls/min; data refreshes within a few minutes)</div>';
    return;
  }

  const st = eco.stats || {}, fl = eco.flow || {}, sn = eco.subnets || {};
  const fmtTao = v => v == null ? '—' :
    `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(v) >= 1e6 ? (Math.abs(v)/1e6).toFixed(2)+'M' : Math.abs(v).toLocaleString()} τ`;
  const flCls = v => v == null ? '' : v > 0 ? 'bull' : v < 0 ? 'bear' : '';

  // Each tile carries a one-line explanation so the parameters are
  // self-documenting (mobile has no hover tooltips).
  const tile = (label, val, cls, why) => `
    <div class="etf-stat tao-stat">
      <span class="etf-stat-lbl">${label}</span>
      <span class="etf-stat-val ${cls || ''}">${val}</span>
      <span class="tao-stat-why">${why}</span>
    </div>`;

  const tiles = [];
  if (st.staked_pct != null)
    tiles.push(tile('Supply staked', `${st.staked_pct}%`, '',
      'Share of all TAO locked in staking — high % = thin liquid float, moves amplify both ways'));
  if (st.alpha_share_pct != null)
    tiles.push(tile('Stake in Alphas vs Root', `${st.alpha_share_pct}%`, '',
      'Of staked TAO, how much is in subnet Alpha pools vs parked on root — rising = dTAO adoption, real subnet conviction'));
  if (fl.net_24h_tao != null)
    tiles.push(tile('Subnet pool flow 24h', fmtTao(fl.net_24h_tao), flCls(fl.net_24h_tao),
      'Net TAO entering (+) or leaving (−) Alpha pools today — the ETF-flow equivalent for TAO'));
  if (fl.net_7d_tao != null)
    tiles.push(tile('Subnet pool flow 7d', fmtTao(fl.net_7d_tao), flCls(fl.net_7d_tao),
      'Weekly net: inflow locks supply (bullish), outflow = unstaking headed for exchanges (bearish)'));
  if (sn.count != null)
    tiles.push(tile('Active subnets', sn.count, '',
      'Subnets competing for emissions — ecosystem size'));
  if (sn.breadth_pct != null)
    tiles.push(tile('Alpha breadth (7d up)', `${sn.breadth_pct}%`,
      sn.breadth_pct >= 60 ? 'bull' : sn.breadth_pct <= 30 ? 'bear' : '',
      '% of subnet tokens up this week — ≥60% = broad demand, ≤30% = narrow market, few winners'));
  if (sn.top5_emission_pct != null)
    tiles.push(tile('Top-5 emission share', `${sn.top5_emission_pct}%`, '',
      'How concentrated rewards are — high = winner-take-most, watch the leaders'));

  // 🏆 Subnet inflow leaders + Σ flow momentum (today vs prev 24h / 7d / 30d pace)
  let leadersBox = '';
  const ld = eco.flow_leaders;
  const fc = eco.flow_cmp || {};
  if ((ld && (ld.h24 || ld.d7 || ld.d30)) || fc.today != null) {
    // Per-window Σ total + comparison chip
    const sigma = (win) => {
      if (win === 'h24' && fc.today != null) {
        let cmpTxt = '';
        if (fc.prev_24h != null) {
          if (fc.prev_24h > 0 && fc.today > 0) {
            const r = fc.today / fc.prev_24h;
            cmpTxt = r >= 1.15 ? `×${r.toFixed(1)} vs prev 24h ↑` : r <= 0.85 ? `×${r.toFixed(1)} vs prev 24h ↓` : '≈ prev 24h';
          } else if (fc.today > 0 && fc.prev_24h <= 0) cmpTxt = 'flipped + (prev 24h was outflow)';
          else if (fc.today <= 0 && fc.prev_24h > 0)  cmpTxt = 'flipped − (prev 24h was inflow)';
          else cmpTxt = `prev 24h ${fmtTao(fc.prev_24h)}`;
          cmpTxt += fc.prev_est ? ' ~' : '';
        }
        return `<span class="tao-lead-sigma ${flCls(fc.today)}">Σ ${fmtTao(fc.today)}</span>${cmpTxt ? `<span class="sn-chip">${cmpTxt}</span>` : ''}`;
      }
      if (win === 'd7' && fc.d7_total != null)
        return `<span class="tao-lead-sigma ${flCls(fc.d7_total)}">Σ ${fmtTao(fc.d7_total)}</span><span class="sn-chip">avg ${fmtTao(fc.d7_daily_avg)}/day${fc.today != null && fc.d7_daily_avg > 0 && fc.today > 0 ? ` · today ×${(fc.today / fc.d7_daily_avg).toFixed(1)} the pace` : ''}</span>`;
      if (win === 'd30' && fc.d30_total != null)
        return `<span class="tao-lead-sigma ${flCls(fc.d30_total)}">Σ ${fmtTao(fc.d30_total)}</span><span class="sn-chip">avg ${fmtTao(fc.d30_daily_avg)}/day</span>`;
      return '';
    };
    const rowL = (lbl, win, L) => {
      const sig = sigma(win);
      if (!L && !sig) return '';
      const t = L && L.top && L.top[0];
      const chips = (L && L.top || []).slice(1)
        .map(x => `<span class="sn-chip">SN${x.netuid} ${x.name} ${fmtTao(x.flow)}</span>`).join('');
      const outc = L && L.out
        ? `<span class="sn-chip bear">top outflow: SN${L.out.netuid} ${L.out.name} ${fmtTao(L.out.flow)}</span>` : '';
      return `<div class="tao-lead-row">
        <span class="tao-lead-win">${lbl}</span>
        ${sig}
        ${t ? `<span class="tao-lead-main bull">top: ${fmtTao(t.flow)} → SN${t.netuid} ${t.name}</span>` : ''}
        <span class="tao-lead-chips">${chips}${outc}</span>
      </div>`;
    };
    leadersBox = `<div class="tao-leaders">
      <div class="smc-header">🏆 SUBNET FLOWS — Σ totals, momentum & where the TAO went</div>
      ${rowL('24H', 'h24', ld && ld.h24)}${rowL('7D', 'd7', ld && ld.d7)}${rowL('30D', 'd30', ld && ld.d30)}
      ${ld && ld.basis_24h && ld.basis_24h !== 'api'
        ? `<div class="tao-stat-why">${String(ld.basis_24h).startsWith('snapshot')
            ? `24h figures estimated from an in-app pool snapshot (${ld.basis_24h}) — approximate`
            : `24h per-subnet figures from AMM buy−sell swap volume (net TAO swapped into each pool)`}</div>` : ''}
      ${fc.prev_est ? `<div class="tao-stat-why">"prev 24h" ~ estimated as the average of the prior 6 days</div>` : ''}
    </div>`;
  }

  // Subnet table — full emission-sorted list; top 10 shown, rest expandable
  let table = '';
  if (sn.top && sn.top.length) {
    const row = s => {
      const c7 = s.chg_7d, c1 = s.chg_1d;
      const cCls  = c7 == null ? '' : c7 > 0 ? 'bull' : 'bear';
      const c1Cls = c1 == null ? '' : c1 > 0 ? 'bull' : 'bear';
      return `<tr>
        <td>SN${s.netuid}</td>
        <td>${s.name || '—'}</td>
        <td>${s.alpha_price_tao != null ? s.alpha_price_tao.toFixed(4) + ' τ' : '—'}</td>
        <td>${s.emission_share_pct != null ? s.emission_share_pct + '%' : '—'}</td>
        <td class="${c1Cls}">${c1 != null ? (c1 > 0 ? '+' : '') + c1.toFixed(1) + '%' : '—'}</td>
        <td class="${cCls}">${c7 != null ? (c7 > 0 ? '+' : '') + c7.toFixed(1) + '%' : '—'}</td>
      </tr>`;
    };
    const head = sn.top.slice(0, 10).map(row).join('');
    const rest = sn.top.slice(10).map(row).join('');
    table = `<div style="overflow-x:auto;margin-top:10px">
      <table class="sn-table">
        <thead><tr><th>ID</th><th>Subnet</th><th>Alpha price</th><th>Emission</th><th>1d</th><th>7d</th></tr></thead>
        <tbody>${head}</tbody>
        ${rest ? `<tbody id="snTableRest" style="display:none">${rest}</tbody>` : ''}
      </table></div>
      ${rest ? `<button class="sn-showall" id="snShowAllBtn"
        onclick="const r=document.getElementById('snTableRest');const open=r.style.display==='none';
                 r.style.display=open?'':'none';
                 this.textContent=open?'Hide — show top 10 only':'Show all ${sn.top.length} subnets by emission ▾';">
        Show all ${sn.top.length} subnets by emission ▾</button>` : ''}`;
  }

  if (!table) {
    table = `<div class="etf-unavailable" style="padding:10px 0">Subnet emission table refreshing —
      Taostats rate limit (5 calls/min) hit; retries automatically within ~3 minutes</div>`;
  }

  // Price ÷ Daily Chain Buys — subnets ranked by how much daily TAO buy pressure
  // they get per unit of Alpha price (lowest ratio first = heaviest buying not
  // yet in price).
  // Horizontal bar leaderboard — reused for buy-pressure and inflow rankings.
  const barList = (title, rows, opt = {}) => {
    if (!rows || !rows.length) return opt.empty || '';
    const key = opt.key || 'buys';
    const mx = Math.max(...rows.map(r => Math.abs(r[key]))) || 1;
    const bars = rows.map(r => {
      const v = r[key];
      const pct = Math.max(3, Math.round(Math.abs(v) / mx * 100));
      const vcls = key === 'flow' ? (v >= 0 ? 'bull' : 'bear') : 'bull';
      return `<div class="tao-barrow">
        <span class="tao-barlbl">SN${r.netuid} ${(r.name || '').slice(0, 16)}</span>
        <span class="tao-bartrack"><span class="tao-bar ${vcls}" style="width:${pct}%"></span></span>
        <span class="tao-barval ${vcls}">${fmtTao(v)}</span>
      </div>`;
    }).join('');
    return `<div class="tao-barlist">
      <div class="smc-header">${title}</div>${bars}
      ${opt.sub ? `<div class="tao-stat-why">${opt.sub}</div>` : ''}</div>`;
  };
  const winLabel = w => !w || !w.days ? 'no history yet' :
    w.days >= (w.target_days || w.days) ? `${w.days} days` : `${w.days} of ${w.target_days} days so far`;

  let cbTable = '';
  const cb = eco.chain_buys;
  if (cb && cb.rows && cb.rows.length) {
    const fmtP = v => v == null ? '—' : v >= 1 ? v.toFixed(4) : v.toFixed(6);
    const cbRow = (s, i) => `<tr>
        <td>${i + 1}</td>
        <td>${s.name || '—'} <span class="sn-chip">SN${s.netuid}</span></td>
        <td>${s.alpha_price_tao != null ? fmtP(s.alpha_price_tao) + ' τ' : '—'}</td>
        <td>${s.daily_chain_buys != null ? Math.round(s.daily_chain_buys).toLocaleString() + ' τ' : '—'}</td>
        <td>${s.price_per_buy != null ? s.price_per_buy.toFixed(6) : '—'}</td>
      </tr>`;
    const cbHead = cb.rows.slice(0, 10).map(cbRow).join('');
    const cbRest = cb.rows.slice(10).map((s, i) => cbRow(s, i + 10)).join('');
    // Buy-pressure leaderboards: 24h now, 7d/30d accumulating in KV over time.
    const buildingNote = 'Multi-day buy history builds up as daily snapshots accumulate — bars fill in over the coming days.';
    const charts =
      barList('🟢 24H CHAIN BUYS — heaviest buying right now', cb.buys_24h,
        {key: 'buys', sub: 'TAO spent buying each subnet\'s Alpha in the last 24h.'}) +
      barList(`🟢 7D CHAIN BUYS — ${winLabel(cb.d7)}`, cb.d7 && cb.d7.rows,
        {key: 'buys', empty: `<div class="tao-barlist"><div class="smc-header">🟢 7D CHAIN BUYS — ${winLabel(cb.d7)}</div><div class="tao-stat-why">${buildingNote}</div></div>`}) +
      barList(`🟢 30D CHAIN BUYS — ${winLabel(cb.d30)}`, cb.d30 && cb.d30.rows,
        {key: 'buys', empty: `<div class="tao-barlist"><div class="smc-header">🟢 30D CHAIN BUYS — ${winLabel(cb.d30)}</div><div class="tao-stat-why">${buildingNote}</div></div>`});
    cbTable = `<div style="overflow-x:auto;margin-top:14px">
      <div class="smc-header">🔎 PRICE ÷ DAILY CHAIN BUYS — most buy pressure per unit of price (lowest first)</div>
      <table class="sn-table">
        <thead><tr><th>#</th><th>Subnet</th><th>Price</th><th>Daily chain buys</th><th>Price / buys</th></tr></thead>
        <tbody>${cbHead}</tbody>
        ${cbRest ? `<tbody id="cbTableRest" style="display:none">${cbRest}</tbody>` : ''}
      </table>
      ${cbRest ? `<button class="sn-showall" id="cbShowAllBtn"
        onclick="const r=document.getElementById('cbTableRest');const open=r.style.display==='none';
                 r.style.display=open?'':'none';
                 this.textContent=open?'Hide — show top 10 only':'Show all ${cb.count} subnets ▾';">
        Show all ${cb.count} subnets ▾</button>` : ''}
      <div class="tao-stat-why">Daily chain buys = TAO spent buying each subnet's Alpha over 24h
      (${cb.basis || 'dTAO pool AMM'}). A low ratio means heavy daily buying the price hasn't caught up to
      — accumulation; a high ratio means price is rich for the buy flow it's getting.</div>
      ${charts}
    </div>`;
  }

  // Subnet inflow / outflow leaders per window (24h live; 7d/30d accumulate),
  // plus the ecosystem fresh-vs-rotation read.
  let inflowCharts = '';
  const ir = eco.inflow_ranks;
  const comp = eco.flow_composition;
  if (ir || comp) {
    const wl = w => !w ? '' : !w.days ? 'no history yet'
      : (w.target_days && w.days < w.target_days) ? `${w.days} of ${w.target_days} days so far`
      : `${w.days} day${w.days > 1 ? 's' : ''}`;
    const buildNote = 'Multi-day per-subnet flow builds up as daily snapshots accumulate — bars fill in over the coming days.';
    const flowWin = (title, w) => {
      if (!w) return '';
      const has = (w.in && w.in.length) || (w.out && w.out.length);
      if (!has) return `<div class="tao-barlist"><div class="smc-header">${title} · ${wl(w)}</div>
        <div class="tao-stat-why">${buildNote}</div></div>`;
      return barList(`${title} · ${wl(w)} — top inflow`, w.in, {key: 'flow'}) +
             barList(`${title} — top outflow`, w.out, {key: 'flow'});
    };
    // Fresh-from-root vs rotation tiles (24h / 7d / 30d).
    let compBox = '';
    if (comp) {
      const ct = (lbl, c) => !c ? '' : tile(lbl, `${c.fresh_share_pct}% fresh`,
        c.direction === 'outflow' ? 'bear' : c.fresh_share_pct >= 60 ? 'bull' : '',
        `${c.label} · net ${fmtTao(c.net)}`);
      const t2 = [ct('Fresh vs rotation · 24h', comp.h24), ct('7d', comp.d7), ct('30d', comp.d30)]
        .filter(Boolean).join('');
      compBox = `${t2 ? `<div class="etf-stats" style="grid-template-columns:repeat(auto-fit,minmax(150px,1fr));margin-top:8px">${t2}</div>` : ''}
        <div class="tao-stat-why">Fresh = net directional flow — pure subnet↔subnet rotation nets to zero, so a high %
        means genuinely new TAO into Alpha pools${comp.alpha_share_pct != null ? `, and ${comp.alpha_share_pct}% of staked TAO now sits in Alphas vs root` : ''}.
        Per-transfer source isn't in the free feed, so this is a net read, not per-subnet attribution.</div>`;
    }
    inflowCharts = `<div style="margin-top:14px">
      <div class="smc-header">📥 SUBNET INFLOW / OUTFLOW — net TAO into each Alpha pool</div>
      ${compBox}
      ${flowWin('24H', ir && ir.h24)}
      ${flowWin('7D', ir && ir.d7)}
      ${flowWin('30D', ir && ir.d30)}
      <div class="tao-stat-why">Green = net TAO INTO a pool (staking demand, supply sink); red = net outflow (unstaking).</div>
    </div>`;
  }

  const notes = (eco.notes || [])
    .map(n => (n && typeof n === 'object') ? n.text : n)
    .filter(Boolean).join(' · ');
  grid.innerHTML = `
    <div class="etf-stats" style="grid-template-columns:repeat(auto-fit,minmax(170px,1fr))">${tiles.join('')}</div>
    ${leadersBox}
    ${table}
    ${cbTable}
    ${inflowCharts}
    ${notes ? `<div class="macro-reason" style="margin-top:8px">${notes}</div>` : ''}
    <div class="tao-explainer">The dTAO loop: buying a subnet's Alpha deposits TAO into its pool
    (locked supply); emissions follow Alpha prices, so the table shows where the market is voting.
    Pool inflow + broad breadth + rising Alpha share = ecosystem demand pulling TAO off exchanges —
    the bullish setup. Outflow + narrow breadth = rotation/de-risking.</div>`;
}

/* ─── Traditional markets + regime strip ──────────────────────────────────── */
function renderMarketContext(markets, regime) {
  // Traditional-markets pills (DXY / 10Y / SPX) stay in the Macro card —
  // they ARE macro. Crypto-structure pills get their own card below.
  const el = document.getElementById('marketsStrip');
  if (el) {
    const pills = (markets?.markets || []).map(m => {
      const cls = m.impact === 'bullish' ? 'bull' : m.impact === 'bearish' ? 'bear' : '';
      const arr = m.trend === 'up' ? '↑' : m.trend === 'down' ? '↓' : '→';
      return `<span class="ctx-pill ${cls}" title="${m.reason}">${m.label} ${m.value} ${arr}</span>`;
    });
    el.innerHTML = pills.join('');
    el.style.display = pills.length ? '' : 'none';
  }

  // 🌊 Crypto Market Regime card: BTC.D, rotation, stables, OI split
  const sec   = document.getElementById('cryptoRegimeSection');
  const strip = document.getElementById('cryptoRegimeStrip');
  if (!sec || !strip) return;
  const pills = [];
  if (regime) {
    if (regime.btc_dominance != null)
      pills.push(`<span class="ctx-pill" title="Bitcoin market-cap dominance">BTC.D ${regime.btc_dominance}%</span>`);
    const rCls = regime.regime === 'altseason' ? 'bull' : regime.regime === 'btc-led' ? 'bear' : '';
    pills.push(`<span class="ctx-pill ${rCls}" title="${regime.regime_note || ''}">Rotation: ${regime.regime}${regime.alt_spread_7d != null ? ` (${regime.alt_spread_7d > 0 ? '+' : ''}${regime.alt_spread_7d}pp)` : ''}</span>`);
    if (regime.stable_30d_pct != null) {
      const sCls = regime.stable_30d_pct >= 2 ? 'bull' : regime.stable_30d_pct <= -1 ? 'bear' : '';
      pills.push(`<span class="ctx-pill ${sCls}" title="${regime.anchored === 'daily_close' ? 'Total stablecoin supply change over 30 completed days' : 'USDT market-cap change over 30d'} — crypto liquidity proxy">Stables ${regime.stable_30d_pct > 0 ? '+' : ''}${regime.stable_30d_pct}%/30d</span>`);
    }
    const oi = regime.oi;
    if (oi && oi.alt_btc_ratio != null) {
      const oCls = oi.zone === 'room-to-run' ? 'bull' : (oi.zone === 'alt-froth' || oi.zone === 'heating') ? 'bear' : '';
      const oLbl = oi.zone === 'alt-froth' ? 'exit alts' : oi.zone === 'heating' ? 'heating' :
                   oi.zone === 'room-to-run' ? 'room to run' : 'balanced';
      pills.push(`<span class="ctx-pill ${oCls}" title="${oi.note || ''} · BTC OI $${oi.btc_oi_b}B · ETH $${oi.eth_oi_b}B · ALTs $${oi.alt_oi_b}B (OKX perps)">ALT/BTC OI ${oi.alt_btc_ratio} — ${oLbl}</span>`);
    }
  }
  strip.innerHTML = pills.join('');
  sec.style.display = pills.length ? '' : 'none';

  // Rolled-up verdict for alt positions + header sub
  const sumEl = document.getElementById('cryptoRegimeSummary');
  const subEl = document.getElementById('cryptoRegimeSub');
  const s = regime?.summary;
  if (sumEl && s) {
    const bCls = s.bias === 'alt-friendly' ? 'bull' : s.bias === 'alt-hostile' ? 'bear' : '';
    sumEl.style.display = '';
    sumEl.innerHTML = `Alt bias: <span class="${bCls}" style="font-weight:700">${s.bias.toUpperCase()}</span>` +
      `${s.alt_pts ? ` (${s.alt_pts > 0 ? '+' : ''}${s.alt_pts} pts to alt signals)` : ''}` +
      `${s.liq_pts ? ` · liquidity ${s.liq_pts > 0 ? '+' : ''}${s.liq_pts} (all tokens)` : ''}` +
      ` — ${s.text}`;
    if (subEl) subEl.textContent = `Net: ${s.bias.toUpperCase()} for alts` +
      (regime.anchored === 'daily_close' && regime.as_of ? ` · fixed at ${regime.as_of} daily close` : ' · live');
  } else if (sumEl) {
    sumEl.style.display = 'none';
  }
  _bindRegimeHistory();
}

// History charts for the regime card: one small line chart per reading
// (one axis each - never two scales on one chart), dashed lines at the
// limits where the reading starts moving the score, hover for day + value.
// Fetched only when the panel is opened; one fetch per page load.
let _regimeHistLoaded = false;
function _bindRegimeHistory() {
  const det = document.getElementById('cryptoRegimeHist');
  if (!det || det._bound) return;
  det._bound = true;
  det.addEventListener('toggle', () => { if (det.open && !_regimeHistLoaded) _loadRegimeHistory(); });
}

function _loadRegimeHistory() {
  const grid = document.getElementById('cryptoRegimeHistGrid');
  if (!grid) return;
  _regimeHistLoaded = true;
  grid.innerHTML = '<div class="rh-empty">Loading…</div>';
  fetch(`${API}/market-regime/history`)
    .then(r => r.ok ? r.json() : Promise.reject(r.status))
    .then(h => {
      const L = h.limits || {};
      const charts = [
        { key: 'rotation', title: 'Alt rotation (pp, 7d vs BTC)', fmt: v => `${v > 0 ? '+' : ''}${v.toFixed(2)}pp`,
          lines: (L.rotation || []).map(v => ({ v, lbl: v > 0 ? 'altseason' : 'BTC-led' })) },
        { key: 'stables', title: 'Stablecoin supply (30d %)', fmt: v => `${v > 0 ? '+' : ''}${v.toFixed(2)}%`,
          lines: (L.stables || []).map(v => ({ v, lbl: v > 0 ? 'expanding' : 'contracting' })) },
        { key: 'btc_d', title: 'BTC dominance (%)', fmt: v => `${v.toFixed(2)}%`, lines: [] },
        { key: 'oi_ratio', title: 'ALT/BTC OI ratio', fmt: v => v.toFixed(2),
          lines: (L.oi_ratio || []).map(v => ({ v, lbl: v >= 1 ? 'exit alts' : v >= 0.85 ? 'heating' : 'room to run' })) },
      ];
      grid.innerHTML = charts.map(c => `<div class="rh-chart" data-k="${c.key}"></div>`).join('');
      charts.forEach(c => _drawRegimeChart(grid.querySelector(`[data-k="${c.key}"]`), h[c.key] || [], c));
    })
    .catch(() => { _regimeHistLoaded = false; grid.innerHTML = '<div class="rh-empty">History unavailable — try again later.</div>'; });
}

function _drawRegimeChart(el, pts, c) {
  if (!el) return;
  const last = pts.length ? pts[pts.length - 1] : null;
  const head = `<div class="rh-title"><span>${c.title}</span>${last ? `<b>${c.fmt(last.v)}</b>` : ''}</div>`;
  if (pts.length < 2) {
    el.innerHTML = head + `<div class="rh-empty">Builds up one point per daily close${pts.length ? ' (1 so far)' : ''}.</div>`;
    return;
  }
  const W = Math.max(200, (el.clientWidth || 300) - 22), H = 90, pl = 2, pr = c.lines.length ? 70 : 2, pt = 6, pb = 14;
  const vals = pts.map(p => p.v).concat(c.lines.map(l => l.v));
  let lo = Math.min(...vals), hi = Math.max(...vals);
  const pad = (hi - lo) * 0.08 || 1; lo -= pad; hi += pad;
  const x = i => pl + i * (W - pl - pr) / (pts.length - 1);
  const y = v => pt + (hi - v) / (hi - lo) * (H - pt - pb);
  const path = pts.map((p, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)},${y(p.v).toFixed(1)}`).join(' ');
  const refs = c.lines.map(l => `
      <line x1="${pl}" x2="${W - pr}" y1="${y(l.v).toFixed(1)}" y2="${y(l.v).toFixed(1)}"
            stroke="var(--muted)" stroke-width="1" stroke-dasharray="3 3" opacity=".7"/>
      <text x="${W - pr + 4}" y="${(y(l.v) + 3).toFixed(1)}" fill="var(--muted)" font-size="9">${l.lbl} ${l.v}</text>`).join('');
  el.innerHTML = head + `
    <svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" role="img" aria-label="${c.title}, ${pts.length} daily closes">
      ${refs}
      <path d="${path}" fill="none" stroke="var(--neutral)" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>
      <line class="rh-x" y1="${pt}" y2="${H - pb}" stroke="var(--muted)" stroke-width="1" style="display:none"/>
      <circle class="rh-dot" r="4" fill="var(--neutral)" stroke="var(--card)" stroke-width="2" style="display:none"/>
      <text x="${pl}" y="${H - 2}" fill="var(--muted)" font-size="9">${pts[0].day}</text>
      <text x="${W - pr}" y="${H - 2}" text-anchor="end" fill="var(--muted)" font-size="9">${last.day}</text>
      <rect x="0" y="0" width="${W}" height="${H}" fill="transparent"/>
    </svg><div class="rh-tip"></div>`;
  const svg = el.querySelector('svg'), tip = el.querySelector('.rh-tip');
  const xl = el.querySelector('.rh-x'), dot = el.querySelector('.rh-dot');
  const move = ev => {
    const r = svg.getBoundingClientRect();
    const cx = ((ev.touches ? ev.touches[0].clientX : ev.clientX) - r.left) / r.width * W;
    const i = Math.max(0, Math.min(pts.length - 1, Math.round((cx - pl) / ((W - pl - pr) / (pts.length - 1)))));
    const p = pts[i];
    xl.setAttribute('x1', x(i)); xl.setAttribute('x2', x(i)); xl.style.display = '';
    dot.setAttribute('cx', x(i)); dot.setAttribute('cy', y(p.v)); dot.style.display = '';
    tip.textContent = `${p.day} · ${c.fmt(p.v)}`;
    tip.style.left = `${x(i) + (svg.offsetLeft || 0)}px`;
    tip.style.top = `${y(p.v) + (svg.offsetTop || 0)}px`;
    tip.style.transform = y(p.v) < 30 ? 'translate(-50%, 14px)' : 'translate(-50%, -110%)';
    tip.style.display = 'block';
  };
  const hide = () => { tip.style.display = 'none'; xl.style.display = 'none'; dot.style.display = 'none'; };
  svg.addEventListener('mousemove', move);
  svg.addEventListener('touchstart', move, { passive: true });
  svg.addEventListener('touchmove', move, { passive: true });
  svg.addEventListener('mouseleave', hide);
  svg.addEventListener('touchend', hide);
}

/* ─── Upcoming economic events ────────────────────────────────────────────── */
async function loadCalendar() {
  const el = document.getElementById('calendarStrip');
  if (!el) return;
  try {
    const res = await fetch(`${API}/calendar`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    _renderMegaIpos(data.mega_ipos);
    const evs = data.events || [];
    if (!evs.length) { el.style.display = 'none'; return; }
    el.innerHTML = evs.slice(0, 4).map(e => {
      const soon = e.days_away <= 2 && !e.released;
      const when = e.released ? 'released today'
                 : e.days_away === 0 ? 'TODAY'
                 : e.days_away === 1 ? 'tomorrow'
                 : `in ${e.days_away}d`;
      const icon = e.released ? '✅' : '⏳';
      return `<span class="ctx-pill cal ${soon ? 'cal-soon' : ''}" title="${e.date}">${icon} ${e.name} — ${when}</span>`;
    }).join('');
    el.style.display = '';
  } catch (_) { el.style.display = 'none'; }
}

// Mega-IPOs (mega_ipo.py): listings valued at >= 50% of BTC's market cap.
// Information only: two past cases (Aramco, SpaceX) are not a pattern.
function _renderMegaIpos(m) {
  const el = document.getElementById('megaIpoStrip');
  if (!el) return;
  while (el.firstChild) el.removeChild(el.firstChild);
  const items = (m && m.items) || [];
  if (!items.length) { el.style.display = 'none'; return; }
  const big = v => v >= 1e12 ? `$${(v / 1e12).toFixed(1)}T` : `$${Math.round(v / 1e9)}B`;
  const pct = v => (v >= 0 ? '+' : '') + v.toFixed(1) + '%';
  const add = (cls, text) => {
    const p = document.createElement('div'); p.className = cls; p.textContent = text; el.appendChild(p);
  };
  add('mega-ipo-title', '🏦 Mega-IPOs (valued at ≥ 50% of Bitcoin\'s market cap'
      + (m.threshold_usd ? `, ≈ ${big(m.threshold_usd)} now` : '') + ')');
  items.forEach(e => {
    const d = e.days_to;
    const when = d == null ? 'date not set'
      : d > 1 ? `in ${d} days (${e.date})` : d === 1 ? `tomorrow (${e.date})`
      : d === 0 ? `TODAY (${e.date})` : `listed ${-d} days ago (${e.date})`;
    const raising = e.deal_usd ? `raising ${big(e.deal_usd)}` : '';
    const val = e.share_of_btc != null
      ? `valued ${big(e.valuation_usd)} = ${Math.round(e.share_of_btc * 100)}% of BTC's market cap`
      : (raising ? 'valuation not confirmed' : 'size not confirmed');
    const size = raising ? `${raising} · ${val}` : val;
    let line = `${e.name} — ${when} · ${size}`;
    if (d != null && d < 0 && e.btc) {
      const lbl = ['50d before', 'day 0→18', 'day 18→70'];
      const done = e.btc.map((v, i) => v == null ? null : `${lbl[i]} ${pct(v)}`).filter(Boolean);
      if (done.length) line += ` · BTC ${done.join(', ')}`;
    }
    if (e.note) line += ` · ${e.note}`;
    add('mega-ipo-item', '• ' + line);
  });
  const hist = (m.history || []).filter(h => h.btc && h.btc[0] != null);
  if (hist.length) {
    add('mega-ipo-note', `Past mega-IPOs, BTC in the 50 days before: ` +
      hist.map(h => `${h.name} ${pct(h.btc[0])}`).join(', ') +
      ` · BTC rose into normal big IPOs (+23% avg over 11). Only ${hist.length} giant ` +
      `case${hist.length > 1 ? 's' : ''} so far: information, not a signal.`);
  }
  el.style.display = '';
}

/* ─── Signal outcome tracker (this device) ────────────────────────────────── */
const SIGLOG_KEY = 'signal_log_v1';
const _sigLog = {
  read()  { try { return JSON.parse(localStorage.getItem(SIGLOG_KEY) || '[]'); } catch (_) { return []; } },
  write(l){ try { localStorage.setItem(SIGLOG_KEY, JSON.stringify(l)); } catch (_) {} },
};

function trackSignal(a) {
  const sig = a?.signal;
  if (!sig || sig.direction === 'NEUTRAL' || !a.candles?.length) return;
  const last = a.candles[a.candles.length - 1];
  const id = `${a.symbol}|${a.timeframe}|${last.timestamp}`;
  const log = _sigLog.read();
  if (log.some(e => e.id === id)) return;
  log.push({ id, sym: a.symbol, tf: a.timeframe, dir: sig.direction,
             tier: sig.tier, strength: sig.strength, price: last.close,
             ts: last.timestamp });
  while (log.length > 400) log.shift();
  _sigLog.write(log);
}

function evaluateSignals(a) {
  const log = _sigLog.read();
  const candles = a?.candles || [];
  let changed = false;
  log.forEach(e => {
    if (e.done || e.sym !== a.symbol || e.tf !== a.timeframe) return;
    const idx = candles.findIndex(c => c.timestamp === e.ts);
    if (idx >= 0) {
      const fwd = candles.slice(idx + 1);
      if (fwd.length >= 4) {   // outcome = 4 closed candles later
        e.ret  = (fwd[3].close / e.price - 1) * 100;
        e.win  = (e.dir === 'LONG') === (e.ret > 0);
        e.done = true; changed = true;
      }
    } else if (candles.length && candles[0].timestamp > e.ts) {
      // signal candle scrolled out of the window — settle against latest close
      e.ret  = (candles[candles.length - 1].close / e.price - 1) * 100;
      e.win  = (e.dir === 'LONG') === (e.ret > 0);
      e.done = true; changed = true;
    }
  });
  if (changed) _sigLog.write(log);
  renderSignalAccuracy(log);
}

function renderSignalAccuracy(log) {
  const sec  = document.getElementById('sigAccSection');
  const grid = document.getElementById('sigAccGrid');
  if (!sec || !grid) return;
  const done = (log || _sigLog.read()).filter(e => e.done);
  if (done.length < 3) { sec.style.display = 'none'; return; }
  sec.style.display = '';

  const tiers = ['Confirmed', 'Strong', 'Moderate', 'Weak'];
  const rows = tiers.map(t => {
    const sub = done.filter(e => e.tier === t);
    if (!sub.length) return '';
    const wins = sub.filter(e => e.win).length;
    const rate = Math.round(wins / sub.length * 100);
    const avg  = sub.reduce((s, e) => s + (e.dir === 'LONG' ? e.ret : -e.ret), 0) / sub.length;
    const cls  = rate >= 55 ? 'bull' : rate <= 45 ? 'bear' : '';
    return `<div class="sigacc-row">
      <span class="sigacc-tier">${t}</span>
      <span class="sigacc-rate ${cls}">${rate}% win</span>
      <span class="sigacc-n">${wins}/${sub.length} signals</span>
      <span class="sigacc-avg ${avg >= 0 ? 'bull' : 'bear'}">${avg >= 0 ? '+' : ''}${avg.toFixed(2)}% avg</span>
    </div>`;
  }).join('');
  const total = done.length, totWins = done.filter(e => e.win).length;
  grid.innerHTML = `${rows}
    <div class="sigacc-row sigacc-total">
      <span class="sigacc-tier">All</span>
      <span class="sigacc-rate">${Math.round(totWins / total * 100)}% win</span>
      <span class="sigacc-n">${totWins}/${total} signals</span>
      <span class="sigacc-avg"></span>
    </div>`;
}

function renderMacro(data) {
  const sec  = document.getElementById('macroSection');
  const grid = document.getElementById('macroGrid');
  const subEl = document.getElementById('macroSub');
  if (!sec || !grid) return;
  if (!data || !data.events || !data.events.length) { sec.style.display = 'none'; return; }
  sec.style.display = '';

  const s = data.summary || {};
  if (subEl) {
    const biasCls = s.bias === 'risk-on' ? 'bull' : s.bias === 'risk-off' ? 'bear' : '';
    let intraday = '';
    if (s.intraday_active && (s.intraday_drivers || []).length) {
      const d = s.intraday_drivers[0];
      const when = d.days_to_next != null && d.days_to_next >= 0
        ? (d.days_to_next <= 0 ? 'due now' : d.days_to_next === 1 ? 'in 1 day' : `in ${d.days_to_next} days`)
        : (d.days_since_release != null ? `${d.days_since_release}d ago` : 'soon');
      intraday = ` · <span class="macro-intraday-flag">⚡ ${d.label.split(' (')[0]} ${when} — impacting intraday</span>`;
    }
    subEl.innerHTML = `Net macro bias: <span class="${biasCls}">${(s.bias || 'mixed').toUpperCase()}</span> ` +
      `· ${s.bullish_count || 0} bullish / ${s.bearish_count || 0} bearish · ${data.source || 'FRED'}${intraday}`;
  }

  const impactCls = i => i === 'bullish' ? 'macro-bull' : i === 'bearish' ? 'macro-bear' : 'macro-neu';
  const impactIcon = i => i === 'bullish' ? '▲' : i === 'bearish' ? '▼' : '—';
  const arrow = d => d === 'up' ? '↑' : d === 'down' ? '↓' : '→';

  // Next-release line: exact date for scheduled series, ~estimate otherwise.
  const nextStr = e => {
    if (!e.next_release) return '';
    const d = e.days_to_next;
    let rel = '';
    if (d != null) {
      rel = d <= 0 ? 'due now' : d === 1 ? 'in 1 day' : `in ${d} days`;
    }
    const tilde = e.scheduled ? '' : '~';
    return `Next: ${tilde}${e.next_release}${rel ? ` (${rel})` : ''}`;
  };
  const immBadge = e => e.imminent
    ? `<span class="macro-imminent" title="A scheduled release is within ±1 day — it moves price even on 1H/2H/4H, so it is weighted on intraday charts">⚡ within ±1 day</span>`
    : '';

  const fmtVal = (v, unit) => {
    if (v == null) return '—';
    const sign = (unit === 'K jobs' || unit === '%') && v > 0 ? '+' : '';
    if (unit === 'K jobs') return `${sign}${Math.round(v)}K`;
    if (unit === 'K')      return `${Math.round(v)}K`;
    if (unit === 'idx')    return v.toFixed(1);
    return `${sign}${v.toFixed(2)}%`;
  };

  grid.innerHTML = data.events.map(e => `
    <div class="macro-item ${impactCls(e.impact)}${e.imminent ? ' macro-item-imminent' : ''}">
      <div class="macro-top">
        <span class="macro-label">${e.label}${e.inflection && e.fresh ? ' <span class="macro-flip" title="This release flipped direction vs the prior one — possible regime change">🔄 TURN</span>' : ''}${immBadge(e)}</span>
        <span class="macro-cadence">${e.cadence}</span>
      </div>
      <div class="macro-vals">
        <span class="macro-cur">${fmtVal(e.current, e.unit)}</span>
        <span class="macro-chg">${arrow(e.direction)} prev ${fmtVal(e.previous, e.unit)}</span>
      </div>
      <div class="macro-impact">
        <span class="macro-badge ${impactCls(e.impact)}">${impactIcon(e.impact)} ${e.impact}</span>
        <span class="macro-asof">${e.as_of ? `as of ${e.as_of}` : ''}</span>
      </div>
      <div class="macro-next">${nextStr(e)}</div>
      <div class="macro-reason">${e.reason || ''}</div>
    </div>
  `).join('');
}

/* ─── Signal Tracker ──────────────────────────────────────────────────────────
   Every published signal and what it is doing now. Live trades first, then
   anything that closed inside the window (3 days by default) so the record of
   wins and losses sits next to the open risk.

   Read-only: this renders what the monitor recorded. Nothing here advances a
   signal, and the numbers come from the API rather than being recomputed in the
   browser — two places computing "is this a win" is one place too many. */

const _TK_STATUS_LABEL = {
  PENDING: 'Waiting', OPEN: 'Open', PARTIAL_TP: 'Partial TP', TP_HIT: 'All TP hit',
  SL_HIT: 'Stopped', EXPIRED: 'Expired', CANCELLED: 'Cancelled', CLOSED: 'Closed',
};

const _tkPct = v => (v == null ? '<span class="tk-muted">—</span>'
  : `<span class="${v > 0 ? 'tk-pos' : v < 0 ? 'tk-neg' : 'tk-muted'}">${v > 0 ? '+' : ''}${v.toFixed(2)}%</span>`);

function _tkAge(h) {
  if (h == null) return '—';
  if (h < 24) return `${h.toFixed(0)}h`;
  return `${(h / 24).toFixed(1)}d`;
}

function _tkLadder(row) {
  // The PRICES, not just whether a rung was reached. "TP2" alone says nothing
  // you can act on; the level and how far away it is are the whole point.
  if (!row.targets?.length) return '<span class="tk-muted">—</span>';
  const rows = row.targets.map(t => {
    const cls = t.hit ? 'hit' : (t.number === row.next_target ? 'next' : '');
    const px  = fmtPrice(t.hit ? (t.hit_price ?? t.price) : t.price);
    const state = t.hit
      ? '<span class="tk-tp-state hit">✓</span>'
      : (t.distance_pct == null
          ? ''
          : `<span class="tk-tp-state">${t.distance_pct >= 0
              ? `${t.distance_pct.toFixed(2)}%`
              : 'through'}</span>`);
    const tip = t.hit
      ? `TP${t.number} hit at ${px}`
      : (t.distance_pct == null ? `TP${t.number} at ${px}`
         : `TP${t.number} at ${px} — ${Math.abs(t.distance_pct).toFixed(2)}% ${
             t.distance_pct >= 0 ? 'away' : 'through'}`);
    return `<div class="tk-tp-row ${cls}" title="${tip}">`
         + `<span class="tk-tp-lbl">TP${t.number}</span>`
         + `<span class="tk-tp-px">${px}</span>${state}</div>`;
  }).join('');
  return `<div class="tk-ladder">${rows}</div>`;
}

function _tkExcursion(row) {
  // How far it ran for and against, from the fill. A loss that first ran well
  // in your favour is a stop-placement problem, not a signal problem — that is
  // only visible if the peak is shown next to the result.
  if (row.mfe_pct == null && row.mae_pct == null) return '';
  const up = row.mfe_pct == null ? '\u2014' : `+${row.mfe_pct.toFixed(2)}%`;
  const dn = row.mae_pct == null ? '\u2014' : `${row.mae_pct.toFixed(2)}%`;
  return `<div class="tk-exc" title="Best and worst the trade ran, measured from the fill">`
       + `<span class="tk-pos">${up}</span> / <span class="tk-neg">${dn}</span></div>`;
}

/* Badges under the symbol, on their own line so they never run into the
   Side column (the symbol cell does not wrap). */
function _tkBadges(row) {
  const b = [];
  if (row.size_hint && row.size_hint.size < 1)
    b.push(`<span class="tk-size" title="1D size cap (tested): ${row.size_hint.open} ${row.direction}s were already open when this opened, so it gets ${row.size_hint.size}× the normal risk. Full size while fewer than 3 are open the same way, then 3 ÷ (open + 1).">size ${row.size_hint.size}×</span>`);
  if (['1W', 'BW'].includes(row.timeframe))
    b.push(`<span class="tk-unproven" title="Weekly picks are not yet proven: the 1W backtest since 2022 is a coin flip (46% wins, -0.04R). Judged once 30 weekly trades (5+ longs) have closed.">not yet proven</span>`);
  return b.length ? `<div class="tk-badges">${b.join('')}</div>` : '';
}

function _tkRow(row) {
  const dir = (row.direction || '').toLowerCase();
  const status = (row.status || '').toLowerCase();
  // A closed trade is judged on its realised move; a live one on where it is now.
  const move = row.state === 'closed' ? (row.realized_return_pct ?? row.move_pct) : row.move_pct;
  const priceCell = row.state === 'closed'
    ? `${fmtPrice(row.close_price)}<div class="tk-muted" style="font-size:.68rem">close</div>`
    : `${fmtPrice(row.live_price)}<div class="tk-muted" style="font-size:.68rem">live</div>`;
  /* Once the stop is at entry or better the trade cannot lose — that is worth
     more than the distance number, so it replaces it. */
  const cushion = row.risk_free
    ? `<div class="tk-pos" style="font-size:.68rem">risk-free</div>`
    : row.stop_distance_pct == null
      ? ''
      : `<div class="tk-muted" style="font-size:.68rem">${row.stop_distance_pct >= 0
          ? `${row.stop_distance_pct.toFixed(2)}% clear` : 'breached'}</div>`;
  /* A working order has no position, so the entry cell shows how far price
     still has to come rather than a P/L that does not exist yet. */
  const entryGap = row.entry_distance_pct == null
    ? ''
    : `<div class="tk-muted" style="font-size:.68rem">${row.entry_distance_pct >= 0
        ? `${row.entry_distance_pct.toFixed(2)}% away` : 'reached'}</div>`;

  return `<tr>
    <td class="tk-sym">${row.symbol}<span class="tk-tf">${row.timeframe || ''}</span>${
      row.republished > 1
        ? `<span class="tk-rep" title="Republished on ${row.republished} candles with the same levels — one setup, not ${row.republished} trades">×${row.republished}</span>`
        : ''}${_tkBadges(row)}</td>
    <td><span class="tk-dir ${dir}">${row.direction}</span></td>
    <td><span class="tk-status ${status}">${_TK_STATUS_LABEL[row.status] || row.status}</span></td>
    <td class="tk-num">${fmtPrice(row.entry)}${entryGap}</td>
    <td class="tk-num">${priceCell}</td>
    <td class="tk-num">${fmtPrice(row.stop_loss)}${row.stop_moved
        ? ` <span class="tk-moved" title="Moved from ${fmtPrice(row.original_stop)}">↑</span>` : ''}${cushion}</td>
    <td>${_tkLadder(row)}</td>
    <td class="tk-num">${_tkPct(move)}${row.r_multiple != null
        ? `<div class="tk-muted" style="font-size:.68rem">${row.r_multiple >= 0 ? '+' : ''}${row.r_multiple.toFixed(2)}R</div>` : ''}
      ${_tkExcursion(row)}</td>
    <td class="tk-num tk-muted">${_tkAge(row.age_hours)}</td>
    <td class="tk-remark">${row.remark || ''}</td>
    <td class="tk-action">${row.action || ''}</td>
  </tr>`;
}

function _tkTable(rows) {
  return `<table class="tracker-table">
    <thead><tr>
      <th>Symbol</th><th>Side</th><th>Status</th><th>Entry</th><th>Price</th>
      <th>Stop</th><th>Targets</th><th>P/L</th><th>Age</th>
      <th>Remarks</th><th>Next course of action</th>
    </tr></thead>
    <tbody>${rows.map(_tkRow).join('')}</tbody>
  </table>`;
}

/* Which batches are expanded. Persisted, because the tracker re-renders on a
   5-minute poll — without this, anything you opened would snap shut under you.

   Every batch starts COLLAPSED. With dozens of live signals across the six 4H
   slots, opening
   them all makes the section hundreds of rows long; the batch headers alone —
   date, slot, count, scoreboard — are the summary most of the time, and you
   open the one you want. */
const TK_OPEN_KEY = 'cryptomonk.tracker.open';

function _tkOpenMap() {
  try { return JSON.parse(localStorage.getItem(TK_OPEN_KEY)) || {}; }
  catch (_) { return {}; }
}

/* The SAME slot appears in both sections — a batch published at 8am can have
   live signals and closed ones. The slot alone is therefore not a unique key:
   querySelector returned the first match, so clicking the closed batch toggled
   the live one above it, and the two shared one stored open/closed state. */
function _tkBatchKey(key, section) { return `${section}:${key}`; }

function _tkIsOpen(key, section) {
  const map = _tkOpenMap();
  const k = _tkBatchKey(key, section);
  return k in map ? !!map[k] : false;
}

function _tkToggleBatch(key, section) {
  const map = _tkOpenMap();
  const k = _tkBatchKey(key, section);
  map[k] = !_tkIsOpen(key, section);
  try { localStorage.setItem(TK_OPEN_KEY, JSON.stringify(map)); } catch (_) {}
  const row = document.querySelector(`.tk-batch[data-uid="${CSS.escape(k)}"]`);
  if (!row) return;
  const open = map[k];
  row.classList.toggle('collapsed', !open);
  const hdr = row.querySelector('.tk-batch-hdr');
  if (hdr) hdr.setAttribute('aria-expanded', String(open));
}

// Delegated once, on the container — the table is replaced wholesale on every
// refresh, so a handler bound to each header would be lost on the next poll.
document.addEventListener('click', e => {
  const hdr = e.target.closest?.('.tk-batch-hdr');
  if (hdr) { _tkToggleBatch(hdr.dataset.key, hdr.dataset.section); return; }
  // The section header itself. Ignore clicks on the Refresh button inside it.
  const sec = e.target.closest?.('.tracker-header');
  if (sec && !e.target.closest('button')) _tkToggleSection();
});

document.addEventListener('keydown', e => {
  if (e.key !== 'Enter' && e.key !== ' ') return;
  const t = e.target;
  if (t?.classList?.contains('tracker-header')) { e.preventDefault(); _tkToggleSection(); }
  else if (t?.classList?.contains('tk-batch-hdr')) {
    e.preventDefault(); _tkToggleBatch(t.dataset.key, t.dataset.section);
  }
});

/* The section itself starts OPEN, showing the batch headers with their counts
   and scoreboards. That is the useful default: a compact index of every batch,
   with the rows one click away. (It shipped collapsed-by-default first; seeing
   it in use, the headers ARE the summary — hiding them hid the whole point.)
   The choice is remembered either way. */
const TK_SECTION_KEY = 'cryptomonk.tracker.section';

function _tkSectionOpen() {
  try {
    const v = localStorage.getItem(TK_SECTION_KEY);
    return v === null ? true : v === 'open';
  } catch (_) { return true; }
}

function _tkApplySection() {
  const sec = document.getElementById('trackerSection');
  const hdr = document.getElementById('trackerHeader');
  if (!sec) return;
  const open = _tkSectionOpen();
  sec.classList.toggle('collapsed', !open);
  if (hdr) hdr.setAttribute('aria-expanded', String(open));
}

function _tkToggleSection() {
  try { localStorage.setItem(TK_SECTION_KEY, _tkSectionOpen() ? 'closed' : 'open'); }
  catch (_) {}
  _tkApplySection();
}

function _tkBatchScore(sum) {
  // Only decided trades count. A batch still running shows nothing rather than
  // an implied 0%.
  if (!sum || !sum.decided) return '';
  return `<span class="tk-batch-score">`
    + `<span class="tk-win">${sum.wins}W</span> · <span class="tk-loss">${sum.losses}L</span>`
    + ` · ${sum.win_rate_pct}%</span>`;
}

function _tkBatches(batches, flatRows, section) {
  // Grouped by the slot each signal was PUBLISHED in — "the 8pm batch" is the
  // unit these are decided and reviewed in. Falls back to one flat table if an
  // older API build returns no batches, so the section never renders empty.
  //
  // The fallback now SAYS it is a fallback. Rendering it silently looked
  // identical to the grouping and collapse controls having been removed, which
  // is exactly how it was reported.
  if (!batches?.length) {
    const note = flatRows?.length
      ? `<div class="tk-degraded">Showing an ungrouped list — this deployment's API
         returned no publication batches, so there is nothing to collapse.</div>`
      : '';
    return note + _tkTable(flatRows);
  }
  return batches.map(b => {
    const open = _tkIsOpen(b.key, section);
    return `<div class="tk-batch${open ? '' : ' collapsed'}" data-key="${b.key}"
         data-uid="${_tkBatchKey(b.key, section)}">
      <div class="tk-batch-hdr" role="button" tabindex="0" aria-expanded="${open}"
           data-key="${b.key}" data-section="${section}"
           title="Click to ${open ? 'collapse' : 'expand'} this batch">
        <span class="tk-caret" aria-hidden="true">▾</span>
        <span class="tk-batch-title">${b.title}</span>
        <span class="tk-batch-count">${b.count} signal${b.count === 1 ? '' : 's'}</span>
        ${_tkBatchScore(b.summary)}
      </div>
      <div class="tk-batch-body">${_tkTable(b.rows)}</div>
    </div>`;
  }).join('');
}

/* Staleness has TWO independent halves, and the first version of this conflated
   them and cried wolf.

   THE CODE — this file. Its version is the constant below, baked into the
   source, so it says what is actually executing.

   THE SHELL — index.html. It carries the `?v=` on the script tag. The server
   IGNORES that query string and serves whatever dashboard.js currently is, so a
   stale shell still pulls fresh code. Reading the query string therefore
   measures the shell, not the code.

   The first version read the query string and announced "this page is running
   an old build". On an installed PWA holding a v179 index.html against v185
   code, that warned about code which was in fact current — a false alarm on
   every single poll.

   They need different treatment:
   - Stale SHELL is recoverable. The HTML is missing elements this code expects
     (the tracker's collapse caret lives in index.html, which is exactly why it
     went missing). Clear the caches and reload ONCE — silently, because a
     banner the user has to act on is a worse fix than one they never see.
   - Stale CODE cannot self-fix: old code has none of this in it, so it can
     never warn about itself. If we somehow do detect it, say so plainly.

   Fails SILENT, never loud-wrong. A false "you are out of date" is worse than
   none — that is the whole lesson of the first attempt. */
/* Drop every cache and reload, at most once per session. The sessionStorage
   guard is not optional: without it a shell that will not refresh — an iOS home
   screen app pinning its start_url is the usual culprit — reloads forever. */
async function _recoverStaleShell() {
  try {
    if (sessionStorage.getItem('cm.shellRecovered')) return false;
    sessionStorage.setItem('cm.shellRecovered', '1');
  } catch (_) { return false; }          // no storage, no guard, no reload
  try {
    if (window.caches) {
      const keys = await caches.keys();
      await Promise.all(keys.map(k => caches.delete(k)));
    }
    const regs = await navigator.serviceWorker?.getRegistrations?.() || [];
    await Promise.all(regs.map(r => r.update()));
  } catch (_) {}
  // A plain reload can be answered from the very cache that is stale, so ask
  // for the shell by a URL nothing has cached yet.
  const u = new URL(location.href);
  u.searchParams.set('_fresh', CODE_BUILD);
  location.replace(u.toString());
  return true;
}

function _checkBuild(serverBuild) {
  if (!serverBuild) return;

  // 1. Is the SHELL behind the code that is running? Recoverable, so recover.
  if (SHELL_BUILD && SHELL_BUILD !== '?' && SHELL_BUILD !== CODE_BUILD) {
    _recoverStaleShell();
    return;
  }

  // 2. Is the CODE behind what the server ships? Rare — this code has to be
  //    new enough to contain the check at all — and not fixable from here.
  if (CODE_BUILD === serverBuild) {
    document.getElementById('buildNotice')?.remove();
    return;
  }
  if (document.getElementById('buildNotice')) return;
  const el = document.createElement('div');
  el.id = 'buildNotice';
  el.className = 'build-notice';
  el.innerHTML = `⚠ This page is running an old build (v${CODE_BUILD}); the server ships v${serverBuild}.
    Parts of the dashboard may be missing or behave oddly.
    <button type="button" onclick="_forceRefresh()">Reload</button>
    <span class="build-notice-hint">If it persists: on iPhone, close the app from the
      app switcher and reopen. On a Mac, quit it fully (Cmd+Q).</span>`;
  document.body.prepend(el);
}

/* The Reload button. location.reload() can be served from the stale cache, so
   clear first — and bypass the once-per-session guard, since this is a person
   deliberately asking. */
async function _forceRefresh() {
  try { sessionStorage.removeItem('cm.shellRecovered'); } catch (_) {}
  await _recoverStaleShell();
}

/* ─── Pattern history ────────────────────────────────────────────────────────
   What the detectors saw on past bars, from the log. Pattern state is otherwise
   entirely ephemeral: it is recomputed from candles every request, so once a
   pattern's candles age out of the lookback there is no way to ask whether it
   ever fired or how long it lasted.

   Hidden until migration 005 has run AND something has been logged — an empty
   frame would read as "nothing ever happened" when the truth is "not recorded
   yet". */
const PAT_LABEL = {
  rsi_divergence: 'RSI Divergence', choch: 'CHoCH', liquidity_grab: 'Liquidity Grab',
  engulfing: 'Engulfing', flag: 'Flag', triangle: 'Triangle', acc_eql_fvg: 'Acc+EQL+FVG',
  reversal: 'Reversal',
};

// What happened to it: a confirmed pattern whose target was reached, one that
// failed, or still open. Only flags, triangles and reversals have a target.
function _patOutcome(e) {
  const d = e.detail || {};
  if (d.outcome === 'target_hit') return '<span class="pat-dir bull">🎯 target hit</span>';
  if (e.status === 'invalidated') return '<span class="pat-dir bear">✕ failed</span>';
  if (e.status === 'expired') return '<span class="pat-age">expired</span>';
  if (!['flag', 'triangle', 'reversal'].includes(e.pattern_kind)) return '<span class="pat-age">no target</span>';
  return e.status === 'confirmed' ? '<span class="pat-age">open</span>' : '<span class="pat-age">—</span>';
}
const PAT_STATUS_CLS = {
  forming: 'pat-forming', confirmed: 'pat-confirmed',
  expired: 'pat-expired', invalidated: 'pat-invalid',
};

function _patRow(e) {
  const when = e.candle_close_time
    ? new Date(e.candle_close_time).toLocaleString('en-GB', e.timeframe === '1D'
        ? { day: '2-digit', month: 'short', year: '2-digit' }
        : { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' })
    : '—';
  // age_candles is only recorded for divergences; triangles/flags leave it
  // null. Guard on null explicitly — `+null === 0` is finite, so the old check
  // printed the literal "null".
  const age = (e.age_candles != null && Number.isFinite(+e.age_candles))
    ? `${e.age_candles}` : '—';
  // direction is 'bullish'/'bearish' (or LONG/SHORT) — the old check only
  // matched 'LONG', so every side rendered bearish-red.
  const isBull = e.direction === 'bullish' || e.direction === 'LONG';
  const dir = e.direction ? `<span class="pat-dir ${isBull ? 'bull' : 'bear'}">${e.direction}</span>` : '';
  // Fall back to the pattern_type column so flags (no detail.type) still label.
  const detail = (e.detail && (e.detail.description || e.detail.signal || e.detail.type))
    || e.pattern_type || '';
  const name = (e.pattern_kind === 'reversal' && e.detail && e.detail.label)
    || PAT_LABEL[e.pattern_kind] || e.pattern_kind;
  return `<tr>
    <td class="pat-when">${when}</td>
    <td>${e.timeframe || '—'}</td>
    <td>${name}</td>
    <td><span class="pat-status ${PAT_STATUS_CLS[e.status] || ''}">${e.status}</span></td>
    <td>${_patOutcome(e)}</td>
    <td>${dir}</td>
    <td class="pat-age">${age}</td>
    <td class="pat-detail">${detail}</td>
  </tr>`;
}

async function loadPatternHistory() {
  const sec = document.getElementById('patHistSection');
  const body = document.getElementById('patHistBody');
  const sub = document.getElementById('patHistSub');
  if (!sec || !body) return;
  try {
    const res = await fetch(`${API}/patterns/history?symbol=${S.symbol}&limit=60`);
    if (!res.ok) { sec.style.display = 'none'; return; }
    const data = await res.json();
    const rows = data.events || [];
    if (!rows.length) { body.innerHTML = ''; sec.style.display = 'none'; return; }
    body.innerHTML = `<table class="tracker-table pat-table">
      <thead><tr><th>BAR</th><th>TF</th><th>PATTERN</th><th>STATUS</th><th>OUTCOME</th><th>SIDE</th>
        <th>AGE</th><th>DETAIL</th></tr></thead>
      <tbody>${rows.map(_patRow).join('')}</tbody></table>
      <div class="pat-age" style="margin-top:8px;font-size:12px;line-height:1.4">
        A diary of what the detectors saw, one row per pattern per candle — not a win rate.
        Since Nov 2026 the 1D patterns of every coin are logged at each daily close (8 AM SGT);
        older 2H rows came from the retired intraday run, which stopped on 11 Oct.
        OUTCOME: 🎯 target hit = price reached the pattern's measured-move target ·
        ✕ failed = it broke back · open = confirmed, target not reached yet ·
        no target = Radar signs (divergence, CHoCH…), which have none.</div>`;
    if (sub) sub.textContent = `${S.symbol} · ${rows.length} observation${rows.length === 1 ? '' : 's'}`;
    sec.style.display = '';
  } catch (_) { sec.style.display = 'none'; }
}

/* Published signals: the live ones as before (grouped by batch), then the
   closed ones as one flat list for the chosen period, every column shown. */
let _tkData = { live: [], closed: [], liveBatches: [] };
const _tkMs = iso => (iso ? Date.parse(iso) : null);
const _TK_RESULT = { TP_HIT: ['WIN', 'bull'], SL_HIT: ['LOSS', 'bear'], EXPIRED: ['EXPIRED', 'muted'],
                     CANCELLED: ['NOT FILLED', 'muted'], CLOSED: ['CLOSED', 'muted'] };

function _tkResult(r) {
  const ret = r.realized_return_pct ?? r.move_pct;
  if (['SL_HIT', 'CLOSED', 'TP_HIT'].includes(r.status) && ret != null)
    return ret > 0 ? ['WIN', 'bull'] : ret < 0 ? ['LOSS', 'bear'] : ['BREAK-EVEN', 'muted'];
  return _TK_RESULT[r.status] || [r.status, 'muted'];
}

function _tkRender(body, scoreEl) {
  const { live, closed, liveBatches } = _tkData;
  const key = _periodOf('pub');
  const rows = closed.filter(r => _inPeriod(_tkMs(r.closed_at) ?? _tkMs(r.opened_at), key, 'pub'))
    .sort((x, y) => (_tkMs(y.closed_at) || 0) - (_tkMs(x.closed_at) || 0));
  _periodRows.pub = rows;
  const decided = rows.filter(r => ['TP_HIT', 'SL_HIT', 'CLOSED'].includes(r.status));
  const res = decided.map(_tkResult);
  const wins = res.filter(x => x[0] === 'WIN').length;
  const losses = res.filter(x => x[0] === 'LOSS').length;
  const sumRet = decided.reduce((a, r) => a + (r.realized_return_pct ?? r.move_pct ?? 0), 0);
  const unfilled = rows.length - decided.length;
  const label = _periodLabel('pub').toLowerCase();
  scoreEl.innerHTML = `${live.length} live · ` + (decided.length
    ? `<span class="tk-win">${wins}W</span> · <span class="tk-loss">${losses}L</span> ${label}`
    : `no results ${label}`);
  body.innerHTML =
    (live.length
      ? `<div class="tracker-group-title">Live — ${live.length}</div>`
        + _tkBatches(liveBatches, live, 'live')
      : `<div class="tk-empty">No live signals. The next set publishes at the next close (8 AM SGT).</div>`)
    + `<div class="tracker-group-title">Closed</div>
       <div class="per-bar">${_periodTabs('pub')}</div>`
    + _periodStats('pub', { n: decided.length, wins, losses, realized: sumRet,
        avg: decided.length ? sumRet / decided.length : 0, unit: '%',
        note: unfilled ? `${unfilled} expired / not filled (in the CSV)` : '' })
        .replace(`data-scope="pub" ${decided.length ? '' : 'disabled'}`, `data-scope="pub" ${rows.length ? '' : 'disabled'}`);
}

async function loadTracker(force) {
  const section = document.getElementById('trackerSection');
  const body    = document.getElementById('trackerBody');
  const scoreEl = document.getElementById('trackerScore');
  const metaEl  = document.getElementById('trackerMeta');
  if (!section || !body) return;

  try {
    const days = _daysNeeded('pub');
    const res = await fetch(`${API}/signals/tracker?days=${days}`, force ? {cache: 'no-store'} : undefined);
    if (res.status === 503) {
      // No database configured: the tracker has nothing to track. Stay hidden
      // rather than showing an empty table that looks like "no trades".
      section.classList.add('hidden');
      return;
    }
    const data = await res.json();
    _checkBuild(data.frontend_build);
    const live = data.live || [], closed = data.closed || [];
    section.classList.remove('hidden');
    _tkApplySection();     // collapsed unless this browser chose otherwise

    _tkData = { live, closed, liveBatches: data.live_batches };
    _periodLoaded.pub = days;
    _periodRender.pub = () => _tkRender(body, scoreEl);
    _periodReload.pub = () => loadTracker(true);
    metaEl.textContent = data.environment && data.environment !== 'production'
      ? `${data.environment} data` : '';
    _tkRender(body, scoreEl);
  } catch (e) {
    console.warn('[tracker] load failed', e);
    // Leave whatever was last rendered in place — a failed poll must not blank
    // a table someone is reading.
    if (!body.innerHTML) section.classList.add('hidden');
  }
}


// Range boxes are numbered oldest first, each with its own colour, so a
// marker or a note can be matched to its box when boxes overlap.
const RANGE_COLORS = ['#f59e0b', '#f472b6', '#60a5fa'];
const RANGE_NUMS = ['①', '②', '③', '④', '⑤'];
function _rangeColor(i) { return RANGE_COLORS[i % RANGE_COLORS.length]; }
function _rangeNum(i) { return RANGE_NUMS[i] || `#${i + 1}`; }

// The plain-language line under the structure chart for each range box.
function _renderRangeNotes(boxes) {
  const el = document.getElementById('rangeNotes');
  if (!el) return;
  while (el.firstChild) el.removeChild(el.firstChild);
  if (!boxes || !boxes.length) { el.style.display = 'none'; return; }
  el.style.display = '';
  const h = document.createElement('div');
  h.className = 'range-notes-title';
  h.textContent = '🟧 Ranges on this chart';
  el.appendChild(h);
  boxes.forEach((b, i) => {
    const p = document.createElement('p');
    p.className = 'range-note';
    const n = document.createElement('b');
    n.className = 'range-num';
    n.style.color = _rangeColor(i);
    n.textContent = _rangeNum(i) + ' ';
    p.appendChild(n);
    p.appendChild(document.createTextNode(b.text || ''));
    el.appendChild(p);
  });
}
