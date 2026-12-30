from datetime import datetime, timezone
import hl_1d as h
import hl_account as ha
import hl_execution as hx

H = 3_600_000


class FakeIO:
    def __init__(self, positions=(), mids=None, status=None, orders=None, free=10_000.0):
        self.pos = list(positions)
        self.mids = mids or {}
        self.st = status or {}
        self.orders = orders or {}
        self.free = free
        self.calls = []

    def positions(self):
        return self.pos

    def table(self):
        return {"SOL": {"sz_decimals": 2, "max_leverage": 20}, "ETH": {"sz_decimals": 4, "max_leverage": 25},
                "BTC": {"sz_decimals": 5, "max_leverage": 40}}

    def free_usd(self):
        return self.free

    def mid(self, coin):
        return self.mids.get(coin)

    def status(self, sid):
        return self.st.get(sid)

    def order(self, ref):
        if ref in self.orders:
            return self.orders[ref]
        return next((o for o in self.orders.values() if isinstance(o, dict) and o.get("oid") == ref), None)

    def confirm_flat(self, coin):
        return True

    def place(self, coin, is_buy, size, px, sl, tp, cl, lev):
        self.calls.append(("place", coin, is_buy, size, px, sl, tp, lev))
        return {"state": "resting", "oid": 7}

    def tp(self, coin, exit_buy, size, px, cloid):
        self.calls.append(("tp", coin, exit_buy, size, px))
        return {"status": "ok"}

    def cancel(self, coin, oid):
        self.calls.append(("cancel", coin, oid))
        for o in self.orders.values():
            if o.get("oid") == oid and o.get("coin") == coin:
                o["status"] = "canceled"
        return {"status": "ok", "response": {"type": "cancel", "data": {"statuses": ["success"]}}}

    def close(self, coin, cloid):
        self.calls.append(("close", coin))
        return {"status": "ok"}

    def cancel_exits(self, coin):
        self.calls.append(("cancel_exits", coin))

    @staticmethod
    def resolve(sym, table):
        return sym if sym in table else None

    @staticmethod
    def round_px(px, dec):
        return round(px, 4)

    @staticmethod
    def round_sz(sz, dec):
        return round(sz, dec) or None

    @staticmethod
    def accepted(resp):
        return True, None

    @staticmethod
    def cloid(sid, intent):
        return f"{sid}:{intent}"


CONF = {"risk_usd": 10.0, "leverage": 5, "max_exposure_usd": 5000.0}


def pick(sym="SOL", d="LONG", sid="s1", entry=100.0, sl=95.0, tps=(105, 110, 115), strength=70):
    return {"signal_id": sid, "symbol": sym, "direction": d, "entry": entry, "sl": sl,
            "tp_targets": list(tps), "strength": strength}


def test_places_a_limit_with_stop_and_last_target_sized_to_risk():
    io = FakeIO(mids={"SOL": 100.5})
    book = {}
    out = h.step(book, [pick()], io=io, now_ms=0, conf=CONF)
    assert len(out["placed"]) == 1
    kind, coin, is_buy, size, px, sl, tp, lev = io.calls[0]
    assert (coin, is_buy, px, sl, tp, lev) == ("SOL", True, 100.0, 95.0, 115, 5)
    assert size == 2.0                 # $10 / 5% = $200 notional at $100
    assert book["s1"]["state"] == "pending"


def test_skips_when_price_already_past_tp1_or_stop_or_coin_busy():
    io = FakeIO(mids={"SOL": 106.0, "ETH": 2000.0}, positions=[{"coin": "ETH"}])
    out = h.step({}, [pick(), pick("ETH", sid="s2", entry=2000, sl=1900, tps=(2100, 2200))], io=io,
                 now_ms=0, conf=CONF)
    assert out["skipped"] == {"SOL": "PRICE_MOVED_ON", "ETH": "COIN_BUSY"}
    assert not io.calls


def test_tracker_already_finished_is_skipped():
    io = FakeIO(mids={"SOL": 100.0}, status={"s1": "CLOSED"})
    out = h.step({}, [pick()], io=io, now_ms=0, conf=CONF)
    assert out["skipped"]["SOL"] == "TRACKER_CLOSED"


def test_size_cap_shrinks_the_fourth_same_way_trade():
    book = {f"o{i}": {"coin": c, "direction": "LONG", "state": "open", "placed_ms": 0, "filled_ms": 0,
                      "notional_usd": 100} for i, c in enumerate(("A", "B", "C"))}
    io = FakeIO(mids={"SOL": 100.0}, positions=[{"coin": c} for c in ("A", "B", "C")])
    out = h.step(book, [pick()], io=io, now_ms=1, conf=CONF)
    r = out["placed"][0]
    assert r["size_cap"] == 0.75 and r["risk_usd"] == 7.5 and r["size"] == 1.5


def test_fill_adds_tp1_and_tp2_for_a_third_each():
    book = {}
    io = FakeIO(mids={"SOL": 100.0})
    h.step(book, [pick()], io=io, now_ms=0, conf=CONF)
    io2 = FakeIO(positions=[{"coin": "SOL"}], orders={"s1:open": {"status": "filled"}})
    out = h.step(book, [pick()], io=io2, now_ms=H, conf=CONF)
    assert book["s1"]["state"] == "open" and len(out["filled"]) == 1
    assert [c for c in io2.calls if c[0] == "tp"] == [("tp", "SOL", False, 0.67, 105), ("tp", "SOL", False, 0.67, 110)]


def test_unfilled_after_24h_is_cancelled():
    book = {"s1": {"signal_id": "s1", "coin": "SOL", "direction": "LONG", "state": "pending",
                   "placed_ms": 0, "cloid": "c", "oid": 9}}
    io = FakeIO(orders={"c": entry_order("SOL", 9, "open")}, status={"s1": "PENDING"})
    h.step(book, [], io=io, now_ms=24 * H, conf=CONF)
    assert book["s1"]["state"] == "cancelled" and ("cancel", "SOL", 9) in io.calls


def test_tracker_close_closes_the_position_at_market():
    book = {"s1": {"signal_id": "s1", "coin": "SOL", "direction": "LONG", "state": "open",
                   "placed_ms": 0, "filled_ms": 0, "cloid": "s1:open", "oid": 7}}
    io = FakeIO(positions=[{"coin": "SOL"}], status={"s1": "CLOSED"},
                orders={"s1:open": entry_order("SOL", 7)})
    h.step(book, [], io=io, now_ms=H, conf=CONF)
    assert book["s1"]["state"] == "closed" and ("close", "SOL") in io.calls
    assert book["s1"]["reason"] == "the published pick was closed - ours was closed at market to match"


def test_seven_days_closes_and_hl_exit_marks_closed():
    book = {"a": {"signal_id": "a", "coin": "SOL", "direction": "LONG", "state": "open", "placed_ms": 0,
                  "filled_ms": 0, "cloid": "a:open", "oid": 7},
            "b": {"signal_id": "b", "coin": "ETH", "direction": "SHORT", "state": "open", "placed_ms": 0,
                  "filled_ms": 0, "cloid": "b:open", "oid": 8}}
    io = FakeIO(positions=[{"coin": "SOL"}], status={"a": "OPEN", "b": "OPEN"},
                orders={"a:open": entry_order("SOL", 7), "b:open": entry_order("ETH", 8)})
    h.step(book, [], io=io, now_ms=7 * 24 * H, conf=CONF)
    assert book["a"]["reason"] == "held 7 days (the time limit) - closed at market"
    assert book["b"]["reason"] == "closed on Hyperliquid by its stop or a target (which one could not be read)"


def test_exposure_cap():
    io = FakeIO(mids={"SOL": 100.0})
    out = h.step({}, [pick()], io=io, now_ms=0, conf={**CONF, "max_exposure_usd": 150})
    assert out["skipped"]["SOL"] == "MAX_EXPOSURE"


