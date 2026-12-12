from copy import deepcopy
from datetime import date, timedelta
import math
from pathlib import Path
import random
import sys
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'backend'))
import ml_1d_uncertainty as m


def fixture(days=21):
    rows=[];candidate={};baseline={}
    for i in range(days):
        sid=str(i)
        rows.append(dict(signal_id=sid,publication_day=(date(2025,1,1)+timedelta(days=i)).isoformat(),actual='UP'))
        p=.55+i/100
        candidate[sid]=dict(UP=p,DOWN=(1-p)/2,NEUTRAL=(1-p)/2)
        baseline[sid]=dict(UP=1/3,DOWN=1/3,NEUTRAL=1/3)
    return rows,candidate,baseline


def call(f):
    rows,candidate,baseline=f
    return m.compare(rows,candidate=candidate,baselines={'uniform':baseline})


def test_paired_intervals_are_reproducible_and_do_not_mutate_rng_or_input():
    f=fixture();before=deepcopy(f);state=random.getstate()
    a=call(f);b=call(f)
    assert a==b and f==before and state==random.getstate()
    assert a['status']=='SENSITIVITY_INTERVAL_AVAILABLE'
    assert a['resamples']==2000 and a['block_days']==7 and a['seed']==568
    assert a['complete_nonoverlapping_blocks']==3
    assert not a['training_ready'] and not a['inference_enabled']
    assert a['intervals']['uniform']['lower']<a['intervals']['uniform']['upper']


def test_identical_predictors_give_zero_delta_and_interval():
    rows,candidate,_=fixture()
    r=m.compare(rows,candidate=candidate,baselines={'same':deepcopy(candidate)})
    assert r['point_log_loss_improvement']['same']==0
    assert r['intervals']['same']==dict(lower=0,upper=0)


def test_constant_delta_has_known_interval_and_sign():
    rows,candidate,baseline=fixture(14)
    for sid in candidate:
        candidate[sid]=dict(UP=.8,DOWN=.1,NEUTRAL=.1)
        baseline[sid]=dict(UP=.2,DOWN=.4,NEUTRAL=.4)
    a=call((rows,candidate,baseline));b=call((rows,baseline,candidate))
    for key in ('lower','upper'):
        assert a['intervals']['uniform'][key]==pytest.approx(math.log(4))
        assert b['intervals']['uniform'][key]==pytest.approx(-math.log(4))


def test_both_baselines_use_the_same_resampled_days():
    rows,candidate,baseline=fixture()
    r=m.compare(rows,candidate=candidate,baselines={'one':baseline,'two':deepcopy(baseline)})
    assert r['intervals']['one']==r['intervals']['two']


def test_calendar_gaps_are_not_compressed_or_imputed():
    rows,candidate,baseline=fixture()
    sid=rows.pop(10)['signal_id'];candidate.pop(sid);baseline.pop(sid)
    r=call((rows,candidate,baseline))
    assert r['status']=='CALENDAR_GAPS_INTERVAL_UNAVAILABLE' and r['intervals'] is None
    assert r['missing_calendar_days']==1
    assert r['gaps']==[dict(after_day='2025-01-10',before_day='2025-01-12',missing_days=1)]


def test_short_series_cannot_get_an_interval():
    r=call(fixture(13))
    assert r['status']=='TOO_FEW_DAYS_INTERVAL_UNAVAILABLE' and r['intervals'] is None


def test_duplicating_whole_busy_day_does_not_change_interval():
    rows,candidate,baseline=fixture();before=call((rows,candidate,baseline))
    extra=deepcopy(rows[0]);extra['signal_id']='extra';rows.append(extra)
    candidate['extra']=deepcopy(candidate['0']);baseline['extra']=deepcopy(baseline['0'])
    after=call((rows,candidate,baseline))
    assert before['intervals']==after['intervals']
    assert before['point_log_loss_improvement']==pytest.approx(after['point_log_loss_improvement'])


def test_reordering_rows_does_not_change_intervals():
    f=fixture();before=call(f);f[0].reverse()
    assert before==call(f)


@pytest.mark.parametrize('damage',['missing_id','duplicate','nan','bad_sum'])
def test_invalid_predictions_fail_closed(damage):
    rows,candidate,baseline=fixture()
    if damage=='missing_id':baseline.pop('0')
    if damage=='duplicate':rows.append(deepcopy(rows[0]))
    if damage=='nan':candidate['0']['UP']=float('nan')
    if damage=='bad_sum':candidate['0']['UP']=1
    with pytest.raises(m.scoring.InvalidScores):call((rows,candidate,baseline))


def test_draws_are_non_circular_blocks_truncated_to_day_count():
    rng=random.Random(568)
    for _ in range(30):
        indices=m._draw_indices(rng,22)
        assert len(indices)==22 and all(0<=i<22 for i in indices)
        for offset in range(0,22,7):
            block=indices[offset:offset+7]
            assert block==list(range(block[0],block[0]+len(block)))


def test_linear_percentiles_match_known_example():
    assert m._percentile([0,10,20,30,40],.025)==pytest.approx(1)
    assert m._percentile([0,10,20,30,40],.975)==pytest.approx(39)
