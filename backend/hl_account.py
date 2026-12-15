"""
Read-only Hyperliquid account adapter — Phase 1 of the live-execution work.

Reads OUR OWN account's balance and open perpetual positions from Hyperliquid's
public ``info`` endpoint. It performs NO signing and places NO orders — the info
endpoint needs no key. This is the proof-of-connection and the "what do I
actually hold" reconcile foundation that a later, explicitly-armed executor
builds on; by construction it can place nothing.

Config (env):
  HYPERLIQUID_ENV              testnet (default) | mainnet — picks the API host
  HYPERLIQUID_ACCOUNT_ADDRESS  the MAIN account address (0x…); info requests use
                               the account's public address, never the agent's

The agent/API key (HYPERLIQUID_AGENT_KEY) is deliberately NOT read here: reads
don't need it, so Phase 1 never touches a secret that could place a trade.
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

import requests

_TIMEOUT = 8

_MAINNET = "https://api.hyperliquid.xyz"
_TESTNET = "https://api.hyperliquid-testnet.xyz"


def _env(explicit: Optional[str] = None) -> str:
    return (explicit or os.getenv("HYPERLIQUID_ENV", "testnet")).strip().lower()


def base_url(env: Optional[str] = None) -> str:
    """API host for the configured network. Anything but an explicit 'mainnet'
    stays on TESTNET — a config typo must never silently point live."""
    return _MAINNET if _env(env) == "mainnet" else _TESTNET


# A second account (the 1D book, hl_1d) runs inside `using(...)`: for that
# block only, the address and the signing key come from it instead of
# HYPERLIQUID_ACCOUNT_ADDRESS / HYPERLIQUID_AGENT_KEY. A ContextVar, so it is
# per request/thread - code outside the block (the scalp, the 4H book) always
# sees the main account. Threads started inside the block do NOT inherit it,
# so the 1D book never fans out to threads.
import contextlib
import contextvars

_ACCOUNT: "contextvars.ContextVar[Optional[Dict[str, str]]]" = contextvars.ContextVar(
    "hl_account_override", default=None)


@contextlib.contextmanager
def using(address: str, key: str, tag: str):
    tok = _ACCOUNT.set({"address": (address or "").strip(), "key": (key or "").strip(), "tag": tag})
    try:
        yield
    finally:
        _ACCOUNT.reset(tok)


def override_key() -> Optional[str]:
    """The signing key of the account in use, when it is not the main one."""
    o = _ACCOUNT.get()
    return o["key"] if o else None


def scope_tag() -> str:
    """'' for the main account, ':<tag>' inside using(...) (for KV keys)."""
    o = _ACCOUNT.get()
    return f":{o['tag']}" if o else ""


def account_address(explicit: Optional[str] = None) -> str:
    o = _ACCOUNT.get()
    if explicit:
        return explicit.strip()
    if o:
        return o["address"]
    return os.getenv("HYPERLIQUID_ACCOUNT_ADDRESS", "").strip()


def configured() -> bool:
    """True when an account address is set — the minimum to read state."""
    return bool(account_address())


def _num(x: Any) -> Optional[float]:
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _post_info(body: Dict[str, Any], *, env: Optional[str] = None,
               session: Optional[Any] = None) -> Any:
    """POST to the info endpoint. `session` is injectable for tests (any object
    with a .post(url, json=, timeout=) returning a .json()/.raise_for_status())."""
    resp = (session or requests).post(f"{base_url(env)}/info", json=body,
                                      timeout=_TIMEOUT)
    resp.raise_for_status()
    return resp.json()


def parse_state(data: Any, address: str, env: Optional[str] = None) -> Dict[str, Any]:
    """Normalise a Hyperliquid ``clearinghouseState`` payload into a compact,
    UI-friendly account snapshot. Pure — no network — so it is unit-testable
    against a captured sample."""
    data = data or {}
    ms = data.get("marginSummary") or {}
    positions = []
    incomplete = not isinstance(data.get("assetPositions"), list)
    for ap in data.get("assetPositions") or []:
        p = ap.get("position") or {}
        szi = _num(p.get("szi"))
        if szi is None or not p.get("coin"):
            incomplete = True
        if not szi:                                   # flat / zero-size → skip
            continue
        lev = p.get("leverage") or {}
        positions.append({
            "coin": p.get("coin"),
            "side": "long" if szi > 0 else "short",
            "size": abs(szi),
            "signed_size": szi,
            "entry_px": _num(p.get("entryPx")),
            "position_value_usd": _num(p.get("positionValue")),
            "unrealized_pnl_usd": _num(p.get("unrealizedPnl")),
            "leverage": _num(lev.get("value")),
            "leverage_type": lev.get("type"),
            "liquidation_px": _num(p.get("liquidationPx")),
            "margin_used_usd": _num(p.get("marginUsed")),
        })
    return {
        "configured": True,
        "env": _env(env),
        "address": address,
        "account_value_usd": _num(ms.get("accountValue")),
        "total_margin_used_usd": _num(ms.get("totalMarginUsed")),
        "total_notional_usd": _num(ms.get("totalNtlPos")),
        "withdrawable_usd": _num(data.get("withdrawable")),
        **({"positions_incomplete": True} if incomplete else {}),
        "open_positions": positions,
        "open_position_count": len(positions),
        # This adapter can only READ. Nothing here (or downstream of it yet) can
        # sign or place an order; a later phase flips this behind an arm switch.
        "live_ready": False,
    }


def account_state(address: Optional[str] = None, *, env: Optional[str] = None,
                  session: Optional[Any] = None) -> Dict[str, Any]:
    """Read our account's balance + open positions. Returns a not-configured
    marker (no exception) when no address is set."""
    addr = account_address(address)
    if not addr:
        return {"configured": False,
                "error": "HYPERLIQUID_ACCOUNT_ADDRESS is not set"}
    data = _post_info({"type": "clearinghouseState", "user": addr},
                      env=env, session=session)
    return parse_state(data, addr, env)


def _classify_trigger(order: Dict[str, Any], side: str,
                      mark: Optional[float]) -> Optional[str]:
    """'sl' / 'tp' for a reduce-only trigger order, from Hyperliquid's orderType
    ("Stop Market", "Take Profit Limit", ...); falls back to where the trigger
    sits relative to the mark when the type is missing."""
    ot = str(order.get("orderType") or "").lower()
    if ot.startswith("stop"):
        return "sl"
    if ot.startswith("take profit"):
        return "tp"
    px = _num(order.get("triggerPx"))
    if px is None or mark is None:
        return None
    below = px < mark
    return ("sl" if below else "tp") if side == "long" else ("tp" if below else "sl")


def _pct(a: Optional[float], b: Optional[float]) -> Optional[float]:
    return round((a - b) / b * 100, 2) if a is not None and b else None


def enrich_positions(state: Dict[str, Any], orders: Any,
                     mids: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Each open position with its live mark, stop-loss and take-profit(s).

    Pure (no network), so it is unit-testable against captured payloads.
    `orders` is Hyperliquid's frontendOpenOrders list; REDUCE-ONLY orders on
    the position's coin count as its SL / TP: triggers by type (or side of the
    mark), and resting reduce-only LIMIT orders as take-profits (v54 places
    TPs as limits). Distances are % from the current mark; R:R uses the
    nearest TP against the stop, from entry.
    """
    by_coin: Dict[str, List[Dict[str, Any]]] = {}
    limit_tps: Dict[str, List[float]] = {}
    for o in orders or []:
        if not (isinstance(o, dict) and o.get("reduceOnly")):
            continue
        if o.get("isTrigger"):
            by_coin.setdefault(str(o.get("coin")), []).append(o)
        elif _num(o.get("limitPx")) is not None:
            limit_tps.setdefault(str(o.get("coin")), []).append(_num(o.get("limitPx")))
    out = []
    for p in state.get("open_positions") or []:
        coin, side = p.get("coin"), p.get("side")
        entry, size = p.get("entry_px"), p.get("size") or 0
        mark = _num((mids or {}).get(coin))
        sign = 1 if side == "long" else -1
        sls, tps = [], []
        for o in by_coin.get(str(coin), []):
            kind = _classify_trigger(o, side, mark)
            px = _num(o.get("triggerPx"))
            if px is None or kind is None:
                continue
            (sls if kind == "sl" else tps).append(px)
        tps.extend(limit_tps.get(str(coin), []))
        # The stop that fires first, and TPs nearest-first, in trade direction.
        sl = (max(sls) if side == "long" else min(sls)) if sls else None
        tps.sort(reverse=(side != "long"))
        tp = tps[0] if tps else None
        risk = abs(entry - sl) if entry is not None and sl is not None else None
        reward = abs(tp - entry) if entry is not None and tp is not None else None
        margin = p.get("margin_used_usd")
        upnl = p.get("unrealized_pnl_usd")
        out.append({
            **p,
            "mark_px": mark,
            "move_pct": (round(sign * _pct(mark, entry), 2)
                         if _pct(mark, entry) is not None else None),
            "roe_pct": round(upnl / margin * 100, 2) if upnl is not None and margin else None,
            "sl_px": sl,
            "sl_dist_pct": _pct(sl, mark),
            "tp_px": tp,
            "tp_dist_pct": _pct(tp, mark),
            "tp_all_px": tps,
            "risk_usd": round(risk * size, 2) if risk is not None else None,
            "reward_usd": round(reward * size, 2) if reward is not None else None,
            "rr": round(reward / risk, 2) if risk and reward is not None else None,
            "liq_dist_pct": _pct(p.get("liquidation_px"), mark),
            "protected": sl is not None,
        })
    return out


