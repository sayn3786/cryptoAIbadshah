"""
Hyperliquid order SIGNING + placement — Phase 4a. The FIRST write path.

Nothing here fires unless a human has armed it (hl_execution.is_armed(): all
switches on, agent key present, kill switch off). On top of that, MAINNET is
hard-blocked unless HL_ALLOW_MAINNET is explicitly on — so this phase can only
trade testnet by default even when "armed". Signing uses the official
hyperliquid-python-sdk with the no-withdrawal AGENT key (imported lazily, only
when we actually send).

Every placement is:
  * exact-once — the Phase 3 deterministic cloid + KV claim (a retry no-ops),
  * reconciled — never opens a second position on a coin we already hold,
  * capped — max orders per run AND max total notional exposure.

`open_position` is a pure decision that takes the account snapshot, the asset
table and an injected `send_fn` (mocked in tests) — so the whole gate is tested
without the SDK or the network. The SDK send wrappers are the only impure part.
"""
from __future__ import annotations

import os
from typing import Any, Callable, Dict, List, Optional

import hl_account
import hl_execution
import hl_meta
from kv import release as _kv_release

DEFAULT_MAX_ORDERS_PER_RUN = 3
DEFAULT_MAX_EXPOSURE_USD = 100.0
# Market orders fill near the LIVE price, not the signal's entry. Size and check
# exposure against a worst-case fill = live_mid * (1 + this).
MARKET_SLIPPAGE = 0.05
# Stale-entry rule: refuse to open when the live price has already moved too far
# from the signal's entry, because the trade is no longer the one the signal
# described (a worse reward-to-risk, or already heading for the stop). The limit
# is tied to the stop: at most HALF the entry→stop distance
# (HL_ENTRY_DRIFT_STOP_FRACTION), never more than HL_MAX_ENTRY_DEVIATION (2%).
# A signal without a stop gets the 2% cap. (Was a flat 15%, which let entries
# open past TP1 or next to the stop.)
DEFAULT_MAX_ENTRY_DEVIATION = 0.02
DEFAULT_ENTRY_DRIFT_STOP_FRACTION = 0.5


