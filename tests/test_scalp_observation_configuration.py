"""Offline scheduler configuration: inactive defaults must not touch storage."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from unittest.mock import Mock
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
import scalp_observation_pilot as pilot


@pytest.fixture
def config(monkeypatch):
    import db
    now = datetime(2026, 12, 7, 13, 1, tzinfo=timezone.utc)
    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now
    monkeypatch.setattr(pilot, "datetime", FrozenDatetime)
    start = now.replace(minute=now.minute // 15 * 15, second=0, microsecond=0)
    value = dict(collection_enabled=True, activation_approved=True, scheduled=True,
        operator='synthetic-operator', approval_reference='synthetic-approval',
        environment='production', network='testnet', max_captured_workflows=1,
        max_events=8, required_migration='027', training_eligible=False,
        account_hash='a'*64, symbol='BTC', slot_ms=int(start.timestamp()*1000),
        starts_at=start.isoformat(), ends_at=(start+timedelta(minutes=15)).isoformat())
    engine = Mock()
    monkeypatch.setattr(db, 'get_engine', engine)
    monkeypatch.setattr(pilot, 'account_preflight', Mock(return_value={'ok':True}))
    return value, engine


@pytest.mark.parametrize('change', [dict(collection_enabled=False),
    dict(activation_approved=False), dict(scheduled=False), dict(operator=None),
    dict(approval_reference=''), dict(network='mainnet'), dict(environment='preview'),
    dict(max_captured_workflows=2), dict(max_captured_workflows=True), dict(max_events=9), dict(training_eligible=True),
    dict(required_migration='026'), dict(slot_ms=True), dict(ends_at='bad'),
    dict(starts_at='2026-01-01T00:00:00+00:00',ends_at='2026-01-01T00:15:00+00:00')])
def test_invalid_or_inactive_configuration_never_constructs(config, monkeypatch, change):
    value, engine = config
    monkeypatch.setenv('SCALP_OBSERVATION_COHORT_JSON',json.dumps(value|change))
    assert pilot.configured_pilot() is None
    engine.assert_not_called()


@pytest.mark.parametrize('raw', ['', '{', '[]', 'x'*8193])
def test_absent_and_malformed_config(config, monkeypatch, raw):
    _, engine = config
    monkeypatch.setenv('SCALP_OBSERVATION_COHORT_JSON',raw)
    assert pilot.configured_pilot() is None
    engine.assert_not_called()


def test_approved_config_constructs_without_claim_or_connect(config, monkeypatch):
    import kv
    value, engine = config
    claim = Mock(side_effect=AssertionError('claim attempted'))
    monkeypatch.setattr(kv, 'claim_durable', claim)
    monkeypatch.setenv('SCALP_OBSERVATION_COHORT_JSON',json.dumps(value))
    caller = pilot.configured_pilot()
    assert isinstance(caller,pilot.PilotCaller)
    assert caller.scope.slot_ms == value['slot_ms']
    engine.return_value.begin.assert_not_called()
    claim.assert_not_called()
    pilot.account_preflight.return_value = {'ok':False}
    engine.reset_mock()
    assert pilot.configured_pilot() is None
    engine.assert_not_called()


@pytest.mark.parametrize('enabled',[False,True])
def test_cron_keeps_original_runner_arguments_unless_pilot_supplied(monkeypatch,enabled):
    import app
    monkeypatch.setattr(app,'_cron_authorized',lambda:True)
    monkeypatch.setattr(app,'_amd_run',lambda:{})
    monkeypatch.setattr(app,'_htf_fwd_run',lambda:{})
    marker=object() if enabled else None
    monkeypatch.setattr(pilot,'configured_pilot',lambda:marker)
    run=Mock(return_value={'ok':True})
    monkeypatch.setattr(app,'_scalp_run',run)
    with app.app.test_request_context('/api/cron/scalp',method='POST'):
        app.api_cron_scalp()
    run.assert_called_once_with(**({'observation_pilot':marker} if enabled else {}))


def test_engine_construction_failure_preserves_runner(config, monkeypatch):
    value, engine = config
    monkeypatch.setenv('SCALP_OBSERVATION_COHORT_JSON', json.dumps(value))
    engine.side_effect = RuntimeError('private database details')
    assert pilot.configured_pilot() is None


def test_repository_draft_cannot_activate(config, monkeypatch):
    _, engine = config
    draft = Path(__file__).resolve().parents[1] / 'docs/scalp-observation-cohort-20261207.json'
    monkeypatch.setenv('SCALP_OBSERVATION_COHORT_JSON', draft.read_text())
    assert pilot.configured_pilot() is None
    engine.assert_not_called()
