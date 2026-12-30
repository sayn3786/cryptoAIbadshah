"""
1D book <-> Hyperliquid reconciliation (P0 safety, Dec 15 2026). READ-ONLY and
PURE: no network, no orders, no writes. The caller supplies what it read from
the exchange; anything it could not read is passed as None and reported as
UNAVAILABLE - never as "empty" (an unreadable account is not a flat account).

Inputs
  book      {signal_id: record} - the 1D book (hl_1d records)
  state     Hyperliquid clearinghouseState payload (raw dict) or None
  orders    frontendOpenOrders list or None
  fills     userFills / userFillsByTime list or None
  mids      allMids {coin: px} or None
  hist      historicalOrders list (optional): maps an oid to its client id

Per coin (every exchange position + every active record) it reports: the
recorded entry size, the exchange's opening fills and reductions since the
record was placed, the expected and actual remaining size and the unexplained
difference, stop coverage (stop quantity vs the live position, trigger side),
take-profit integrity (repeated prices, total vs position), duplicate entry
orders (and whether they re-used ONE client order id), orphan orders and
positions, and a severity:
  CRITICAL  a live position with no valid stop, or stops covering < 99% of it
  HIGH      unexplained size difference, duplicate entry, or a position the
            book does not know
  MEDIUM    repeated / excessive take-profits, an active record with no
            position, orphan reduce-only orders
  UNKNOWN   the exchange data needed to judge it was unavailable
  OK
`entry_gate` turns the same evidence into PASS / WARNING / BLOCK / UNKNOWN
for new entries; existing positions are always still managed.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Any, Dict, Iterable, List, Optional

SEVERITY_ORDER = ("CRITICAL", "HIGH", "UNKNOWN", "MEDIUM", "OK")
SIZE_TOL = 0.01            # 1% of the recorded size (plus one lot) is rounding, not a discrepancy
COVER_MIN = 0.99           # stops must cover >= 99% of the live position
TP_OVER = 1.02             # take-profits totalling > 102% of the position overlap
ACTIVE = ("pending", "open")


def _num(x: Any) -> Optional[float]:
    try:
        v = float(x)
        return v if v == v else None
    except (TypeError, ValueError):
        return None


def state_valid(state: Any) -> bool:
    """A clearinghouseState we can trust: the position list and margin summary
    are present. A null / error / partial payload is NOT a flat account."""
    return (isinstance(state, dict) and isinstance(state.get("assetPositions"), list)
            and isinstance(state.get("marginSummary"), dict))


def positions_of(state: Any) -> Dict[str, Dict[str, Any]]:
    out = {}
    for ap in (state or {}).get("assetPositions") or []:
        p = (ap or {}).get("position") or {}
        szi = _num(p.get("szi"))
        if not szi or not p.get("coin"):
            continue
        out[str(p["coin"])] = {"coin": str(p["coin"]), "side": "long" if szi > 0 else "short", "size": abs(szi),
                               "entry_px": _num(p.get("entryPx")), "upnl": _num(p.get("unrealizedPnl")),
                               "margin_used": _num(p.get("marginUsed"))}
    return out


def _exit_side_ok(order: Dict[str, Any], side: str) -> bool:
    """An exit for a long sells ("A"), for a short buys ("B")."""
    s = str(order.get("side") or "")
    return s == ("A" if side == "long" else "B") if s in ("A", "B") else True


def classify_order(order: Dict[str, Any], side: str, mark: Optional[float]) -> Optional[str]:
    """'sl' / 'tp' / None for a REDUCE-ONLY order on a position of `side`."""
    if not order.get("reduceOnly"):
        return None
    ot = str(order.get("orderType") or "").lower()
    if order.get("isTrigger") or "stop" in ot or "take profit" in ot:
        if ot.startswith("stop"):
            return "sl"
        if ot.startswith("take profit"):
            return "tp"
        px = _num(order.get("triggerPx"))
        if px is None or mark is None:
            return None
        below = px < mark
        return ("sl" if below else "tp") if side == "long" else ("tp" if below else "sl")
    return "tp"                                          # a reduce-only resting limit is a take-profit


def stop_check(orders: Iterable[Dict[str, Any]], side: str, size: float, mark: Optional[float]) -> Dict[str, Any]:
    """Stop coverage of one live position from its open reduce-only stops."""
    stops = [o for o in orders if classify_order(o, side, mark) == "sl"]
    problems: List[str] = []
    whole = [o for o in stops if o.get("isPositionTpsl")]
    valid = []
    for o in stops:
        px = _num(o.get("triggerPx"))
        if not _exit_side_ok(o, side):
            problems.append(f"stop oid {o.get('oid')} is on the wrong side (would ADD to the position)")
            continue
        if px is None or px <= 0:
            problems.append(f"stop oid {o.get('oid')} has no usable trigger price")
            continue
        if mark is not None and ((side == "long" and px >= mark) or (side == "short" and px <= mark)):
            problems.append(f"stop oid {o.get('oid')} trigger {px:g} is already through the mark {mark:g}")
        valid.append(o)
    qty = sum(_num(o.get("sz")) or 0.0 for o in valid if not o.get("isPositionTpsl"))
    if any(o in valid for o in whole):
        cover = 1.0                                     # a position-wide stop closes all of it
    else:
        cover = (qty / size) if size else None
    trig = [_num(o.get("triggerPx")) for o in valid]
    trig = [t for t in trig if t]
    worst = (min(trig) if side == "long" else max(trig)) if trig else None
    return {"n": len(stops), "valid_n": len(valid), "qty": round(qty, 10), "cover": None if cover is None else round(cover, 4),
            "position_wide": bool(whole), "furthest_px": worst, "problems": problems,
            "oids": [o.get("oid") for o in stops]}


def tp_check(orders: Iterable[Dict[str, Any]], side: str, size: float, mark: Optional[float],
             planned: Iterable[float] = ()) -> Dict[str, Any]:
    """Take-profit integrity: repeated prices, total quantity vs the position.
    A price that the record's own plan lists twice (TP2 == TP3) is legitimate."""
    tps = [o for o in orders if classify_order(o, side, mark) == "tp"]
    by_px: Dict[float, List[Dict[str, Any]]] = defaultdict(list)
    for o in tps:
        px = _num(o.get("triggerPx")) if o.get("isTrigger") else _num(o.get("limitPx"))
        if px:
            by_px[round(px, 10)].append(o)
    plan_count: Dict[float, int] = defaultdict(int)
    for p in planned:
        if _num(p):
            plan_count[round(float(p), 10)] += 1
    repeated = []
    for px, lst in sorted(by_px.items()):
        if len(lst) > 1:
            repeated.append({"px": px, "count": len(lst), "qty": round(sum(_num(o.get("sz")) or 0 for o in lst), 10),
                             "legit": len(lst) <= plan_count.get(px, 0)})
    qty = sum(_num(o.get("sz")) or 0.0 for o in tps if not o.get("isPositionTpsl"))
    return {"n": len(tps), "prices": len(by_px), "qty": round(qty, 10),
            "over": bool(size and qty > size * TP_OVER), "repeated": repeated,
            "suspect_repeats": [r for r in repeated if not r["legit"]]}


