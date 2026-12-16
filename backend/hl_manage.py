"""
Hyperliquid POSITION MANAGER — move the stop to entry (break-even), and clean
up exit orders left behind by closed positions.

WHEN the stop moves is set by HL_BREAKEVEN_TRIGGER:
  * "1R" (default, v54): once the mark has gone 1 x risk in the trade's favour,
    risk being entry → the resting stop. Backtests (two non-overlapping
    125-day periods) found that moving at TP1 cut too many TP2 winners short.
    Any positive multiple works ("1.5R", "0.8").
  * "tp1" (v53): once TP1 has filled, as described below.

In "tp1" mode:

Auto-exec opens each position with a stop for the FULL size and a split
take-profit (TP1 closes part, TP2 the rest). Nothing on the exchange can move a
stop when another order fills, so this runs on a schedule and looks at what is
actually on the exchange:

  * TP1 has filled  ⇔  part of the position has been closed while the rest is
    still open. Two independent signals, either is enough: the stop (placed for
    the FULL size) is now bigger than the position, or the account's fill
    history shows a closing fill on the coin after its latest opening fill.
    Stateless: no database, no ledger — the exchange is the source of truth,
    and a re-run is a no-op.
  * Then the remainder's stop moves to ENTRY (the position's average entry
    price): the new stop is placed FIRST and the old one cancelled after, so the
    position is never without a stop, even if a cancel fails.
  * If price has already come back through entry before the manager ran, a stop
    at entry would sit on the wrong side of the market — the remainder is closed
    at market instead, which is what the stop at entry would have done.

Orphans: a reduce-only order (stop, trigger TP or limit TP) on a coin with no
open position and no resting entry order is cancelled once it is
ORPHAN_MIN_AGE_MS (2 min) old, so a
leftover take-profit can never close part of a LATER position on the same coin.
The age floor covers the moments between an open and the state read; auto-exec
also clears a coin's leftovers right before it opens that coin
(hl_autoexec.execute), which closes the gap for a re-entry within minutes.

Only protective actions (a tighter stop, a reduce-only close, cancelling
reduce-only orders of closed positions). Gated like order
placement: the arm switch must be on, and MAINNET is blocked unless
HL_ALLOW_MAINNET is set. `plan` is pure and unit-tested; `run` does the I/O.
"""
from __future__ import annotations

import os
import time
from typing import Any, Callable, Dict, List, Optional, Union

import hl_account
import hl_execution
import hl_meta


def _num(x: Any) -> Optional[float]:
    try:
        v = float(x)
        return v if v == v else None
    except (TypeError, ValueError):
        return None


def _same_px(a: Optional[float], b: Optional[float]) -> bool:
    return a is not None and b is not None and abs(a - b) <= abs(b) * 1e-6


# The owner's fixed-exit scalps (Oct 30): the stop moves to entry once TP1 has
# filled (it was 1R, v54, which with a 10% stop / 25% TP1 would move it well
# before TP1). HL_BREAKEVEN_TRIGGER=1R brings v54 back.
DEFAULT_BREAKEVEN_TRIGGER: Union[float, str] = "tp1"
ORPHAN_MIN_AGE_MS = 2 * 60 * 1000


def breakeven_trigger() -> Union[float, str]:
    """"tp1" (default: once TP1 has filled) or a positive R multiple, from
    HL_BREAKEVEN_TRIGGER ("1R", "1.5r", "0.8", "tp1"). Anything unreadable falls
    back to the default."""
    raw = os.getenv("HL_BREAKEVEN_TRIGGER", "").strip().lower()
    if raw == "tp1" or not raw:
        return "tp1" if raw == "tp1" else DEFAULT_BREAKEVEN_TRIGGER
    try:
        r = float(raw.rstrip("r"))
    except ValueError:
        return DEFAULT_BREAKEVEN_TRIGGER
    return r if r > 0 else DEFAULT_BREAKEVEN_TRIGGER