def test_gate_off_by_default_and_never_the_scalp_account(monkeypatch):
    for k in ("HL_1D_EXECUTE", "HYPERLIQUID_1D_ACCOUNT_ADDRESS", "HYPERLIQUID_1D_AGENT_KEY"):
        monkeypatch.delenv(k, raising=False)
    assert not h.gate()["ok"]
    monkeypatch.setenv("HL_1D_EXECUTE", "1")
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "1")
    monkeypatch.setenv("HYPERLIQUID_1D_ACCOUNT_ADDRESS", "0xabc")
    monkeypatch.setenv("HYPERLIQUID_1D_AGENT_KEY", "k")
    monkeypatch.setenv("HYPERLIQUID_ACCOUNT_ADDRESS", "0xABC")
    assert "the 1D account must not be the scalp's account" in h.gate()["reasons"]
    monkeypatch.setenv("HYPERLIQUID_ACCOUNT_ADDRESS", "0xdef")
    assert h.gate()["ok"]


def test_account_switch_is_scoped(monkeypatch):
    monkeypatch.setenv("HYPERLIQUID_ACCOUNT_ADDRESS", "0xmain")
    monkeypatch.setenv("HYPERLIQUID_AGENT_KEY", "mainkey")
    assert ha.account_address() == "0xmain" and ha.scope_tag() == ""
    with ha.using("0xone", "onekey", "1d"):
        assert ha.account_address() == "0xone" and ha.override_key() == "onekey"
        assert ha.scope_tag() == ":1d" and hx.agent_key_present()
    assert ha.account_address() == "0xmain" and ha.override_key() is None


def test_max_new_places_only_one(monkeypatch):
    io = FakeIO(mids={"SOL": 100.0, "ETH": 2000.0})
    out = h.step({}, [pick(), pick("ETH", sid="s2", entry=2000, sl=1900, tps=(2100, 2200), strength=80)],
                 io=io, now_ms=0, conf=CONF, max_new=1)
    assert [r["coin"] for r in out["placed"]] == ["ETH"]
    out = h.step({}, [pick()], io=FakeIO(mids={"SOL": 100.0}), now_ms=0, conf=CONF, max_new=0)
    assert not out["placed"]
    monkeypatch.setenv("HL_1D_EXECUTE", "test")
    assert h.mode() == "test"
    monkeypatch.setenv("HL_1D_EXECUTE", "1")
    assert h.mode() == "on"


def test_default_risk_is_30(monkeypatch):
    monkeypatch.delenv("HL_1D_RISK_USD", raising=False)
    assert h.cfg()["risk_usd"] == 30.0
    monkeypatch.setenv("HL_1D_RISK_USD", "10")
    assert h.cfg()["risk_usd"] == 10.0


def test_record_counts_only_filled_trades_and_attaches_pnl():
    book = {
        "a": {"signal_id": "a", "coin": "ICP", "symbol": "ICP", "direction": "SHORT", "state": "closed",
              "filled_ms": 1_000, "closed_ms": 9_000, "risk_usd": 30.0},
        "b": {"signal_id": "b", "coin": "SOL", "symbol": "SOL", "direction": "LONG", "state": "cancelled",
              "placed_ms": 0, "closed_ms": 5_000},                                  # never filled
        "c": {"signal_id": "c", "coin": "ETH", "symbol": "ETH", "direction": "LONG", "state": "open",
              "filled_ms": 2_000, "risk_usd": 30.0},
    }
    trades = [{"coin": "ICP", "side": "short", "closed_at": 8_000, "pnl_usd": 45.0, "exit_px": 4.1},
              {"coin": "ICP", "side": "long", "closed_at": 8_500, "pnl_usd": -9.0}]   # wrong side: ignored
    assert h.attach_pnl(book, trades) == 1
    assert book["a"]["pnl_usd"] == 45.0 and book["a"]["r_mult"] == 1.5
    rec = h.record(book)
    assert rec["traded"] == 2 and rec["closed"] == 1 and rec["open"] == 1 and rec["not_filled"] == 1
    assert rec["win_pct"] == 100.0 and rec["pnl_usd"] == 45.0
    text = h.note("closed", {**book["a"], "reason": "stop or target on HL", "_record": rec})
    assert "P&L $+45.00 (+1.50R)" in text and "1 picks never filled (not counted)" in text


def test_the_reason_says_what_the_published_pick_did():
    row = {"entry_price": "0.021983880000", "close_price": "0.021983880000",
           "targets": [{"hit_at": "2026-12-05T01:00:00Z"}, {"hit_at": None}]}
    t = h.ended_text("SL_HIT", row, filled=False)
    assert "break-even" in t and "TP1" in t and "before our order filled" in t and "0.0219839" in t
    t = h.ended_text("SL_HIT", {"entry_price": 0.0219, "close_price": 0.0247, "targets": []}, filled=True)
    assert t == "the published pick hit its stop (0.0247) - ours was closed at market to match"
    assert "reached its final target" in h.ended_text("TP_HIT", {"close_price": 0.018}, filled=True)
    assert h.ended_text("EXPIRED", None, filled=False).startswith("the published pick reached its time limit")


def test_a_cancel_uses_the_tracker_row_when_the_io_has_it():
    io = FakeIO(mids={"SOL": 100.0}, status={"s1": "SL_HIT"}, orders={"c": entry_order("SOL", 1, "open")})
    io.detail = lambda sid: {"entry_price": 100.0, "close_price": 100.0, "targets": [{"hit_at": "x"}]}
    book = {"s1": {"signal_id": "s1", "coin": "SOL", "state": "pending", "placed_ms": 0, "cloid": "c", "oid": 1,
                   "direction": "LONG"}}
    h.step(book, [], io=io, now_ms=H, conf=CONF)
    assert book["s1"]["state"] == "cancelled" and "break-even" in book["s1"]["reason"]


# ── every close says how and why ──────────────────────────────────────────────
def _gone(orders):
    r = {"signal_id": "s", "coin": "SOL", "direction": "LONG", "state": "open", "placed_ms": 0, "filled_ms": 0,
         "entry": 100.0, "sl": 90.0, "tps": [110.0, 120.0, 130.0]}
    return h.hl_exit_text(r, FakeIO(orders=orders))


def test_hl_exit_says_which_order_closed_it():
    assert _gone({"s:tp1": {"status": "filled"}, "s:tp2": {"status": "filled"},
                  "s:tp3": {"status": "filled"}}).startswith("final target hit on Hyperliquid (130) after TP1 and TP2")
    assert _gone({"s:sl": {"status": "triggered"}}).startswith("stop hit on Hyperliquid (90)")
    assert _gone({"s:tp1": {"status": "filled"}}).startswith(
        "break-even stop hit on Hyperliquid at the entry (100) after TP1")
    assert "could not be read" in _gone({})


def test_tracker_8h_early_exit_is_named():
    row = {"symbol": "ENJUSDT", "direction": "SHORT", "close_reason": "OPPOSITE_SIGNAL_8H", "close_price": 0.0151}
    t = h.ended_text("CLOSED", row, filled=True)
    assert t == ("the published pick was closed early at the 8H close (0.0151): ENJ's 8H signal turned LONG at 62+ "
                 "(the tested early exit) - ours was closed at market to match")
    t1 = h.ended_text("CLOSED", {**row, "close_reason": "OPPOSITE_SIGNAL"}, filled=True)
    assert "at the 1D close" in t1 and "1D signal turned LONG" in t1
    assert h.ended_text("EXPIRED", {}, filled=True).startswith("the published pick reached its time limit")
    assert "(manual close)" in h.ended_text("CLOSED", {"close_reason": "MANUAL_CLOSE"}, filled=True)


def test_unfilled_reason_reads_plainly():
    book = {"s1": {"signal_id": "s1", "coin": "SOL", "direction": "LONG", "state": "pending",
                   "placed_ms": 0, "cloid": "c", "oid": 9}}
    h.step(book, [], io=FakeIO(orders={"c": entry_order("SOL", 9, "open")}, status={"s1": "PENDING"}), now_ms=24 * H, conf=CONF)
    assert book["s1"]["reason"] == "our limit order did not fill within 24 hours - cancelled"


class KIO(FakeIO):
    def table(self):
        return {**super().table(), "kSHIB": {"sz_decimals": 0, "max_leverage": 10}}

    @staticmethod
    def round_px(px, dec):
        return round(px, 8)


