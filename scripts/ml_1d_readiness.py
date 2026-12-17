#!/usr/bin/env python3
"""Report calendar coverage of local prepared 1D records; never fit a model.

Split boundaries and minimum day counts are review proposals, not proof of
statistical power. This report does not inspect target returns or directions.
"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
import ml_1d_research as research

VERSION = 'daily_evaluation_coverage_proposal_v2'
VALIDATION_START = '2027-01-24T00:00:00Z'
TEST_START = '2027-02-17T00:00:00Z'
MINIMUM_DAYS = {'train': 60, 'validation': 20, 'test': 20}


def assess(data, *, validation_start, test_start):
    if not isinstance(data, dict):
        raise research.Rejected('EXPECTED_PREPARED_OBJECT')
    cutoff = research.aware(data.get('as_of'))
    rows = data.get('rows')
    if (data.get('feature_version') != research.CORE_FEATURE_VERSION
            or data.get('label_version') != research.LABEL_VERSION
            or data.get('training_ready') is not False
            or not isinstance(rows, list) or len(rows) > 10000):
        raise research.Rejected('INVALID_PREPARED_HEADER')
    records = []
    for row in rows:
        if not isinstance(row, dict) or row.get('training_eligible') is not False:
            raise research.Rejected('INVALID_PREPARED_ROW')
        f, label = row.get('features'), row.get('label')
        if not isinstance(f, dict) or not isinstance(label, dict):
            raise research.Rejected('MISSING_FEATURE_OR_LABEL_RECORD')
        if (f.get('feature_version') != research.CORE_FEATURE_VERSION
                or not isinstance(f.get('signal_id'), str) or not f['signal_id'].strip()
                or label.get('signal_id') != f['signal_id']
                or label.get('label_version') != research.LABEL_VERSION
                or f.get('source') not in research.SOURCES
                or label.get('source') != f['source']
                or type(f.get('entry_at_ms')) is not int
                or type(f.get('exit_at_ms')) is not int
                or label.get('entry_at_ms') != f['entry_at_ms']
                or label.get('exit_at_ms') != f['exit_at_ms']):
            raise research.Rejected('MISMATCHED_PREPARED_RECORD')
        available = research.aware(label.get('available_at'))
        if not f['exit_at_ms'] <= int(available.timestamp()*1000) <= int(cutoff.timestamp()*1000):
            raise research.Rejected('UNAVAILABLE_LABEL')
        records.append(f)
    splits = research.purged_split(records, validation_start=validation_start,
                                   test_start=test_start)
    coverage = {}
    for name, group in splits.items():
        days = sorted({r['publication_day'] for r in group})
        coverage[name] = dict(rows=len(group), publication_days=len(days),
            first_day=days[0] if days else None, last_day=days[-1] if days else None,
            source_counts=dict(Counter(r['source'] for r in group)))
        if name in MINIMUM_DAYS:
            coverage[name]['proposed_minimum_days'] = MINIMUM_DAYS[name]
            coverage[name]['missing_days'] = max(0, MINIMUM_DAYS[name]-len(days))
    met = all(coverage[s]['missing_days'] == 0 for s in MINIMUM_DAYS)
    return dict(version=VERSION, as_of=cutoff.isoformat(),
        feature_version=research.CORE_FEATURE_VERSION, label_version=research.LABEL_VERSION,
        validation_start=research.aware(validation_start).isoformat(),
        test_start=research.aware(test_start).isoformat(), coverage=coverage,
        proposed_minimum_coverage_met=met, plan_approved=False, training_ready=False,
        status='COVERAGE_REQUIRES_REVIEW' if met else 'INSUFFICIENT_PUBLICATION_DAYS',
        limitations=['Coverage only; does not certify source data or statistical power.',
                    'Same-day picks are correlated; day count is not a guarantee of independence.',
                    'No outcome values inspected, model fitted, or live behavior changed.'])


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('input', type=Path)
    p.add_argument('--validation-start', help='Override both v2 dates together')
    p.add_argument('--test-start', help='Override both v2 dates together')
    a = p.parse_args()
    if (a.validation_start is None) != (a.test_start is None):
        p.error('Specify both split dates or neither')
    if a.validation_start is None:
        a.validation_start, a.test_start = VALIDATION_START, TEST_START
    if a.input.stat().st_size > 10_000_000:
        p.error('Input exceeds 10 MB')
    raw = a.input.read_bytes()
    try:
        result = assess(json.loads(raw), validation_start=a.validation_start,
                        test_start=a.test_start)
    except (research.Rejected, KeyError, TypeError) as e:
        p.error(str(e))
    result['prepared_input_sha256'] = hashlib.sha256(raw).hexdigest()
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
