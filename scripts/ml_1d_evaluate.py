#!/usr/bin/env python3
"""Synthetic-only offline runner. CLI generates its own fixtures; no input file.

This is a wiring/leakage test, not authorization to evaluate real publications.
"""
import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sys
import warnings
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
import ml_1d_research as research
import ml_1d_scoring as scoring
import ml_1d_uncertainty as uncertainty
import ml_1d_readiness as readiness

VERSION = 'daily_synthetic_evaluation_runner_v2'
FEATURES = research.FEATURE_PROFILES[research.CORE_FEATURE_VERSION]
SEED = 568


def synthetic_fixture():
    """108 fabricated days, three deliberately separable classes per day."""
    first = datetime(2025, 1, 1, tzinfo=timezone.utc)
    rows = []
    for day in range(108):
        receipt = first + timedelta(days=day, minutes=5)
        start = receipt.replace(minute=0) + timedelta(hours=1)
        end = start + timedelta(hours=24)
        for index, actual in enumerate(scoring.CLASSES):
            sid = f'synthetic-{day:03d}-{index}'
            center = {'UP': 80, 'DOWN': 20, 'NEUTRAL': 50}[actual]
            values = dict(rsi=center+(day%3-1), rsi_slope=(center-50)/10,
                stoch_rsi_k=center, stoch_rsi_d=center, bollinger_bandwidth=.1+(day%5)/100)
            f = dict(signal_id=sid, feature_version=research.CORE_FEATURE_VERSION,
                strategy_version='synthetic_only', source='okx', features=values,
                publication_day=receipt.date().isoformat(), receipt_at=receipt.isoformat(),
                entry_at_ms=int(start.timestamp()*1000), exit_at_ms=int(end.timestamp()*1000))
            label = {k:f[k] for k in ('signal_id','source','entry_at_ms','exit_at_ms')}
            label.update(label_version=research.LABEL_VERSION, direction=actual,
                         available_at=end.isoformat(), execution_pnl_verified=False)
            rows.append(dict(features=f, label=label, training_eligible=False))
    return dict(data_kind='builtin_synthetic_v1', feature_version=research.CORE_FEATURE_VERSION,
        label_version=research.LABEL_VERSION, as_of=(first+timedelta(days=110)).isoformat(),
        training_ready=False, rows=rows), (first+timedelta(days=64)).isoformat(), (first+timedelta(days=86)).isoformat()


def _admit(data, *, validation_start, test_start, train_only=False):
    if not isinstance(data, dict) or data.get('data_kind') != 'builtin_synthetic_v1':
        raise research.Rejected('SYNTHETIC_DATA_ONLY')
    coverage = readiness.assess(data, validation_start=validation_start, test_start=test_start)
    if train_only and any(coverage['coverage'][k]['rows'] for k in ('validation', 'test')):
        raise research.Rejected('HOLDOUT_ROWS_FORBIDDEN')
    if coverage['coverage']['train']['missing_days'] or (
            not train_only and not coverage['proposed_minimum_coverage_met']):
        raise research.Rejected('INSUFFICIENT_PUBLICATION_DAYS')
    rows = {r['features']['signal_id']: r for r in data['rows']}
    for sid, row in rows.items():
        if not sid.startswith('synthetic-') or row['features'].get('strategy_version') != 'synthetic_only':
            raise research.Rejected('SYNTHETIC_DATA_ONLY')
        values = row['features'].get('features')
        if not isinstance(values, dict) or set(values) != set(FEATURES):
            raise research.Rejected('INVALID_FEATURE_SCHEMA')
        values = {k:research.number(values[k]) for k in FEATURES}
        if (any(not 0 <= values[k] <= 100 for k in ('rsi','stoch_rsi_k','stoch_rsi_d'))
                or values['bollinger_bandwidth'] < 0):
            raise research.Rejected('FEATURE_OUT_OF_RANGE')
        if row['label'].get('direction') not in scoring.CLASSES:
            raise research.Rejected('INVALID_LABEL_CLASS')
    splits = research.purged_split([r['features'] for r in rows.values()],
        validation_start=validation_start, test_start=test_start)
    for group in splits.values():
        group.sort(key=lambda f:(f['receipt_at'], f['signal_id']))
    for name, boundary in [('train',validation_start),('validation',test_start)]:
        if any(research.aware(rows[f['signal_id']]['label']['available_at']) >= research.aware(boundary)
               for f in splits[name]):
            raise research.Rejected('LABEL_UNAVAILABLE_AT_SPLIT_BOUNDARY')
    return coverage, rows, splits


