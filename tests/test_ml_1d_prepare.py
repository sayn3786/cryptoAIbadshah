"""Exercise the offline command's evidence gates and version selection."""
import json
from pathlib import Path
import subprocess
import sys

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'ml_1d_prepare.py'


def test_cli_distinguishes_receipts_from_missing_candles(tmp_path):
    snapshot = dict(created_at='2026-12-01T00:04:01+00:00',
        source_timestamps=dict(provider='okx', last_closed_candle_ms=1796083200000),
        data_quality_flags=dict(data_quality='good', stale=False, demo_data=False),
        indicator_values=dict(rsi=40, rsi_slope=-2, stoch_rsi_k=25, stoch_rsi_d=30,
                              bollinger_bandwidth=.2, volume_ratio=None))
    row = dict(id='published', environment='production', strategy_name='close_top5',
        strategy_version='v60_close_top5', timeframe='1D', voided=False, exchange='okx',
        generated_at='2026-12-01T00:04:00+00:00',
        receipt_at='2026-12-01T00:05:00+00:00', snapshot=snapshot)
    p = tmp_path / 'input.json'
    p.write_text(json.dumps(dict(as_of='2026-12-09T12:00:00+00:00',
        rows=[row, row | dict(id='unpublished', receipt_at=None)])))
    before = p.read_bytes()
    result = subprocess.run([sys.executable, str(SCRIPT), str(p), '--feature-version',
        'daily_stored_technicals_core_v2'], text=True, capture_output=True, check=True)
    report = json.loads(result.stdout)
    assert report['rejected_reasons'] == dict(MISSING_CANDLE_EVIDENCE=1, MISSING_ACCEPTED_RECEIPT=1)
    assert report['feature_version'] == 'daily_stored_technicals_core_v2'
    assert report['prepared_rows'] == 0 and report['training_ready'] is False
    assert p.read_bytes() == before