DEFAULT_CLOSED_DAYS = 3          # how long a closed trade stays in the list
MAX_CLOSED_DAYS = 365            # the dashboard's custom range, up to a year
_CLOSED_LOOKBACK_DAYS = MAX_CLOSED_DAYS + 14   # pair against opens this far back
_FILLS_PAGE = 2000               # userFillsByTime returns at most this many per call
_FILLS_PAGES = 10               # HL serves at most the 10,000 most recent fills


def fills_paged(addr: str, start_ms: int, *, env: Optional[str] = None,
                session: Optional[Any] = None) -> List[Dict[str, Any]]:
    """Every fill since `start_ms`, oldest first. userFillsByTime caps a reply
    at 2000 fills from the START of the range, so a busy month would silently
    lose its newest fills; page forward from the last one until a short page."""
    out: List[Dict[str, Any]] = []
    seen = set()
    start = int(start_ms)
    for _ in range(_FILLS_PAGES):
        page = _post_info({"type": "userFillsByTime", "user": addr, "startTime": start},
                          env=env, session=session) or []
        page = [f for f in page if isinstance(f, dict)]
        for f in page:
            key = (f.get("tid"), f.get("oid"), f.get("time"))
            if key not in seen:
                seen.add(key)
                out.append(f)
        if len(page) < _FILLS_PAGE:
            break
        start = int(max(_num(f.get("time")) or 0 for f in page))
    return out


