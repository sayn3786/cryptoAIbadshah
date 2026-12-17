from copy import deepcopy
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import ml_1d_refresh as refresh


def test_refresh_requires_complete_audit_and_retains_void_history():
    prior = dict(as_of='2026-12-15T12:00:00Z', rows=[
        dict(id='A', voided=False, receipt_at='2026-12-12T00:01:00.1234Z')],
        candles_by_signal={'A': {}})
    audit = dict(cutoff='2026-12-16T12:00:00Z', data=[])
    with pytest.raises(ValueError, match='INCOMPLETE_EXPORT'):
        refresh.merge(prior, audit, [])
    audit['data'] = [dict(id='A', voided=True, receipt_at='2026-12-12T00:01:00.123400Z')]
    merged, changes = refresh.merge(prior, audit, [])
    assert changes == ['A'] and merged['candles_by_signal'] == {}
    assert not prior['rows'][0]['voided']
    prior['rows'][0]['voided'] = True
    assert refresh.merge(prior, audit, [])[1] == []
    with pytest.raises(ValueError, match='DUPLICATE_SIGNAL'):
        refresh.merge(prior, audit, prior['rows'])


def test_retain_availability_only_for_identical_evidence():
    old = dict(rows=[dict(features=dict(signal_id='A'), label=dict(available_at='old', direction='UP'))])
    new = deepcopy(old)
    new['rows'][0]['label']['available_at'] = 'new'
    assert refresh.preserve(old, new, []) == 1 and new == old
    new['rows'][0]['label']['direction'] = 'DOWN'
    with pytest.raises(ValueError, match='PRIOR_RECORD_DRIFT'):
        refresh.preserve(old, new, [])
    with pytest.raises(ValueError, match='LOST_PRIOR_RECORD'):
        refresh.preserve(old, {'rows': []}, [])
    assert refresh.preserve(old, {'rows': []}, ['A']) == 0


def test_modified_checkpoint_cannot_supply_old_availability(tmp_path):
    (tmp_path/'prepared.json').write_text('{}')
    (tmp_path/'checkpoint.json').write_text('{"prepared_sha256":"wrong"}')
    with pytest.raises(ValueError, match='PREVIOUS_PREPARED_MISMATCH'):
        refresh.load_checkpoint(tmp_path)


def test_new_download_is_not_backdated(monkeypatch):
    old = dict(as_of='2026-12-13T12:00:00Z', rows=[], candles_by_signal={})
    audit = dict(cutoff='2026-12-14T12:00:00Z', data=[
        dict(id='A', voided=False, receipt_at='2026-12-12T00:01:00Z')])
    downloaded = '2026-12-14T12:01:00+00:00'
    monkeypatch.setattr(refresh.research, 'feature_record', lambda *a, **kw: {'exit_at_ms': 1})
    monkeypatch.setattr(refresh.research, 'price_label', lambda *a, **kw: None)
    monkeypatch.setattr(refresh, 'fetch', lambda *a: dict(retrieved_at=downloaded, source='okx', candles=[]))
    result, _ = refresh.merge(old, audit, [dict(id='A', symbol='ABC')])
    assert result['as_of'] == downloaded
    assert result['source_extract_as_of'] == '2026-12-14T12:00:00+00:00'