def shock_marks(env: Optional[str] = None) -> Dict[str, int]:
    """{coin: ms} of 1D-book fast-drop exits on this account (hl_1d.mark_shock):
    that reduction is NOT TP1. Best-effort: {} when unreadable."""
    try:
        import json as _json
        import kv as _kv
        k = f"hl:shock:{hl_account._env(env)}:{hl_account.account_address().lower()}"
        d = _json.loads(_kv.get_value(k) or "{}")
        return {str(c): int(v) for c, v in d.items()} if isinstance(d, dict) else {}
    except Exception:                                    # noqa: BLE001
        return {}


def closed_after(coin: str, fills: Optional[List[Dict[str, Any]]], since_ms: int) -> bool:
    """A closing fill on `coin` after `since_ms` (a real target after a fast-drop exit)."""
    for f in fills or []:
        if isinstance(f, dict) and str(f.get("coin")) == str(coin) and str(f.get("dir") or "").startswith("Close"):
            t = _num(f.get("time"))
            if t is not None and t > since_ms:
                return True
    return False


def last_open(coin: str, fills: Optional[List[Dict[str, Any]]]) -> float:
    """Time of the most recent OPENING fill on `coin` (0 when none)."""
    ts = [_num(f.get("time")) for f in fills or [] if isinstance(f, dict) and str(f.get("coin")) == str(coin)
          and str(f.get("dir") or "").startswith("Open")]
    ts = [t for t in ts if t is not None]
    return max(ts) if ts else 0.0


def partially_closed(coin: str, fills: Optional[List[Dict[str, Any]]]) -> bool:
    """A closing fill on `coin` after its most recent opening fill."""
    opens, closes = [], []
    for f in fills or []:
        if not isinstance(f, dict) or str(f.get("coin")) != str(coin):
            continue
        d, t = str(f.get("dir") or ""), _num(f.get("time"))
        if t is None:
            continue
        if d.startswith("Open"):
            opens.append(t)
        elif d.startswith("Close"):
            closes.append(t)
    return bool(opens and closes and max(closes) > max(opens))


# Safety net: a position with NO stop (a partial close, a failed re-placement,
# anything) gets a protective stop this far beyond the mark once it has been
# seen unprotected for PROTECT_GRACE_MS, so a fresh entry whose exits are still
# being placed is never touched.
DEFAULT_PROTECT_STOP_PCT = 1.0
PROTECT_GRACE_MS = 120_000


def protect_stop_pct() -> float:
    try:
        v = float(os.getenv("HL_PROTECT_STOP_PCT", "") or DEFAULT_PROTECT_STOP_PCT)
    except ValueError:
        v = DEFAULT_PROTECT_STOP_PCT
    return v if v > 0 else DEFAULT_PROTECT_STOP_PCT


def unprotected(positions: List[Dict[str, Any]], orders: List[Dict[str, Any]],
                mids: Dict[str, Any]) -> List[str]:
    """Coins with an open position and no stop-loss order. Pure."""
    out = []
    for p in positions or []:
        coin, side = p.get("coin"), p.get("side")
        if not coin or not _num(p.get("size")) or side not in ("long", "short"):
            continue
        mark = _num((mids or {}).get(coin))
        if not any(isinstance(o, dict) and o.get("isTrigger") and o.get("reduceOnly")
                   and str(o.get("coin")) == str(coin)
                   and hl_account._classify_trigger(o, side, mark) == "sl"
                   for o in orders or []):
            out.append(str(coin))
    return out