def _cloid_by_oid(hist: Any) -> Dict[Any, str]:
    out = {}
    for h in hist or []:
        o = (h or {}).get("order") if isinstance(h, dict) and "order" in h else h
        if isinstance(o, dict) and o.get("oid") is not None and o.get("cloid"):
            out[o["oid"]] = str(o["cloid"])
    return out


def _worst(levels: Iterable[str]) -> str:
    ls = list(levels) or ["OK"]
    return min(ls, key=SEVERITY_ORDER.index)


def reconcile(net: str, book: Dict[str, Dict[str, Any]], state: Any, orders: Any = None, fills: Any = None,
              mids: Any = None, hist: Any = None, now_ms: Optional[int] = None,
              unavailable: Optional[List[str]] = None, spot: Any = None) -> Dict[str, Any]:
    """`spot`: {"total", "hold"} spot USDC (hl_account.spot_usdc_detail). On a
    UNIFIED account the spot USDC is the whole balance and the perps account
    value only the part tied up, so margin use is judged as the 1D page does
    (hl_account.balance_view); without it, perps only (and said so)."""
    unavailable = list(unavailable or [])
    ok_state = state_valid(state)
    if not ok_state and "positions" not in unavailable:
        unavailable.append("positions")
    if orders is None and "orders" not in unavailable:
        unavailable.append("orders")
    if fills is None and "fills" not in unavailable:
        unavailable.append("fills")
    pos = positions_of(state) if ok_state else {}
    active = [r for r in (book or {}).values() if isinstance(r, dict) and r.get("state") in ACTIVE]
    recs: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in active:
        recs[str(r.get("coin") or "")].append(r)
    ords: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for o in orders or []:
        if isinstance(o, dict) and o.get("coin"):
            ords[str(o["coin"])].append(o)
    cl_by_oid = _cloid_by_oid(hist)
    # Flat does not mean safe: an original, non-reduce-only entry can still
    # rest after its trade record is retired. Match exact identifiers, never
    # infer ownership just because an unrelated order is on the same coin.
    retired_entries: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    retired_records: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in (book or {}).values():
        if not isinstance(r, dict) or r.get("state") not in ("closed", "cancelled"):
            continue
        coin = str(r.get("coin") or "")
        if not coin:
            continue
        for order_coin, lst in ords.items():
            if order_coin.upper() != coin.upper():
                continue
            for o in lst:
                if o.get("reduceOnly") is not False or o.get("isTrigger") is not False:
                    continue
                oid = o.get("oid")
                cloid = o.get("cloid") or cl_by_oid.get(oid)
                same_oid = oid is not None and r.get("oid") is not None and str(oid) == str(r["oid"])
                same_cloid = bool(cloid and r.get("cloid") and str(cloid).lower() == str(r["cloid"]).lower())
                if not (same_oid or same_cloid):
                    continue
                retired_entries[order_coin].append({"oid": oid, "cloid": cloid, "size": _num(o.get("sz")),
                                                    "signal_id": r.get("signal_id"), "state": r.get("state")})
                if r not in retired_records[order_coin]:
                    retired_records[order_coin].append(r)
    rows = []
    for coin in sorted(set(pos) | {c for c in recs if c} | set(retired_entries)):
        rs = recs.get(coin, [])
        p = pos.get(coin)
        mark = _num((mids or {}).get(coin)) if mids else None
        open_rs = [r for r in rs if r.get("state") == "open" or (p and r.get("state") == "pending")]
        recorded = round(sum(_num(r.get("size")) or 0 for r in open_rs), 10)
        direction = ((rs[0].get("direction") if rs else None)
                     or (p and ("LONG" if p["side"] == "long" else "SHORT"))
                     or (retired_records[coin][0].get("direction") if retired_records.get(coin) else None))
        side = p["side"] if p else ("long" if direction == "LONG" else "short")
        row: Dict[str, Any] = {"network": net, "coin": coin, "direction": direction,
                               "records": [{"signal_id": r.get("signal_id"), "state": r.get("state"),
                                            "size": r.get("size"), "oid": r.get("oid"), "cloid": r.get("cloid"),
                                            "placed_ms": r.get("placed_ms"), "filled_ms": r.get("filled_ms")}
                                           for r in rs + retired_records.get(coin, [])],
                               "recorded_size": recorded if rs else None,
                               "actual_size": p["size"] if p else (None if not ok_state else 0.0),
                               "issues": []}
        levels = []
        if retired_entries.get(coin):
            row["retired_entry_orders"] = retired_entries[coin]
            for entry in retired_entries[coin]:
                row["issues"].append(f"resting entry oid {entry['oid']} on {entry['state']} 1D record "
                                     f"{entry['signal_id']} - original entry still live")
            levels.append("HIGH")
        # An active record with a failed cleanup is also not fully reconciled.
        if any(r.get("entry_cleanup_pending") for r in rs):
            row["issues"].append("original entry cleanup has not been confirmed")
            levels.append("HIGH")
        # fills since the earliest record was placed: what the exchange actually did
        if fills is not None and rs:
            since = min(int(r.get("placed_ms") or 0) for r in rs) - 60_000
            mine = [f for f in fills if isinstance(f, dict) and str(f.get("coin")) == coin
                    and int(f.get("time") or 0) >= since]
            opens = [f for f in mine if str(f.get("dir") or "").startswith("Open")]
            closes = [f for f in mine if str(f.get("dir") or "").startswith("Close")]
            entry_sz = round(sum(_num(f.get("sz")) or 0 for f in opens), 10)
            reduced = round(sum(_num(f.get("sz")) or 0 for f in closes), 10)
            oids: Dict[Any, float] = defaultdict(float)
            for f in opens:
                oids[f.get("oid")] += _num(f.get("sz")) or 0
            cl: Dict[str, List[Any]] = defaultdict(list)
            for oid in oids:
                c = cl_by_oid.get(oid)
                if c:
                    cl[c].append(oid)
            rec_cloids = {str(r.get("cloid")) for r in rs if r.get("cloid")}
            row.update(entry_fills=entry_sz, entry_orders=[{"oid": k, "sz": round(v, 10), "cloid": cl_by_oid.get(k)}
                                                           for k, v in oids.items()],
                       reductions=reduced,
                       # what should be held: what the BOOK meant to enter (a partly filled entry
                       # counts only what filled), less what the exchange has since closed
                       expected_size=max(0.0, round((min(recorded, entry_sz) if entry_sz else recorded) - reduced, 10))
                       if open_rs else None,
                       exchange_consistent=(abs(entry_sz - reduced - (pos[coin]["size"] if coin in pos else 0.0))
                                            <= max(1e-9, SIZE_TOL * max(entry_sz, 1e-12))) if entry_sz else None)
            n_expected = max(1, len(open_rs))
            lot0 = 10 ** -int((rs[0].get("sz_decimals") or 0))
            # history (duplicates in the fill window) matters only while the position is still too big
            oversized = bool(p and recorded and p["size"] > recorded * (1 + SIZE_TOL) + lot0 / 2)

            def flag(text):
                if oversized or not p:
                    row["issues"].append(text)
                    levels.append("HIGH")
                else:
                    row.setdefault("notes", []).append(f"{text} - resolved: the position is now within the recorded size")
            if len(oids) > n_expected:
                same = [c for c, lst in cl.items() if len(lst) > 1]
                why = ("distinct exchange orders used the SAME client order id"
                       if any(c in rec_cloids for c in same) else
                       "more entry orders filled than the book placed" + (" (client ids unknown)" if not cl else ""))
                flag(f"duplicate entry: {len(oids)} entry orders filled for {n_expected} record(s) - {why}")
                row["duplicate_entry"] = {"orders": len(oids), "records": n_expected, "same_cloid": same}
            if entry_sz and recorded and entry_sz > recorded * (1 + SIZE_TOL):
                row["over_entered"] = True
                flag(f"exchange entry fills {entry_sz:g} > recorded entry {recorded:g} "
                     f"({entry_sz / recorded:.2f}x): {entry_sz - recorded:g} more was entered than the book placed")
        else:
            row.update(entry_fills=None, entry_orders=None, reductions=None, expected_size=None)
        # size difference
        if p and rs:
            exp = row.get("expected_size") if row.get("expected_size") is not None else recorded
            lot = 10 ** -int((rs[0].get("sz_decimals") or 0))
            if row.get("over_entered"):
                # the fills include entries the book never placed (and their exits): the reliable
                # test is whether the position is still LARGER than the record
                exp = recorded
                row["expected_size"] = recorded
            diff = round(p["size"] - exp, 10)
            if row.get("over_entered") and diff < 0:
                diff = 0.0
            row["unexplained_diff"] = diff if abs(diff) > max(lot, SIZE_TOL * max(recorded, 1e-12)) else 0.0
            if row["unexplained_diff"]:
                ratio = p["size"] / exp if exp else None
                row["issues"].append(f"exchange position {p['size']:g} vs expected {exp:g}"
                                     + (f" ({ratio:.2f}x)" if ratio else ""))
                levels.append("HIGH")
        elif p and not rs:
            row["unexplained_diff"] = p["size"]
            row["issues"].append("position on the exchange that the 1D book does not know (manual, another "
                                 "strategy on this account, or a lost record)")
            levels.append("HIGH")
        elif rs and ok_state and not p and any(r.get("state") == "open" for r in rs):
            row["unexplained_diff"] = -recorded
            row["issues"].append("the book has an open trade but the exchange has no position")
            levels.append("MEDIUM")
        else:
            row["unexplained_diff"] = None if not ok_state else 0.0
        # protection
        if p:
            if orders is None:
                row["stops"] = row["tps"] = None
                row["issues"].append("open orders unavailable: stop coverage NOT verified")
                levels.append("UNKNOWN")
            else:
                planned = [t for r in rs for t in (r.get("tps") or [])]
                sc = stop_check(ords.get(coin, []), p["side"], p["size"], mark)
                tc = tp_check(ords.get(coin, []), p["side"], p["size"], mark, planned)
                row["stops"], row["tps"] = sc, tc
                if not sc["valid_n"]:
                    row["issues"].append("NO valid stop-loss on the exchange")
                    levels.append("CRITICAL")
                elif sc["cover"] is not None and sc["cover"] < COVER_MIN:
                    row["issues"].append(f"stops cover only {sc['cover'] * 100:.1f}% of the position "
                                         f"({sc['qty']:g} of {p['size']:g})")
                    levels.append("CRITICAL")
                for prob in sc["problems"]:
                    row["issues"].append(prob)
                    levels.append("HIGH")
                if tc["suspect_repeats"]:
                    row["issues"].append("repeated take-profit prices: " + ", ".join(
                        f"{x['count']}x @ {x['px']:g}" for x in tc["suspect_repeats"]))
                    levels.append("MEDIUM")
                if tc["over"]:
                    # by design the final target is attached for the full entry and TP1/TP2 sit on
                    # top of it; all are reduce-only, so they can never close more than is held
                    row["notes"] = row.get("notes", []) + [
                        f"take-profits total {tc['qty']:g} vs position {p['size']:g} (reduce-only: cannot over-close)"]
        if not ok_state:
            levels.append("UNKNOWN")
        row["severity"] = _worst(levels)
        rows.append(row)
    # orphan reduce-only orders: on a coin with no position and no resting entry
    orphans = []
    if ok_state and orders is not None:
        entry_coins = {str(o.get("coin")) for o in orders if isinstance(o, dict)
                       and not o.get("reduceOnly") and not o.get("isTrigger")}
        for coin, lst in ords.items():
            if coin in pos or coin in entry_coins:
                continue
            ro = [o.get("oid") for o in lst if o.get("reduceOnly")]
            if ro:
                orphans.append({"coin": coin, "oids": ro})
    margin = (state or {}).get("marginSummary") or {} if ok_state else {}
    acct = _num(margin.get("accountValue"))
    used = _num(margin.get("totalMarginUsed"))
    ntl = _num(margin.get("totalNtlPos"))
    bal = margin_view(acct, used, spot) if ok_state and isinstance(spot, dict) else None
    levels = [r["severity"] for r in rows] + (["MEDIUM"] if orphans else []) + (["UNKNOWN"] if unavailable else [])
    return {"network": net, "verified": ok_state and orders is not None and fills is not None,
            "unavailable": unavailable, "as_of_ms": now_ms, "rows": rows, "orphan_orders": orphans,
            "account": {"value_usd": acct, "margin_used_usd": used, "notional_usd": ntl,
                        "margin_used_pct": (round(bal["in_use_usd"] / bal["total_usd"] * 100, 1) if bal and bal["total_usd"]
                                            else round(used / acct * 100, 1) if acct and used is not None else None),
                        "margin_basis": ("perps value + free spot USDC; in use = perps margin used" if bal else "perps account only"),
                        "balance_usd": bal["total_usd"] if bal else acct,
                        "in_use_usd": bal["in_use_usd"] if bal else used,
                        "free_usd": bal["free_usd"] if bal else None,
                        "unified": bal["unified"] if bal else None,
                        # Hyperliquid's own numbers, side by side, so each can be checked on its screen
                        "raw": {"perps_account_value": acct, "perps_margin_used": used,
                                "positions_margin_sum": round(sum(p["margin_used"] or 0 for p in pos.values()), 2),
                                "perps_withdrawable": _num((state or {}).get("withdrawable")) if ok_state else None,
                                "spot_usdc_total": _num((spot or {}).get("total")) if isinstance(spot, dict) else None,
                                "spot_usdc_hold": _num((spot or {}).get("hold")) if isinstance(spot, dict) else None},
                        "upnl_usd": round(sum(p["upnl"] or 0 for p in pos.values()), 2) if pos else 0.0,
                        "positions": len(pos),
                        "directions": sorted({p["side"] for p in pos.values()})},
            "severity": _worst(levels),
            "counts": {s: sum(1 for r in rows if r["severity"] == s) for s in SEVERITY_ORDER}}


