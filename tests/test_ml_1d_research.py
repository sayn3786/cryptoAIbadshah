from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
import sys
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'backend'))
import ml_1d_research as m

AS_OF='2026-12-09T12:00:00+00:00'

@pytest.fixture
def row():
    return dict(id='test',strategy_version='v60_close_top5',environment='production',
        strategy_name='close_top5',timeframe='1D',voided=False,exchange='okx',
        generated_at='2026-12-01T00:04:00+00:00',receipt_at='2026-12-01T00:05:00+00:00',
        snapshot={'created_at':'2026-12-01T00:04:01+00:00',
        'source_timestamps':{'provider':'okx','last_closed_candle_ms':1796083200000},
        'data_quality_flags':{'data_quality':'good','stale':False,'demo_data':False},
        'indicator_values':{'rsi':40,'rsi_slope':-2,'stoch_rsi_k':25,'stoch_rsi_d':30,
        'bollinger_bandwidth':0.2,'volume_ratio':1.2,'future_pnl':999}})


def bars(record):
    return [dict(timestamp=record['entry_at_ms']+i*m.HOUR_MS,
                 open=100,high=102,low=99,close=101) for i in range(24)]


def test_features_allowlist_and_post_receipt_entry(row):
    before=deepcopy(row)
    r=m.feature_record(row,as_of=AS_OF)
    assert set(r['features'])==set(m.FEATURES) and 'future_pnl' not in r['features']
    assert datetime.fromtimestamp(r['entry_at_ms']/1000,timezone.utc).hour==1
    assert row==before
    # Signal tracker status/returns never select the price-direction population.
    assert m.feature_record(row|{'status':'CANCELLED','realized_return_pct':999},as_of=AS_OF)==r


@pytest.mark.parametrize('value',[None,True,float('nan'),float('inf'),'40'])
def test_missing_nonfinite_features_reject(row,value):
    row['snapshot']['indicator_values']['rsi']=value
    with pytest.raises(m.Rejected): m.feature_record(row,as_of=AS_OF)


@pytest.mark.parametrize('change',[{'created_at':'2026-12-01T00:06:00+00:00'},
    {'created_at':'2026-12-01T00:03:00+00:00'},
    {'created_at':'2026-12-01T00:04:01'}])
def test_feature_availability_must_be_proven(row,change):
    row['snapshot'].update(change)
    with pytest.raises(m.Rejected): m.feature_record(row,as_of=AS_OF)


def test_source_and_quality(row):
    row['exchange']='binance'
    with pytest.raises(m.Rejected,match='SOURCE'): m.feature_record(row,as_of=AS_OF)
    row['exchange']='okx';row['snapshot']['data_quality_flags']['stale']=True
    with pytest.raises(m.Rejected,match='QUALITY'): m.feature_record(row,as_of=AS_OF)


def test_label_is_independent_of_tracker_and_source_matched(row):
    r=m.feature_record(row,as_of=AS_OF)
    label=m.price_label(r,bars(r),source='okx',as_of=AS_OF)
    assert label['direction']=='UP' and label['gross_spot_return_bps']==pytest.approx(100)
    assert label['execution_pnl_verified'] is False
    with pytest.raises(m.Rejected,match='SOURCE'):
        m.price_label(r,bars(r),source='binance',as_of=AS_OF)
    with pytest.raises(m.Rejected,match='MATURE'):
        m.price_label(r,bars(r),source='okx',as_of='2026-12-02T00:59:59+00:00')


@pytest.mark.parametrize('damage',['gap','duplicate','future','missing','geometry'])
def test_bad_candles_never_make_labels(row,damage):
    r=m.feature_record(row,as_of=AS_OF);c=bars(r)
    if damage=='gap':c[10]['timestamp']+=m.HOUR_MS
    if damage=='duplicate':c[10]=dict(c[9])
    if damage=='future':c[-1]['timestamp']+=24*m.HOUR_MS
    if damage=='missing':c.pop()
    if damage=='geometry':c[0]['low']=110
    with pytest.raises(m.Rejected):m.price_label(r,c,source='okx',as_of=AS_OF)


