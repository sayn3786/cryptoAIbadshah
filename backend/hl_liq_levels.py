"""
Hyperliquid LIQUIDATION CLUSTERS (Nov 21 2026) - INFORMATION ONLY, logged
daily for a later pre-registered test.

Why: Hyperliquid is on-chain, so every open position - size, entry and its
EXACT liquidation price - is public (CoinMarketCap's "Hyperliquid · Exact"
heatmap). Other exchanges publish no positions; their "liquidation maps" are
estimates. This reads the real positions of Hyperliquid's larger wallets and
adds up where they would be force-closed:

  above price  short liquidations (forced BUYING if price gets there)
  below price  long liquidations (forced SELLING)

How (public Hyperliquid info API, no key):
  1. wallets: the leaderboard's largest accounts (once a day) plus the
     wallets behind large recent trades (every run)
  2. positions: clearinghouseState per wallet, in rotation, paced under the
     API's rate limit (about 500 wallets a minute); a full pass takes a few runs
  3. clusters: liquidation prices within 20% of price summed in 0.5% bins;
     the biggest bins each side are the clusters

Coverage is the larger wallets, not every account - the totals understate the
whole of Hyperliquid, and Hyperliquid is only part of the market.

PRE-REGISTERED TEST (written Nov 21 2026, before any data): once 60+ daily
snapshots exist, for each coin-day where both sides have a cluster within 10%
of price, does price reach the side with the LARGER cluster first, within 3
days? MAGNET if >= 55% with z >= 2 in both halves of the data; otherwise no
edge. Until then nothing here is scored.
"""
from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

HL_INFO = "https://api.hyperliquid.xyz/info"
LEADERBOARD = "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard"

MAX_WALLETS = 4000           # wallets kept in the rotation
LEADER_MIN_USD = 10_000.0    # leaderboard accounts at least this big
TRADE_MIN_USD = 10_000.0     # a wallet's recent fills adding up to this add it
POS_MIN_USD = 10_000.0       # positions smaller than this are ignored
MAX_POS_PER_WALLET = 8
STALE_S = 24 * 3600          # a wallet's positions older than this are dropped
RANGE = 0.20                 # clusters within +/-20% of price
BIN = 0.005                  # 0.5% bins
TOP = 3                      # clusters shown per side
REQ_PER_S = 7.0              # clearinghouseState weighs 2: ~840 of the 1200/min
WORKERS = 4


def _post(body: Dict, timeout: int = 15):
    import requests
    r = requests.post(HL_INFO, json=body, timeout=timeout)
    r.raise_for_status()
    return r.json()


def hl_symbol(coin: str, known: Iterable[str]) -> Optional[tuple]:
    """(our symbol, price scale) for a Hyperliquid coin; kPEPE -> (PEPE, 1/1000)."""
    known = set(known)
    if coin in known:
        return coin, 1.0
    if coin.startswith("k") and coin[1:] in known:
        return coin[1:], 0.001
    return None


# ── wallet discovery ─────────────────────────────────────────────────────────
def _week_volume(r: Dict) -> float:
    for w in r.get("windowPerformances") or []:
        try:
            if w[0] == "week":
                return float((w[1] or {}).get("vlm") or 0)
        except (IndexError, TypeError, ValueError, AttributeError):
            continue
    return 0.0


