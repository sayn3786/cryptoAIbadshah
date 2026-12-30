"""P0 regression tests (Dec 15 2026): 1D book <-> Hyperliquid discrepancies,
duplicate entries, stop coverage, unknown order outcomes and the safety guard.
Deterministic; no network."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
sys.path.insert(0, os.path.dirname(__file__))

import hl_1d as h                                                    # noqa: E402
import hl_manage                                                     # noqa: E402
import hl_reconcile as rc                                            # noqa: E402
from test_hl_1d import CONF, FakeIO, pick, entry_order                            # noqa: E402

H = 3_600_000
T0 = 1_765_000_000_000                                               # Dec 2025-ish, any fixed ms


# ── exchange payload builders ───────────────────────────────────────────────
def state(*pos):
    return {"marginSummary": {"accountValue": "100", "totalMarginUsed": "91.4", "totalNtlPos": "450"},
            "assetPositions": [{"position": {"coin": c, "szi": str(-s if d == "short" else s), "entryPx": "1",
                                             "unrealizedPnl": "0.5", "marginUsed": "5"}} for c, s, d in pos]}


def stop(coin, sz, px, oid, side="B", whole=False):
    return {"coin": coin, "side": side, "sz": str(sz), "oid": oid, "isTrigger": True, "reduceOnly": True,
            "triggerPx": str(px), "orderType": "Stop Market", "isPositionTpsl": whole, "limitPx": str(px)}


def tp(coin, sz, px, oid, side="B", trigger=False):
    return {"coin": coin, "side": side, "sz": str(sz), "oid": oid, "isTrigger": trigger, "reduceOnly": True,
            "triggerPx": str(px), "limitPx": str(px), "orderType": "Take Profit Limit" if trigger else "Limit"}


def fill(coin, sz, oid, t, d="Open Short"):
    return {"coin": coin, "sz": str(sz), "oid": oid, "time": t, "dir": d}


def hist(oid, cloid):
    return {"order": {"oid": oid, "cloid": cloid}, "status": "filled"}


def rec(coin, size, sid="s1", d="SHORT", tps=(0.9, 0.8, 0.7), dec=0, state_="open", cloid="0xabc", oid=1):
    return {"signal_id": sid, "symbol": coin, "coin": coin, "direction": d, "state": state_, "size": size,
            "sz_decimals": dec, "tps": list(tps), "entry": 1.0, "sl": 1.1, "cloid": cloid, "oid": oid,
            "placed_ms": T0, "filled_ms": T0 + 1000}


def row(rep, coin):
    return next(r for r in rep["rows"] if r["coin"] == coin)


# ── the three discrepancies seen on Dec 15 ──────────────────────────────────
def test_mainnet_ada_188_vs_376_is_a_duplicate_entry_with_one_client_id():
    book = {"s1": rec("ADA", 188, tps=(0.6, 0.55, 0.5))}
    orders = [stop("ADA", 188, 0.75, 11), stop("ADA", 188, 0.75, 12),        # each bracket's own stop
              tp("ADA", 188, 0.5, 21, trigger=True), tp("ADA", 188, 0.5, 22, trigger=True)]
    fills = [fill("ADA", 188, 1, T0 + 500), fill("ADA", 188, 2, T0 + 40_000)]
    rep = rc.reconcile("mainnet", book, state(("ADA", 376, "short")), orders, fills, {"ADA": "0.66"},
                       [hist(1, "0xabc"), hist(2, "0xabc")], now_ms=T0 + H)
    r = row(rep, "ADA")
    assert r["severity"] == "HIGH" and r["actual_size"] == 376 and r["recorded_size"] == 188
    assert r["unexplained_diff"] == 188 and r["entry_fills"] == 376
    assert r["duplicate_entry"]["same_cloid"] == ["0xabc"]
    assert any("SAME client order id" in i for i in r["issues"])
    assert r["stops"]["cover"] == 1.0                                       # 2 x 188 covers 376: protected
    assert any(x["px"] == 0.5 and not x["legit"] for x in r["tps"]["repeated"])  # repeated final TP


def test_mainnet_bnb_0064_vs_0128():
    book = {"s1": rec("BNB", 0.064, dec=3, tps=(880, 850, 820))}
    orders = [stop("BNB", 0.064, 960, 11), stop("BNB", 0.064, 960, 12),
              tp("BNB", 0.064, 820, 21, trigger=True), tp("BNB", 0.064, 820, 22, trigger=True)]
    fills = [fill("BNB", 0.064, 1, T0 + 500), fill("BNB", 0.064, 2, T0 + 900)]
    rep = rc.reconcile("mainnet", book, state(("BNB", 0.128, "short")), orders, fills, {"BNB": "900"},
                       [hist(1, "0xabc"), hist(2, "0xabc")])
    r = row(rep, "BNB")
    assert r["severity"] == "HIGH" and r["unexplained_diff"] == pytest.approx(0.064)
    assert r["stops"]["cover"] == 1.0


def test_testnet_gram_174_vs_834_with_twenty_take_profits():
    book = {"s1": rec("GRAM", 174, tps=(0.9, 0.8, 0.7))}
    orders = [stop("GRAM", 834, 1.2, 1, whole=False)]
    orders += [tp("GRAM", 58, 0.9, 100 + k) for k in range(10)] + [tp("GRAM", 58, 0.8, 200 + k) for k in range(10)]
    fills = [fill("GRAM", s, k, T0 + k * 1000) for k, s in enumerate((174, 174, 174, 174, 138))]
    rep = rc.reconcile("testnet", book, state(("GRAM", 834, "short")), orders, fills, {"GRAM": "1.0"})
    r = row(rep, "GRAM")
    assert r["severity"] == "HIGH" and round(r["actual_size"] / r["recorded_size"], 2) == 4.79
    assert r["tps"]["n"] == 20 and r["tps"]["prices"] == 2 and len(r["tps"]["suspect_repeats"]) == 2
    assert r["tps"]["over"] is True                                         # 20 x 58 = 1160 > 834
    assert any("duplicate entry: 5 entry orders" in i for i in r["issues"])
    assert rep["account"]["margin_used_pct"] == 91.4


# ── protection ──────────────────────────────────────────────────────────────
def test_partially_protected_position_is_critical():
    book = {"s1": rec("ADA", 188)}
    rep = rc.reconcile("mainnet", book, state(("ADA", 376, "short")), [stop("ADA", 188, 0.75, 11)], [], {"ADA": "0.66"})
    r = row(rep, "ADA")
    assert r["severity"] == "CRITICAL" and r["stops"]["cover"] == 0.5
    assert any("cover only 50.0%" in i for i in r["issues"])


def test_no_stop_is_critical_and_a_position_wide_stop_covers_everything():
    book = {"s1": rec("ADA", 188)}
    rep = rc.reconcile("mainnet", book, state(("ADA", 188, "short")), [], [], {"ADA": "0.66"})
    assert row(rep, "ADA")["severity"] == "CRITICAL"
    rep = rc.reconcile("mainnet", book, state(("ADA", 188, "short")), [stop("ADA", 0, 0.75, 9, whole=True)], [],
                       {"ADA": "0.66"})
    assert row(rep, "ADA")["stops"]["cover"] == 1.0 and row(rep, "ADA")["severity"] == "OK"


def test_wrong_side_stop_is_not_counted():
    book = {"s1": rec("ADA", 188)}
    rep = rc.reconcile("mainnet", book, state(("ADA", 188, "short")), [stop("ADA", 188, 0.75, 9, side="A")], [],
                       {"ADA": "0.66"})
    r = row(rep, "ADA")
    assert r["stops"]["valid_n"] == 0 and r["severity"] == "CRITICAL"


def test_legitimate_same_price_targets_are_not_flagged():
    book = {"s1": rec("SOL", 3, tps=(90, 80, 80))}                           # TP2 == TP3 in the plan
    orders = [stop("SOL", 3, 110, 1), tp("SOL", 1, 90, 2), tp("SOL", 1, 80, 3), tp("SOL", 1, 80, 4, trigger=True)]
    rep = rc.reconcile("mainnet", book, state(("SOL", 3, "short")), orders, [fill("SOL", 3, 1, T0 + 1)], {"SOL": "100"})
    r = row(rep, "SOL")
    assert r["tps"]["repeated"] and not r["tps"]["suspect_repeats"] and r["severity"] == "OK"


# ── fills: partial entries, partial targets, manual changes ─────────────────
def test_partial_entry_fill_is_not_a_discrepancy():
    book = {"s1": rec("SOL", 3, state_="pending")}
    rep = rc.reconcile("mainnet", book, state(("SOL", 1.2, "short")), [stop("SOL", 3, 110, 1)],
                       [fill("SOL", 1.2, 1, T0 + 1)], {"SOL": "100"})
    r = row(rep, "SOL")
    assert r["expected_size"] == 1.2 and r["unexplained_diff"] == 0 and r["severity"] == "OK"


def test_partial_take_profit_fill_reduces_the_expected_size():
    book = {"s1": rec("SOL", 3)}
    fills = [fill("SOL", 3, 1, T0 + 1), fill("SOL", 1, 7, T0 + H, d="Close Short")]
    rep = rc.reconcile("mainnet", book, state(("SOL", 2, "short")), [stop("SOL", 2, 100, 1)], fills, {"SOL": "95"})
    r = row(rep, "SOL")
    assert r["reductions"] == 1 and r["expected_size"] == 2 and r["severity"] == "OK"


def test_manual_add_is_reported_not_acted_on():
    book = {"s1": rec("SOL", 3)}
    fills = [fill("SOL", 3, 1, T0 + 1), fill("SOL", 2, 99, T0 + H)]          # someone added 2 by hand
    rep = rc.reconcile("mainnet", book, state(("SOL", 5, "short")), [stop("SOL", 5, 110, 1)], fills, {"SOL": "100"})
    r = row(rep, "SOL")
    assert r["severity"] == "HIGH" and r["unexplained_diff"] == 2
    assert "client ids unknown" in " ".join(r["issues"])


def test_position_without_record_and_orphan_orders():
    rep = rc.reconcile("mainnet", {}, state(("XRP", 10, "short")), [stop("XRP", 10, 3, 1), stop("DOT", 5, 9, 2)],
                       [], {"XRP": "2"})
    assert row(rep, "XRP")["severity"] == "HIGH"
    assert rep["orphan_orders"] == [{"coin": "DOT", "oids": [2]}]


# ── missing data is UNKNOWN, never "flat" ───────────────────────────────────
def test_missing_exchange_data_is_unknown_not_empty():
    book = {"s1": rec("ADA", 188)}
    rep = rc.reconcile("mainnet", book, None, None, None, None)
    assert rep["severity"] == "UNKNOWN" and "positions" in rep["unavailable"] and not rep["verified"]
    r = row(rep, "ADA")
    assert r["actual_size"] is None and r["unexplained_diff"] is None        # not "0 / closed"
    rep = rc.reconcile("mainnet", book, state(("ADA", 188, "short")), None, [], {"ADA": "0.66"})
    assert row(rep, "ADA")["severity"] == "UNKNOWN" and row(rep, "ADA")["stops"] is None
    assert not rc.state_valid({"assetPositions": []}) and not rc.state_valid(None)


def test_repeated_reconciliation_is_pure():
    book = {"s1": rec("ADA", 188)}
    args = ("mainnet", book, state(("ADA", 376, "short")), [stop("ADA", 376, 0.75, 1)], [], {"ADA": "0.66"})
    import copy
    snap = copy.deepcopy(book)
    a, b = rc.reconcile(*args), rc.reconcile(*args)
    assert a == b and book == snap


# ── pre-entry gate ──────────────────────────────────────────────────────────
def test_entry_gate_results():
    book = {"s1": rec("ADA", 188)}
    pos = {"ADA": {"size": 376}}
    assert rc.entry_gate(book, False, pos, 100)["result"] == "UNKNOWN"
    assert rc.entry_gate(book, True, pos, None)["result"] == "UNKNOWN"
    assert rc.entry_gate(book, True, {"ADA": {"size": 188}}, 100, mid_ok=False)["result"] == "UNKNOWN"
    assert rc.entry_gate(book, True, pos, 100)["result"] == "BLOCK"
    assert rc.entry_gate(book, True, {"ADA": {"size": 188}}, 100)["result"] == "PASS"
    assert rc.entry_gate(book, True, {"ADA": {"size": 188}, "XRP": {"size": 1}}, 100)["result"] == "WARNING"


# ── the guarded pass ────────────────────────────────────────────────────────
class Claims:
    """A shared fake KV for claims: one per account, like the real key."""
    def __init__(self, fail=False):
        self.taken, self.fail = set(), fail

    def claim(self, key):
        if self.fail:
            raise RuntimeError("KV down")
        if key in self.taken:
            return False
        self.taken.add(key)
        return True


class GIO(FakeIO):
    def __init__(self, claims=None, place_exc=None, place_res=None, state_ok=True, flat=True, acct="0xA", **kw):
        super().__init__(**kw)
        self.claims = claims or Claims()
        self.place_exc, self.place_res = place_exc, place_res
        self._ok, self._flat, self.acct = state_ok, flat, acct
        self.released = []

    def state_ok(self):
        return self._ok

    def confirm_flat(self, coin):
        return self._flat

    def claim_strict(self, sid):
        return self.claims.claim(f"{self.acct}:{sid}")

    def release(self, sid):
        self.released.append(sid)
        self.claims.taken.discard(f"{self.acct}:{sid}")

    def place(self, *a):
        self.calls.append(("place",) + a[:5])
        if self.place_exc:
            raise self.place_exc
        return self.place_res or {"state": "resting", "oid": 7}


@pytest.fixture
def guard(monkeypatch):
    monkeypatch.setenv("HL_1D_SAFETY_GUARD", "1")


def places(io):
    return sum(1 for c in io.calls if c[0] == "place")


def test_guard_is_off_by_default(monkeypatch):
    monkeypatch.delenv("HL_1D_SAFETY_GUARD", raising=False)
    assert not h.safety_guard_on()


def test_unverified_account_read_changes_nothing(guard):
    book = {"s1": {**rec("SOL", 2.0, d="LONG"), "sz_decimals": 2}}
    io = GIO(positions=[], state_ok=False, mids={"SOL": 100.0})              # API answered nonsense
    out = h.step(book, [pick(sid="s2")], io=io, now_ms=T0 + H, conf=CONF)
    assert out["blocked_by"] == "STATE_UNKNOWN" and book["s1"]["state"] == "open" and not io.calls


def test_missing_position_not_confirmed_flat_keeps_the_trade_and_its_stop(guard):
    book = {"s1": {**rec("SOL", 2.0, d="LONG"), "sz_decimals": 2}}
    io = GIO(positions=[], flat=False, mids={"SOL": 100.0})
    h.step(book, [], io=io, now_ms=T0 + H, conf=CONF)
    assert book["s1"]["state"] == "open" and ("cancel_exits", "SOL") not in io.calls
    io = GIO(positions=[], flat=True, mids={"SOL": 100.0},
             orders={"0xabc": entry_order("SOL", 1)})                       # verified flat and terminal entry
    h.step(book, [], io=io, now_ms=T0 + H, conf=CONF)
    assert book["s1"]["state"] == "closed" and ("cancel_exits", "SOL") in io.calls


def test_accepted_but_timed_out_entry_is_never_resent(guard):
    claims, book = Claims(), {}
    io = GIO(claims=claims, place_exc=TimeoutError(), mids={"SOL": 100.5})
    out = h.step(book, [pick()], io=io, now_ms=T0, conf=CONF)
    assert places(io) == 1 and not io.released and book["s1"]["outcome_unknown"] and out["unknown"] == ["SOL"]
    # next pass: the exchange shows the order FILLED under our client id -> adopted, not re-sent
    io2 = GIO(claims=claims, mids={"SOL": 100.5}, orders={"s1:open": {"known": True, "status": "filled", "oid": 55}},
              positions=[{"coin": "SOL", "side": "long", "size": 2.0, "entry_px": 100}])
    h.step(book, [pick()], io=io2, now_ms=T0 + 60_000, conf=CONF)
    assert places(io2) == 0 and book["s1"]["state"] == "open" and book["s1"]["oid"] == 55


def test_unknown_entry_that_never_reached_the_exchange_is_cancelled_not_resent(guard):
    claims, book = Claims(), {}
    h.step(book, [pick()], io=GIO(claims=claims, place_res={"state": "error", "error": "502"}, mids={"SOL": 100.5}),
           now_ms=T0, conf=CONF)
    assert book["s1"]["outcome_unknown"]
    io = GIO(claims=claims, mids={"SOL": 100.5}, orders={"s1:open": {"known": False}})
    h.step(book, [pick()], io=io, now_ms=T0 + 5 * 60_000, conf=CONF)
    assert book["s1"]["state"] == "pending"                                  # within the grace: wait
    h.step(book, [pick()], io=io, now_ms=T0 + 11 * 60_000, conf=CONF)
    assert book["s1"]["state"] == "cancelled" and places(io) == 0


def test_explicit_rejection_releases_the_claim_for_a_retry(guard):
    claims = Claims()
    io = GIO(claims=claims, place_res={"state": "error", "error": "Insufficient margin", "explicit": True},
             mids={"SOL": 100.5})
    h.step({}, [pick()], io=io, now_ms=T0, conf=CONF)
    assert io.released == ["s1"]


def test_kv_unavailable_blocks_the_entry(guard):
    io = GIO(claims=Claims(fail=True), mids={"SOL": 100.5})
    out = h.step({}, [pick()], io=io, now_ms=T0, conf=CONF)
    assert places(io) == 0 and out["skipped"]["SOL"] == "CLAIM_UNAVAILABLE"


def test_successful_order_then_failed_book_save_does_not_double_enter(guard):
    claims = Claims()
    io = GIO(claims=claims, mids={"SOL": 100.5})
    h.step({}, [pick()], io=io, now_ms=T0, conf=CONF)                         # the book save is then LOST
    io2 = GIO(claims=claims, mids={"SOL": 100.5}, orders={"s1:open": {"known": True, "status": "open", "oid": 7}})
    out = h.step({}, [pick()], io=io2, now_ms=T0 + 60_000, conf=CONF)
    assert places(io) + places(io2) == 1 and out.get("adopted") == ["SOL"]


def test_concurrent_or_lock_expired_passes_enter_once(guard):
    claims = Claims()                                                         # two runs, each with its own book copy
    a, b = GIO(claims=claims, mids={"SOL": 100.5}), GIO(claims=claims, mids={"SOL": 100.5})
    h.step({}, [pick()], io=a, now_ms=T0, conf=CONF)
    out = h.step({}, [pick()], io=b, now_ms=T0, conf=CONF)
    assert places(a) + places(b) == 1 and out["skipped"]["SOL"] == "ALREADY_PLACED"


def test_cross_account_claims_are_isolated(guard):
    claims = Claims()
    a, b = GIO(claims=claims, acct="0xA", mids={"SOL": 100.5}), GIO(claims=claims, acct="0xB", mids={"SOL": 100.5})
    h.step({}, [pick()], io=a, now_ms=T0, conf=CONF)
    h.step({}, [pick()], io=b, now_ms=T0, conf=CONF)
    assert places(a) == 1 and places(b) == 1                                 # each account places its own


def test_gate_blocks_new_entries_but_still_manages_open_trades(guard):
    old = T0 - 8 * 24 * H
    book = {"s0": {**rec("ADA", 188), "placed_ms": T0 - H, "filled_ms": T0 - H},
            "s9": {**rec("BNB", 0.064, sid="s9", dec=3), "placed_ms": old, "filled_ms": old}}
    io = GIO(positions=[{"coin": "ADA", "side": "short", "size": 376, "entry_px": 1},
                        {"coin": "BNB", "side": "short", "size": 0.064, "entry_px": 900}],
             mids={"SOL": 100.5, "ADA": 0.9, "BNB": 880},
             orders={"0xabc": entry_order("BNB", 1)})
    out = h.step(book, [pick()], io=io, now_ms=T0, conf=CONF)
    assert out["gate"]["result"] == "BLOCK" and out["skipped"]["SOL"] == "SAFETY_GATE_BLOCK" and places(io) == 0
    assert ("close", "BNB") in io.calls and book["s9"]["state"] == "closed"  # the 7-day close still ran


def test_stale_prices_and_unknown_margin_block_entries(guard):
    io = GIO(mids={"SOL": 100.5}, free=None)
    out = h.step({}, [pick()], io=io, now_ms=T0, conf=CONF)
    assert out["gate"]["result"] == "UNKNOWN" and places(io) == 0


def test_repeated_guarded_passes_produce_no_duplicate_actions(guard):
    claims, book = Claims(), {}
    for k in range(3):
        io = GIO(claims=claims, mids={"SOL": 100.5},
                 orders={"s1:open": {"known": True, "status": "open", "oid": 7}} if k else {})
        h.step(book, [pick()], io=io, now_ms=T0 + k * 60_000, conf=CONF)
        assert places(io) == (1 if k == 0 else 0)


# ── kSHIB: the record keeps Hyperliquid's case, positions are upper-cased ───
class KIO(FakeIO):
    def table(self):
        return {"kSHIB": {"sz_decimals": 0, "max_leverage": 10}}


def test_k_coin_open_trade_is_not_closed_and_keeps_its_stop(monkeypatch):
    monkeypatch.delenv("HL_1D_SAFETY_GUARD", raising=False)                  # a plain bug fix: no switch
    book = {"s1": {**rec("kSHIB", 1000, d="LONG", tps=(1.05, 1.1, 1.15)), "symbol": "SHIB"}}
    io = KIO(positions=[{"coin": "kSHIB", "side": "long", "size": 1000, "entry_px": 1}], mids={"kSHIB": 1.0})
    h.step(book, [], io=io, now_ms=T0 + H, conf=CONF)
    assert book["s1"]["state"] == "open" and ("cancel_exits", "kSHIB") not in io.calls


def test_k_coin_with_a_position_is_busy():
    book = {}
    io = KIO(positions=[{"coin": "kSHIB", "side": "long", "size": 1000, "entry_px": 1}], mids={"kSHIB": 1.0})
    io.resolve = staticmethod(lambda sym, table: None)                     # SHIB resolves only as kSHIB
    out = h.step(book, [pick(sym="SHIB", entry=0.001, sl=0.0009, tps=(0.0011, 0.0012, 0.0013))], io=io,
                 now_ms=T0, conf=CONF)
    assert out["skipped"].get("SHIB") == "COIN_BUSY" and not any(c[0] == "place" for c in io.calls)


# ── emergency protection does not depend on the 1D pass ─────────────────────
def test_manager_still_protects_an_unprotected_position_whatever_the_pass_did():
    pos = [{"coin": "ADA", "side": "short", "size": 376, "entry_px": 0.7}]
    acts = hl_manage.plan(pos, [], {"ADA": "0.66"}, {"ADA": {"sz_decimals": 0}}, [], trigger="tp1",
                          now_ms=T0 + 10 * 60_000, unprotected_since={"ADA": T0})
    assert any(a["action"] == "protect" and a["size"] == 376 for a in acts)


def test_explicit_flag_only_for_an_exchange_rejection():
    import hl_exchange as he
    rej = he.entry_status({"status": "ok", "response": {"data": {"statuses": [{"error": "Insufficient margin"}]}}})
    assert rej["state"] == "error" and rej["explicit"] is True
    for resp in ({"status": "err", "response": "timeout"}, None, {"status": "ok", "response": {}}):
        st = he.entry_status(resp)
        assert st["state"] == "error" and not st.get("explicit")


def test_unified_account_margin_uses_the_whole_balance():
    st = state(("ADA", 188, "short"))
    st["marginSummary"] = {"accountValue": "88.82", "totalMarginUsed": "91.5"}
    st["withdrawable"] = "0"
    rep = rc.reconcile("mainnet", {"s1": rec("ADA", 188)}, st, [stop("ADA", 188, 0.75, 1)], [], {"ADA": "0.66"},
                       spot={"total": 300.0, "hold": 88.82})
    a = rep["account"]
    assert a["unified"] is True and a["balance_usd"] == 300.0 and a["in_use_usd"] == 91.5 and a["free_usd"] == 208.5
    assert a["margin_used_pct"] == 30.5 and a["margin_basis"].startswith("perps value + free spot")
    rep = rc.reconcile("mainnet", {"s1": rec("ADA", 188)}, st, [stop("ADA", 188, 0.75, 1)], [], {"ADA": "0.66"})
    assert rep["account"]["margin_basis"] == "perps account only" and rep["account"]["margin_used_pct"] == 103.0


def test_take_profits_above_the_position_by_design_are_a_note_not_a_warning():
    book = {"s1": rec("AAVE", 0.36, tps=(80, 75, 71))}
    orders = [stop("AAVE", 0.36, 95.8, 1), tp("AAVE", 0.18, 75, 2), tp("AAVE", 0.36, 71, 3, trigger=True)]
    rep = rc.reconcile("mainnet", book, state(("AAVE", 0.36, "short")), orders, [fill("AAVE", 0.36, 9, T0 + 1)],
                       {"AAVE": "85"})
    r = row(rep, "AAVE")
    assert r["severity"] == "OK" and r["tps"]["over"] and r["notes"]


def test_expected_never_negative_when_extra_entries_were_reduced():
    book = {"s1": rec("GRAM", 174)}
    fills = ([fill("GRAM", 310, k, T0 + k * 1000) for k in range(4)]
             + [fill("GRAM", 406, 50, T0 + 9 * H, d="Close Short")])
    rep = rc.reconcile("testnet", book, state(("GRAM", 834, "short")), [stop("GRAM", 1217, 0.78, 1)], fills,
                       {"GRAM": "0.7"})
    r = row(rep, "GRAM")
    assert r["expected_size"] == 174 and r["unexplained_diff"] == 660 and r["exchange_consistent"] is True
    assert r["severity"] == "HIGH" and any("1066 more was entered" in i for i in r["issues"])


# ── testnet "cut to recorded size" plan ─────────────────────────────────────
def _gram_orders():
    return ([stop("GRAM", 1217, 0.78296, 1)] + [tp("GRAM", 280, 0.62465, 100 + k) for k in range(8)]
            + [tp("GRAM", 280, 0.54631, 200 + k) for k in range(12)])


def test_reduce_plan_for_gram():
    book = {"s1": rec("GRAM", 174)}
    p = rc.reduce_plan(book, state(("GRAM", 834, "short")), _gram_orders(), "GRAM")
    assert p["ok"] and p["excess"] == 660 and p["after"] == 174 and p["side"] == "short"
    assert sorted(p["cancel_oids"]) == list(range(100, 108)) + list(range(200, 212))
    assert p["keep_oids"] == [1] and p["stop_ok_after"] is True               # the stop is never touched


def test_reduce_plan_refuses_anything_unclear():
    book = {"s1": rec("GRAM", 174)}
    st = state(("GRAM", 834, "short"))
    assert not rc.reduce_plan(book, None, _gram_orders(), "GRAM")["ok"]
    assert not rc.reduce_plan(book, st, None, "GRAM")["ok"]
    assert not rc.reduce_plan(book, state(("GRAM", 174, "short")), [], "GRAM")["ok"]       # nothing to cut
    assert not rc.reduce_plan(book, state(("GRAM", 834, "long")), [], "GRAM")["ok"]        # other side
    assert not rc.reduce_plan({}, st, [], "GRAM")["ok"]                                    # no record
    two = {"s1": rec("GRAM", 174), "s2": rec("GRAM", 100, sid="s2")}
    assert not rc.reduce_plan(two, st, [], "GRAM")["ok"]                                   # ambiguous
    assert not rc.reduce_plan(book, state(("XRP", 5, "short")), [], "GRAM")["ok"]          # no position


class MainIO(GIO):
    network = "mainnet"

    def table(self):
        return {coin: {"sz_decimals": 4} for coin in ("ADA", "BNB", "SOL")}

    def claim(self, sid):
        pytest.fail("mainnet must never fall back to a local claim")


@pytest.mark.parametrize("coin,delay", [("ADA", 44206), ("BNB", 44444)])
@pytest.mark.parametrize("status", ["open", "filled", "canceled", "rejected"])
def test_mainnet_replay_after_loss_of_book_and_claim(guard, coin, delay, status):
    signal = pick(coin, "SHORT", sl=105, tps=(95, 90, 85))
    first = MainIO(mids={coin: 100}, orders={"s1:open": {"known": False}})
    h.step({}, [signal], io=first, now_ms=T0, conf=CONF)
    assert places(first) == 1
    prior = dict(known=True, status=status, oid=7, side="A", coin=coin, orig_sz=first.calls[0][3])
    retry = MainIO(mids={coin: 100}, orders={"s1:open": prior})
    book = {}
    result = h.step(book, [signal], io=retry, now_ms=T0 + delay, conf=CONF)
    assert retry.calls == []
    if status == "open":
        assert result["adopted"] == [coin] and book["s1"]["oid"] == 7
    else:
        assert not book and result["skipped"][coin] == "ALREADY_PLACED"


@pytest.mark.parametrize("answer", [None, {}, {"known": 0}, TimeoutError()])
def test_mainnet_lookup_unverified_blocks_before_claim(monkeypatch, answer):
    monkeypatch.delenv("HL_1D_SAFETY_GUARD", raising=False)
    io = MainIO(mids={"SOL": 100})
    def lookup(_):
        if isinstance(answer, Exception):
            raise answer
        return answer
    io.order = lookup
    result = h.step({}, [pick()], io=io, now_ms=T0, conf=CONF)
    assert result["skipped"]["SOL"] == "ENTRY_LOOKUP_UNKNOWN"
    assert not io.calls and not io.claims.taken


def test_mainnet_guard_off_timeout_and_stale_exchange_cannot_replay(monkeypatch):
    monkeypatch.delenv("HL_1D_SAFETY_GUARD", raising=False)
    claims = Claims()
    args = dict(claims=claims, mids={"SOL": 100}, orders={"s1:open": {"known": False}})
    first = MainIO(**args, place_exc=TimeoutError())
    h.step({}, [pick()], io=first, now_ms=T0, conf=CONF)
    assert places(first) == 1 and not first.released
    again = MainIO(**args)
    h.step({}, [pick()], io=again, now_ms=T0 + 45000, conf=CONF)
    assert not again.calls
    claims.fail = True
    assert h.step({}, [pick()], io=again, now_ms=T0, conf=CONF)["skipped"]["SOL"] == "CLAIM_UNAVAILABLE"
    assert not again.calls


def test_mainnet_concurrent_stale_books_one_sender(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier, Lock

    monkeypatch.delenv("HL_1D_SAFETY_GUARD", raising=False)
    barrier, lock, claims = Barrier(16, timeout=10), Lock(), Claims()

    class Worker(MainIO):
        def claim_strict(self, sid):
            # Every worker has already seen unknownOid and an empty book.
            barrier.wait()
            with lock:
                return super().claim_strict(sid)

    def run(_):
        io = Worker(claims=claims, mids={"SOL": 100}, orders={"s1:open": {"known": False}})
        h.step({}, [pick()], io=io, now_ms=T0, conf=CONF)
        return places(io)

    with ThreadPoolExecutor(max_workers=16) as pool:
        assert sum(pool.map(run, range(16))) == 1


@pytest.mark.parametrize("change", [{"coin": "ETH"}, {"side": "A"}, {"orig_sz": 99}, {"oid": None}])
def test_mainnet_mismatched_resting_order_never_adopted_or_resent(guard, change):
    prior = dict(known=True, status="open", oid=7, coin="SOL", side="B", orig_sz=2)
    io = MainIO(mids={"SOL": 100}, orders={"s1:open": {**prior, **change}})
    book = {}
    h.step(book, [pick()], io=io, now_ms=T0, conf=CONF)
    assert not book and not io.calls


def test_after_the_cut_history_is_a_resolved_note_and_raw_margin_is_shown():
    book = {"s1": rec("GRAM", 174)}
    fills = ([fill("GRAM", 310, k, T0 + k * 1000) for k in range(4)]
             + [fill("GRAM", 1066, 50, T0 + 9 * H, d="Close Short")])
    st = state(("GRAM", 174, "short"))
    rep = rc.reconcile("testnet", book, st, [stop("GRAM", 1217, 0.78, 1)], fills, {"GRAM": "0.7"},
                       [hist(k, "0xabc") for k in range(4)], spot={"total": 1153.4, "hold": 961.55})
    r = row(rep, "GRAM")
    assert r["severity"] == "OK" and r["unexplained_diff"] == 0 and not r["issues"]
    assert any("resolved" in n for n in r["notes"])
    raw = rep["account"]["raw"]
    assert raw["perps_margin_used"] == 91.4 and raw["positions_margin_sum"] == 5 and raw["spot_usdc_hold"] == 961.55
    # still oversized: stays HIGH
    rep = rc.reconcile("testnet", book, state(("GRAM", 834, "short")), [stop("GRAM", 1217, 0.78, 1)], fills[:4],
                       {"GRAM": "0.7"}, [hist(k, "0xabc") for k in range(4)])
    assert row(rep, "GRAM")["severity"] == "HIGH"


def test_margin_view_matches_testnet_dec16():
    m = rc.margin_view(964.33, 187.72, {"total": 1154.88, "hold": 961.23})
    assert m == {"unified": True, "total_usd": 1157.98, "in_use_usd": 187.72, "free_usd": 970.26}
    assert rc.margin_view(100.0, 20.0, {"total": 50.0, "hold": 0.0})["free_usd"] == 130.0   # separate balances


# ── risk scaled with the balance (mainnet base $11) ─────────────────────────
MCONF = {"risk_usd": 11.0, "leverage": 5, "max_exposure_usd": 5000.0, "daily_loss_usd": 33.0}


def test_risk_scale_is_off_without_a_base(monkeypatch):
    monkeypatch.delenv("HL_1D_MAINNET_RISK_BASE_BALANCE_USD", raising=False)
    c, info = h.risk_scale(MCONF, 900.0, "mainnet")
    assert c is MCONF and not info["on"]


def test_risk_scale_follows_the_balance_with_an_11_dollar_floor(monkeypatch):
    monkeypatch.setenv("HL_1D_MAINNET_RISK_BASE_BALANCE_USD", "300")
    for total, risk, loss in ((300, 11.0, 33.0), (600, 22.0, 66.0), (450, 16.5, 49.5),
                              (1500, 55.0, 165.0), (240, 11.0, 33.0)):
        c, info = h.risk_scale(MCONF, total, "mainnet")
        assert (c["risk_usd"], c["daily_loss_usd"]) == (risk, loss), total
    c, info = h.risk_scale(MCONF, None, "mainnet")                       # unreadable balance: base risk
    assert c["risk_usd"] == 11.0 and info["why"].startswith("balance unreadable")


def test_risk_scale_sizes_new_trades(monkeypatch):
    monkeypatch.setenv("HL_1D_MAINNET_RISK_BASE_BALANCE_USD", "300")
    c, _ = h.risk_scale(MCONF, 600, "mainnet")
    out = h.step({}, [pick()], io=FakeIO(mids={"SOL": 100.5}), now_ms=T0, conf=c)
    assert out["placed"][0]["risk_usd"] == 22.0                          # 2x the base after the balance doubled


# ── XLM, Dec 16: a stale fast-drop mark must not read a fresh trade as "TP1 filled" ──
def _xlm(now):
    pos = [{"coin": "XLM", "side": "short", "size": 300, "entry_px": 0.11702}]
    stops = [stop("XLM", 300, 0.13, 7)]
    D = 86_400_000
    fills = [fill("XLM", 300, 1, now - 7 * D),                                  # the earlier XLM short
             fill("XLM", 150, 2, now - 6 * D, d="Close Short"),                 # its half15 cut
             fill("XLM", 150, 3, now - 5 * D, d="Close Short"),                 # its final close
             fill("XLM", 300, 4, now - 60_000)]                                  # today's entry, a minute ago
    return pos, stops, fills, {"XLM": now - 6 * D}                               # the mark from the cut


def test_stale_shock_mark_does_not_close_a_fresh_position():
    now = T0
    pos, stops, fills, shocks = _xlm(now)
    acts = hl_manage.plan(pos, stops, {"XLM": "0.1171"}, {"XLM": {"sz_decimals": 0}}, fills, trigger="tp1",
                          now_ms=now, shocks=shocks)
    assert not [a for a in acts if a["action"] in ("close_remainder", "move_stop")]


def test_a_current_trades_shock_mark_still_works():
    now = T0
    pos = [{"coin": "XLM", "side": "short", "size": 150, "entry_px": 0.11702}]
    stops = [stop("XLM", 300, 0.13, 7)]
    fills = [fill("XLM", 300, 4, now - 3 * H), fill("XLM", 150, 5, now - 2 * H, d="Close Short")]   # its own cut
    shocks = {"XLM": now - 2 * H}
    acts = hl_manage.plan(pos, stops, {"XLM": "0.115"}, {"XLM": {"sz_decimals": 0}}, fills, trigger="tp1",
                          now_ms=now, shocks=shocks)
    assert not [a for a in acts if a["action"] in ("close_remainder", "move_stop")]   # the cut is not TP1
    fills.append(fill("XLM", 50, 6, now - H, d="Close Short"))                          # a real TP1 later
    acts = hl_manage.plan(pos, stops, {"XLM": "0.110"}, {"XLM": {"sz_decimals": 0}}, fills, trigger="tp1",
                          now_ms=now, shocks=shocks)
    assert any(a["action"] == "move_stop" for a in acts)


# ── why a pick waited ───────────────────────────────────────────────────────
def test_waits_are_written_only_when_a_reason_changes_and_shown_when_placed():
    t0 = 1_765_843_560_000                                                  # an 08:06 SGT-ish moment
    w, ch = h.track_waits({}, {"KAS": "THIN_BOOK"}, [], t0)
    assert ch and w["KAS"]["first_ms"] == t0
    w, ch = h.track_waits(w, {"KAS": "THIN_BOOK"}, [], t0 + 60_000)
    assert not ch                                                           # same reason: no write
    w, ch = h.track_waits(w, {"KAS": "INSUFFICIENT_MARGIN"}, [], t0 + H)
    assert ch and len(w["KAS"]["reasons"]) == 2
    txt = h.wait_text(w["KAS"], t0 + 3 * H + 28 * 60_000)
    assert txt.startswith("⏳ waited 3h 28m: THIN_BOOK") and "INSUFFICIENT_MARGIN" in txt and txt.endswith("SGT")
    w, ch = h.track_waits(w, {}, ["KAS"], t0 + 4 * H)
    assert ch and "KAS" not in w
    assert h.wait_text(None, t0) is None


def test_placed_note_carries_the_wait_line():
    r = {"symbol": "KAS", "direction": "SHORT", "entry": 0.021533, "sl": 0.025238, "tps": [0.0197, 0.0151, 0.0108],
         "notional_usd": 21, "leverage": 3, "risk_usd": 3.63, "size_cap": 0.33, "placed_ms": T0,
         "waited": "⏳ waited 3h 28m: THIN_BOOK 8:06 AM → 11:34 AM SGT"}
    assert "⏳ waited 3h 28m" in h.note("placed", r, "mainnet")


@pytest.mark.parametrize("enabled", ["0", "1"])
@pytest.mark.parametrize("score", [None, False, "90", {}, [], -1, 0, 50.99, 100.01,
                                   float("nan"), float("inf"), -float("inf")])
def test_invalid_mainnet_strength_never_claims_or_places(monkeypatch, enabled, score):
    monkeypatch.setenv("HL_1D_SAFETY_GUARD", enabled)
    io = MainIO(mids={"SOL": 100}, orders={"s1:open": {"known": False}})
    signal = pick(strength=score)
    if score is None:
        signal.pop("strength")
    book = {}
    result = h.step(book, [signal], io=io, now_ms=T0, conf=CONF)
    assert result["skipped"]["SOL"] == "INVALID_STRENGTH"
    assert not book and not io.calls and not io.claims.taken


@pytest.mark.parametrize("score", [51, 100])
def test_malformed_sibling_does_not_block_valid_entry_or_bypass_replay(guard, score):
    io = MainIO(mids={"SOL": 100}, orders={"s1:open": {"known": False}})
    picks = [pick("ADA", sid="bad", strength="bad"), pick(strength=score)]
    h.step({}, picks, io=io, now_ms=T0, conf=CONF)
    assert places(io) == 1
    h.step({}, picks, io=io, now_ms=T0 + 45000, conf=CONF)
    assert places(io) == 1


def test_bad_cached_score_preserves_existing_unconfirmed_position_and_stop(guard):
    book = {"s1": {**rec("SOL", 2.0, d="LONG"), "sz_decimals": 2}}
    io = MainIO(positions=[], flat=False, mids={"SOL": 100.0})
    h.step(book, [pick(strength=float("nan"))], io=io, now_ms=T0 + H, conf=CONF)
    assert book["s1"]["state"] == "open" and not io.calls


@pytest.mark.parametrize("match", ["oid", "cloid", "history"])
@pytest.mark.parametrize("retired", ["closed", "cancelled"])
def test_resting_original_entry_is_visible_even_on_flat_retired_record(match, retired):
    original = rec("GRAM", 42, state_=retired, oid=7, cloid="0xold")
    order = {"coin": "GRAM", "oid": 7 if match == "oid" else 8, "sz": "14",
             "reduceOnly": False, "isTrigger": False}
    history = [hist(8, "0xold")] if match == "history" else []
    if match == "cloid":
        order["cloid"] = "0xold"
    report = rc.reconcile("mainnet", {"s1": original}, state(), [order], [], {}, history)
    assert report["severity"] == "HIGH"
    r = row(report, "GRAM")
    assert r["actual_size"] == 0 and r["retired_entry_orders"][0]["size"] == 14
    assert r["records"][0]["state"] == retired and "original entry still live" in r["issues"][0]
    import reconcile_report
    assert "original entry still live" in reconcile_report.render(report)


def test_no_inference_from_same_coin_manual_order_or_reduce_only():
    original = rec("GRAM", 42, state_="closed", oid=7, cloid="0xold")
    unrelated = {"coin": "GRAM", "oid": 9, "sz": "14", "reduceOnly": False, "isTrigger": False}
    assert rc.reconcile("mainnet", {"s1": original}, state(), [unrelated], [], {})["severity"] == "OK"
    # Same ID on a different coin, or a reduce-only/trigger order, isn't the original resting entry.
    for o in (dict(unrelated, coin="OTHER", oid=7), dict(unrelated, oid=7, reduceOnly=True),
              dict(unrelated, oid=7, isTrigger=True)):
        r = rc.reconcile("mainnet", {"s1": original}, state(), [unrelated, o], [], {})
        assert all(not x.get("retired_entry_orders") for x in r["rows"])