def test_kshib_prices_are_scaled_per_1000():
    # SHIB at $0.000012 trades on Hyperliquid as kSHIB at $0.012 per 1,000
    io = KIO(mids={"kSHIB": 0.0119})
    book = {}
    p = pick("SHIB", d="SHORT", entry=0.000012, sl=0.0000132, tps=(0.0000114, 0.0000108, 0.0000100))
    out = h.step(book, [p], io=io, now_ms=0, conf=CONF)
    assert len(out["placed"]) == 1
    kind, coin, is_buy, size, px, sl, tp, lev = io.calls[0]
    assert coin == "kSHIB" and not is_buy
    assert (px, sl, tp) == (0.012, 0.0132, 0.01)
    assert size == round(10 / 0.10 / 0.012)                     # $100 notional / $0.012 per kSHIB
    r = book["s1"]
    assert r["px_scale"] == 1000.0 and r["tps"] == [0.0114, 0.0108, 0.01]


def test_scaled_coin_prefers_the_plain_listing():
    io = KIO()
    assert h.scaled_coin(io, "SOL", io.table()) == ("SOL", 1.0)
    assert h.scaled_coin(io, "SHIB", io.table()) == ("kSHIB", 1000.0)
    assert h.scaled_coin(io, "DOGE", io.table()) == (None, 1.0)


def test_other_paths_still_see_shib_as_unlisted():
    import hl_meta as hm
    assert hm.resolve_coin("SHIB", {"kSHIB": {}}) is None


def test_tp_plan_respects_the_10_dollar_minimum():
    rs = lambda sz, dec: round(sz, dec) or None                      # noqa: E731
    # $200 of SOL at $100: thirds are worth ~$70 at their prices
    assert h.tp_plan(2.0, [105, 110, 115], 2, rs) == [(1, 105, 0.67), (2, 110, 0.67)]
    # LINK short, 5.2 LINK (~$39): a third (1.7) is under $10 at 5.9 -> halves
    assert h.tp_plan(5.2, [6.96, 5.9, 4.55], 1, rs) == [(1, 6.96, 2.6)]
    # even half under $10 -> no resting TP (the attached last target closes it all)
    assert h.tp_plan(2.0, [4.0, 3.0, 2.0], 1, rs) == []


def _open_rec(**kw):
    return {"s1": {"signal_id": "s1", "symbol": "SOL", "coin": "SOL", "direction": "LONG", "state": "open",
                   "placed_ms": 0, "filled_ms": 0, "size": 2.0, "sz_decimals": 2, "tps": [105, 110, 115],
                   "entry": 100, "sl": 95, **kw}}


def _orders(**st):
    """FakeIO order map: every tp id unknown unless given."""
    out = {f"s1:tp{i}{c}": {"known": False} for i in (1, 2) for c in ("", "b", "c", "d")}
    out.update({f"s1:{k}": v for k, v in st.items()})
    return out


def test_repair_replaces_a_rejected_target_under_a_new_id():
    io = FakeIO(positions=[{"coin": "SOL", "size": 2.0}],
                orders=_orders(tp1={"known": True, "status": "open"},
                               tp2={"known": True, "status": "minTradeNtlRejected"}))
    book = _open_rec()
    out = h.step(book, [], io=io, now_ms=H, conf=CONF)
    assert [c for c in io.calls if c[0] == "tp"] == [("tp", "SOL", False, 0.67, 110)]   # only TP2
    assert out["repaired"] == ["SOL TP2"] and book["s1"]["tp_tries"] == {"2": 1}


def test_repair_retries_up_to_three_times_30_minutes_apart_and_keeps_the_error():
    class Rej(FakeIO):
        @staticmethod
        def accepted(resp):
            return False, "Reduce only order would increase position"
    io = Rej(positions=[{"coin": "SOL", "size": 2.0}], orders=_orders(tp1={"known": True, "status": "open"}))
    book = _open_rec()
    sent = []
    for k, t in enumerate((H, H + 60_000, H + 31 * 60_000, H + 62 * 60_000, H + 93 * 60_000)):
        io.calls.clear()
        h.step(book, [], io=io, now_ms=t, conf=CONF)
        sent.append(len([c for c in io.calls if c[0] == "tp"]))
    assert sent == [1, 0, 1, 1, 0]                       # 3 tries, spaced, then it stops
    r = book["s1"]
    assert r["tp_tries"] == {"2": 3} and "would increase position" in r["tp_errors"][-1]["error"]


def test_targets_are_sized_from_the_position_actually_held():
    # the entry filled 1.2 of 2.0 (a partly filled limit): thirds of 1.2, not of 2.0
    io = FakeIO(positions=[{"coin": "SOL", "size": 1.2}], orders=_orders())
    book = _open_rec()
    h.step(book, [], io=io, now_ms=H, conf=CONF)
    assert [c[3] for c in io.calls if c[0] == "tp"] == [0.4, 0.4]


def test_repair_waits_on_a_failed_lookup_and_leaves_live_orders():
    io = FakeIO(positions=[{"coin": "SOL"}])                          # every lookup None
    book = _open_rec()
    h.step(book, [], io=io, now_ms=H, conf=CONF)
    assert not [c for c in io.calls if c[0] == "tp"] and not book["s1"].get("tps_ok")
    io = FakeIO(positions=[{"coin": "SOL"}], orders=_orders(tp1=entry_order("GRAM", 632888567464),
                                                         tp2={"known": True, "status": "open"}))
    h.step(book, [], io=io, now_ms=H, conf=CONF)
    assert not [c for c in io.calls if c[0] == "tp"] and book["s1"]["tps_ok"]


def test_records_checked_by_older_rules_are_rechecked_once():
    io = FakeIO(positions=[{"coin": "SOL", "size": 2.0}],
                orders=_orders(tp1={"known": True, "status": "minTradeNtlRejected"},
                               tp2={"known": True, "status": "open"}))
    book = _open_rec(tps_ok=True, tp_retry=[1])                        # marked done by the Dec 7 rule
    h.step(book, [], io=io, now_ms=H, conf=CONF)
    assert [c for c in io.calls if c[0] == "tp"] == [("tp", "SOL", False, 0.67, 105)]


class ClaimIO(FakeIO):
    claimed = set()

    def claim(self, sid):
        if sid in self.claimed:
            return False
        self.claimed.add(sid)
        return True

    def release(self, sid):
        self.claimed.discard(sid)


def test_an_entry_is_placed_once_across_overlapping_runs():
    ClaimIO.claimed = set()
    a, b = ClaimIO(mids={"SOL": 100.5}), ClaimIO(mids={"SOL": 100.5})
    out_a = h.step({}, [pick()], io=a, now_ms=0, conf=CONF)          # two runs, each with its own
    out_b = h.step({}, [pick()], io=b, now_ms=0, conf=CONF)          # stale copy of the book
    assert len(out_a["placed"]) == 1 and not out_b["placed"]
    assert out_b["skipped"]["SOL"] == "ALREADY_PLACED"


def test_a_failed_placement_releases_the_claim():
    ClaimIO.claimed = set()

    class Fail(ClaimIO):
        def place(self, *a):
            return {"state": "error", "error": "Insufficient margin"}
    out = h.step({}, [pick()], io=Fail(mids={"SOL": 100.5}), now_ms=0, conf=CONF)
    assert out["errors"] and not ClaimIO.claimed
    out = h.step({}, [pick()], io=ClaimIO(mids={"SOL": 100.5}), now_ms=60_000, conf=CONF)
    assert len(out["placed"]) == 1                                     # retried next pass


def test_a_claimed_entry_hyperliquid_has_is_taken_into_the_book():
    # the save after placing failed: claimed, on Hyperliquid, missing from the book
    ClaimIO.claimed = {"s1"}
    io = ClaimIO(mids={"SOL": 100.5}, orders={"s1:open": {"known": True, "status": "open", "oid": 42}})
    book = {}
    out = h.step(book, [pick()], io=io, now_ms=0, conf=CONF)
    assert out["adopted"] == ["SOL"] and book["s1"]["state"] == "pending" and book["s1"]["oid"] == 42
    assert not [c for c in io.calls if c[0] == "place"]                # never sent twice


def test_a_claim_without_an_order_on_hyperliquid_is_skipped():
    ClaimIO.claimed = {"s1"}
    out = h.step({}, [pick()], io=ClaimIO(mids={"SOL": 100.5}), now_ms=0, conf=CONF)
    assert out["skipped"]["SOL"] == "ALREADY_PLACED" and not out["placed"]


