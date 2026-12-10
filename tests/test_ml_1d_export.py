"""Offline export excludes bad chronology and never promotes training rows."""
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
import sys
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from ml_1d_export import review_export

NOW = datetime(2026,12,6,tzinfo=timezone.utc)

@pytest.fixture
def row():
    return dict(id='synthetic', environment='production',strategy_name='close_top5',
        strategy_version='v60_close_top5',timeframe='1D',voided=False,
        generated_at='2026-11-24T00:04:21+00:00',candle_close_time='2026-11-24T00:00:00+00:00',
        receipt_at='2026-11-24T00:05:00+00:00',entry_filled_at='2026-11-24T03:00:00+00:00',
        closed_at='2026-11-25T00:00:00+00:00',status='SL_HIT',
        execution_evidence='candle_simulation',broker_fill_verified=False,
        snapshot={'indicator_values':{'rsi':40},'data_quality_flags':{
            'data_quality':'good','demo_data':False,'stale':False}})


def test_review_candidate_is_not_training_eligible_and_input_unchanged(row):
    before=deepcopy(row)
    result=review_export([row],as_of=NOW)['rows'][0]
    assert result['review_candidate'] is True
    assert result['training_eligible'] is False and result['label'] is None
    assert result['category']=='SIMULATED_TRACKER_OUTCOME'
    assert result['proposed_research_entry_not_before']=='2026-11-24T01:00:00+00:00'
    assert row==before


@pytest.mark.parametrize('change,reason',[
    ({'timeframe':'1W'},'OUT_OF_SCOPE'),
    ({'receipt_at':None},'MISSING_OR_INVALID_RECEIPT_AT'),
    ({'receipt_at':'2026-11-24T00:05:00'},'MISSING_OR_INVALID_RECEIPT_AT'),
    ({'closed_at':'2026-11-24T00:00:00+00:00'},'CLOSE_BEFORE_ENTRY'),
    ({'entry_filled_at':'2026-11-24T00:00:00+00:00'},'ENTRY_BEFORE_PROPOSED_RESEARCH_START'),
    ({'status':'CANCELLED','close_reason':'NEVER_FILLED','entry_filled_at':None},'NEVER_FILLED_NOT_RETURN_LABEL'),
    ({'status':'OPEN','closed_at':None},'OUTCOME_NOT_TERMINAL'),
    ({'snapshot':{}},'MISSING_SNAPSHOT'),
    ({'voided':True},'VOID_STATUS_UNVERIFIED'),
    ({'execution_evidence':'unknown'},'EXECUTION_EVIDENCE_UNVERIFIED'),
    ({'closed_at':'2026-12-07T00:00:00+00:00'},'FUTURE_EVIDENCE'),
])
def test_rejections(row,change,reason):
    result=review_export([row|change],as_of=NOW)['rows'][0]
    assert reason in result['rejection_reasons']
    assert result['review_candidate'] is False and result['training_eligible'] is False


def test_observed_tnsr_ordering_is_quarantined(row):
    row['closed_at']='2026-11-24T00:00:00+00:00'
    reasons=review_export([row],as_of=NOW)['rows'][0]['rejection_reasons']
    assert {'CLOSE_BEFORE_GENERATION','CLOSE_BEFORE_RECEIPT','CLOSE_BEFORE_ENTRY'} <= set(reasons)


def test_duplicate_ids_and_missing_ids_fail_closed(row):
    for rows in ([row,row],[row|{'id':None}]):
        with pytest.raises(ValueError,match='SIGNAL_ID'):
            review_export(rows,as_of=NOW)
    with pytest.raises(ValueError,match='TIMEZONE'):
        review_export([row],as_of=NOW.replace(tzinfo=None))