def _num(x: Any) -> Optional[float]:
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _flag(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in ("1", "true", "yes", "on")


def caps() -> Dict[str, float]:
    return {
        "notional_usd": hl_execution._num_env("HL_TRADE_NOTIONAL_USD",
                                              hl_execution.DEFAULT_NOTIONAL_USD),
        "leverage": max(1, int(hl_execution._num_env("HL_LEVERAGE",
                                                     hl_execution.DEFAULT_LEVERAGE))),
        "max_orders_per_run": int(hl_execution._num_env("HL_MAX_ORDERS_PER_RUN",
                                                        DEFAULT_MAX_ORDERS_PER_RUN)),
        "max_exposure_usd": hl_execution._num_env("HL_MAX_EXPOSURE_USD",
                                                  DEFAULT_MAX_EXPOSURE_USD),
        "max_entry_deviation": hl_execution._num_env("HL_MAX_ENTRY_DEVIATION",
                                                     DEFAULT_MAX_ENTRY_DEVIATION),
        "entry_drift_stop_fraction": hl_execution._num_env(
            "HL_ENTRY_DRIFT_STOP_FRACTION", DEFAULT_ENTRY_DRIFT_STOP_FRACTION),
    }


def allowed_entry_drift(entry: Any, sl: Any, cfg: Dict[str, Any]) -> float:
    """The largest |live − entry| / entry at which a signal may still open.

    min(stop_fraction × |entry − stop| / entry, max_entry_deviation). Pure.
    Falls back to the cap when there's no usable stop."""
    cap = float(cfg.get("max_entry_deviation", DEFAULT_MAX_ENTRY_DEVIATION))
    frac = float(cfg.get("entry_drift_stop_fraction", DEFAULT_ENTRY_DRIFT_STOP_FRACTION))
    try:
        e, stop = float(entry), float(sl)
    except (TypeError, ValueError):
        return cap
    if e <= 0 or stop <= 0 or stop == e:
        return cap
    return min(frac * abs(e - stop) / e, cap)


def action_ok(resp: Any):
    """(ok, detail) for a Hyperliquid ACTION response (updateLeverage, etc.).
    The exchange returns application-level rejections inside a 200 as
    status != 'ok', never as an exception."""
    if not isinstance(resp, dict):
        return False, "non-dict response"
    if resp.get("status") != "ok":
        return False, str(resp.get("response") or resp.get("status") or resp)[:200]
    return True, None


# ── impure: sign + send via the SDK (agent key). Imported lazily. ────────────

def _exchange(env: Optional[str] = None):
    # The last line of defence: nothing signs for MAINNET unless the app-wide
    # lock is open, whatever the caller checked (Dec 5 2026, the 1D mainnet book).
    if hl_account.base_url(env) == hl_account._MAINNET and not _flag("HL_ALLOW_MAINNET"):
        raise RuntimeError("MAINNET_NOT_ALLOWED: HL_ALLOW_MAINNET is off")
    from eth_account import Account                       # lazy: only when sending
    from hyperliquid.exchange import Exchange
    over = hl_account.override_key()
    key = over if over is not None else (os.getenv("HYPERLIQUID_AGENT_KEY") or "").strip()
    if not key:
        raise RuntimeError("HYPERLIQUID_AGENT_KEY not set")
    wallet = Account.from_key(key)
    return Exchange(wallet, hl_account.base_url(env),
                    account_address=hl_account.account_address())


def send_market_open(coin: str, is_buy: bool, size: float, cloid_str: str,
                     env: Optional[str] = None, leverage: Optional[float] = None) -> Any:
    """Set the coin's leverage to the PLANNED value, then market-open. Without
    the leverage update the order would inherit whatever per-coin leverage the
    account already has (e.g. a leftover 20x), so the realised risk would not
    match what was planned/sized. The leverage update can be REJECTED inside a
    200 (e.g. cross margin on an isolated-only coin) — abort if so, rather than
    place under the old leverage."""
    from hyperliquid.utils.signing import Cloid
    ex = _exchange(env)
    if leverage:
        ok, detail = action_ok(ex.update_leverage(int(leverage), coin, True))
        if not ok:
            raise RuntimeError(f"leverage update rejected: {detail}")
    return ex.market_open(coin, is_buy, size, cloid=Cloid.from_str(cloid_str))


def send_limit_open_with_tpsl(coin: str, is_buy: bool, size: float, px: float,
                              sl_px: float, tp_px: float, *, cloid: str, sl_cloid: str,
                              tp_cloid: str, env: Optional[str] = None,
                              leverage: Optional[float] = None) -> Any:
    """A resting GTC limit OPEN with its stop and take-profit attached
    (Hyperliquid's normalTpsl grouping): the two reduce-only children activate
    only when the entry fills, so a fill is never without a stop, even between
    scheduler runs. Leverage is set first, as for a market open."""
    from hyperliquid.utils.signing import Cloid
    ex = _exchange(env)
    if leverage:
        ok, detail = action_ok(ex.update_leverage(int(leverage), coin, True))
        if not ok:
            raise RuntimeError(f"leverage update rejected: {detail}")
    exit_buy = not is_buy
    orders = [
        {"coin": coin, "is_buy": is_buy, "sz": float(size), "limit_px": float(px),
         "order_type": {"limit": {"tif": "Gtc"}}, "reduce_only": False,
         "cloid": Cloid.from_str(cloid)},
        {"coin": coin, "is_buy": exit_buy, "sz": float(size), "limit_px": float(sl_px),
         "order_type": {"trigger": {"triggerPx": float(sl_px), "isMarket": True, "tpsl": "sl"}},
         "reduce_only": True, "cloid": Cloid.from_str(sl_cloid)},
        {"coin": coin, "is_buy": exit_buy, "sz": float(size), "limit_px": float(tp_px),
         "order_type": {"trigger": {"triggerPx": float(tp_px), "isMarket": False, "tpsl": "tp"}},
         "reduce_only": True, "cloid": Cloid.from_str(tp_cloid)},
    ]
    return ex.bulk_orders(orders, grouping="normalTpsl")


def entry_status(resp: Any) -> Dict[str, Any]:
    """The entry leg of a bulk order response: {"state": "resting" | "filled" |
    "error", "oid", "avg_px", "error"}. Pure."""
    try:
        if not isinstance(resp, dict) or resp.get("status") != "ok":
            return {"state": "error", "error": str(resp)[:200]}
        st = (((resp.get("response") or {}).get("data") or {}).get("statuses") or [None])[0]
    except Exception:                                     # noqa: BLE001
        return {"state": "error", "error": "unreadable response"}
    if isinstance(st, dict) and "resting" in st:
        return {"state": "resting", "oid": st["resting"].get("oid")}
    if isinstance(st, dict) and "filled" in st:
        f = st["filled"]
        return {"state": "filled", "oid": f.get("oid"), "avg_px": _num(f.get("avgPx"))}
    err = st.get("error") if isinstance(st, dict) else st
    # "explicit": the exchange itself said no (a status with an error string) -
    # the only case in which the order certainly does not exist
    return {"state": "error", "error": str(err)[:200],
            "explicit": isinstance(st, dict) and isinstance(st.get("error"), str) and bool(st["error"].strip())}


def send_market_close(coin: str, cloid_str: str, env: Optional[str] = None) -> Any:
    from hyperliquid.utils.signing import Cloid
    return _exchange(env).market_close(coin, cloid=Cloid.from_str(cloid_str))


def send_market_reduce(coin: str, size: float, cloid_str: str,
                       env: Optional[str] = None) -> Any:
    """Close only `size` of the position on `coin` at market (reduce-only via
    the SDK's market_close with sz) - used to unwind an add whose stop could
    not be placed, leaving the original part and its stop as they were."""
    from hyperliquid.utils.signing import Cloid
    return _exchange(env).market_close(coin, sz=float(size), cloid=Cloid.from_str(cloid_str))


def _send_trigger(ex, coin: str, is_buy_exit: bool, size: float, px: float,
                  tpsl: str, cloid: Optional[str]) -> Any:
    """One REDUCE-ONLY market-trigger order (tpsl 'sl' or 'tp')."""
    from hyperliquid.utils.signing import Cloid
    ot = {"trigger": {"triggerPx": float(px), "isMarket": True, "tpsl": tpsl}}
    kw: Dict[str, Any] = {"reduce_only": True}
    if cloid:
        kw["cloid"] = Cloid.from_str(cloid)
    return ex.order(coin, is_buy_exit, float(size), float(px), ot, **kw)


def _send_limit_tp(ex, coin: str, is_buy_exit: bool, size: float, px: float,
                   cloid: Optional[str]) -> Any:
    """One REDUCE-ONLY resting limit take-profit (GTC). It rests in the book and
    fills at `px` or better, paying the maker fee instead of a market trigger's
    taker fee plus slippage."""
    from hyperliquid.utils.signing import Cloid
    kw: Dict[str, Any] = {"reduce_only": True}
    if cloid:
        kw["cloid"] = Cloid.from_str(cloid)
    return ex.order(coin, is_buy_exit, float(size), float(px), {"limit": {"tif": "Gtc"}}, **kw)


def tp_order_type() -> str:
    """"limit" (v54 default: resting maker orders) or "trigger" (v53: market
    triggers), from HL_TP_ORDER."""
    return "trigger" if os.getenv("HL_TP_ORDER", "").strip().lower() == "trigger" else "limit"


def send_exit_orders(coin: str, is_buy_exit: bool, size: float,
                     sl_px: Optional[float], tp_px: Optional[float],
                     *, env: Optional[str] = None,
                     sl_cloid: Optional[str] = None,
                     tp_cloid: Optional[str] = None,
                     tp_size: Optional[float] = None,
                     tp2_px: Optional[float] = None,
                     tp2_size: Optional[float] = None,
                     tp2_cloid: Optional[str] = None,
                     tp_type: Optional[str] = None,
                     evidence_signal: Optional[Dict[str, Any]] = None,
                     evidence_observer: Optional[Callable] = None,
                     scalp_order_observer: Optional[Callable] = None) -> Dict[str, Any]:
    """Place REDUCE-ONLY stop-loss + take-profit orders for an open position.
    `is_buy_exit` is the side that CLOSES the position — the opposite of the
    entry (a LONG exits by selling). The stop is a market trigger (isMarket
    True) so it fills when price crosses the level. Take-profits are resting
    limit orders by default (`tp_type` "limit", see tp_order_type) or market
    triggers ("trigger"). reduce_only means they can only shrink the position,
    never flip or add to it. Impure (SDK); each order is placed independently
    so a rejected stop does not abort a TP.

    The stop always covers the FULL size. With `tp_size` + `tp2_px`/`tp2_size`
    the take-profit is split: TP1 closes `tp_size`, TP2 the rest (after TP1 the
    position manager moves the stop to entry). Without them, TP1 closes the
    whole position. Returns {"sl": resp?, "tp": resp?, "tp2": resp?}."""
    ex = _exchange(env)
    limit = (tp_type or tp_order_type()) == "limit"

    def _tp(sz, px, cloid):
        if limit:
            return _send_limit_tp(ex, coin, is_buy_exit, sz, px, cloid)
        return _send_trigger(ex, coin, is_buy_exit, sz, px, "tp", cloid)

    def observed(call, intent, cloid):
        if scalp_order_observer is not None and hl_account._env(env) == "testnet":
            return scalp_order_observer(call, intent, cloid, is_buy_exit)
        if evidence_observer is None or hl_account._env(env) != 'testnet':
            return call()
        from open_order_capture import observed_order
        return observed_order(call, observer=evidence_observer,
            signal=evidence_signal, instrument=coin, cloid=cloid,
            network='testnet', intent=intent, is_buy=is_buy_exit)

    out: Dict[str, Any] = {}
    if sl_px and sl_px > 0:
        out["sl"] = observed(lambda: _send_trigger(ex, coin, is_buy_exit, size, sl_px, "sl", sl_cloid), 'sl', sl_cloid)
    if tp_px and tp_px > 0:
        out["tp"] = observed(lambda: _tp(tp_size or size, tp_px, tp_cloid), 'tp1', tp_cloid)
    if tp2_px and tp2_px > 0 and tp2_size:
        out["tp2"] = observed(lambda: _tp(tp2_size, tp2_px, tp2_cloid), 'tp2', tp2_cloid)
    return out


def send_stop(coin: str, is_buy_exit: bool, size: float, px: float, *,
              cloid: Optional[str] = None, env: Optional[str] = None) -> Any:
    """A single reduce-only stop — the position manager's break-even stop."""
    return _send_trigger(_exchange(env), coin, is_buy_exit, size, px, "sl", cloid)


def send_take_profit(coin: str, is_buy_exit: bool, size: float, px: float, *,
                     cloid: Optional[str] = None, env: Optional[str] = None) -> Any:
    """A single reduce-only resting limit take-profit (the scalp book moving a
    running scalp's target)."""
    return _send_limit_tp(_exchange(env), coin, is_buy_exit, size, px, cloid)


def cancel_order(coin: str, oid: int, env: Optional[str] = None) -> Any:
    """Cancel one resting order by exchange order id."""
    return _exchange(env).cancel(coin, int(oid))


def order_accepted(resp: Any):
    """(accepted, detail) for a Hyperliquid order response. The exchange returns
    order-level rejections — IOC non-fills, insufficient margin — INSIDE a 200
    JSON (status 'ok' with a statuses list carrying an 'error'), never as an
    exception. Treat any non-'ok' status or any per-order 'error' as a rejection
    so the caller can release the claim instead of holding it forever."""
    if not isinstance(resp, dict):
        return False, "non-dict response"
    if resp.get("status") != "ok":
        return False, str(resp.get("status") or resp)[:200]
    data = ((resp.get("response") or {}).get("data")) or {}
    for s in data.get("statuses") or []:
        if isinstance(s, dict) and s.get("error"):
            return False, str(s["error"])[:200]
    return True, None


# ── pure: the guarded execution decision ─────────────────────────────────────

def _open_positions(account_state: Dict[str, Any]) -> List[Dict[str, Any]]:
    return (account_state or {}).get("open_positions") or []


def _current_exposure_usd(account_state: Dict[str, Any]) -> float:
    total = 0.0
    for p in _open_positions(account_state):
        v = p.get("position_value_usd")
        if isinstance(v, (int, float)):
            total += abs(v)
    return total


def open_position(signal: Dict[str, Any], *, account_state: Dict[str, Any],
                  table: Optional[Dict[str, Any]] = None,
                  mark_px: Optional[float] = None,
                  run_order_count: int = 0,
                  send_fn: Optional[Callable] = None,
                  claim_fn: Optional[Callable] = None,
                  known_fn: Optional[Callable] = None,
                  release_fn: Optional[Callable] = None,
                  mark_fn: Optional[Callable] = None,
                  cfg: Optional[Dict[str, Any]] = None,
                  env: Optional[str] = None,
                  evidence_observer: Optional[Callable] = None) -> Dict[str, Any]:
    """Attempt one live OPEN for a signal, through every guard. Returns a result
    dict and NEVER raises for a business reject. `signal` needs: symbol, entry,
    direction (LONG/SHORT), id, candle_ts.

    Sizing and exposure use the LIVE mid (what a market order fills near), not
    the caller's `entry`; `entry` is only a staleness sanity-check. Reason codes:
    DISARMED, MAINNET_NOT_ALLOWED, MAX_ORDERS_PER_RUN, SYMBOL_NOT_ON_HYPERLIQUID,
    POSITION_EXISTS, ALREADY_PLACED (exchange), ORDER_STATUS_UNAVAILABLE,
    NO_MARK_PRICE, STALE_ENTRY, <can_place reason>, MAX_EXPOSURE,
    ALREADY_PLACED (claim), SEND_FAILED, SEND_REJECTED.
    """
    cfg = cfg or caps()
    e = hl_account._env(env)

    st = hl_execution.arm_status()
    if not st["armed"]:
        return {"ok": False, "reason": "DISARMED", "detail": st["reasons"]}
    if e == "mainnet" and not _flag("HL_ALLOW_MAINNET"):
        return {"ok": False, "reason": "MAINNET_NOT_ALLOWED"}

    if run_order_count >= cfg["max_orders_per_run"]:
        return {"ok": False, "reason": "MAX_ORDERS_PER_RUN",
                "max_orders_per_run": cfg["max_orders_per_run"]}

    table = table if table is not None else hl_meta.asset_table(env=env)
    coin = hl_meta.resolve_coin(signal.get("symbol"), table)
    if coin is None:
        return {"ok": False, "reason": "SYMBOL_NOT_ON_HYPERLIQUID"}

    # "Already handled" checks come FIRST, before any price-based rejection, so
    # a signal that already became a trade is reported as ALREADY_PLACED /
    # POSITION_EXISTS (routine, silent) and never as e.g. STALE_ENTRY. Otherwise
    # a re-check of a live trade whose price has since moved (the publish
    # catch-up) would claim a trade "was not opened" when it is running.
    if any((p.get("coin") or "").upper() == coin for p in _open_positions(account_state)):
        return {"ok": False, "reason": "POSITION_EXISTS", "coin": coin}

    sig_id, candle_ts = signal.get("id"), signal.get("candle_ts")
    cloid = hl_execution.client_order_id(sig_id, "open", candle_ts)
    # Exchange-side exact-once: if Hyperliquid has ever seen this client order
    # id, this signal was already opened, even if the position has since
    # closed. The app-side claim below is only as durable as the KV store, so it
    # must not be the only guard. Fail closed when the lookup fails; the next
    # scheduled run retries.
    known = (known_fn or hl_account.order_known)(cloid, env=env)
    if known is True:
        return {"ok": False, "reason": "ALREADY_PLACED", "coin": coin, "cloid": cloid,
                "source": "exchange"}
    if known is None:
        return {"ok": False, "reason": "ORDER_STATUS_UNAVAILABLE", "coin": coin,
                "cloid": cloid}

    # A MARKET order fills at the live price — size & cap against that, not entry.
    mark = mark_px if mark_px is not None else (mark_fn or hl_account.mid_price)(coin, env=env)
    if not mark or mark <= 0:
        return {"ok": False, "reason": "NO_MARK_PRICE", "coin": coin}
    entry = signal.get("entry")
    if entry:
        drift = abs(float(entry) - mark) / float(entry)
        allowed = allowed_entry_drift(entry, signal.get("sl"), cfg)
        if drift > allowed:
            return {"ok": False, "reason": "STALE_ENTRY", "coin": coin,
                    "entry": float(entry), "mark_px": mark,
                    "drift_pct": round(drift * 100, 3),
                    "allowed_pct": round(allowed * 100, 3)}

    if e == "testnet" and "scalp_free_usd" in cfg:
        # Repeat the admission check at the live mark using the same remaining budget.
        import math
        free = cfg["scalp_free_usd"]
        if type(free) not in (int, float) or not math.isfinite(free) or free < 0:
            return {"ok": False, "reason": "MARGIN_UNKNOWN"}
    else:
        # Collateral available to back a perp. In a UNIFIED / portfolio-margin
        # account (Hyperliquid's default) the perps accountValue reads 0 / "not
        # meaningful" and the spot USDC is the usable margin, so take the larger of
        # the two. Unknown (both None) leaves the margin check to the exchange.
        perps_free = account_state.get("account_value_usd")
        spot_free = account_state.get("spot_usdc_usd")
        free = None if (perps_free is None and spot_free is None) \
            else max(perps_free or 0.0, spot_free or 0.0)
    plan = hl_meta.can_place(
        signal.get("symbol"), mark,
        notional_usd=cfg["notional_usd"], leverage=cfg["leverage"],
        free_collateral_usd=free, table=table)
    if not plan.get("ok"):
        return {"ok": False, "reason": plan.get("reason"), "plan": plan}

    # Worst-case exposure including slippage on the market fill.
    worst_notional = plan["notional_usd"] * (1 + MARKET_SLIPPAGE)
    if _current_exposure_usd(account_state) + worst_notional > cfg["max_exposure_usd"] + 1e-9:
        return {"ok": False, "reason": "MAX_EXPOSURE", "coin": coin,
                "current_exposure_usd": round(_current_exposure_usd(account_state), 6),
                "worst_case_notional_usd": round(worst_notional, 6),
                "max_exposure_usd": cfg["max_exposure_usd"]}

    claim = claim_fn or hl_execution.claim_order
    release = release_fn or _kv_release
    if not claim(sig_id, "open", candle_ts):
        return {"ok": False, "reason": "ALREADY_PLACED", "coin": coin, "cloid": cloid}

    is_buy = str(signal.get("direction", "")).upper() == "LONG"
    send = send_fn or send_market_open
    try:
        if evidence_observer is None or e != "testnet":
            resp = send(coin, is_buy, plan["size"], cloid, env, plan["leverage"])
        else:
            from open_order_capture import observed_open
            resp = observed_open(
                lambda: send(coin, is_buy, plan["size"], cloid, env, plan["leverage"]),
                observer=evidence_observer, signal=signal, instrument=coin,
                cloid=cloid, network=e, is_buy=is_buy)
    except Exception as exc:                              # noqa: BLE001
        release(hl_execution.order_ledger_key(sig_id, "open", candle_ts))
        return {"ok": False, "reason": "SEND_FAILED", "coin": coin,
                "cloid": cloid, "error": str(exc)}

    accepted, detail = order_accepted(resp)
    if not accepted:
        # The exchange rejected it inside a 200 — free the claim so a real retry
        # can re-attempt, and report the rejection rather than a false success.
        release(hl_execution.order_ledger_key(sig_id, "open", candle_ts))
        return {"ok": False, "reason": "SEND_REJECTED", "coin": coin,
                "cloid": cloid, "detail": detail, "response": resp}

    return {"ok": True, "coin": coin, "asset_id": plan["asset_id"],
            "side": "buy" if is_buy else "sell", "size": plan["size"],
            "mark_px": mark, "notional_usd": plan["notional_usd"],
            "leverage": plan["leverage"], "cloid": cloid, "env": e,
            "response": resp}