def _closed(n, r, t0=0):
    return {f"c{t0 + k}": {"state": "closed", "r_mult": r, "closed_ms": (t0 + k + 1) * H, "pnl_usd": r * 11}
            for k in range(n)}


def test_drift_needs_30_trades_then_trips_on_a_bad_average():
    assert not h.drift(_closed(29, -0.5))["tripped"]                     # too few to judge
    d = h.drift(_closed(30, -0.5))
    assert d["tripped"] and "average -0.50R" in d["why"] and d["n"] == 30
    assert not h.drift(_closed(30, 0.1))["tripped"]


def test_drift_trips_on_a_deep_drawdown_and_counts_from_the_resume():
    book = {**_closed(20, 1.0), **_closed(30, -0.9, t0=20)}             # 27R down from the peak, avg -0.9
    assert h.drift(book)["tripped"]
    book = {**_closed(40, 0.6), **_closed(30, -0.9, t0=40)}             # avg of last 30 -0.9 also trips
    assert h.drift(book)["tripped"]
    resumed = 71 * H                                                     # owner turned trading ON after them
    assert not h.drift(book, resumed)["tripped"] and h.drift(book, resumed)["n"] == 0


def test_block_order_and_drift_switch():
    bad = _closed(30, -0.5, t0=1000)                                     # closed long ago (no 24h loss)
    now = 5000 * H
    assert h.new_trades_block(bad, now, conf=CONF) is None               # drift check off unless asked
    assert h.new_trades_block(bad, now, conf=CONF, drift_since=0) == "DRIFT"
    assert h.new_trades_block(bad, now, conf=CONF, paused=True, drift_since=0) == "PAUSED"


def test_book_liquidity_and_thin_rule():
    levels = [[{"px": "99.9", "sz": "100"}, {"px": "98.5", "sz": "100"}],
              [{"px": "100.1", "sz": "50"}, {"px": "102", "sz": "500"}]]
    liq = h.book_liquidity(levels)
    assert liq == {"spread_pct": 0.2, "depth_usd": round(99.9 * 100 + 100.1 * 50, 2)}
    assert not h.too_thin(liq)                                           # $14,995 within 1%, 0.2% spread: fine
    assert not h.too_thin({"spread_pct": 0.1, "depth_usd": 50_000}) and h.too_thin({"spread_pct": 0.8, "depth_usd": 1e6})
    assert not h.too_thin(None) and h.book_liquidity([[], []]) is None


class LiqIO(FakeIO):
    def __init__(self, liq, **kw):
        super().__init__(**kw)
        self._liq = liq

    def liquidity(self, coin):
        if isinstance(self._liq, Exception):
            raise self._liq
        return self._liq


def test_thin_book_skips_and_a_failed_read_does_not_block():
    out = h.step({}, [pick()], io=LiqIO({"spread_pct": 0.9, "depth_usd": 2_000}, mids={"SOL": 100.5}),
                 now_ms=0, conf=CONF)
    assert out["skipped"]["SOL"] == "THIN_BOOK" and not out["placed"]
    out = h.step({}, [pick()], io=LiqIO(RuntimeError("down"), mids={"SOL": 100.5}), now_ms=0, conf=CONF)
    assert len(out["placed"]) == 1
    out = h.step({}, [pick()], io=LiqIO({"spread_pct": 0.05, "depth_usd": 500_000}, mids={"SOL": 100.5}),
                 now_ms=0, conf=CONF)
    assert len(out["placed"]) == 1


class ShockIO(FakeIO):
    def __init__(self, closes, **kw):
        super().__init__(**kw)
        self._closes = closes
        self.marks = {}

    def candles_1h(self, coin, now_ms):
        return self._closes

    def reduce(self, coin, size, cloid):
        self.calls.append(("reduce", coin, size))
        return {"status": "ok"}

    def mark_shock(self, coin, ms):
        self.marks[coin] = ms


def _open_long(**kw):
    return {"s1": {"signal_id": "s1", "symbol": "SOL", "coin": "SOL", "direction": "LONG", "state": "open",
                   "placed_ms": 0, "filled_ms": 0, "size": 2.0, "sz_decimals": 2, "tps": [105, 110, 115],
                   "entry": 100.0, "sl": 90.0, "tps_ok": True, "tp_tries": {}, **kw}}


DROP = [{"t": k * H, "c": c} for k, c in enumerate([100, 100, 99, 98, 97, 94])]       # -0.6R in 4h


def test_shock_move():
    r = _open_long()["s1"]
    assert abs(h.shock_move(r, DROP) - (-0.6)) < 1e-9                  # 94 vs 100 four hours earlier
    assert h.shock_move(r, DROP[:4]) is None


def test_half_switch_closes_half_once_and_marks_it(monkeypatch):
    monkeypatch.setenv("HL_1D_SHOCK_EXIT", "half")
    io = ShockIO(DROP, positions=[{"coin": "SOL", "size": 2.0}])
    book = _open_long()
    out = h.step(book, [], io=io, now_ms=6 * H + 5, conf=CONF)
    assert [c for c in io.calls if c[0] == "reduce"] == [("reduce", "SOL", 1.0)]
    assert book["s1"]["shock_ms"] and book["s1"]["state"] == "open" and io.marks == {"SOL": 6 * H + 5}
    assert out["shocked"] == ["SOL half (-0.60R in 4h)"]
    io.calls.clear()
    h.step(book, [], io=io, now_ms=8 * H, conf=CONF)
    assert not [c for c in io.calls if c[0] == "reduce"]               # once per trade


def test_switch_off_after_tp1_or_small_moves(monkeypatch):
    io = ShockIO(DROP, positions=[{"coin": "SOL", "size": 2.0}])
    h.step(_open_long(), [], io=io, now_ms=6 * H, conf=CONF)
    assert not [c for c in io.calls if c[0] == "reduce"]               # default: off
    monkeypatch.setenv("HL_1D_SHOCK_EXIT", "half")
    io = ShockIO(DROP, positions=[{"coin": "SOL", "size": 1.3}])       # TP1 already took a third
    h.step(_open_long(), [], io=io, now_ms=6 * H, conf=CONF)
    assert not [c for c in io.calls if c[0] == "reduce"]
    calm = [{"t": k * H, "c": c} for k, c in enumerate([100, 100, 99, 98, 97, 96])]
    io = ShockIO(calm, positions=[{"coin": "SOL", "size": 2.0}])
    h.step(_open_long(), [], io=io, now_ms=6 * H, conf=CONF)
    assert not [c for c in io.calls if c[0] == "reduce"]               # -0.3R: no shock


def test_full_switch_closes_the_trade(monkeypatch):
    monkeypatch.setenv("HL_1D_SHOCK_EXIT", "full")
    io = ShockIO(DROP, positions=[{"coin": "SOL", "size": 2.0}],
                 orders={"s1:open": entry_order("SOL", 7)})
    book = _open_long(cloid="s1:open", oid=7)
    h.step(book, [], io=io, now_ms=6 * H, conf=CONF)
    assert ("reduce", "SOL", 2.0) in io.calls and book["s1"]["state"] == "closed"
    assert "fast drop" in book["s1"]["reason"]


class Shock15IO(ShockIO):
    def __init__(self, closes15, **kw):
        super().__init__([], **kw)
        self._c15 = closes15

    def candles_1h(self, coin, now_ms):
        raise AssertionError("half15 must use 15m candles")

    def candles_15m(self, coin, now_ms):
        return self._c15


M = 15 * 60_000
DROP15 = [{"t": k * M, "c": 100 - (6 * max(0, k - 4) / 16)} for k in range(21)]   # -0.6R over 16 bars


def test_shock_move_15m_looks_16_bars_back():
    r = _open_long()["s1"]
    assert abs(h.shock_move(r, DROP15, h.M15_MS) - (-0.6)) < 1e-9
    assert h.shock_move(r, DROP15[:16], h.M15_MS) is None