def margin_view(perps_value: Optional[float], perps_used: Optional[float], spot: Dict[str, Any]) -> Dict[str, Any]:
    """Total / in use / free from Hyperliquid's own numbers. On a UNIFIED account
    the spot USDC "hold" is the money backing the perps side (it equals the perps
    account value), NOT margin in use - the margin in use is the perps
    totalMarginUsed (= the open positions' margins added up; testnet Dec 16:
    $187.72 used, while the hold was $961.23). So:
      unified   total = perps value + spot not on hold; in use = perps margin used
      separate  total = perps value + spot;             in use = perps margin used
      free = total - in use."""
    pv, pu = perps_value or 0.0, perps_used or 0.0
    st, sh = _num(spot.get("total")) or 0.0, _num(spot.get("hold")) or 0.0
    unified = sh > 0.005
    total = pv + (max(0.0, st - sh) if unified else st)
    return {"unified": unified, "total_usd": round(total, 2), "in_use_usd": round(pu, 2),
            "free_usd": round(max(0.0, total - pu), 2)}


# ── pre-entry gate ───────────────────────────────────────────────────────────
def entry_gate(book: Dict[str, Dict[str, Any]], state_ok: bool, positions: Dict[str, Dict[str, Any]],
               free_usd: Optional[float], *, now_ms: Optional[int] = None,
               mid_ok: bool = True) -> Dict[str, Any]:
    """PASS / WARNING / BLOCK / UNKNOWN for NEW entries, from what one pass has
    in hand (live positions keyed by coin with "size"; the book). Never stops
    the management of existing positions."""
    reasons: List[str] = []
    if not state_ok:
        return {"result": "UNKNOWN", "reasons": ["account state could not be verified"]}
    if free_usd is None:
        return {"result": "UNKNOWN", "reasons": ["available margin could not be verified"]}
    if not mid_ok:
        return {"result": "UNKNOWN", "reasons": ["market prices unavailable"]}
    level = "PASS"
    sizes: Dict[str, float] = defaultdict(float)
    known = set()
    for r in (book or {}).values():
        if isinstance(r, dict) and r.get("state") in ACTIVE:
            known.add(str(r.get("coin") or "").upper())
            if r.get("state") == "open" or str(r.get("coin") or "").upper() in positions:
                sizes[str(r.get("coin") or "").upper()] += _num(r.get("size")) or 0
        if isinstance(r, dict) and r.get("outcome_unknown") and r.get("state") == "pending":
            reasons.append(f"{r.get('coin')}: an entry's exchange outcome is still unknown")
            level = "BLOCK"
    for coin, p in positions.items():
        size = _num(p.get("size")) or 0
        if coin.upper() not in known:
            reasons.append(f"{coin}: position {size:g} with no active 1D record")
            level = level if level == "BLOCK" else "WARNING"
            continue
        rec = sizes.get(coin.upper(), 0)
        if rec and size > rec * (1 + SIZE_TOL) + 1e-12:
            reasons.append(f"{coin}: exchange position {size:g} > recorded {rec:g} ({size / rec:.2f}x)")
            level = "BLOCK"
    return {"result": level, "reasons": reasons}