def closed_trades_days() -> float:
    try:
        d = float(os.getenv("HL_CLOSED_TRADES_DAYS", "") or DEFAULT_CLOSED_DAYS)
    except ValueError:
        d = DEFAULT_CLOSED_DAYS
    return min(max(d, 1.0), float(MAX_CLOSED_DAYS))


def closed_trades(fills: Any, now_ms: int, days: float = DEFAULT_CLOSED_DAYS) -> List[Dict[str, Any]]:
    """Round-trip trades that CLOSED in the last `days`, newest first. Pure.

    Rebuilt from Hyperliquid fills: a trade starts when the position leaves zero
    and ends when it returns to zero (partial exits — TP1 then TP2 — are one
    trade). Uses each fill's `startPosition`, so a trade whose opening fills are
    older than the fetched window is still closed out correctly; its entry is
    then unknown and shown blank. P&L is closedPnl minus fees on every fill.
    """
    rows = [f for f in (fills or []) if isinstance(f, dict)]
    rows.sort(key=lambda f: (_num(f.get("time")) or 0, str(f.get("tid") or "")))
    cutoff = now_ms - days * 86_400_000
    by_coin: Dict[str, List[Dict[str, Any]]] = {}
    for f in rows:
        by_coin.setdefault(str(f.get("coin")), []).append(f)

    trades: List[Dict[str, Any]] = []
    for coin, fs in by_coin.items():
        cur: Optional[Dict[str, Any]] = None
        for f in fs:
            sz, px = _num(f.get("sz")), _num(f.get("px"))
            start = _num(f.get("startPosition"))
            if not sz or not px or start is None:
                continue
            signed = sz if str(f.get("side")) == "B" else -sz
            end = start + signed
            eps = max(abs(start), abs(end), sz) * 1e-9
            if cur is None:
                cur = {"coin": coin, "side": None, "opens": [], "closes": [],
                       "pnl": 0.0, "fees": 0.0, "opened_at": None,
                       "complete": abs(start) <= eps}
                if abs(start) > eps:
                    cur["side"] = "long" if start > 0 else "short"
            if cur["side"] is None:
                cur["side"] = "long" if signed > 0 else "short"
                cur["opened_at"] = int(_num(f.get("time")) or 0)
            opening = (signed > 0) == (cur["side"] == "long")
            (cur["opens"] if opening else cur["closes"]).append((px, sz, f.get("oid")))
            cur["pnl"] += _num(f.get("closedPnl")) or 0.0
            cur["fees"] += _num(f.get("fee")) or 0.0
            if abs(end) <= eps:
                cur["closed_at"] = int(_num(f.get("time")) or 0)
                trades.append(cur)
                cur = None

    out = []
    for t in trades:
        if t["closed_at"] < cutoff or not t["closes"]:
            continue
        def _avg(legs):
            q = sum(sz for _, sz, _ in legs)
            return (sum(px * sz for px, sz, _ in legs) / q) if q else None
        entry = _avg(t["opens"]) if t["complete"] else None
        exit_px = _avg(t["closes"])
        size = sum(sz for _, sz, _ in t["closes"])
        net = round(t["pnl"] - t["fees"], 4)
        notional = (entry or 0) * size
        pct = round(net / notional * 100, 2) if notional else None
        be_band = 0.001 * notional if notional else 0.01
        out.append({
            "coin": t["coin"], "side": t["side"],
            "opened_at": t["opened_at"], "closed_at": t["closed_at"],
            "entry_px": round(entry, 8) if entry else None,
            "exit_px": round(exit_px, 8) if exit_px else None,
            "size": round(size, 8),
            "exits": len({oid for _, _, oid in t["closes"]}) or len(t["closes"]),
            "gross_pnl_usd": round(t["pnl"], 4),
            "fees_usd": round(t["fees"], 4),
            "pnl_usd": net,
            "pnl_pct": pct,
            "result": "win" if net > be_band else "loss" if net < -be_band else "breakeven",
        })
    out.sort(key=lambda t: t["closed_at"], reverse=True)
    return out


