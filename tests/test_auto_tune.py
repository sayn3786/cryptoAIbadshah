"""Auto-tune: the judge, the testnet-first state machine, the bot reading the
tuned settings, and the endpoints. Deterministic; no network."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
sys.path.insert(0, os.path.dirname(__file__))

import auto_tune as at                                               # noqa: E402
import hl_1d as h                                                    # noqa: E402
from test_hl_1d import CONF, FakeIO, pick, entry_order                            # noqa: E402

D, H = at.DAY_MS, at.HOUR_MS
T0 = 20_000 * D                                                      # a daily close


def _pair(param, cand, cur, ok=True, gain=0.05):
    half = {"candidate": {"n": 300, "avg_r": 0.1, "total_r": 30}, "current": {"n": 300, "avg_r": 0.05, "total_r": 15},
            "t": 3.5, "ok": ok}
    return {"param": param, "candidate": cand, "current": cur, "pass": ok, "gain": gain,
            "halves": {"older": half, "recent": half}}


VERDICT = {"pairs": [_pair("hold_days", 10, 7), _pair("reentry_gap_h", 72, 48, gain=0.04),
                     _pair("shock", "off", "half15", ok=False)], "n_signals": 1500}


def _fresh(when, *, baseline=7, ok=True):
    return {"received_ms": when, "pairs": [_pair("hold_days", 10, baseline, ok=ok)]}


def _book(n, r, start_ms):
    return {f"t{k}": {"r_mult": r, "filled_ms": start_ms + k * H, "state": "closed"} for k in range(n)}


# ── judge on synthetic events ───────────────────────────────────────────────
def _ev(sym, day, r_by_walk, d="SHORT"):
    ts = day * D
    walks = {k: {"result": "target", "r": r_by_walk.get(k, r_by_walk["base"]), "bars": 10} for k in at.WALKS}
    return {"symbol": sym, "ts": ts, "direction": d, "strength": 70, "walks": walks,
            "end": {k: ts + D + 10 * at.M15 for k in at.WALKS}}


def test_judge_passes_only_a_clear_winner_in_both_halves():
    import random
    rnd = random.Random(1)
    evs = []
    for day in range(400):
        for c in range(6):
            base = rnd.gauss(0.05, 0.6)
            evs.append(_ev(f"C{c}", day * 3, {"base": base, "hold10": base + 0.25, "hold5": base, "noshock": base}))
    res = at.judge(evs)
    by = {(p["param"], p["candidate"], p["current"]): p for p in res["pairs"]}
    assert by[("hold_days", 10, 7)]["pass"] is True
    assert by[("hold_days", 5, 7)]["pass"] is False and by[("shock", "off", "half15")]["pass"] is False
    assert by[("hold_days", 7, 10)]["pass"] is False


def test_book_judges_the_reentry_gap_at_the_daily_close():
    evs = [_ev("A", 10, {"base": 1.0}), _ev("A", 11, {"base": 1.0})]       # day 11 is 24h after day 10 closed
    assert len(at.book(evs, "base", 48)) == 1 and len(at.book(evs, "base", 12)) == 2


# ── state machine ───────────────────────────────────────────────────────────
def test_nothing_applies_while_switched_off():
    st = at.empty_state()
    acts = at.on_verdict(st, VERDICT, T0, enabled=False)
    assert acts[0]["kind"] == "would_apply" and at.settings(st, "testnet")["hold_days"] == 7


def test_testnet_takes_the_best_pass_once_a_month_and_mainnet_waits():
    st = at.empty_state()
    acts = at.on_verdict(st, VERDICT, T0, enabled=True)
    assert acts[0]["kind"] == "testnet_applied" and at.settings(st, "testnet")["hold_days"] == 10
    assert at.settings(st, "mainnet")["hold_days"] == 7                     # mainnet untouched
    again = {"pairs": [_pair("reentry_gap_h", 72, 48)]}
    assert at.on_verdict(st, again, T0 + 10 * D, enabled=True)[0]["kind"] == "cooldown"


def test_promotion_after_14_good_days_at_the_next_weekly_close():
    st = at.empty_state()
    at.on_verdict(st, VERDICT, T0, enabled=True)
    books = {"testnet": {**_book(30, 0.05, T0 - 40 * D), **{f"n{k}": v for k, v in _book(8, 0.1, T0 + D).items()}},
             "mainnet": {}}
    v2 = _fresh(T0 + 15 * D)
    assert not at.tick(st, books, {}, _fresh(T0 + 10 * D), T0 + 10 * D, enabled=True, mainnet_allowed=True)   # too early
    acts = at.tick(st, books, {}, v2, T0 + 15 * D, enabled=True, mainnet_allowed=True)
    assert acts[0]["kind"] == "mainnet_scheduled"
    when = st["pending"]["eligible_ms"]
    assert when > T0 + 15 * D and ((when // D) - 4) % 7 == 0               # a Monday 00:00 UTC (or a month start)
    assert not at.tick(st, books, {}, v2, when - H, enabled=True, mainnet_allowed=True)
    acts = at.tick(st, books, {}, v2, when + H, enabled=True, mainnet_allowed=True)
    assert acts[-1]["kind"] == "mainnet_applied" and at.settings(st, "mainnet")["hold_days"] == 10


def test_mainnet_locked_without_its_switch_is_announced_once():
    st = at.empty_state()
    at.on_verdict(st, VERDICT, T0, enabled=True)
    books = {"testnet": _book(8, 0.1, T0 + D), "mainnet": {}}
    v2 = _fresh(T0 + 15 * D)
    at.tick(st, books, {}, v2, T0 + 15 * D, enabled=True, mainnet_allowed=False)
    when = st["pending"]["eligible_ms"]
    a1 = at.tick(st, books, {}, v2, when + H, enabled=True, mainnet_allowed=False)
    a2 = at.tick(st, books, {}, v2, when + 2 * H, enabled=True, mainnet_allowed=False)
    assert [a["kind"] for a in a1] == ["mainnet_locked"] and not a2
    assert at.settings(st, "mainnet")["hold_days"] == 7


def _queued_promotion():
    st = at.empty_state()
    at.on_verdict(st, VERDICT, T0, enabled=True)
    books = {"testnet": {**_book(30, 0.2, T0 - 40 * D),
                        **{f"n{k}": v for k, v in _book(8, 0.2, T0 + D).items()}}, "mainnet": {}}
    v2 = _fresh(T0 + 15 * D)
    assert [a["kind"] for a in at.tick(st, books, {}, v2, T0 + 15 * D, enabled=True,
                                       mainnet_allowed=False)] == ["mainnet_scheduled"]
    when = st["pending"]["eligible_ms"]
    assert [a["kind"] for a in at.tick(st, books, {}, v2, when + H, enabled=True,
                                       mainnet_allowed=False)] == ["mainnet_locked"]
    return st, books, when


@pytest.mark.parametrize("case", ["no_pass", "missing", "expired", "future", "malformed", "weaker_testnet",
                                  "changed_baseline", "different_trial", "missing_queued_baseline"])
def test_queued_promotion_cannot_apply_without_current_evidence(case):
    st, books, when = _queued_promotion()
    now = when + 2 * H
    verdict = _fresh(when)
    if case == "no_pass":
        verdict = _fresh(when, ok=False)
    elif case == "missing":
        verdict = {}
    elif case == "expired":
        verdict = _fresh(now - at.PROMOTE_VERDICT_MAX_AGE_D * D - 1)
    elif case == "future":
        verdict = _fresh(now + 1)
    elif case == "malformed":
        verdict["pairs"] = [None, {"pass": True}]
    elif case == "weaker_testnet":
        # Weak enough to fail promotion, not enough to trip rollback.
        for k, row in books["testnet"].items():
            if k.startswith("n"):
                row["r_mult"] = 0.1
    elif case == "changed_baseline":
        st["active"]["mainnet"]["hold_days"] = 5
        verdict = _fresh(when, baseline=5)
    elif case == "different_trial":
        st["changes"].append({**st["changes"][-1], "at_ms": T0 + D})
    elif case == "missing_queued_baseline":
        del st["pending"]["from"]
    before = dict(st["active"]["mainnet"])
    acts = at.tick(st, books, {}, verdict, now, enabled=True, mainnet_allowed=True)
    assert [a["kind"] for a in acts] == ["mainnet_canceled"]
    assert st["pending"] is None and st["active"]["mainnet"] == before
    assert not any(c["net"] == "mainnet" for c in st["changes"])


def test_locked_promotion_can_apply_if_evidence_is_still_current():
    st, books, when = _queued_promotion()
    acts = at.tick(st, books, {}, _fresh(when + H), when + 2 * H, enabled=True, mainnet_allowed=True)
    assert [a["kind"] for a in acts] == ["mainnet_applied"]
    assert at.settings(st, "mainnet")["hold_days"] == 10 and st["pending"] is None


def test_no_promotion_when_testnet_live_is_worse():
    st = at.empty_state()
    at.on_verdict(st, VERDICT, T0, enabled=True)
    books = {"testnet": {**_book(30, 0.2, T0 - 40 * D), **{f"n{k}": v for k, v in _book(8, 0.0, T0 + D).items()}}}
    assert not at.tick(st, books, {}, _fresh(T0 + 15 * D), T0 + 15 * D, enabled=True,
                       mainnet_allowed=True)


def test_revert_on_drift_or_bad_live_results():
    st = at.empty_state()
    at.on_verdict(st, VERDICT, T0, enabled=True)
    acts = at.tick(st, {"testnet": {}}, {"testnet": True}, {}, T0 + D, enabled=True, mainnet_allowed=False)
    assert acts[0]["kind"] == "reverted" and at.settings(st, "testnet")["hold_days"] == 7
    st = at.empty_state()
    at.on_verdict(st, VERDICT, T0, enabled=True)
    books = {"testnet": {**_book(30, 0.1, T0 - 40 * D), **{f"n{k}": v for k, v in _book(12, -0.3, T0 + D).items()}}}
    acts = at.tick(st, books, {}, {}, T0 + 5 * D, enabled=True, mainnet_allowed=False)
    assert acts[0]["kind"] == "reverted"


def test_only_menu_values_can_ever_apply():
    st = at.empty_state()
    bad = {"pairs": [_pair("hold_days", 30, 7), _pair("leverage", 20, 5)]}
    assert at.on_verdict(st, bad, T0, enabled=True)[0]["kind"] == "no_change"


# ── the bot reads the tuned settings ────────────────────────────────────────
def test_step_uses_tuned_hold_and_reentry_gap():
    st = at.empty_state()
    st["active"]["testnet"] = {"hold_days": 5, "reentry_gap_h": 24}
    conf = at.apply_to_conf(CONF, st, "testnet")
    book = {"s0": {"signal_id": "s0", "symbol": "SOL", "coin": "SOL", "direction": "LONG", "state": "open",
                   "placed_ms": T0 - 5 * D - H, "filled_ms": T0 - 5 * D - H, "size": 2.0, "sz_decimals": 2,
                   "tps": [105, 110, 115], "entry": 100.0, "sl": 90.0, "tps_ok": True, "tp_tries": {},
                   "cloid": "s0:open", "oid": 7}}
    io = FakeIO(positions=[{"coin": "SOL", "side": "long", "size": 2.0, "entry_px": 100}], mids={"SOL": 100.5},
                orders={"s0:open": entry_order("SOL", 7)})
    h.step(book, [], io=io, now_ms=T0, conf=conf)
    assert book["s0"]["state"] == "closed" and "held 5 days" in book["s0"]["reason"]
    prev = {"old": {"coin": "SOL", "direction": "LONG", "state": "closed", "closed_ms": T0 - 30 * H, "filled_ms": 1,
                    "signal_id": "old"}}
    out = h.step(dict(prev), [pick()], io=FakeIO(mids={"SOL": 100.5}), now_ms=T0 + 6 * 60_000, conf=conf)
    assert out["placed"]                                                     # 30h > the tuned 24h gap
    out = h.step(dict(prev), [pick()], io=FakeIO(mids={"SOL": 100.5}), now_ms=T0 + 6 * 60_000, conf=CONF)
    assert out["skipped"]["SOL"] == "RECENTLY_CLOSED"                        # the live 48h without tuning


def test_defaults_match_live_when_nothing_changed():
    s = at.settings(None, "mainnet")
    assert s == {"reentry_gap_h": 48, "hold_days": 7, "shock": "half15"}


# ── endpoints ───────────────────────────────────────────────────────────────
@pytest.fixture
def client(monkeypatch):
    pytest.importorskip("flask")
    import app
    import kv
    store = {}
    monkeypatch.setattr(kv, "get_value", lambda k: store.get(k))
    monkeypatch.setattr(kv, "get_strict", lambda k: store.get(k))
    monkeypatch.setattr(kv, "set_value", lambda k, v, ttl_seconds=0: store.__setitem__(k, v) or True)
    monkeypatch.setenv("CRON_SECRET", "s3cret")
    said = []
    monkeypatch.setattr(app, "_scalp_private", lambda t, *a, **k: said.append(t))
    return app, app.app.test_client(), store, said


HDR = {"x-cron-secret": "s3cret"}


def test_verdict_endpoint_needs_the_server_token_and_applies_testnet_only(client, monkeypatch):
    app, c, store, said = client
    assert c.post("/api/hl/autotune/verdict", json=VERDICT).status_code == 401
    monkeypatch.delenv("HL_AUTO_TUNE", raising=False)
    j = c.post("/api/hl/autotune/verdict", json=VERDICT, headers=HDR).get_json()
    assert j["settings"]["testnet"]["hold_days"] == 7 and j["actions"][0]["kind"] == "would_apply"
    monkeypatch.setenv("HL_AUTO_TUNE", "1")
    j = c.post("/api/hl/autotune/verdict", json=VERDICT, headers=HDR).get_json()
    assert j["settings"]["testnet"]["hold_days"] == 10 and j["settings"]["mainnet"]["hold_days"] == 7
    assert any("TESTNET now uses" in t for t in said)
    v = c.get("/api/hl/autotune", headers=HDR).get_json()
    assert v["enabled"] and not v["mainnet_allowed"] and v["settings"]["testnet"]["hold_days"] == 10


def test_daily_check_cancels_pending_when_shared_verdict_read_fails(client, monkeypatch):
    import kv

    app, _, store, said = client
    st, books, when = _queued_promotion()
    store[app.AUTOTUNE_STATE] = json.dumps(st)
    store[app.AUTOTUNE_VERDICT] = json.dumps(_fresh(when))
    monkeypatch.setattr(app, "_autotune_inputs", lambda: (books, {}))
    monkeypatch.setattr(kv, "claim_once", lambda *a, **k: True)
    monkeypatch.setenv("HL_AUTO_TUNE_MAINNET", "1")

    def strict(key):
        if key == app.AUTOTUNE_VERDICT:
            raise TimeoutError("shared verdict unavailable")
        return store.get(key)

    monkeypatch.setattr(kv, "get_strict", strict)
    app._autotune_daily(when + 15 * 60_000)
    saved = json.loads(store[app.AUTOTUNE_STATE])
    assert at.settings(saved, "mainnet")["hold_days"] == 7 and saved["pending"] is None
    assert any("queued change canceled" in line for line in said)


def test_posted_verdict_that_did_not_persist_cannot_promote(client, monkeypatch):
    import kv

    app, http, store, _ = client
    st, books, when = _queued_promotion()
    store[app.AUTOTUNE_STATE] = json.dumps(st)
    store[app.AUTOTUNE_VERDICT] = json.dumps(_fresh(when))
    monkeypatch.setattr(app, "_autotune_inputs", lambda: (books, {}))
    monkeypatch.setattr(app.time, "time", lambda: (when + H) / 1000)
    monkeypatch.setenv("HL_AUTO_TUNE", "1")
    monkeypatch.setenv("HL_AUTO_TUNE_MAINNET", "1")

    def write(key, value, **_kwargs):
        if key == app.AUTOTUNE_VERDICT:
            return False
        store[key] = value
        return True

    monkeypatch.setattr(kv, "set_value", write)
    result = http.post("/api/hl/autotune/verdict", json=_fresh(when + H, ok=False), headers=HDR).get_json()
    assert any(a["kind"] == "mainnet_canceled" for a in result["actions"])
    assert result["settings"]["mainnet"]["hold_days"] == 7


def test_unchanged_settings_leave_the_env_in_charge():
    assert at.apply_to_conf(CONF, at.empty_state(), "testnet") == CONF
    st = at.empty_state()
    st["active"]["testnet"] = {"shock": "off"}
    c = at.apply_to_conf(CONF, st, "testnet")
    assert c["shock_mode"] == "off" and "hold_ms" not in c and "reentry_gap_h" not in c
    assert at.apply_to_conf(CONF, st, "mainnet") == CONF
