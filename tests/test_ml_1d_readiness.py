from copy import deepcopy
from datetime import datetime, timedelta, timezone
import importlib.util
from pathlib import Path
import pytest

spec = importlib.util.spec_from_file_location('readiness', Path(__file__).resolve().parents[1]/'scripts/ml_1d_readiness.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def prepared(day='2026-12-01', count=1):
    receipt = datetime.fromisoformat(day).replace(tzinfo=timezone.utc) + timedelta(minutes=5)
    start = int(receipt.replace(minute=0).timestamp()*1000) + 3600000
    rows = []
    for i in range(count):
        f = dict(signal_id=str(i), feature_version=m.research.CORE_FEATURE_VERSION,
                 source='okx', receipt_at=receipt.isoformat(), publication_day=day,
                 entry_at_ms=start, exit_at_ms=start+86400000)
        label = {k:f[k] for k in ('signal_id','source','entry_at_ms','exit_at_ms')}
        label.update(label_version=m.research.LABEL_VERSION, available_at='2026-12-10T12:00:00+00:00')
        rows.append(dict(features=f,label=label,training_eligible=False))
    return dict(feature_version=m.research.CORE_FEATURE_VERSION,label_version=m.research.LABEL_VERSION,
                as_of='2026-12-10T12:00:00+00:00',training_ready=False,rows=rows)


def run(d):
    return m.assess(d,validation_start='2026-12-03T00:00:00Z',test_start='2026-12-05T00:00:00Z')


def test_many_same_day_picks_do_not_satisfy_day_floor():
    d=prepared(count=100);before=deepcopy(d);r=run(d)
    assert r['coverage']['train']['publication_days']==1
    assert r['coverage']['train']['missing_days']==59
    assert r['status']=='INSUFFICIENT_PUBLICATION_DAYS'
    assert not r['training_ready'] and not r['plan_approved'] and d==before


def test_boundary_overlap_is_purged():
    r=run(prepared('2026-12-02'))
    assert r['coverage']['purged']['rows']==1 and r['coverage']['train']['rows']==0


@pytest.mark.parametrize('damage',['duplicate','future','identity','profile','window','enabled'])
def test_invalid_inputs_fail_closed(damage):
    d=prepared();row=d['rows'][0]
    if damage=='duplicate':d['rows'].append(deepcopy(row))
    if damage=='future':row['label']['available_at']='2026-12-11T00:00:00Z'
    if damage=='identity':row['label']['signal_id']='other'
    if damage=='profile':row['features']['feature_version']=m.research.FEATURE_VERSION
    if damage=='window':row['label']['exit_at_ms']-=3600000
    if damage=='enabled':row['training_eligible']=True
    with pytest.raises(m.research.Rejected):run(d)


def test_target_values_do_not_choose_split_or_coverage():
    d=prepared();r=run(d)
    d['rows'][0]['label'].update(direction='DOWN',gross_spot_return_bps=-999)
    assert run(d)==r


def test_meeting_proposed_floor_still_does_not_authorize_training():
    d=prepared();d['rows']=[];d['as_of']='2027-01-05T12:00:00Z'
    for start,n in [('2026-09-01',60),('2026-11-01',20),('2026-12-01',20)]:
        for j in range(n):
            day=(datetime.fromisoformat(start)+timedelta(days=j)).date().isoformat()
            row=prepared(day)['rows'][0]
            row['features']['signal_id']=day;row['label']['signal_id']=day
            row['label']['available_at']=d['as_of'];d['rows'].append(row)
    r=m.assess(d,validation_start='2026-11-01T00:00:00Z',test_start='2026-12-01T00:00:00Z')
    assert r['proposed_minimum_coverage_met']
    assert not r['training_ready'] and not r['plan_approved']


def test_v2_three_missing_days_per_window_and_boundary_purges():
    data = prepared()
    data.update(rows=[], as_of='2027-03-11T12:00:00Z')
    for first, count in [('2026-11-21', 25), ('2026-12-19', 36),
                         ('2027-01-27', 21), ('2027-02-17', 20)]:
        for offset in range(count):
            day = (datetime.fromisoformat(first) + timedelta(days=offset)).date().isoformat()
            row = prepared(day)['rows'][0]
            row['features']['signal_id'] = row['label']['signal_id'] = day
            row['label']['available_at'] = data['as_of']
            data['rows'].append(row)
    result = m.assess(data, validation_start=m.VALIDATION_START, test_start=m.TEST_START)
    coverage = result['coverage']
    assert [coverage[k]['publication_days'] for k in ('train', 'validation', 'test')] == [60, 20, 20]
    assert coverage['purged']['first_day'] == '2027-01-23'
    assert coverage['purged']['last_day'] == '2027-02-16'
    assert result['proposed_minimum_coverage_met'] and not result['training_ready']
    data['rows'].pop(0)
    short = m.assess(data, validation_start=m.VALIDATION_START, test_start=m.TEST_START)
    assert short['coverage']['train']['missing_days'] == 1
    assert not short['proposed_minimum_coverage_met']