def _fit(train, rows):
    y = [rows[f['signal_id']]['label']['direction'] for f in train]
    if set(y) != set(scoring.CLASSES):
        raise research.Rejected('TRAINING_REQUIRES_ALL_THREE_CLASSES')
    # Optional packages are loaded only after every admission check succeeds.
    import numpy as np
    import sklearn
    from sklearn.exceptions import ConvergenceWarning
    from sklearn.linear_model import LogisticRegression
    from sklearn.preprocessing import StandardScaler
    days = Counter(f['publication_day'] for f in train)
    weights = [1/days[f['publication_day']] for f in train]
    x = [[f['features'][k] for k in FEATURES] for f in train]
    scaler = StandardScaler().fit(x, sample_weight=weights)
    model = LogisticRegression(C=1, penalty='l2', solver='lbfgs', max_iter=1000, random_state=SEED)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', ConvergenceWarning)
            model.fit(scaler.transform(x), y, sample_weight=weights)
    except ConvergenceWarning:
        raise research.Rejected('MODEL_DID_NOT_CONVERGE') from None
    counts = {c:sum(w for label,w in zip(y,weights) if label==c) for c in scoring.CLASSES}
    priors = {c:(counts[c]+1)/(sum(weights)+3) for c in scoring.CLASSES}
    audit = dict(scaler_mean=scaler.mean_.tolist(), scaler_scale=scaler.scale_.tolist(),
        coefficients=model.coef_.tolist(), intercept=model.intercept_.tolist(),
        classes=model.classes_.tolist(), training_ids=[f['signal_id'] for f in train],
        training_day_weight=sum(weights), class_priors=priors)
    audit_hash = hashlib.sha256(json.dumps(audit,sort_keys=True,allow_nan=False).encode()).hexdigest()
    versions = dict(sklearn=sklearn.__version__, numpy=np.__version__)
    return scaler, model, audit, audit_hash, versions


def run_synthetic(data, *, validation_start, test_start):
    coverage, rows, splits = _admit(data, validation_start=validation_start, test_start=test_start)
    scaler, model, audit, audit_hash, versions = _fit(splits['train'], rows)
    priors = audit['class_priors']
    evaluations = {}
    for name in ('validation','test'):
        group = splits[name]
        probabilities = model.predict_proba(scaler.transform([[f['features'][k] for k in FEATURES] for f in group]))
        predictions = {f['signal_id']:dict(zip(model.classes_.tolist(), map(float,p))) for f,p in zip(group,probabilities)}
        observations = [dict(signal_id=f['signal_id'], publication_day=f['publication_day'],
            actual=rows[f['signal_id']]['label']['direction']) for f in group]
        baselines = {
            'uniform':{f['signal_id']:{c:1/3 for c in scoring.CLASSES} for f in group},
            'training_prior':{f['signal_id']:dict(priors) for f in group}}
        evaluations[name] = dict(predictions=predictions,
            comparison=scoring.compare(observations, candidate=predictions, baselines=baselines),
            uncertainty=uncertainty.compare(observations, candidate=predictions, baselines=baselines))
    return dict(version=VERSION, data_kind='SYNTHETIC_ONLY', coverage=coverage,
        feature_order=list(FEATURES), seed=SEED, model_config=dict(C=1,solver='lbfgs',max_iter=1000),
        package_versions=versions,
        training_audit=audit, training_audit_sha256=audit_hash, evaluations=evaluations,
        training_ready=False, inference_enabled=False,
        evidence_status='SYNTHETIC_WIRING_TEST_NOT_MARKET_PERFORMANCE')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--synthetic-demo', action='store_true', required=True)
    p.parse_args()
    data, valid, test = synthetic_fixture()
    result = run_synthetic(data, validation_start=valid, test_start=test)
    print(json.dumps(result,indent=2,allow_nan=False))


if __name__ == '__main__':
    main()