def test_splits_keep_days_together_and_purge_overlap(row):
    r=m.feature_record(row,as_of=AS_OF)
    out=m.purged_split([r,r|{'signal_id':'other'}],validation_start='2026-12-02T00:00:00+00:00',test_start='2026-12-04T00:00:00+00:00')
    assert len(out['purged'])==2 and not out['train']
    with pytest.raises(m.Rejected,match='DUPLICATE'):
        m.purged_split([r,r],validation_start='2026-12-03T00:00:00+00:00',test_start='2026-12-04T00:00:00+00:00')


def test_core_profile_does_not_select_for_conditional_volume_signal(row):
    row['snapshot']['indicator_values']['volume_ratio'] = None
    with pytest.raises(m.Rejected, match='MISSING_OR_NONFINITE_FEATURE'):
        m.feature_record(row, as_of=AS_OF)
    core = m.feature_record(row, as_of=AS_OF, feature_version=m.CORE_FEATURE_VERSION)
    assert core['feature_version'] == m.CORE_FEATURE_VERSION
    assert set(core['features']) == set(m.FEATURES) - {'volume_ratio'}
    assert m.price_label(core, bars(core), source='okx', as_of=AS_OF)['direction'] == 'UP'
    row['snapshot']['indicator_values']['rsi'] = None
    with pytest.raises(m.Rejected, match='MISSING_OR_NONFINITE_FEATURE'):
        m.feature_record(row, as_of=AS_OF, feature_version=m.CORE_FEATURE_VERSION)


def test_profile_version_is_explicit_and_default_unchanged(row):
    assert m.feature_record(row, as_of=AS_OF)['feature_version'] == m.FEATURE_VERSION
    with pytest.raises(m.Rejected, match='UNKNOWN_FEATURE_VERSION'):
        m.feature_record(row, as_of=AS_OF, feature_version='unknown')


def test_source_timestamp_outside_datetime_range_rejects(row):
    row['snapshot']['source_timestamps']['last_closed_candle_ms'] = 10**1000
    with pytest.raises(m.Rejected, match='SOURCE_CANDLE_TIME_UNVERIFIED'):
        m.feature_record(row, as_of=AS_OF)


def test_label_cannot_shift_window_away_from_publication(row):
    r = m.feature_record(row, as_of=AS_OF)
    r['entry_at_ms'] += m.HOUR_MS
    r['exit_at_ms'] += m.HOUR_MS
    with pytest.raises(m.Rejected, match='INVALID_WINDOW'):
        m.price_label(r, bars(r), source='okx', as_of=AS_OF)


def test_non_object_candle_rejects_without_crashing(row):
    r = m.feature_record(row, as_of=AS_OF)
    c = bars(r)
    c[0] = None
    with pytest.raises(m.Rejected, match='CANDLES'):
        m.price_label(r, c, source='okx', as_of=AS_OF)


def test_splits_reject_mixed_profiles_or_forged_horizon(row):
    r = m.feature_record(row, as_of=AS_OF)
    kwargs = dict(validation_start='2026-12-03T00:00:00+00:00',
                  test_start='2026-12-04T00:00:00+00:00')
    other = m.feature_record(row | {'id': 'other'}, as_of=AS_OF,
                             feature_version=m.CORE_FEATURE_VERSION)
    with pytest.raises(m.Rejected, match='INVALID_OR_MIXED_SPLIT_RECORDS'):
        m.purged_split([r, other], **kwargs)
    with pytest.raises(m.Rejected, match='INVALID_OR_MIXED_SPLIT_RECORDS'):
        m.purged_split([r | {'exit_at_ms': r['exit_at_ms'] - m.HOUR_MS}], **kwargs)
