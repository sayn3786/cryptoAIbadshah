"""Offline pilot admission tests. No exchange, Redis or database connections."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path
import sys
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
import scalp_observation_pilot as pilot
from kv import claim_durable as real_durable_claim


@pytest.fixture
def configured(monkeypatch):
    import hl_account
    import deploy_context
    import kv
    now = datetime(2026, 11, 29, 10, tzinfo=timezone.utc)
    address = "0x" + "A" * 40
    monkeypatch.setattr(hl_account, "account_address", lambda: address)
    monkeypatch.setattr(hl_account, "_env", lambda: "testnet")
    monkeypatch.setattr(hl_account, "scope_tag", lambda: "")
    monkeypatch.setattr(deploy_context, "environment", lambda: "research")
    claim = Mock(return_value=True)
    monkeypatch.setattr(kv, "claim_durable", claim)
    scope = pilot.PilotScope("research", hashlib.sha256(address.lower().encode()).hexdigest(),
                             "BTC", 123, now, now + timedelta(hours=1))
    return scope, now, dict(configured=True, address=address.lower(), env="testnet"), claim


@pytest.mark.parametrize("change", [dict(slot_ms=True), dict(symbol="bad!"),
    dict(account_hash="bad"), dict(environment="unknown"), dict(ends_at=None)])
def test_scope_rejects_invalid_configuration(configured, change):
    scope, *_ = configured
    with pytest.raises(ValueError):
        pilot.PilotScope(**(vars(scope) | change))


def test_window_and_claim_identity(configured):
    scope, now, *_ = configured
    for start, end in [(now.replace(tzinfo=None), now), (now, now),
                       (now, now + timedelta(hours=1, seconds=1))]:
        with pytest.raises(ValueError, match="INVALID_PILOT_WINDOW"):
            pilot.PilotScope(**(vars(scope) | dict(starts_at=start, ends_at=end)))
    shifted = pilot.PilotScope(**(vars(scope) | dict(
        starts_at=now + timedelta(minutes=5), ends_at=now + timedelta(minutes=10))))
    assert shifted.claim_key == scope.claim_key


@pytest.mark.parametrize("failure", [None, "duplicate", "redis", "account", "network",
                                     "environment", "symbol", "slot", "expiry", "late_claim"])
def test_admission_preserves_market_path(configured, monkeypatch, failure):
    scope, now, acct, claim = configured
    setup = dict(symbol="BTC", slot_ms=123)
    engine, report = Mock(), Mock()
    clock = Mock(return_value=now)
    import hl_account
    import deploy_context
    if failure == "duplicate": claim.return_value = False
    if failure == "redis": claim.side_effect = TimeoutError("private")
    if failure == "account": acct["address"] = "0x" + "b" * 40
    if failure == "network": monkeypatch.setattr(hl_account, "_env", lambda: "mainnet")
    if failure == "environment": monkeypatch.setattr(deploy_context, "environment", lambda: "preview")
    if failure == "symbol": setup["symbol"] = "ETH"
    if failure == "slot": setup["slot_ms"] = 124
    if failure == "expiry": clock.return_value = scope.ends_at
    if failure == "late_claim": clock.side_effect = [now, scope.ends_at]
    caller = pilot.PilotCaller(scope=scope, engine=engine, report=report, clock=clock)
    engine.begin.assert_not_called()
    market = Mock(return_value=object())
    result = caller.run_market(market, setup, acct=acct, orders=["original"])
    assert result is market.return_value
    market.assert_called_once()
    assert market.call_args.kwargs["orders"] == ["original"]
    assert ("observation_capture" in market.call_args.kwargs) is (failure is None)
    engine.begin.assert_not_called()
    status = report.call_args.args[0]
    assert status["flush_status"] == "NOT_RUN"
    assert "private" not in str(status)
    assert claim.call_count == (1 if failure in (None, "duplicate", "redis", "late_claim") else 0)
    if claim.called:
        claim.assert_called_once_with(scope.claim_key, ttl_seconds=172800)


@pytest.mark.parametrize("workflow_raises", [False, True])
@pytest.mark.parametrize("flush_raises", [False, True])
def test_transaction_and_report_follow_protection(configured, monkeypatch, workflow_raises, flush_raises):
    scope, now, acct, _ = configured
    import scalp_order_observation
    events, order = [{"phase": "INTENT"}, {"phase": "RESPONSE"}], []
    def wrappers(**kw):
        return lambda: [kw["sink"](e) for e in events]
    monkeypatch.setattr(scalp_order_observation, "order_wrappers", wrappers)
    connection = object()
    @contextmanager
    def begin():
        assert order == ["orders", "protection"]
        order.append("begin")
        yield connection
        if flush_raises:
            raise RuntimeError("ambiguous commit")
        order.append("commit")
    engine = Mock()
    engine.begin = Mock(side_effect=begin)
    persisted = Mock()
    monkeypatch.setattr(pilot, "persist", persisted)
    reports = []
    def report(status):
        order.append("report")
        reports.append(status)
        raise RuntimeError("report failure")
    caller = pilot.PilotCaller(scope=scope, engine=engine, report=report, clock=lambda: now)
    def market(setup, *, observation_capture, **kw):
        def workflow(wrapper):
            order.append("orders")
            wrapper()
            order.append("protection")
            if workflow_raises:
                raise TimeoutError("original workflow")
            return "original result"
        return observation_capture.run(workflow, account_state=kw["acct"])
    if workflow_raises:
        with pytest.raises(TimeoutError, match="original workflow"):
            caller.run_market(market, dict(symbol="BTC", slot_ms=123), acct=acct)
    else:
        assert caller.run_market(market, dict(symbol="BTC", slot_ms=123), acct=acct) == "original result"
    assert reports == [dict(admission="CLAIMED", event_count=2,
                            flush_status="FAILED" if flush_raises else "FLUSHED")]
    assert caller.scan_status([], [], [], {}, {}) == dict(stage="MARKET_CALLED", **reports[0])
    assert order[-1] == "report"
    assert persisted.call_count == 2
    assert [call.args for call in persisted.call_args_list] == [(e, connection) for e in events]
    engine.begin.assert_called_once()


def test_two_callers_share_one_durable_admission(configured):
    scope, now, acct, claim = configured
    claim.side_effect = [True, False]
    market = Mock()
    for _ in range(2):
        caller = pilot.PilotCaller(scope=scope, engine=Mock(), clock=lambda: now)
        caller.run_market(market, dict(symbol="BTC", slot_ms=123), acct=acct)
    assert "observation_capture" in market.call_args_list[0].kwargs
    assert "observation_capture" not in market.call_args_list[1].kwargs
    assert market.call_count == 2  # Observation admission never becomes a trading gate.


def test_scope_change_during_claim_suppresses_capture(configured, monkeypatch):
    scope, now, acct, claim = configured
    import hl_account
    def claim_then_change(*args, **kwargs):
        monkeypatch.setattr(hl_account, "account_address", lambda: "0x" + "b" * 40)
        return True
    claim.side_effect = claim_then_change
    report, market = Mock(), Mock(return_value=42)
    caller = pilot.PilotCaller(scope=scope, engine=Mock(), clock=lambda: now, report=report)
    assert caller.run_market(market, dict(symbol="BTC", slot_ms=123), acct=acct) == 42
    assert "observation_capture" not in market.call_args.kwargs
    assert report.call_args.args[0]["admission"] == "SCOPE_CHANGED"


@pytest.mark.parametrize("observer", ["observation_capture", "observation_order_functions"])
def test_conflicting_observers_rejected_before_workflow(configured, observer):
    scope, now, acct, claim = configured
    caller = pilot.PilotCaller(scope=scope, engine=Mock(), clock=lambda: now)
    market = Mock()
    with pytest.raises(ValueError, match="PILOT_OBSERVER_CONFLICT"):
        caller.run_market(market, dict(symbol="BTC", slot_ms=123), acct=acct, **{observer: None})
    market.assert_not_called()
    claim.assert_not_called()


def test_unavailable_durable_store_never_uses_local_fallback(configured, monkeypatch):
    scope, now, acct, _ = configured
    import kv
    monkeypatch.setattr(kv, "claim_durable", real_durable_claim)
    monkeypatch.setattr(kv, "kv_enabled", lambda: False)
    fallback = Mock()
    monkeypatch.setattr(kv, "_file_claim", fallback)
    report, market = Mock(), Mock(return_value=42)
    caller = pilot.PilotCaller(scope=scope, engine=Mock(), clock=lambda: now, report=report)
    assert caller.run_market(market, dict(symbol="BTC", slot_ms=123), acct=acct) == 42
    assert "observation_capture" not in market.call_args.kwargs
    assert report.call_args.args[0]["admission"] == "ADMISSION_FAILED"
    fallback.assert_not_called()


@pytest.mark.parametrize("context", [":1d-testnet", ":1d-mainnet"])
@pytest.mark.parametrize("during_claim", [False, True])
@pytest.mark.parametrize("workflow_raises", [False, True])
def test_account_context_excludes_capture_without_changing_workflow(
        configured, monkeypatch, context, during_claim, workflow_raises):
    scope, now, acct, claim = configured
    import hl_account
    if during_claim:
        def change_context(*args, **kwargs):
            monkeypatch.setattr(hl_account, "scope_tag", lambda: context)
            return True
        claim.side_effect = change_context
    else:
        monkeypatch.setattr(hl_account, "scope_tag", lambda: context)
    engine, report = Mock(), Mock()
    caller = pilot.PilotCaller(scope=scope, engine=engine, report=report, clock=lambda: now)
    setup, orders, result = dict(symbol="BTC", slot_ms=123), ["original"], object()
    error = TimeoutError("original market failure")
    market = Mock(side_effect=error) if workflow_raises else Mock(return_value=result)
    if workflow_raises:
        with pytest.raises(TimeoutError) as raised:
            caller.run_market(market, setup, acct=acct, orders=orders)
        assert raised.value is error
    else:
        assert caller.run_market(market, setup, acct=acct, orders=orders) is result
    market.assert_called_once_with(setup, acct=acct, orders=orders)
    assert claim.call_count == int(during_claim)
    engine.begin.assert_not_called()
    assert report.call_args.args[0] == dict(
        admission="SCOPE_CHANGED" if during_claim else "OUT_OF_SCOPE",
        flush_status="NOT_RUN", event_count=0)


@pytest.mark.parametrize("stage", [
    "SYMBOL_SKIPPED", "NO_MATCHING_SETUP", "SESSION_OR_LEAN_FILTER",
    "SIGNAL_NOT_CLAIMED", "ENTRY_REJECTED", "EXISTING_POSITION",
    "RUNNER_ERROR", "RUNNER_SKIPPED", "NO_MARKET_CALLBACK"])
def test_scan_diagnostics_are_scoped_and_read_only(configured, stage):
    scope, now, acct, claim = configured
    caller = pilot.PilotCaller(scope=scope, engine=Mock(), clock=lambda: now)
    target = dict(symbol="BTC", slot_ms=123)
    found = [target] if stage != "NO_MATCHING_SETUP" else [dict(target, slot_ms=456)]
    filtered = [] if stage == "SESSION_OR_LEAN_FILTER" else found
    new = [] if stage == "SIGNAL_NOT_CLAIMED" else filtered
    skipped = {"BTC": "private"} if stage == "SYMBOL_SKIPPED" else {}
    decision = {"ENTRY_REJECTED": "rejected", "EXISTING_POSITION": "managed"}.get(stage)
    hl = dict(ran=stage != "RUNNER_SKIPPED", ok=stage != "RUNNER_ERROR",
              decisions=[dict(symbol="BTC", decision=decision, reason="private")])
    assert caller.scan_status(found, filtered, new, skipped, hl) == {"stage": stage}
    claim.assert_not_called()


@pytest.mark.parametrize("duplicate", [True, False])
def test_target_diagnostics_survive_unrelated_market_calls(configured, duplicate):
    scope, now, acct, claim = configured
    caller = pilot.PilotCaller(scope=scope, engine=Mock(), clock=lambda: now)
    if duplicate:
        claim.return_value = False
    else:
        claim.side_effect = RuntimeError("private")
    market = Mock(return_value=1234)
    for symbol in ("BTC", "ETH"):
        assert caller.run_market(market, dict(symbol=symbol, slot_ms=123), acct=acct) == 1234
    assert caller.scan_status([], [], [], {}, {}) == dict(
        stage="MARKET_CALLED", admission="DUPLICATE" if duplicate else "ADMISSION_FAILED",
        event_count=0, flush_status="NOT_RUN")
    assert market.call_count == 2 and claim.call_count == 1
