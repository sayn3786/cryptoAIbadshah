"""Synthetic-only integration/leakage tests; optional research packages required."""
from copy import deepcopy
import os
from pathlib import Path
import subprocess
import sys
import warnings
import pytest

if os.environ.get('REQUIRE_ML_OFFLINE_TESTS'):
    import sklearn
else:
    pytest.importorskip('sklearn', reason='Install requirements-ml-offline.txt for runner tests')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import ml_1d_evaluate as runner


@pytest.fixture
def fixture():
    return runner.synthetic_fixture()


def run(fixture):
    data,valid,test=fixture
    return runner.run_synthetic(data,validation_start=valid,test_start=test)


def test_end_to_end_is_reproducible_and_disabled(fixture):
    before=deepcopy(fixture);a=run(fixture);b=run(fixture)
    assert a==b and fixture==before
    assert a['data_kind']=='SYNTHETIC_ONLY'
    assert not a['training_ready'] and not a['inference_enabled']
    c=a['coverage']['coverage']
    assert [c[s]['publication_days'] for s in ('train','validation','test','purged')]==[63,21,22,2]
    assert a['training_audit']['training_day_weight']==pytest.approx(63)
    for split in ('validation','test'):
        r=a['evaluations'][split]['comparison']
        assert set(r['baselines'])=={'uniform','training_prior'}
        assert all(v>0 for v in r['log_loss_improvement'].values())  # deliberately separable fiction
        assert not r['inference_enabled']


def test_future_targets_cannot_change_fit_or_predictions(fixture):
    first=run(fixture);data,valid,test=fixture
    for row in data['rows']:
        if row['features']['receipt_at']>=valid:
            old=row['label']['direction']
            row['label']['direction']={'UP':'DOWN','DOWN':'NEUTRAL','NEUTRAL':'UP'}[old]
    second=run(fixture)
    assert first['training_audit_sha256']==second['training_audit_sha256']
    for split in ('validation','test'):
        assert first['evaluations'][split]['predictions']==second['evaluations'][split]['predictions']
        assert first['evaluations'][split]['comparison']!=second['evaluations'][split]['comparison']


def test_test_features_cannot_change_training_or_validation(fixture):
    first=run(fixture);data,valid,test=fixture
    for row in data['rows']:
        if row['features']['receipt_at']>=test:
            row['features']['features']['rsi']=100
    second=run(fixture)
    assert first['training_audit']==second['training_audit']
    assert first['evaluations']['validation']==second['evaluations']['validation']
    assert first['evaluations']['test']['predictions']!=second['evaluations']['test']['predictions']


@pytest.mark.parametrize('damage',['real','identity','small','missing_class','future_availability','nan','duplicate'])
def test_rejects_invalid_admission_before_fitting(fixture,damage,monkeypatch):
    from sklearn.linear_model import LogisticRegression
    def forbidden(*args,**kwargs):raise AssertionError('Model fit must not be called')
    monkeypatch.setattr(LogisticRegression,'fit',forbidden)
    data,valid,test=fixture
    if damage=='real':data.pop('data_kind')
    if damage=='identity':data['rows'][0]['features']['strategy_version']='v60_close_top5'
    if damage=='small':data['rows']=data['rows'][:3]
    if damage=='missing_class':
        for row in data['rows']:
            if row['features']['receipt_at']<valid:row['label']['direction']='UP'
    if damage=='future_availability':data['rows'][0]['label']['available_at']=valid
    if damage=='nan':data['rows'][0]['features']['features']['rsi']=float('nan')
    if damage=='duplicate':data['rows'].append(deepcopy(data['rows'][0]))
    with pytest.raises(runner.research.Rejected):run(fixture)


def test_nonconvergence_fails_without_fallback(fixture,monkeypatch):
    from sklearn.linear_model import LogisticRegression
    from sklearn.exceptions import ConvergenceWarning
    def fail(*args,**kwargs):warnings.warn('synthetic convergence failure',ConvergenceWarning)
    monkeypatch.setattr(LogisticRegression,'fit',fail)
    with pytest.raises(runner.research.Rejected,match='MODEL_DID_NOT_CONVERGE'):run(fixture)


def test_busy_training_day_keeps_same_weight(fixture):
    first=run(fixture);data,valid,test=fixture
    extra=deepcopy(data['rows'][:3])
    for row in extra:
        row['features']['signal_id']+='-copy';row['label']['signal_id']+='-copy'
    data['rows'].extend(extra);second=run(fixture)
    for k in ('scaler_mean','scaler_scale'):
        assert first['training_audit'][k]==pytest.approx(second['training_audit'][k])
    assert first['training_audit']['class_priors']==pytest.approx(second['training_audit']['class_priors'])
    for split in ('validation','test'):
        assert first['evaluations'][split]['comparison']['candidate']['log_loss']==pytest.approx(
            second['evaluations'][split]['comparison']['candidate']['log_loss'])


def test_cli_has_no_real_input_option():
    script=Path(runner.__file__)
    result=subprocess.run([sys.executable,str(script),'--input','real.json'],capture_output=True,text=True)
    assert result.returncode!=0 and not result.stdout


def test_synthetic_runner_includes_paired_sensitivity_for_both_baselines(fixture):
    result=run(fixture)
    assert result['version']=='daily_synthetic_evaluation_runner_v2'
    for split in ('validation','test'):
        e=result['evaluations'][split];u=e['uncertainty']
        assert u['status']=='SENSITIVITY_INTERVAL_AVAILABLE'
        assert set(u['intervals'])=={'uniform','training_prior'}
        assert u['point_log_loss_improvement']==e['comparison']['log_loss_improvement']
        assert u['resamples']==2000 and not u['inference_enabled']


def test_calendar_gap_is_visible_and_disables_validation_interval(fixture):
    data,valid,test=fixture
    missing_day=data['rows'][70*3]['features']['publication_day']
    data['rows']=[r for r in data['rows'] if r['features']['publication_day']!=missing_day]
    result=run(fixture)
    assert result['coverage']['coverage']['validation']['publication_days']==20
    u=result['evaluations']['validation']['uncertainty']
    assert u['status']=='CALENDAR_GAPS_INTERVAL_UNAVAILABLE'
    assert u['intervals'] is None and u['missing_calendar_days']==1
    assert result['evaluations']['test']['uncertainty']['status']=='SENSITIVITY_INTERVAL_AVAILABLE'
    assert not result['inference_enabled']


def test_training_rehearsal_matches_evaluator_without_holdouts(fixture):
    import ml_1d_train as trainer
    report = trainer.rehearsal()
    assert report == trainer.rehearsal()
    assert report['training_audit_sha256'] == run(fixture)['training_audit_sha256']
    assert len(report['training_audit']['training_ids']) == 189
    assert not report['inference_enabled'] and not report['deployment_allowed']
    assert 'evaluations' not in report
    assert report['coverage']['coverage']['purged']['rows'] == 3
    with pytest.raises(runner.research.Rejected, match='HOLDOUT_ROWS_FORBIDDEN'):
        trainer.train(*fixture)


def test_training_cli_refuses_real_input_and_overwrite(tmp_path):
    cmd = [sys.executable, str(Path(runner.__file__).with_name('ml_1d_train.py')), '--synthetic-demo']
    out = tmp_path / 'model.json'
    assert subprocess.run(cmd + ['--input', 'prepared.json']).returncode != 0
    subprocess.run(cmd + ['--output', str(out)], check=True)
    before = out.read_bytes()
    assert subprocess.run(cmd + ['--output', str(out)]).returncode != 0
    assert out.read_bytes() == before