def fee_split(fills: List[Dict[str, Any]], since_ms: int) -> Dict[str, Any]:
    """Fees paid since `since_ms`, split by maker (rested in the book) vs taker
    (crossed it: market closes, stop triggers, entries that crossed), and by
    opening vs closing fills. Pure; reads Hyperliquid's own `crossed` / `fee`."""
    out = {"fills": 0, "notional_usd": 0.0, "fees_usd": 0.0,
           "maker": {"fills": 0, "notional_usd": 0.0, "fees_usd": 0.0},
           "taker": {"fills": 0, "notional_usd": 0.0, "fees_usd": 0.0},
           "opens": {"fills": 0, "taker": 0}, "closes": {"fills": 0, "taker": 0}}
    for f in fills or []:
        if int(f.get("time") or 0) < since_ms:
            continue
        px, sz, fee = _num(f.get("px")) or 0.0, _num(f.get("sz")) or 0.0, _num(f.get("fee")) or 0.0
        k = "taker" if f.get("crossed") else "maker"
        for b in (out, out[k]):
            b["fills"] += 1
            b["notional_usd"] += px * sz
            b["fees_usd"] += fee
        leg = "closes" if "close" in str(f.get("dir") or "").lower() else "opens"
        out[leg]["fills"] += 1
        out[leg]["taker"] += k == "taker"
    for b in (out, out["maker"], out["taker"]):
        b["notional_usd"], b["fees_usd"] = round(b["notional_usd"], 2), round(b["fees_usd"], 4)
    out["fee_pct"] = round(100 * out["fees_usd"] / out["notional_usd"], 4) if out["notional_usd"] else None
    return out