def plan(positions: List[Dict[str, Any]], orders: List[Dict[str, Any]],
         mids: Dict[str, Any], table: Dict[str, Any],
         fills: Optional[List[Dict[str, Any]]] = None, *,
         trigger: Union[float, str, None] = None,
         now_ms: Optional[int] = None,
         unprotected_since: Optional[Dict[str, int]] = None,
         shocks: Optional[Dict[str, int]] = None) -> List[Dict[str, Any]]:
    """What to do for each open position. Pure.

    `positions` are hl_account.parse_state rows; `orders` Hyperliquid's
    frontendOpenOrders; `mids` allMids; `table` the asset table (szDecimals);
    `fills` the account's recent userFills (optional second TP1 signal);
    `trigger` "tp1" or an R multiple (default: breakeven_trigger()).
    Returns actions, each {"coin", "action", ...}:
      move_stop       place a stop at entry for the remainder, cancel `cancel_oids`
      cancel_stale    a stop at entry already exists — just cancel the old ones
      close_remainder ("tp1" mode) price is back through entry — close at market
      cancel_orphans  reduce-only orders on a coin with no position
      protect         a position with no stop, unprotected for PROTECT_GRACE_MS+
                      (per `unprotected_since`, {coin: first seen ms}): a stop
                      protect_stop_pct() beyond the mark for the whole size
    Positions that need nothing are omitted.
    """
    trigger = breakeven_trigger() if trigger is None else trigger
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    stops_by_coin: Dict[str, List[Dict[str, Any]]] = {}
    for o in orders or []:
        if not (isinstance(o, dict) and o.get("isTrigger") and o.get("reduceOnly")):
            continue
        stops_by_coin.setdefault(str(o.get("coin")), []).append(o)

    # Coins with a resting ENTRY (a limit open, neither trigger nor reduce-only):
    # the position there may be a PARTIAL fill, smaller than the stop attached to
    # the whole order - that is not TP1 (TAO, Dec 9 2026: a partly filled entry
    # had its stop moved to entry).
    entry_resting = {str(o.get("coin")) for o in orders or []
                     if isinstance(o, dict) and not o.get("isTrigger") and not o.get("reduceOnly")}

    actions = []
    for p in positions or []:
        coin, side = p.get("coin"), p.get("side")
        size, entry = _num(p.get("size")), _num(p.get("entry_px"))
        if not coin or not size or not entry or side not in ("long", "short"):
            continue
        mark = _num((mids or {}).get(coin))
        stops = [o for o in stops_by_coin.get(str(coin), [])
                 if hl_account._classify_trigger(o, side, mark) == "sl"]
        if not stops:
            first = (unprotected_since or {}).get(str(coin))
            if first is not None and mark and now_ms - first >= PROTECT_GRACE_MS:
                sz_dec = int((table.get(coin) or {}).get("sz_decimals") or 0)
                pct = protect_stop_pct() / 100
                px = mark * (1 - pct) if side == "long" else mark * (1 + pct)
                actions.append({"coin": coin, "action": "protect", "side": side,
                                "size": size, "stop_px": hl_meta.round_price(px, sz_dec),
                                "entry_px": entry, "mark_px": mark,
                                "unprotected_s": int((now_ms - first) / 1000)})
            continue
        sz_dec = int((table.get(coin) or {}).get("sz_decimals") or 0)
        be_px = hl_meta.round_price(entry, sz_dec)
        at_entry = [o for o in stops if _same_px(_num(o.get("triggerPx")), be_px)]
        others = [o for o in stops if o not in at_entry]
        biggest = max((_num(o.get("sz")) or 0) for o in stops)
        step = 10 ** -max(0, sz_dec)
        shock_ms = (shocks or {}).get(str(coin))
        if shock_ms and last_open(coin, fills) > shock_ms + 60_000:
            # the mark belongs to an EARLIER trade on this coin (it outlives it by up
            # to 14 days): XLM Dec 16 2026 - a fresh short was read as "TP1 filled"
            # from the old trade's closes and closed at entry a minute after filling
            shock_ms = None
        if shock_ms:
            # a 1D fast-drop exit halved this position: only a LATER close (a target) is TP1
            partial = closed_after(coin, fills, shock_ms + 60_000)
        else:
            shrank = biggest > size + step / 2 and str(coin) not in entry_resting
            partial = shrank or partially_closed(coin, fills)  # position shrank below its stop / a close fill

        if at_entry:
            if others:
                actions.append({"coin": coin, "action": "cancel_stale",
                                "cancel_oids": [o.get("oid") for o in others]})
            continue
        if trigger != "tp1":
            # v54: move once price has gone `trigger` x risk in our favour.
            pxs = [p_ for p_ in (_num(o.get("triggerPx")) for o in others) if p_]
            if not pxs or mark is None:
                continue
            stop_px = max(pxs) if side == "long" else min(pxs)   # the one that fires first
            risk = abs(entry - stop_px)
            if not risk:
                continue
            target = entry + float(trigger) * risk if side == "long" \
                else entry - float(trigger) * risk
            reached = mark >= target if side == "long" else mark <= target
            if not reached:
                continue
            actions.append({"coin": coin, "action": "move_stop", "side": side,
                            "size": size, "stop_px": be_px, "entry_px": entry,
                            "trigger": f"{float(trigger):g}R", "trigger_px": target,
                            "cancel_oids": [o.get("oid") for o in others]})
            continue
        if not partial:
            continue                                   # TP1 not filled yet
        # Would a stop at entry already be through the market?
        crossed = mark is not None and (mark <= be_px if side == "long" else mark >= be_px)
        if crossed:
            actions.append({"coin": coin, "action": "close_remainder",
                            "side": side, "size": size, "entry_px": be_px,
                            "mark_px": mark})
            continue
        actions.append({"coin": coin, "action": "move_stop", "side": side,
                        "size": size, "stop_px": be_px, "entry_px": entry,
                        "trigger": "tp1",
                        "cancel_oids": [o.get("oid") for o in others]})

    # Reduce-only orders whose position is gone (stopped out, or TP2 filled).
    # A coin with a resting (non-reduce-only) ENTRY order is not orphaned: its
    # reduce-only orders are the stop / take-profit attached to that entry
    # (the scalp book's limit entries), waiting for it to fill.
    held = {str(p.get("coin")) for p in positions or [] if _num(p.get("size"))}
    held |= {str(o.get("coin")) for o in orders or []
             if isinstance(o, dict) and not o.get("reduceOnly") and not o.get("isTrigger")}
    orphans: Dict[str, List[Any]] = {}
    for o in orders or []:
        if not (isinstance(o, dict) and o.get("reduceOnly")):
            continue
        c = str(o.get("coin"))
        ts = _num(o.get("timestamp"))
        if c in held or ts is None or now_ms - ts < ORPHAN_MIN_AGE_MS:
            continue
        orphans.setdefault(c, []).append(o.get("oid"))
    for c, oids in orphans.items():
        actions.append({"coin": c, "action": "cancel_orphans", "cancel_oids": oids})
    return actions