# ── testnet-only: cut a position back to the size the book recorded ─────────
def reduce_plan(book: Dict[str, Dict[str, Any]], state: Any, orders: Any, coin: str) -> Dict[str, Any]:
    """What `reduce to recorded size` would do for one coin. Pure. Refuses
    (ok False + reason) unless: the account read is verified, the open orders
    were read, exactly ONE open 1D record holds the coin, the exchange position
    is on the record's side and LARGER than recorded by at least one lot.
    Plan: a reduce-only market close of the excess; cancel the resting
    reduce-only take-profit LIMIT orders on the coin (the bot re-places TP1/TP2
    for the recorded size); stops and trigger orders are never touched."""
    if not state_valid(state):
        return {"ok": False, "reason": "account state could not be verified"}
    if not isinstance(orders, list):
        return {"ok": False, "reason": "open orders could not be read"}
    pos = {k.upper(): v for k, v in positions_of(state).items()}
    p = pos.get(str(coin).upper())
    if not p:
        return {"ok": False, "reason": f"no {coin} position on the exchange"}
    recs = [r for r in (book or {}).values() if isinstance(r, dict) and r.get("state") == "open"
            and str(r.get("coin") or "").upper() == str(coin).upper()]
    if len(recs) != 1:
        return {"ok": False, "reason": f"{len(recs)} open 1D records for {coin} (exactly one is required)"}
    r = recs[0]
    if ("long" if r.get("direction") == "LONG" else "short") != p["side"]:
        return {"ok": False, "reason": "the exchange position is on the other side from the record"}
    dec = int(r.get("sz_decimals") or 0)
    lot = 10 ** -dec
    recorded = _num(r.get("size")) or 0.0
    if recorded <= 0:
        return {"ok": False, "reason": "the record has no size"}
    import math
    excess = math.floor((p["size"] - recorded) / lot + 1e-9) * lot
    excess = round(excess, dec)
    if excess < lot:
        return {"ok": False, "reason": f"nothing to cut: exchange {p['size']:g} vs recorded {recorded:g}"}
    hl_coin = p["coin"]
    mine = [o for o in orders if isinstance(o, dict) and str(o.get("coin")).upper() == hl_coin.upper()]
    cancel = [o.get("oid") for o in mine if o.get("reduceOnly") and not o.get("isTrigger")]
    keep = [o.get("oid") for o in mine if o.get("oid") not in cancel]
    stops = stop_check(mine, p["side"], p["size"] - excess, None)
    return {"ok": True, "coin": hl_coin, "side": p["side"], "signal_id": r.get("signal_id"),
            "recorded": recorded, "actual": p["size"], "excess": excess, "after": round(p["size"] - excess, dec),
            "sz_decimals": dec, "cancel_oids": cancel, "keep_oids": keep,
            "stop_cover_after": stops["cover"], "stop_ok_after": bool(stops["valid_n"]) and (stops["cover"] or 0) >= COVER_MIN}