def test_half15_closes_half_on_15m_drop_once_per_slot(monkeypatch):
    monkeypatch.setenv("HL_1D_SHOCK_EXIT", "half15")
    assert h.shock_mode() == "half15"
    calm = [{"t": k * M, "c": 100.0} for k in range(21)]
    io = Shock15IO(calm, positions=[{"coin": "SOL", "size": 2.0}])
    book = _open_long()
    h.step(book, [], io=io, now_ms=21 * M + 5, conf=CONF)
    assert not [c for c in io.calls if c[0] == "reduce"] and book["s1"]["shock_slot15"] == 21
    io._c15 = DROP15
    h.step(book, [], io=io, now_ms=21 * M + 60_000, conf=CONF)
    assert not [c for c in io.calls if c[0] == "reduce"]                 # same 15m slot: not re-checked
    out = h.step(book, [], io=io, now_ms=22 * M, conf=CONF)
    assert [c for c in io.calls if c[0] == "reduce"] == [("reduce", "SOL", 1.0)]
    assert book["s1"]["state"] == "open" and book["s1"]["shock_mode"] == "half15" and io.marks
    assert out["shocked"] == ["SOL half15 (-0.60R in 4h)"]
    n = out["shock_notes"][0]
    assert n["px"] == DROP15[-1]["c"] and n["at"] == 22 * M and n["what"] == out["shocked"][0]
    text = h.shock_note(n, "mainnet")
    assert "closed HALF at market" in text and f"closed ~{h._px(DROP15[-1]['c'])}" in text and "🕒" in text


def test_unknown_shock_mode_is_off(monkeypatch):
    monkeypatch.setenv("HL_1D_SHOCK_EXIT", "quarter")
    assert h.shock_mode() == "off"


def _gap_rec(coin="SOL", d="LONG", closed_ms=0, filled=True):
    return {"coin": coin, "direction": d, "state": "closed", "closed_ms": closed_ms,
            "filled_ms": 1 if filled else None, "signal_id": "old"}


def test_reentry_gap_skips_the_same_way_within_48h(monkeypatch):
    monkeypatch.delenv("HL_1D_REENTRY_GAP_H", raising=False)
    H = h.HOUR_MS
    now = 4 * 24 * H + 6 * 60_000                                            # 6 minutes after a daily close
    for rec, placed in ((_gap_rec(closed_ms=now - 47 * H), False),             # 47h ago, same way: skip
                        (_gap_rec(closed_ms=now - 49 * H), True),              # 49h ago: free
                        (_gap_rec(d="SHORT", closed_ms=now - 2 * H), True),    # other way: free
                        (_gap_rec(closed_ms=now - 2 * H, filled=False), True),  # never filled: not a trade
                        (_gap_rec(coin="ETH", closed_ms=now - 2 * H), True)):  # another coin
        out = h.step({"old": dict(rec)}, [pick()], io=FakeIO(mids={"SOL": 100.5}), now_ms=now, conf=CONF)
        assert bool(out["placed"]) is placed, rec
        if not placed:
            assert out["skipped"]["SOL"] == "RECENTLY_CLOSED"


def test_reentry_gap_switch(monkeypatch):
    H = h.HOUR_MS
    book = {"old": _gap_rec(closed_ms=1)}
    monkeypatch.setenv("HL_1D_REENTRY_GAP_H", "off")
    assert h.reentry_gap_h() == 0 and not h.closed_recently(book, "SOL", "LONG", H)
    monkeypatch.setenv("HL_1D_REENTRY_GAP_H", "24")
    assert h.closed_recently(book, "SOL", "LONG", 23 * H) and not h.closed_recently(book, "SOL", "LONG", 25 * H)
    monkeypatch.setenv("HL_1D_REENTRY_GAP_H", "junk")
    assert h.reentry_gap_h() == 48


def _watch_response(status):
    return {"status": "ok", "response": {"type": "order", "data": {"statuses": [status]}}}


