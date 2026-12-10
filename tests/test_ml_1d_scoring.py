from copy import deepcopy
import math
from pathlib import Path
import sys
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'backend'))
import ml_1d_scoring as m


def observations():
    return [dict(signal_id=str(i), publication_day='2026-12-01' if i<2 else '2026-12-02',
                 actual=c) for i,c in enumerate(m.CLASSES)]


def predictions(rows, perfect=False):
    return {r['signal_id']: {c: float(c==r['actual']) if perfect else 1/3 for c in m.CLASSES}
            for r in rows}


def test_uniform_and_perfect_have_known_scores():
    rows=observations()
    uniform=m.score(rows,predictions(rows))
    assert uniform['log_loss']==pytest.approx(math.log(3))
    assert uniform['brier_score']==pytest.approx(2/3)
    assert uniform['balanced_accuracy']==pytest.approx(1/3)
    assert uniform['argmax_tie_rows']==3
    perfect=m.score(rows,predictions(rows,True))
    assert perfect['log_loss']==0 and perfect['brier_score']==0
    assert perfect['balanced_accuracy']==1


def test_busy_day_does_not_outweigh_quiet_day():
    rows=[dict(signal_id=str(i),publication_day='2026-12-01',actual='UP') for i in range(9)]
    rows.append(dict(signal_id='quiet',publication_day='2026-12-02',actual='DOWN'))
    p={r['signal_id']:dict(UP=.8,DOWN=.1,NEUTRAL=.1) for r in rows}
    s=m.score(rows,p)
    assert s['log_loss']==pytest.approx((-math.log(.8)-math.log(.1))/2)
    assert s['class_day_weight']['UP']==pytest.approx(.5)
    assert s['balanced_accuracy'] is None  # no neutral outcomes


@pytest.mark.parametrize('damage',['nan','inf','bool','negative','sum','missing_class','missing_id','extra_id','duplicate','bad_day','bad_actual'])
def test_invalid_evidence_is_not_silently_scored(damage):
    rows=observations();p=predictions(rows)
    if damage in ('nan','inf','bool','negative'):
        p['0']['UP']={'nan':float('nan'),'inf':float('inf'),'bool':True,'negative':-.1}[damage]
    if damage=='sum':p['0']['UP']=.9
    if damage=='missing_class':p['0'].pop('DOWN')
    if damage=='missing_id':p.pop('0')
    if damage=='extra_id':p['extra']=dict(p['0'])
    if damage=='duplicate':rows.append(dict(rows[0]))
    if damage=='bad_day':rows[0]['publication_day']='20261201'
    if damage=='bad_actual':rows[0]['actual']='WIN'
    with pytest.raises(m.InvalidScores):m.score(rows,p)


def test_zero_actual_probability_clips_log_loss_and_bins_include_one():
    rows=observations();p=predictions(rows,True)
    p['0']=dict(UP=0.,DOWN=1.,NEUTRAL=0.)
    s=m.score(rows,p)
    assert s['log_loss']==pytest.approx(-.25*math.log(m.LOG_EPSILON))
    assert s['calibration']['DOWN'][-1]['mean_probability']==1
    assert s['calibration']['DOWN'][-1]['observed_frequency']==pytest.approx(.5)


def test_comparison_is_paired_immutable_and_does_not_enable_anything():
    rows=observations();p=predictions(rows,True);baseline=predictions(rows)
    before=deepcopy((rows,p,baseline))
    r=m.compare(rows,candidate=p,baselines={'uniform':baseline})
    assert r['log_loss_improvement']['uniform']==pytest.approx(math.log(3))
    assert not r['training_ready'] and not r['inference_enabled']
    assert (rows,p,baseline)==before
    baseline.pop('0')
    with pytest.raises(m.InvalidScores):m.compare(rows,candidate=p,baselines={'uniform':baseline})