def _flag(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in ("1", "true", "yes", "on")


def run(*, env: Optional[str] = None,
        stop_fn: Optional[Callable] = None,
        cancel_fn: Optional[Callable] = None,
        close_fn: Optional[Callable] = None,
        read_fn: Optional[Callable] = None,
        observer_fn: Optional[Callable] = None,
        evidence: bool = True) -> Dict[str, Any]:
    """One manager pass. Never raises for an exchange rejection — each action's
    outcome is reported. I/O is injectable for tests."""
    import hl_exchange
    st = hl_execution.arm_status()
    if not st["armed"]:
        return {"ok": True, "ran": False, "reason": "DISARMED", "detail": st["reasons"]}
    e = hl_account._env(env)
    if e == "mainnet" and not _flag("HL_ALLOW_MAINNET"):
        return {"ok": True, "ran": False, "reason": "MAINNET_NOT_ALLOWED"}

    stop_fn = stop_fn or hl_exchange.send_stop
    cancel_fn = cancel_fn or hl_exchange.cancel_order
    close_fn = close_fn or hl_exchange.send_market_close
    if read_fn is None:
        def read_fn():
            addr = hl_account.account_address()
            state = hl_account.account_state(env=env)
            orders = hl_account._post_info({"type": "frontendOpenOrders", "user": addr}, env=env) or []
            has_pos = bool(state.get("open_positions"))
            mids = hl_account.all_mids(env=env) if has_pos else {}
            fills = []
            if has_pos:
                try:
                    fills = hl_account._post_info({"type": "userFills", "user": addr}, env=env) or []
                except Exception:                       # noqa: BLE001 — stop-size signal still works
                    fills = []
            return (state.get("open_positions") or [], orders, mids,
                    hl_meta.asset_table(env=env), fills)
    positions, orders, mids, table, fills = read_fn()
    now_ms = int(time.time() * 1000)
    since = _track_unprotected(e, unprotected(positions, orders, mids), now_ms)
    actions = plan(positions, orders, mids, table, fills, now_ms=now_ms,
                   unprotected_since=since, shocks=shock_marks(e))

    from manager_execution_evidence import configured_observer, observed_call
    observer = (observer_fn or configured_observer(e)) if evidence else None
    observations = []
    # Buffer in memory; database I/O happens only after ALL protective actions.
    event_sink = observations.append if observer is not None else None

    results = []
    for a in actions:
        coin = a["coin"]
        res = dict(a)
        try:
            if a["action"] == "move_stop":
                # Deterministic id: a re-run after a lost response is rejected as
                # a duplicate by the exchange instead of stacking a second stop.
                cloid = hl_execution.client_order_id(coin, "breakeven", a["stop_px"])
                is_buy_exit = a["side"] != "long"
                resp = observed_call(
                    lambda: stop_fn(coin, is_buy_exit, a["size"], a["stop_px"], cloid=cloid, env=env),
                    observer=event_sink,network=e,action=a,cloid=cloid,orders=orders)
                ok, detail = hl_exchange.order_accepted(resp)
                res["placed"] = ok
                if not ok:
                    res["error"] = detail
                    results.append(res)                # keep the old stop; retry next run
                    continue
                res["cancelled"] = _cancel_all(cancel_fn, coin, a["cancel_oids"], env)
            elif a["action"] == "protect":
                cloid = hl_execution.client_order_id(coin, "protect", a["stop_px"])
                is_buy_exit = a["side"] != "long"
                resp = observed_call(
                    lambda: stop_fn(coin, is_buy_exit, a["size"], a["stop_px"], cloid=cloid, env=env),
                    observer=event_sink,network=e,action=a,cloid=cloid,orders=orders)
                ok, detail = hl_exchange.order_accepted(resp)
                res["placed"] = ok
                if not ok:
                    res["error"] = detail
            elif a["action"] in ("cancel_stale", "cancel_orphans"):
                res["cancelled"] = _cancel_all(cancel_fn, coin, a["cancel_oids"], env)
            elif a["action"] == "close_remainder":
                cloid = hl_execution.client_order_id(coin, "breakeven_close", a["entry_px"])
                resp = observed_call(lambda: close_fn(coin, cloid, env),
                    observer=event_sink,network=e,action=a,cloid=cloid,orders=orders)
                ok, detail = hl_exchange.order_accepted(resp)
                res["closed"] = ok
                if not ok:
                    res["error"] = detail
        except Exception as exc:                        # noqa: BLE001
            res["error"] = type(exc).__name__
        results.append(res)
    out = {"ok": True, "ran": True, "positions": len(positions),
           "actions": len(actions), "results": results}
    if observer is not None:
        recorded = 0
        for observation in observations:
            try:
                observer(observation)
                recorded += 1
            except Exception:
                pass
        out['execution_evidence'] = {'observed':len(observations), 'recorded':recorded,
                                     'failed':len(observations)-recorded}
    return out


def _track_unprotected(env: str, coins: List[str], now_ms: int) -> Dict[str, int]:
    """{coin: when it was first seen without a stop}, kept in KV across the
    every-minute runs; coins protected again drop out. Never raises: without a
    KV nothing is ever old enough, so no protective stop is placed."""
    import json
    key = f"hl:unprotected:{env}{hl_account.scope_tag()}"
    try:
        import kv
        seen = json.loads(kv.get_value(key) or "{}")
        seen = seen if isinstance(seen, dict) else {}
    except Exception:                                   # noqa: BLE001
        return {}
    out = {c: int(seen.get(c) or now_ms) for c in coins}
    try:
        kv.set_value(key, json.dumps(out), ttl_seconds=86_400)
    except Exception:                                   # noqa: BLE001
        return {}
    return out


def _cancel_all(cancel_fn: Callable, coin: str, oids: List[Any],
                env: Optional[str]) -> List[Dict[str, Any]]:
    out = []
    for oid in oids or []:
        try:
            cancel_fn(coin, oid, env)
            out.append({"oid": oid, "ok": True})
        except Exception as exc:                        # noqa: BLE001
            out.append({"oid": oid, "ok": False, "error": type(exc).__name__})
    return out
