"""Offline training rehearsal. Only built-in synthetic data can enter the CLI."""
import argparse
import hashlib
import json
from pathlib import Path

import ml_1d_evaluate as runner


def train(data, validation_start, test_start):
    coverage, rows, splits = runner._admit(
        data, validation_start=validation_start, test_start=test_start, train_only=True)
    group = splits['train']
    _, _, audit, digest, versions = runner._fit(group, rows)
    training = [rows[f['signal_id']] for f in group]
    raw = json.dumps(training, sort_keys=True, allow_nan=False).encode()
    return dict(version='daily_synthetic_training_v1', data_kind='SYNTHETIC_ONLY',
                feature_version=data['feature_version'], label_version=data['label_version'],
                feature_order=list(runner.FEATURES), seed=runner.SEED,
                model_config=dict(solver='lbfgs', C=1, max_iter=1000, penalty='l2'),
                training_input_sha256=hashlib.sha256(raw).hexdigest(),
                training_audit=audit, training_audit_sha256=digest, package_versions=versions,
                coverage=coverage, training_ready=False, inference_enabled=False,
                deployment_allowed=False)


def rehearsal():
    data, valid, test = runner.synthetic_fixture()
    data['rows'] = [r for r in data['rows'] if r['features']['receipt_at'] < valid]
    return train(data, valid, test)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--synthetic-demo', action='store_true', required=True)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    result = json.dumps(rehearsal(), sort_keys=True, indent=2, allow_nan=False)
    if args.output:
        with args.output.open('x', encoding='utf-8') as dest:
            dest.write(result + '\n')
    else:
        print(result)


if __name__ == '__main__':
    main()