def leaderboard_wallets(rows: Sequence[Dict], limit: int = MAX_WALLETS) -> List[str]:
    """Mostly ACTIVE traders: the largest accounts run low leverage, so their
    liquidation prices sit far from price; the clusters near price come from
    leveraged, active wallets. Three quarters ranked by the week's trading
    volume, a quarter by account size; no duplicates."""
    rows_ok = []
    for r in rows or []:
        try:
            av = float(r.get("accountValue") or 0)
        except (TypeError, ValueError):
            continue
        a = str(r.get("ethAddress") or "").lower()
        if a.startswith("0x") and av >= LEADER_MIN_USD:
            rows_ok.append((av, _week_volume(r), a))
    by_vol = [a for _, v, a in sorted(rows_ok, key=lambda x: -x[1]) if v > 0]
    by_size = [a for av, _, a in sorted(rows_ok, key=lambda x: -x[0])]
    out, seen = [], set()
    for a in by_vol[:limit * 3 // 4] + by_size:
        if a not in seen:
            seen.add(a)
            out.append(a)
        if len(out) >= limit:
            break
    return out


def fetch_leaderboard(get: Optional[Callable] = None) -> List[str]:
    import requests
    get = get or (lambda: requests.get(LEADERBOARD, timeout=60).json())
    data = get() or {}
    return leaderboard_wallets(data.get("leaderboardRows") or [])


def trade_wallets(trades: Sequence[Dict]) -> List[str]:
    """Wallets whose recent fills ADD UP to TRADE_MIN_USD (a big order fills
    in many small pieces), largest first."""
    tot: Dict[str, float] = {}
    for t in trades or []:
        try:
            usd = float(t["px"]) * float(t["sz"])
        except (KeyError, TypeError, ValueError):
            continue
        for u in t.get("users") or []:
            u = str(u).lower()
            if u.startswith("0x"):
                tot[u] = tot.get(u, 0.0) + usd
    return [u for u, v in sorted(tot.items(), key=lambda x: -x[1]) if v >= TRADE_MIN_USD]


def merge_wallets(current: Sequence[str], new: Sequence[str], limit: int = MAX_WALLETS) -> List[str]:
    """New wallets first (they just traded big), then the rest; no duplicates."""
    seen, out = set(), []
    for a in list(new) + list(current):
        if a not in seen:
            seen.add(a)
            out.append(a)
    return out[:limit]


# ── positions ────────────────────────────────────────────────────────────────
def positions_of(state: Optional[Dict], known: Iterable[str]) -> List[list]:
    """[[symbol, size (+long/-short), liq px, entry px, notional usd,
    leverage, leverage type, unrealized P&L usd, account value usd]] of one
    wallet's positions that have a liquidation price. The last four (Nov 30
    2026, for the whale alert) may be missing on rows stored before."""
    out = []
    try:
        acct = float(((state or {}).get("marginSummary") or {}).get("accountValue") or 0) or None
    except (TypeError, ValueError):
        acct = None
    for ap in (state or {}).get("assetPositions") or []:
        p = (ap or {}).get("position") or {}
        m = hl_symbol(str(p.get("coin") or ""), known)
        if not m:
            continue
        try:
            szi, liq = float(p.get("szi") or 0), p.get("liquidationPx")
            if liq is None or not szi:
                continue
            liq = float(liq) * m[1]
            entry = float(p.get("entryPx") or 0) * m[1]
            usd = abs(float(p.get("positionValue") or 0))
        except (TypeError, ValueError):
            continue
        lev = p.get("leverage") or {}
        try:
            lev_v = float(lev.get("value")) if lev.get("value") is not None else None
        except (TypeError, ValueError):
            lev_v = None
        try:
            upnl = round(float(p.get("unrealizedPnl")), 2) if p.get("unrealizedPnl") is not None else None
        except (TypeError, ValueError):
            upnl = None
        if usd >= POS_MIN_USD and liq > 0:
            row = [m[0], round(szi, 6), round(liq, 8), round(entry, 8), round(usd)]
            if usd >= WHALE_MIN_USD:          # only whale-sized rows carry the extras (keeps the KV small)
                row += [round(lev_v) if lev_v else None, lev.get("type"),
                        round(upnl) if upnl is not None else None, round(acct) if acct else None]
            out.append(row)
    return sorted(out, key=lambda x: -x[4])[:MAX_POS_PER_WALLET]


def scan(wallets: Sequence[str], start: int, known: Iterable[str], *, budget_s: float = 180.0,
         fetch: Optional[Callable] = None, rate: float = REQ_PER_S, clock=time.monotonic,
         sleep=time.sleep) -> tuple:
    """Read wallets from `start` (wrapping) until the budget runs out.
    ({wallet: [ts, positions]}, next start, checked, errors)."""
    fetch = fetch or (lambda a: _post({"type": "clearinghouseState", "user": a}))
    known = list(known)
    n = len(wallets)
    if not n:
        return {}, 0, 0, 0
    t0, out, errors, checked = clock(), {}, 0, 0
    order = [wallets[(start + k) % n] for k in range(n)]
    step = WORKERS / rate if rate else 0

    def one(a):
        t = clock()
        try:
            res = (a, positions_of(fetch(a), known), None)
        except Exception as exc:                          # noqa: BLE001
            res = (a, None, exc)
        if step:
            sleep(max(0.0, step - (clock() - t)))
        return res
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        k = 0
        while k < n and clock() - t0 < budget_s:
            batch = order[k:k + WORKERS * 4]
            for a, pos, err in ex.map(one, batch):
                checked += 1
                if err is not None:
                    errors += 1
                else:
                    out[a] = [int(time.time()), pos]
            k += len(batch)
    return out, (start + checked) % n, checked, errors


def merge_positions(book: Dict[str, list], fresh: Dict[str, list], now_s: int) -> Dict[str, list]:
    """Fresh reads replace old ones; wallets with no positions or stale reads drop out."""
    out = {a: v for a, v in (book or {}).items() if now_s - int(v[0]) <= STALE_S}
    for a, v in fresh.items():
        if v[1]:
            out[a] = v
        else:
            out.pop(a, None)
    return out


# ── clusters ─────────────────────────────────────────────────────────────────
def clusters(book: Dict[str, list], prices: Dict[str, float]) -> Dict[str, Dict]:
    """Per coin: the biggest short-liquidation bins above price and long ones below."""
    bins: Dict[str, Dict[tuple, float]] = {}
    wallets: Dict[str, set] = {}
    wpx: Dict[str, Dict[tuple, float]] = {}      # size-weighted liquidation price per bin
    for a, (_, pos) in (book or {}).items():
        for sym, szi, liq, _entry, usd, *_extra in pos:
            px = prices.get(sym)
            if not px:
                continue
            rel = liq / px - 1
            side = "above" if szi < 0 else "below"
            # a short's liquidation sits above price, a long's below; one on the
            # wrong side is already past its level (stale read) - skip it
            if abs(rel) > RANGE or (side == "above") != (rel > 0):
                continue
            key = (side, int(rel // BIN))
            bins.setdefault(sym, {})
            bins[sym][key] = bins[sym].get(key, 0.0) + usd
            wpx.setdefault(sym, {})
            wpx[sym][key] = wpx[sym].get(key, 0.0) + usd * liq
            wallets.setdefault(sym, set()).add(a)
    out = {}
    for sym, b in bins.items():
        px = prices[sym]
        res = {"price": px, "wallets": len(wallets[sym])}
        for side in ("above", "below"):
            items = [(usd, i) for (s, i), usd in b.items() if s == side]
            top = sorted(items, reverse=True)[:TOP]
            res[side] = []
            for usd, i in sorted(top, key=lambda x: abs(x[1])):
                lp = wpx[sym][(side, i)] / usd if usd else px * (1 + (i + 0.5) * BIN)
                res[side].append({"px": round(lp, 8), "pct": round((lp / px - 1) * 100, 2),
                                  "usd": round(usd)})
            for w in (5, 10):
                res[f"{side}_{w}pct_usd"] = round(sum(u for u, i in items if abs((i + 0.5) * BIN) <= w / 100))
        out[sym] = res
    return out


# ── whale watch (owner, Nov 29 2026): display only ──────────────────────────
WHALE_MIN_USD = 10_000_000.0  # positions at least this big (owner: the real whales are $10M+)
WHALE_NEAR = 0.03             # liquidation within 3% of price (owner: whales sit 1-3% away)
WHALE_TOP = 3                 # per coin
# Shown and ALERTED only from $20M (owner, Dec 6 2026: $10M was too noisy).
# The $10M+ events are still recorded quietly - liq_forward_test was
# pre-registered on them - and their wallets still followed.
ALERT_MIN_USD = 20_000_000.0


def whales(book: Dict[str, list], prices: Dict[str, float], *, min_usd: float = WHALE_MIN_USD,
           near: float = WHALE_NEAR, top: int = WHALE_TOP) -> Dict[str, List[Dict]]:
    """Per coin: the big positions closest to liquidation, from the same
    tracked wallets as the clusters. {sym: [{side, usd, entry, liq, dist_pct,
    wallet}]}, nearest first. Information only, not tested."""
    out: Dict[str, List[Dict]] = {}
    for a, (_, pos) in (book or {}).items():
        for sym, szi, liq, entry, usd, *extra in pos:
            lev, lev_type, upnl, acct = (list(extra) + [None] * 4)[:4]
            px = prices.get(sym)
            if not px or usd < min_usd or liq <= 0:
                continue
            long = szi > 0
            dist = (px - liq) / px if long else (liq - px) / px
            if not (0 < dist <= near):
                continue                       # past its level (stale read) or far away
            out.setdefault(sym, []).append({"side": "long" if long else "short", "usd": round(usd),
                                            "entry": entry, "liq": liq, "dist_pct": round(dist * 100, 2),
                                            "wallet": a, "leverage": lev, "leverage_type": lev_type,
                                            "upnl_usd": upnl, "account_usd": acct})
    return {sym: sorted(v, key=lambda w: w["dist_pct"])[:top] for sym, v in out.items()}


WHALE_ALERT_TTL_S = 24 * 3600   # one alert per wallet / coin / side per day
WHALE_ALERT_MAX = 5              # per run; the rest are summed in one line


def whale_note(sym: str, w: Dict) -> str:
    a = str(w["wallet"])
    extra = []
    if w.get("leverage"):
        extra.append(f"leverage {w['leverage']:g}x{' ' + w['leverage_type'] if w.get('leverage_type') else ''}")
    if w.get("account_usd"):
        extra.append(f"account value {_m(w['account_usd'])}")
    if w.get("upnl_usd") is not None:
        u = w["upnl_usd"]
        extra.append(f"unrealized P&L {'+' if u >= 0 else '−'}{_m(abs(u)) if abs(u) >= 1000 else f'${abs(u):,.0f}'}")
    return (f"🐋 Whale near liquidation · {sym} {w['side'].upper()} {_m(w['usd'])}\n"
            f"entry {_p(w['entry'])} · liquidation {_p(w['liq'])} ({w['dist_pct']:.1f}% away)\n"
            + (" · ".join(extra) + "\n" if extra else "") +
            f"wallet {a[:6]}…{a[-4:]}\n"
            f"position (leverage, P&L, orders): https://hypurrscan.io/address/{a}\n"
            f"history (trades, P&L chart): https://hyperdash.info/trader/{a}\n"
            "Hyperliquid, public on-chain data · information only, not tested")


def new_whales(whale_map: Dict[str, List[Dict]], claim: Callable[[str], bool]) -> List[tuple]:
    """[(sym, whale)] not alerted in the last day - `claim(key)` is a KV
    set-if-absent that returns True the first time."""
    out = []
    for sym, ws in sorted((whale_map or {}).items()):
        for w in ws:
            if claim(f"{w['wallet']}:{sym}:{w['side']}"):
                out.append((sym, w))
    return out


# ── whale FOLLOW (owner, Nov 30 2026): display / alerts only ────────────────
# Every wallet that has shown up in whale watch is followed; each pass reads
# its $10M+ positions and alerts when one is OPENED, CLOSED or FLIPPED (size
# changes are ignored). A wallet's first read is recorded silently.
FOLLOW_MIN_USD = 10_000_000.0
FOLLOW_MAX = 40                  # wallets followed (most recently seen kept)
# Seeded by the owner (Nov 30 2026): the 40x BTC whale that left whale watch
# (closed its $88M short, opened a new position) before following existed.
FOLLOW_SEED = ("0x1f250df59a777d61cb8bd043c12970f3afe4f925",)


def big_positions(state: Optional[Dict], known: Iterable[str], min_usd: float = FOLLOW_MIN_USD) -> Dict[str, Dict]:
    """{symbol: {side, usd, szi, entry, lev, lev_type, liq}} of one wallet's $min_usd+ positions."""
    out = {}
    for ap in (state or {}).get("assetPositions") or []:
        p = (ap or {}).get("position") or {}
        m = hl_symbol(str(p.get("coin") or ""), known)
        if not m:
            continue
        try:
            szi = float(p.get("szi") or 0)
            usd = abs(float(p.get("positionValue") or 0))
            entry = float(p.get("entryPx") or 0) * m[1]
            liq = float(p["liquidationPx"]) * m[1] if p.get("liquidationPx") is not None else None
        except (TypeError, ValueError):
            continue
        if not szi or usd < min_usd:
            continue
        lev = p.get("leverage") or {}
        out[m[0]] = {"side": "long" if szi > 0 else "short", "usd": round(usd), "szi": szi, "entry": entry,
                     "lev": lev.get("value"), "lev_type": lev.get("type"), "liq": liq}
    return out


def follow_diff(prev: Dict[str, Dict], now: Dict[str, Dict], mids: Dict[str, float]) -> List[Dict]:
    """Opened / closed / flipped $10M+ positions between two reads of one wallet."""
    ev = []
    for sym, p in prev.items():
        q = now.get(sym)
        px = mids.get(sym)
        pnl = (px - p["entry"]) * p["szi"] if px and p.get("entry") else None
        if q is None:
            ev.append({"kind": "closed", "sym": sym, "was": p, "exit": px, "pnl": pnl})
        elif q["side"] != p["side"]:
            ev.append({"kind": "flipped", "sym": sym, "was": p, "now": q, "exit": px, "pnl": pnl})
    for sym, q in now.items():
        if sym not in prev:
            ev.append({"kind": "opened", "sym": sym, "now": q})
    return ev


def follow_usd(e: Dict) -> float:
    """The size of the position a follow event is about (the bigger side of a flip)."""
    return max(float((e.get(k) or {}).get("usd") or 0) for k in ("was", "now"))


def follow_note(wallet: str, e: Dict) -> str:
    a = str(wallet)
    def pos(p, with_liq=True):
        lev = f" · {p['lev']:g}x{' ' + p['lev_type'] if p.get('lev_type') else ''}" if p.get("lev") else ""
        liq = ""
        if with_liq and p.get("liq"):
            d = abs(p["liq"] / p["entry"] - 1) * 100 if p.get("entry") else None
            liq = f" · liq {_p(p['liq'])}" + (f" (~{d:.1f}% from entry)" if d is not None else "")
        return f"{e['sym']} {p['side'].upper()} {_m(p['usd'])}{lev} · entry {_p(p['entry'])}{liq}"
    pnl = ""
    if e.get("pnl") is not None:
        pnl = f" · ≈ {'+' if e['pnl'] >= 0 else '−'}{_m(abs(e['pnl']))} at ~{_p(e['exit'])}"
    if e["kind"] == "opened":
        head = f"🐋 {a[:6]}…{a[-4:]} OPENED {pos(e['now'])}"
    elif e["kind"] == "closed":
        head = f"🐋 {a[:6]}…{a[-4:]} CLOSED {pos(e['was'], False)}{pnl}"
    else:
        head = (f"🐋 {a[:6]}…{a[-4:]} FLIPPED {e['sym']}: closed {e['was']['side'].upper()} {_m(e['was']['usd'])}{pnl}"
                f"\nnow {pos(e['now'])}")
    return (head + f"\nposition: https://hypurrscan.io/address/{a}\nhistory: https://hyperdash.info/trader/{a}\n"
            "followed whale (was near liquidation) · Hyperliquid public data · information only, not tested")


def _m(v: float) -> str:
    if v <= 0:
        return "none"
    return f"${v / 1e9:.2f}B" if v >= 1e9 else f"${v / 1e6:.1f}M" if v >= 1e6 else f"${v / 1e3:.0f}K"


def _p(v: float) -> str:
    return f"${v:,.0f}" if v >= 100 else f"${v:,.4g}"


def note_lines(summary: Optional[Dict], symbols: Sequence[str] = ("BTC", "ETH", "SOL")) -> List[str]:
    """Market Update lines: the largest cluster each side for the majors."""
    coins = (summary or {}).get("coins") or {}
    lines = []
    for sym in symbols:
        c = coins.get(sym)
        if not c or not (c.get("above") or c.get("below")):
            continue
        parts = []
        for side, who in (("above", "shorts"), ("below", "longs")):
            if c.get(side):
                big = max(c[side], key=lambda x: x["usd"])
                parts.append(f"{who} {_m(big['usd'])} at {_p(big['px'])} ({big['pct']:+.1f}%)")
        lines.append(f"   💧 {sym} {_p(c['price'])}: " + " · ".join(parts))
    if not lines:
        return []
    return ["💧 Hyperliquid liquidation clusters — exact, larger wallets only; information, not yet tested"] + lines


def dumps(obj: Any) -> str:
    return json.dumps(obj, separators=(",", ":"))