def positions_detail(address: Optional[str] = None, *, env: Optional[str] = None,
                     session: Optional[Any] = None,
                     days: Optional[float] = None) -> Dict[str, Any]:
    """Account snapshot + enriched positions (entry, mark, SL, TP, P&L, R:R).
    Three read-only info calls; open orders and mids are best-effort so a
    failure there still shows the positions, just without SL/TP or mark."""
    addr = account_address(address)
    if not addr:
        return {"configured": False,
                "error": "HYPERLIQUID_ACCOUNT_ADDRESS is not set"}
    state = parse_state(_post_info({"type": "clearinghouseState", "user": addr},
                                   env=env, session=session), addr, env)
    orders, mids, partial = [], {}, []
    if state["open_positions"]:
        try:
            orders = _post_info({"type": "frontendOpenOrders", "user": addr},
                                env=env, session=session) or []
        except Exception:                                # noqa: BLE001
            partial.append("orders")
        try:
            mids = all_mids(env=env, session=session)
        except Exception:                                # noqa: BLE001
            partial.append("mids")
    # Closed trades are independent of whether anything is open now.
    import time as _time
    now_ms = int(_time.time() * 1000)
    days = closed_trades_days() if days is None else min(max(float(days), 1.0),
                                                         float(MAX_CLOSED_DAYS))
    closed: List[Dict[str, Any]] = []
    fees = None
    try:
        lookback = min(_CLOSED_LOOKBACK_DAYS, days + 14)
        fills = fills_paged(addr, now_ms - int(lookback * 86_400_000), env=env, session=session)
        closed = closed_trades(fills, now_ms, days)
        fees = fee_split(fills, now_ms - int(days * 86_400_000))
    except Exception:                                    # noqa: BLE001
        partial.append("fills")
    return {
        "configured": True,
        "env": state["env"],
        "address": _mask(addr),
        "closed_trades": closed,
        "closed_days": days,
        "fees": fees,
        "account_value_usd": state["account_value_usd"],
        "total_notional_usd": state["total_notional_usd"],
        "withdrawable_usd": state["withdrawable_usd"],
        "total_margin_used_usd": state["total_margin_used_usd"],
        "unrealized_pnl_usd": round(sum(p.get("unrealized_pnl_usd") or 0
                                        for p in state["open_positions"]), 2),
        "positions": enrich_positions(state, orders, mids),
        "partial": partial,
    }


def order_known(cloid: str, address: Optional[str] = None, *, env: Optional[str] = None,
                session: Optional[Any] = None) -> Optional[bool]:
    """Has the exchange EVER seen an order with this client order id?

    True if Hyperliquid knows it (open, filled, cancelled, …), False if it
    answers unknownOid, None if the lookup failed or answered something else.
    This is the durable, exchange-side exact-once check: it can't be lost the
    way an app-side claim can when no shared KV store is configured."""
    addr = account_address(address)
    if not addr or not cloid:
        return None
    try:
        data = _post_info({"type": "orderStatus", "user": addr, "oid": cloid},
                          env=env, session=session)
    except Exception:                                    # noqa: BLE001
        return None
    status = (data or {}).get("status") if isinstance(data, dict) else None
    if status == "order":
        return True
    if status == "unknownOid":
        return False
    return None


def order_status(cloid: str, address: Optional[str] = None, *, env: Optional[str] = None,
                 session: Optional[Any] = None) -> Optional[Dict[str, Any]]:
    """The exchange's record of the order with this client order id.

    {"known": False} when Hyperliquid answers unknownOid; otherwise {"known":
    True, "status" (filled / open / canceled / rejected / …), "oid", "coin",
    "side", "orig_sz", "placed_ms", "status_ms"}. None if the lookup failed."""
    addr = account_address(address)
    if not addr or not cloid:
        return None
    try:
        data = _post_info({"type": "orderStatus", "user": addr, "oid": cloid},
                          env=env, session=session)
    except Exception:                                    # noqa: BLE001
        return None
    if not isinstance(data, dict):
        return None
    if data.get("status") == "unknownOid":
        return {"known": False}
    if data.get("status") != "order":
        return None
    o = data.get("order") if isinstance(data.get("order"), dict) else {}
    inner = o.get("order") if isinstance(o.get("order"), dict) else {}
    return {"known": True, "status": o.get("status"), "oid": inner.get("oid"),
            "coin": inner.get("coin"), "side": inner.get("side"),
            "orig_sz": _num(inner.get("origSz")), "placed_ms": inner.get("timestamp"),
            "status_ms": o.get("statusTimestamp")}


def fills_by_oid(fills: Any) -> Dict[Any, Dict[str, Any]]:
    """{oid: {"px": size-weighted average, "sz": total, "time": first fill ms}}. Pure."""
    out: Dict[Any, Dict[str, Any]] = {}
    for f in fills or []:
        if not isinstance(f, dict):
            continue
        sz, px, t = _num(f.get("sz")), _num(f.get("px")), _num(f.get("time"))
        if not sz or not px or f.get("oid") is None:
            continue
        cur = out.setdefault(f["oid"], {"notional": 0.0, "sz": 0.0, "time": t})
        cur["notional"] += sz * px
        cur["sz"] += sz
        if t is not None and (cur["time"] is None or t < cur["time"]):
            cur["time"] = t
    return {k: {"px": round(v["notional"] / v["sz"], 8), "sz": round(v["sz"], 8),
                "time": v["time"]} for k, v in out.items() if v["sz"]}