class WatchIO(FakeIO):
    def __init__(self, *args, claimed=None, reduction=None, stop_order=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.claimed = set() if claimed is None else claimed
        self.reduction = reduction
        self.stop_order = stop_order
        self.order_ids = []

    def claim_tp1_watch(self, sid, intent):
        item = sid, intent
        if item in self.claimed:
            return False
        self.claimed.add(item)
        return True

    def reduce(self, coin, size, cloid):
        self.calls.append(("reduce", coin, size))
        self.order_ids.append(cloid)
        if isinstance(self.reduction, Exception):
            raise self.reduction
        return self.reduction if self.reduction is not None else _watch_response({"filled": {"totalSz": str(size)}})

    def be_stop(self, coin, exit_buy, size, px, cloid):
        self.calls.append(("be_stop", coin, exit_buy, size, px))
        self.order_ids.append(cloid)
        return self.stop_order if self.stop_order is not None else _watch_response({"resting": {"oid": 7}})


def _watch_book(size, split=1):
    return _open_long(size=size, tp_split=split)


def _watch_pos(size):
    return [{"coin": "SOL", "side": "long", "size": size, "entry_px": 100.2}]


def test_tp1_watch_moves_the_stop_when_too_small_to_take_a_part():
    book = _watch_book(0.15)
    io = WatchIO(positions=_watch_pos(0.15), mids={"SOL": 105.5})
    out = h.step(book, [], io=io, now_ms=1 * H, conf=CONF)
    assert ("be_stop", "SOL", False, 0.15, 100.2) in io.calls and not any(c[0] == "reduce" for c in io.calls)
    assert book["s1"]["tp1w"] == "stop" and book["s1"]["tp1w_stop_oid"] == 7
    assert "confirmed a new stop" in out["tp1_watch"][0] and "previous stop is not confirmed" in out["tp1_watch"][0]
    n = len(io.calls)
    h.step(book, [], io=io, now_ms=2 * H, conf=CONF)                    # once per trade
    assert not any(c[0] in ("be_stop", "reduce") for c in io.calls[n:])


def test_tp1_watch_closes_half_when_the_half_is_big_enough():
    book = _watch_book(0.25)
    io = WatchIO(positions=_watch_pos(0.25), mids={"SOL": 105.5})
    out = h.step(book, [], io=io, now_ms=1 * H, conf=CONF)
    assert ("reduce", "SOL", 0.12) in io.calls and book["s1"]["tp1w"] == "half"
    assert "filled 0.12 of 0.12 SOL" in out["tp1_watch"][0]
    assert "stop move is not confirmed" in out["tp1_watch"][0]


def test_tp1_watch_waits_for_tp1_and_skips_trades_with_a_tp1_order():
    io = WatchIO(positions=_watch_pos(0.15), mids={"SOL": 104.0})
    book = _watch_book(0.15)
    out = h.step(book, [], io=io, now_ms=1 * H, conf=CONF)
    assert not out.get("tp1_watch") and not book["s1"].get("tp1w")
    io = WatchIO(positions=_watch_pos(2.0), mids={"SOL": 106.0})
    out = h.step(_watch_book(2.0, split=3), [], io=io, now_ms=1 * H, conf=CONF)
    assert not out.get("tp1_watch") and not any(c[0] in ("be_stop", "reduce") for c in io.calls)


def test_tp1_watch_retries_a_definitive_rejection_with_a_distinct_id_up_to_three_times():
    book = _watch_book(0.15)
    io = WatchIO(positions=_watch_pos(0.15), mids={"SOL": 105.5},
                 stop_order=_watch_response({"error": "definitive rejection"}))
    for k in range(5):
        out = h.step(book, [], io=io, now_ms=(k + 1) * H, conf=CONF)
        assert not out.get("tp1_watch")
    assert sum(1 for c in io.calls if c[0] == "be_stop") == 3 and not book["s1"].get("tp1w")
    assert len(set(io.order_ids)) == 3 and book["s1"]["tp1w_state"] == "rejected"


def test_tp1_watch_reports_the_confirmed_partial_fill_without_topping_up():
    book = _watch_book(0.25)
    io = WatchIO(positions=_watch_pos(0.25), mids={"SOL": 105.5},
                 reduction=_watch_response({"filled": {"totalSz": "0.04"}}))
    out = h.step(book, [], io=io, now_ms=H, conf=CONF)
    assert "filled 0.04 of 0.12 SOL" in out["tp1_watch"][0] and "closed half" not in out["tp1_watch"][0]
    assert book["s1"]["tp1w_state"] == "partial" and book["s1"]["tp1w_filled_sz"] == "0.04"
    out = h.step(book, [], io=io, now_ms=2 * H, conf=CONF)
    assert not out.get("tp1_watch") and len(io.order_ids) == 1


def test_tp1_watch_does_not_retry_ambiguous_or_inconsistent_outcomes():
    for reply in (TimeoutError("timeout after submit"), {"status": "ok"}, {"status": "err"},
                  _watch_response({"filled": {"totalSz": "NaN"}}),
                  _watch_response({"filled": {"totalSz": "0"}}),
                  _watch_response({"filled": {"totalSz": "0.13"}}),
                  _watch_response({"filled": {"totalSz": "0.04"}, "error": "contradictory"}),
                  _watch_response({"resting": {"oid": 7}})):
        book = _watch_book(0.25)
        io = WatchIO(positions=_watch_pos(0.25), mids={"SOL": 105.5}, reduction=reply)
        out = h.step(book, [], io=io, now_ms=H, conf=CONF)
        assert not out.get("tp1_watch") and book["s1"]["tp1w_state"] == "unknown"
        assert any("reconcile before retry" in error["error"] for error in out["errors"])
        h.step(book, [], io=io, now_ms=2 * H, conf=CONF)
        assert len(io.order_ids) == 1


def test_tp1_watch_sent_order_is_not_repeated_if_the_book_save_was_lost():
    claimed = set()
    before = _watch_book(0.25)
    first_io = WatchIO(positions=_watch_pos(0.25), mids={"SOL": 105.5}, claimed=claimed)
    first = h.step(before, [], io=first_io, now_ms=H, conf=CONF)
    assert first.get("tp1_watch") and len(first_io.order_ids) == 1
    # New process loaded the pre-order book, but the durable claim survived.
    stale = _watch_book(0.25)
    second_io = WatchIO(positions=_watch_pos(0.21), mids={"SOL": 105.5}, claimed=claimed)
    second = h.step(stale, [], io=second_io, now_ms=2 * H, conf=CONF)
    assert not second.get("tp1_watch") and not second_io.order_ids
    assert stale["s1"]["tp1w_state"] == "unknown"


def test_tp1_watch_never_sends_when_it_cannot_claim_an_attempt():
    class NoStorage(WatchIO):
        def claim_tp1_watch(self, sid, intent):
            raise RuntimeError("KV unavailable")

    book = _watch_book(0.25)
    io = NoStorage(positions=_watch_pos(0.25), mids={"SOL": 105.5})
    out = h.step(book, [], io=io, now_ms=H, conf=CONF)
    assert not io.order_ids and not book["s1"].get("tp1w_tries")
    assert any("claim unavailable" in error["error"] for error in out["errors"])


def test_tp1_watch_does_not_retry_an_unclassified_legacy_attempt():
    book = _watch_book(0.25)
    book["s1"]["tp1w_tries"] = 1
    io = WatchIO(positions=_watch_pos(0.25), mids={"SOL": 105.5})
    out = h.step(book, [], io=io, now_ms=H, conf=CONF)
    assert not io.order_ids and book["s1"]["tp1w_state"] == "unknown"
    assert any("Prior attempt" in error["error"] for error in out["errors"])


def test_tp1_watch_does_not_call_a_filled_stop_resting():
    book = _watch_book(0.15)
    io = WatchIO(positions=_watch_pos(0.15), mids={"SOL": 105.5},
                 stop_order=_watch_response({"filled": {"totalSz": "0.15"}}))
    out = h.step(book, [], io=io, now_ms=H, conf=CONF)
    assert "entry stop filled 0.15 of 0.15 SOL" in out["tp1_watch"][0]
    assert "new stop" not in out["tp1_watch"][0] and "tp1w_stop_oid" not in book["s1"]


def test_reentry_gap_is_judged_at_the_daily_close_like_the_test(monkeypatch):
    """KAS, Dec 16: the last KAS short closed 44.5 h before the 8 AM close; the pick
    must stay skipped all day, not go in at 11:34 when 48 h had passed."""
    monkeypatch.delenv("HL_1D_REENTRY_GAP_H", raising=False)
    H = h.HOUR_MS
    close = 10 * 24 * H                                                      # a daily close (00:00 UTC)
    prev = _gap_rec(closed_ms=close - int(44.5 * H))
    for now in (close + 6 * 60_000, close + int(3.5 * H), close + 20 * H):   # 8:06, 11:34, late evening
        out = h.step({"old": dict(prev)}, [pick()], io=FakeIO(mids={"SOL": 100.5}), now_ms=now, conf=CONF)
        assert not out["placed"] and out["skipped"]["SOL"] == "RECENTLY_CLOSED", now
    # a same-way trade that closes AFTER today's close also blocks the rest of the day
    later = _gap_rec(closed_ms=close + 2 * H)
    out = h.step({"old": later}, [pick()], io=FakeIO(mids={"SOL": 100.5}), now_ms=close + 5 * H, conf=CONF)
    assert out["skipped"]["SOL"] == "RECENTLY_CLOSED"
    # 49 h before the close: free from the start of the day
    free = _gap_rec(closed_ms=close - 49 * H)
    out = h.step({"old": free}, [pick()], io=FakeIO(mids={"SOL": 100.5}), now_ms=close + 6 * 60_000, conf=CONF)
    assert out["placed"]


def _ms(y, m, d):
    return int(datetime(y, m, d, tzinfo=timezone.utc).timestamp() * 1000)


def test_halving_phase_dates(monkeypatch):
    monkeypatch.delenv("HL_1D_LAST_HALVING", raising=False)
    assert not h.halving_mid(_ms(2026, 12, 16))                 # month ~32: late
    assert h.halving_mid(_ms(2025, 1, 1))                       # month ~8 after 2024-04-20
    assert not h.halving_mid(_ms(2024, 8, 1))                   # month ~3: early
    assert h.halving_mid(_ms(2028, 12, 1))                      # after the estimated 2028 date
    assert h.halving_months(_ms(2015, 1, 1)) is None
    monkeypatch.setenv("HL_1D_LAST_HALVING", "2028-06-15")      # the real date, once known
    assert not h.halving_mid(_ms(2028, 12, 1))                  # only ~5.5 months after it


def test_mid_phase_short_skip_is_off_by_default_and_skips_only_shorts(monkeypatch):
    for v in ("HL_1D_MID_SHORT_SKIP", "HL_1D_MAINNET_MID_SHORT_SKIP", "HL_1D_LAST_HALVING"):
        monkeypatch.delenv(v, raising=False)
    now = _ms(2025, 1, 1) + 6 * 60_000
    short = pick(d="SHORT", entry=100.0, sl=105.0, tps=(95, 90, 85))
    out = h.step({}, [short], io=FakeIO(mids={"SOL": 99.5}), now_ms=now, conf=CONF)
    assert out["placed"]                                        # switch off: unchanged
    monkeypatch.setenv("HL_1D_MID_SHORT_SKIP", "1")
    out = h.step({}, [short], io=FakeIO(mids={"SOL": 99.5}), now_ms=now, conf=CONF)
    assert not out["placed"] and out["skipped"]["SOL"] == "HALVING_MID_SHORT"
    out = h.step({}, [pick()], io=FakeIO(mids={"SOL": 100.5}), now_ms=now, conf=CONF)
    assert out["placed"]                                        # longs untouched
    late = _ms(2026, 12, 16) + 6 * 60_000
    out = h.step({}, [short], io=FakeIO(mids={"SOL": 99.5}), now_ms=late, conf=CONF)
    assert out["placed"]                                        # outside the mid phase: untouched
    assert not h.mid_short_skip_on("mainnet")                   # mainnet has its own switch


def _series(n, start_day, value_fn):
    from datetime import timedelta
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    return [((base + timedelta(days=start_day + k)).strftime("%Y-%m-%d"), value_fn(k)) for k in range(n)]


def test_dollar_trend_matches_the_test_definition():
    flat = _series(40, 0, lambda k: 100.0)
    rising = _series(40, 0, lambda k: 100.0 if k < 15 else 102.0)
    now = _ms(2026, 2, 10)                                     # day 40; values to day 33 are visible
    assert h.dollar_trend(flat, now) == "FLAT"
    assert h.dollar_trend(rising, now) == "RISING"
    falling = _series(40, 0, lambda k: 100.0 if k < 15 else 98.5)
    assert h.dollar_trend(falling, now) == "FALLING"
    late_jump = _series(40, 0, lambda k: 100.0 if k < 36 else 110.0)   # last 4 days: not visible yet
    assert h.dollar_trend(late_jump, now) == "FLAT"
    assert h.dollar_trend(_series(10, 0, lambda k: 100.0), now) is None
    assert h.dollar_trend([("bad", "x")], now) is None


def test_dollar_tag_on_new_trades_and_shadow_summary():
    out = h.step({}, [pick()], io=FakeIO(mids={"SOL": 100.5}), now_ms=4 * 24 * h.HOUR_MS,
                 conf={**CONF, "dollar_trend": "FALLING"})
    assert out["placed"][0]["dollar"] == "FALLING"
    out = h.step({}, [pick()], io=FakeIO(mids={"SOL": 100.5}), now_ms=4 * 24 * h.HOUR_MS, conf=CONF)
    assert "dollar" not in out["placed"][0]                    # no data: no tag, trade unchanged
    book = {}
    for k in range(30):
        book[f"f{k}"] = {"direction": "SHORT", "filled_ms": 1, "dollar": "FALLING", "r_mult": -0.2}
        book[f"r{k}"] = {"direction": "SHORT", "filled_ms": 1, "dollar": "FLAT", "r_mult": 0.3}
    book["l"] = {"direction": "LONG", "filled_ms": 1, "dollar": "FALLING", "r_mult": 1.0}
    book["u"] = {"direction": "SHORT", "filled_ms": None, "dollar": "FALLING", "r_mult": None}
    s = h.dollar_shadow(book)
    assert s["shorts"]["FALLING"]["n"] == 30 and s["ready"] and s["verdict"] == "AGREES"
    assert s["rest_avg_r"] == 0.3
    small = h.dollar_shadow({"a": book["f0"]})
    assert not small["ready"] and small["verdict"] is None


def _chart(vals, start_day=0):
    base = int(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp())
    return [{"date": str(base + (start_day + k) * 86400), "totalCirculatingUSD": {"peggedUSD": v}}
            for k, v in enumerate(vals)]


def test_stable_trend_matches_the_test_definition():
    now = _ms(2026, 2, 10)                                       # day 40; reads day 39 vs day 9
    vals = [100.0] * 41
    assert h.stable_trend(_chart(vals), now) == "STEADY"
    vals[39] = 103.0
    assert h.stable_trend(_chart(vals), now) == "GROWING"
    vals[39] = 99.0
    assert h.stable_trend(_chart(vals), now) == "SHRINKING"
    vals[39], vals[40] = 100.0, 50.0                             # the trade's own day: not used
    assert h.stable_trend(_chart(vals), now) == "STEADY"
    assert h.stable_trend(_chart([100.0] * 5), now) is None
    assert h.stable_trend([{"bad": 1}], now) is None


def test_stable_tag_and_shadow_summary():
    out = h.step({}, [pick()], io=FakeIO(mids={"SOL": 100.5}), now_ms=4 * 24 * h.HOUR_MS,
                 conf={**CONF, "stable_trend": "SHRINKING", "dollar_trend": "FLAT"})
    assert out["placed"][0]["stable"] == "SHRINKING" and out["placed"][0]["dollar"] == "FLAT"
    book = {}
    for k in range(30):
        book[f"s{k}"] = {"direction": "LONG", "filled_ms": 1, "stable": "SHRINKING", "r_mult": -0.1}
        book[f"g{k}"] = {"direction": "LONG", "filled_ms": 1, "stable": "GROWING", "r_mult": -0.05}
    book["x"] = {"direction": "SHORT", "filled_ms": 1, "stable": "SHRINKING", "r_mult": 2.0}
    s = h.stable_shadow(book)
    assert s["longs"]["SHRINKING"]["n"] == 30 and s["ready"] and s["verdict"] == "DOES NOT AGREE"
    assert h.dollar_shadow({})["shorts"]["FALLING"]["n"] == 0     # dollar check unchanged


# ── volatility shadow tag (record only) ─────────────────────────────────────
def _vbars(widths):
    return [{"timestamp": k * 24 * h.HOUR_MS, "open": 100.0, "high": 100 + w / 2, "low": 100 - w / 2,
             "close": 100.0} for k, w in enumerate(widths)]


def test_vol_band_matches_the_backtest_and_drops_the_forming_candle():
    import atr_ratio_1d_test as ar
    import random
    rnd = random.Random(7)
    bars = _vbars([rnd.uniform(1, 6) for _ in range(160)] + [12.0] * 10 + [0.5] * 30)
    atrs = ar.atr_series(bars)
    for i in (130, 165, 175, 199):
        now = (i + 1) * 24 * h.HOUR_MS + 5 * h.HOUR_MS            # candle i is the last CLOSED one
        assert h.vol_band(bars + _vbars([99.0] * (i + 2))[i + 1:i + 2], now) == \
            (ar.band(ar.ratio_at(atrs, i)) or "").upper()
    assert h.vol_band(bars[:50], 50 * 24 * h.HOUR_MS) is None
    assert h.vol_band([{"bad": 1}] * 200, 300 * 24 * h.HOUR_MS) is None


def test_vol_tag_and_shadow_summary():
    p = pick()
    out = h.step({}, [p], io=FakeIO(mids={"SOL": 100.5}), now_ms=4 * 24 * h.HOUR_MS,
                 conf={**CONF, "vol_bands": {str(p["symbol"]).upper(): "COMPRESSION"}})
    assert out["placed"][0]["vol"] == "COMPRESSION"
    out2 = h.step({}, [pick()], io=FakeIO(mids={"SOL": 100.5}), now_ms=4 * 24 * h.HOUR_MS, conf=CONF)
    assert "vol" not in out2["placed"][0]
    book = {}
    for k in range(60):
        book[f"c{k}"] = {"direction": "LONG" if k % 2 else "SHORT", "filled_ms": 1, "vol": "COMPRESSION", "r_mult": 0.3}
        book[f"n{k}"] = {"direction": "LONG", "filled_ms": 1, "vol": "NORMAL", "r_mult": 0.05}
    book["u"] = {"direction": "LONG", "vol": "COMPRESSION", "r_mult": -1.0}       # never filled: ignored
    s = h.vol_shadow(book)
    assert s["bands"]["COMPRESSION"]["n"] == 60 and s["ready"] and s["verdict"] == "AGREES"
    assert s["rest_avg_r"] == 0.05
    assert not h.vol_shadow({})["ready"]


# ── GRAM, Dec 2026: a partly filled entry kept resting after its trade ended ──

def entry_order(coin, oid, status="filled"):
    return {"known": True, "status": status, "oid": oid, "coin": coin}


def _gram(**kw):
    return {"signal_id": "g", "coin": "GRAM", "direction": "SHORT", "state": "open", "placed_ms": 0,
            "filled_ms": 0, "cloid": "g:open", "oid": 632888567464, "size": 42.0, **kw}


class FlatIO(FakeIO):
    """confirm_flat answers from a queue (True = flat after the close)."""
    def __init__(self, flat=(True,), **kw):
        super().__init__(**kw)
        self.flat = list(flat)
        self.closes = []

    def close(self, coin, cloid):
        self.closes.append(cloid)
        return super().close(coin, cloid)

    def confirm_flat(self, coin):
        self.calls.append(("confirm_flat", coin))
        return self.flat.pop(0) if self.flat else True


def test_time_limit_close_cancels_the_resting_rest_of_the_entry_first():
    book = {"g": _gram()}
    io = FlatIO(positions=[{"coin": "GRAM", "size": 28}], status={"g": "OPEN"},
                orders={"g:open": entry_order("GRAM", 632888567464, "open")})
    h.step(book, [], io=io, now_ms=7 * 24 * H, conf=CONF)
    assert io.calls.index(("cancel", "GRAM", 632888567464)) < io.calls.index(("close", "GRAM"))
    assert book["g"]["state"] == "closed" and book["g"]["entry_rest_cancelled"] is True


def test_a_fully_filled_entry_is_not_cancelled():
    book = {"g": _gram()}
    io = FlatIO(positions=[{"coin": "GRAM", "size": 42}], status={"g": "OPEN"},
                orders={"g:open": entry_order("GRAM", 632888567464)})
    h.step(book, [], io=io, now_ms=7 * 24 * H, conf=CONF)
    assert not [c for c in io.calls if c[0] == "cancel"] and book["g"]["state"] == "closed"


def test_stop_or_target_close_also_cancels_the_entry_rest():
    book = {"g": _gram()}
    io = FlatIO(positions=[], status={"g": "OPEN"},
                orders={"g:open": entry_order("GRAM", 632888567464, "open")})
    h.step(book, [], io=io, now_ms=H, conf=CONF)
    assert ("cancel", "GRAM", 632888567464) in io.calls and book["g"]["state"] == "closed"


def test_partial_market_close_keeps_stop_and_record_then_retries_with_a_new_id():
    book = {"g": _gram()}
    io = FlatIO(flat=[False, True], positions=[{"coin": "GRAM", "size": 42}], status={"g": "OPEN"},
                orders={"g:open": entry_order("GRAM", 632888567464)})
    out = h.step(book, [], io=io, now_ms=7 * 24 * H, conf=CONF)
    assert book["g"]["state"] == "open" and ("cancel_exits", "GRAM") not in io.calls
    assert any("left part of the position open" in e["error"] for e in out["errors"])
    h.step(book, [], io=io, now_ms=7 * 24 * H + 60_000, conf=CONF)
    assert io.closes == ["g:close", "g:close1"]
    assert book["g"]["state"] == "closed" and ("cancel_exits", "GRAM") in io.calls


def test_cancel_entry_rest_uses_the_record_oid_when_the_lookup_fails():
    io = FakeIO(orders={632888567464: entry_order("GRAM", 632888567464, "open")})
    assert h.cancel_entry_rest(_gram(), io) is True and ("cancel", "GRAM", 632888567464) in io.calls
    assert h.cancel_entry_rest(_gram(oid=None), FakeIO()) is False


class RejectedCancelIO(FlatIO):
    def cancel(self, coin, oid):
        self.calls.append(("cancel", coin, oid))
        return {"status": "ok", "response": {"type": "cancel", "data": {"statuses": [{"error": "rejected"}]}}}


def test_rejected_cancel_even_with_flat_position_does_not_retire_or_cancel_protection():
    book = {"g": _gram(entry_rest_cancelled=True)}
    io = RejectedCancelIO(positions=[], orders={"g:open": entry_order("GRAM", 632888567464, "open")})
    out = h.step(book, [], io=io, now_ms=H, conf=CONF)
    assert not out["closed"] and book["g"]["state"] == "open"
    assert book["g"]["entry_cleanup_pending"] and not book["g"].get("entry_rest_cancelled")
    assert ("cancel_exits", "GRAM") not in io.calls and out["errors"]
    # A later verified cancellation permits the normal retirement.
    io2 = FlatIO(positions=[], orders={"g:open": entry_order("GRAM", 632888567464, "open")})
    h.step(book, [], io=io2, now_ms=H + 60_000, conf=CONF)
    assert book["g"]["state"] == "closed" and not book["g"].get("entry_cleanup_pending")


def test_time_close_remains_reduce_only_intent_but_keeps_active_record_on_cancel_rejection():
    book = {"g": _gram()}
    io = RejectedCancelIO(positions=[{"coin": "GRAM", "size": 28}],
                          orders={"g:open": entry_order("GRAM", 632888567464, "open")})
    out = h.step(book, [], io=io, now_ms=7 * 24 * H, conf=CONF)
    assert ("close", "GRAM") in io.calls and ("cancel_exits", "GRAM") not in io.calls
    assert book["g"]["close_tries"] == 1 and book["g"]["entry_cleanup_pending"]
    assert book["g"]["state"] == "open" and not out["closed"]


def test_pending_expiry_does_not_retire_when_entry_cancel_rejected():
    book = {"g": {**_gram(), "state": "pending"}}
    io = RejectedCancelIO(positions=[], orders={"g:open": entry_order("GRAM", 632888567464, "open")})
    out = h.step(book, [], io=io, now_ms=24 * H, conf=CONF)
    assert book["g"]["state"] == "pending" and not out["closed"] and out["errors"]


def test_cancel_ack_without_terminal_confirmation_is_not_success():
    class AckOnly(FakeIO):
        def cancel(self, coin, oid):
            return {"status": "ok", "response": {"type": "cancel", "data": {"statuses": ["success"]}}}
    r = _gram()
    io = AckOnly(orders={"g:open": entry_order("GRAM", 632888567464, "open")})
    assert not h.cancel_entry_rest(r, io) and not r.get("entry_rest_cancelled")
    # Even an unknownOid is not affirmative proof for a previously known order.
    io.orders["g:open"] = {"known": False}
    assert not h.cancel_entry_rest(r, io)


def test_cancel_lookup_wrong_identity_does_not_cancel_unrelated_order():
    r = _gram()
    io = FakeIO(orders={"g:open": entry_order("OTHER", 632888567464, "open")})
    assert not h.cancel_entry_rest(r, io) and not io.calls
    io = FakeIO(orders={"g:open": entry_order("GRAM", 1, "open")})
    assert not h.cancel_entry_rest(r, io) and not io.calls


def test_cancel_races_fill_requires_fresh_flat_read(monkeypatch):
    # First position read says flat but entry fills before cancellation.
    monkeypatch.setenv("HL_1D_SAFETY_GUARD", "1")
    class FilledDuringCancel(FlatIO):
        def cancel(self, coin, oid):
            self.calls.append(("cancel", coin, oid))
            self.orders["g:open"]["status"] = "filled"
            return {"status": "ok", "response": {"type": "cancel", "data": {"statuses": [{"error": "already filled"}]}}}
    book = {"g": _gram()}
    io = FilledDuringCancel(flat=(True, False), positions=[],
                            orders={"g:open": entry_order("GRAM", 632888567464, "open")})
    out = h.step(book, [], io=io, now_ms=H, conf=CONF)
    assert book["g"]["state"] == "open" and not book["g"].get("entry_rest_cancelled")
    assert ("cancel_exits", "GRAM") not in io.calls and not out["closed"]
    assert io.calls.count(("confirm_flat", "GRAM")) == 2


def test_full_shock_exit_does_not_retire_when_entry_cancel_rejected(monkeypatch):
    monkeypatch.setenv("HL_1D_SHOCK_EXIT", "full")
    class ShockRejected(ShockIO):
        def cancel(self, coin, oid):
            return {"status": "ok", "response": {"type": "cancel", "data": {"statuses": [{"error": "rejected"}]}}}
    io = ShockRejected(DROP, positions=[{"coin": "SOL", "size": 2.0}],
                       orders={"s1:open": entry_order("SOL", 7, "open")})
    book = _open_long(cloid="s1:open", oid=7)
    out = h.step(book, [], io=io, now_ms=6 * H + 5, conf=CONF)
    assert ("reduce", "SOL", 2.0) in io.calls and ("cancel_exits", "SOL") not in io.calls
    assert book["s1"]["state"] == "open" and book["s1"]["entry_cleanup_pending"] and not out["closed"]


def test_record_and_stats_leave_out_a_trade_cut_back_to_size():
    book = {"ok": {"coin": "SOL", "state": "closed", "filled_ms": 1, "closed_ms": 2, "pnl_usd": -5.0, "r_mult": -0.5},
            "gram": {"coin": "GRAM", "state": "closed", "filled_ms": 1, "closed_ms": 3, "pnl_usd": 74.48,
                     "r_mult": 6.53, "reduced_to_record": {"excess": 660, "outcome": "filled"}},
            "open": {"coin": "ETH", "state": "open", "filled_ms": 1}}
    rec = h.record(book)
    assert rec["closed"] == 1 and rec["pnl_usd"] == -5.0 and rec["avg_r"] == -0.5 and rec["wins"] == 0
    assert rec["oversized_excluded"] == 1 and rec["traded"] == 3 and rec["open"] == 1
    assert "1 oversized trade left out (cut back to size)" in h.record_line(rec)
    st = h.stats(book)
    assert st["closed"] == 1 and st["oversized_excluded"] == 1 and st["best_usd"] == -5.0
    assert [c["coin"] for c in st["by_coin"]] == ["SOL"]
    clean = h.record({"ok": book["ok"]})
    assert clean["oversized_excluded"] == 0 and "oversized" not in h.record_line(clean)