def fills_since(start_ms: int, address: Optional[str] = None, *, env: Optional[str] = None,
                session: Optional[Any] = None) -> List[Dict[str, Any]]:
    """The account's fills since `start_ms` (raises on a failed read)."""
    addr = account_address(address)
    if not addr:
        return []
    return _post_info({"type": "userFillsByTime", "user": addr, "startTime": int(start_ms)},
                      env=env, session=session) or []


def all_mids(*, env: Optional[str] = None, session: Optional[Any] = None) -> Dict[str, Any]:
    """Every perp coin's current mid price, as returned by the info endpoint."""
    return _post_info({"type": "allMids"}, env=env, session=session) or {}


def candle_close(coin: str, open_ms: int, *, interval: str = "15m",
                 env: Optional[str] = None, session: Optional[Any] = None) -> Optional[float]:
    """The close of HL's own `interval` candle that opened at `open_ms`, or
    None (not there yet, or the read failed)."""
    step = {"15m": 900_000, "1h": 3_600_000}.get(interval, 900_000)
    try:
        rows = _post_info({"type": "candleSnapshot",
                           "req": {"coin": coin, "interval": interval,
                                   "startTime": int(open_ms), "endTime": int(open_ms) + step}},
                          env=env, session=session) or []
    except Exception:                                     # noqa: BLE001
        return None
    for r in rows if isinstance(rows, list) else []:
        if int(r.get("t") or -1) == int(open_ms):
            return _num(r.get("c"))
    return None


def mid_price(coin: str, *, env: Optional[str] = None,
              session: Optional[Any] = None) -> Optional[float]:
    """The live mid price for one coin — what a MARKET order will fill near, so
    order size and exposure must be computed from this, not a stale signal price."""
    return _num(all_mids(env=env, session=session).get(coin))


def _mask(addr: str) -> str:
    """0x1234…ABCD — enough to recognise the account without printing it whole."""
    a = addr or ""
    return f"{a[:6]}…{a[-4:]}" if len(a) >= 12 else a


def _spot_usdc(data: Any) -> Optional[float]:
    """USDC total from a spotClearinghouseState payload, or None."""
    for b in (data or {}).get("balances") or []:
        if (b.get("coin") or "").upper() == "USDC":
            return _num(b.get("total"))
    return None


def spot_usdc(address: Optional[str] = None, *, env: Optional[str] = None,
              session: Optional[Any] = None) -> Optional[float]:
    """Our SPOT-wallet USDC balance (the drip lands here; perps collateral is a
    separate balance). None when unconfigured. Reads spotClearinghouseState."""
    addr = account_address(address)
    if not addr:
        return None
    data = _post_info({"type": "spotClearinghouseState", "user": addr},
                      env=env, session=session)
    return _spot_usdc(data)


def _spot_usdc_detail(data: Any) -> Dict[str, Optional[float]]:
    for b in (data or {}).get("balances") or []:
        if (b.get("coin") or "").upper() == "USDC":
            return {"total": _num(b.get("total")), "hold": _num(b.get("hold")) or 0.0}
    return {"total": None, "hold": 0.0}


def spot_usdc_detail(address: Optional[str] = None, *, env: Optional[str] = None,
                     session: Optional[Any] = None) -> Dict[str, Optional[float]]:
    """{total, hold} of the spot USDC balance (hold = what open orders /
    positions have tied up on a unified account)."""
    addr = account_address(address)
    if not addr:
        return {"total": None, "hold": 0.0}
    return _spot_usdc_detail(_post_info({"type": "spotClearinghouseState", "user": addr},
                                        env=env, session=session))


def scalp_testnet_free_usd(state: Dict[str, Any]) -> Optional[float]:
    """Resolve this pass's collateral without adding overlapping spot/perp balances."""
    import math
    from decimal import Decimal, InvalidOperation

    address = account_address()
    if not address or state.get("address") != address or state.get("env") != "testnet":
        return None
    mode = _post_info({"type": "userAbstraction", "user": address}, env="testnet")
    if mode in ("disabled", "default"):
        return state.get("withdrawable_usd")
    if mode != "unifiedAccount":
        return None
    snapshot = _post_info({"type": "spotClearinghouseState", "user": address}, env="testnet")
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("balances"), list):
        return None
    usdc = [b for b in snapshot["balances"] if isinstance(b, dict) and b.get("coin") == "USDC"]
    if len(usdc) != 1 or type(usdc[0].get("token")) is not int or usdc[0]["token"] != 0:
        return None
    try:
        total, hold = (Decimal(str(usdc[0][k])) for k in ("total", "hold"))
        if not total.is_finite() or not hold.is_finite() or not 0 <= hold <= total:
            return None
        free = float(total - hold)
        return free if math.isfinite(free) else None
    except (KeyError, InvalidOperation, OverflowError):
        return None


def balance_view(perps_value: Optional[float], perps_free: Optional[float],
                 spot_total: Optional[float], spot_hold: Optional[float],
                 perps_used: Optional[float] = None, reserved: float = 0.0) -> Dict[str, Any]:
    """One honest picture of the money. On a UNIFIED account (Hyperliquid shows
    ONE USDC balance) the spot USDC is the whole balance and the perps account
    value is only the part tied up by orders / positions - so it shows up as
    spot HOLD; adding perps to spot would count it twice. Separate balances:
    perps and spot are different money and add up. Pure."""
    pv, pf = perps_value or 0.0, perps_free or 0.0
    st, sh = spot_total or 0.0, spot_hold or 0.0
    if sh > 0.005 and perps_used is not None:
        # UNIFIED, with the perps margin known (Dec 16 2026): the spot "hold" is the
        # money backing the perps side (= the perps account value), not margin in
        # use. In use = the positions' margin + what resting entry orders reserve.
        total = pv + max(0.0, st - sh)
        in_use = max(0.0, perps_used) + max(0.0, reserved or 0.0)
        return {"unified": True, "total_usd": round(total, 2), "in_use_usd": round(in_use, 2),
                "free_usd": round(max(0.0, total - in_use), 2)}
    if sh > 0.005 or (pv <= 0.005 and st > 0):
        return {"unified": sh > 0.005, "total_usd": round(st, 2), "in_use_usd": round(sh, 2),
                "free_usd": round(max(0.0, st - sh), 2)}
    return {"unified": False, "total_usd": round(pv + st, 2), "in_use_usd": round(max(0.0, pv - pf), 2),
            "free_usd": round(pf + st, 2)}


def public_status(*, env: Optional[str] = None,
                  session: Optional[Any] = None) -> Dict[str, Any]:
    """A SAFE, public-facing connection summary for the dashboard / a browser.

    Reports BOTH the perps collateral (accountValue) and the spot USDC balance —
    the testnet drip lands in spot, so a zero perps value with spot USDC means
    "transfer spot → perps to trade". Hyperliquid account state is already public
    on-chain, but we still (a) mask the address and (b) show the exact figures
    only on TESTNET; on mainnet we report funded/not without the numbers, so a
    public page never advertises real-money size. Never raises.
    """
    e = _env(env)
    if not configured():
        return {"configured": False, "connected": False, "env": e}
    try:
        st = account_state(env=env, session=session)
    except Exception:                                    # noqa: BLE001
        return {"configured": True, "connected": False, "env": e,
                "address": _mask(account_address())}
    spot = None                                          # best-effort; never fails the status
    try:
        spot = spot_usdc(env=env, session=session)
    except Exception:                                    # noqa: BLE001
        pass
    is_testnet = e != "mainnet"
    perp_val = st.get("account_value_usd")
    perps_funded = bool(perp_val and perp_val > 0)
    spot_funded = bool(spot and spot > 0)
    return {
        "configured": True,
        "connected": True,
        "env": st.get("env", e),
        "address": _mask(st.get("address", "")),
        # Exact figures on testnet only; on mainnet report funded, not the size.
        "account_value_usd": perp_val if is_testnet else None,
        "spot_usdc_usd": spot if is_testnet else None,
        "perps_funded": perps_funded,
        "spot_funded": spot_funded,
        "funded": perps_funded or spot_funded,
        # A hint the UI can show: money is in spot, not usable as perp collateral.
        "needs_spot_to_perp_transfer": spot_funded and not perps_funded,
        "open_position_count": st.get("open_position_count", 0),
        "live_ready": False,
    }
