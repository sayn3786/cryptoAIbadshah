"""Refresh from local read-only exports. Network access is limited to public spot candles."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from datetime import datetime, timezone
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import ml_1d_readiness as readiness

research = readiness.research


def fetch(symbol, f):
    start, end = f['entry_at_ms'], f['exit_at_ms']
    source = f['source']
    if not symbol.isalnum():
        raise ValueError('INVALID_SYMBOL')
    if source == 'okx':
        base = 'https://www.okx.com/api/v5/market/history-candles'
        params = {'instId': symbol+'-USDT', 'bar': '1H', 'after': end, 'limit': 100}
    elif source == 'gateio':
        base = 'https://api.gateio.ws/api/v4/spot/candlesticks'
        params = {'currency_pair': symbol+'_USDT', 'interval': '1h',
                  'from': start//1000, 'to': end//1000-1}
    else:
        raise ValueError('UNSUPPORTED_SOURCE')
    url = base + '?' + urlencode(params)
    with urlopen(Request(url, headers={'User-Agent': 'CryptoStars-offline-research/1.0'}),
                 timeout=15) as response:
        payload = json.loads(response.read(1000000))
    if source == 'okx':
        if payload.get('code') != '0':
            raise ValueError('PROVIDER_REJECTED')
        bars = [(int(k[0]), k[1], k[2], k[3], k[4]) for k in payload['data'] if k[8] == '1']
    else:
        bars = [(int(k[0])*1000, k[5], k[3], k[4], k[2]) for k in payload]
    candles = [dict(timestamp=t, open=float(o), high=float(h), low=float(l), close=float(c))
               for t, o, h, l, c in sorted(bars) if start <= t < end]
    return dict(source=source, candles=candles, request_url=url,
                retrieved_at=datetime.now(timezone.utc).isoformat())


def index(rows, key):
    result = {key(row): row for row in rows}
    if len(rows) != len(result):
        raise ValueError('DUPLICATE_SIGNAL')
    return result


def merge(old, audit, delta):
    cutoff = research.aware(audit['cutoff'])
    if cutoff < research.aware(old['as_of']):
        raise ValueError('STALE_AUDIT')
    rows = index(old['rows'] + delta, lambda r: r['id'])
    verified = index(audit['data'], lambda r: r['id'])
    if rows.keys() != verified.keys():
        raise ValueError('INCOMPLETE_EXPORT')
    evidence = {}
    changed = []
    for sid, row in rows.items():
        current = verified[sid]
        if type(current['voided']) is not bool:
            raise ValueError('VOID_UNVERIFIED')
        receipt = current['receipt_at']
        if receipt:
            receipt = research.aware(receipt).isoformat()
        prior = row.get('receipt_at')
        if prior:
            prior = research.aware(prior).isoformat()
        if 'voided' in row and (row['voided'], prior) != (current['voided'], receipt):
            changed.append(sid)
        rows[sid] = dict(row, receipt_at=receipt, voided=current['voided'])
        if not receipt or current['voided']:
            continue
        try:
            f = research.feature_record(rows[sid], as_of=cutoff,
                                        feature_version=research.CORE_FEATURE_VERSION)
        except research.Rejected:
            continue  # Preparation reports the specific feature rejection.
        if f['exit_at_ms'] > cutoff.timestamp()*1000:
            continue
        cached = old['candles_by_signal'].get(sid) if sid not in changed else None
        item = cached or fetch(row['symbol'], f)
        research.price_label(f, item['candles'], source=item['source'], as_of=cutoff)
        evidence[sid] = item
    # The database export precedes any new downloads. Never backdate availability.
    completed = max([cutoff] + [research.aware(v['retrieved_at']) for v in evidence.values()])
    return dict(rows=list(rows.values()), as_of=completed.isoformat(), candles_by_signal=evidence,
                source_extract_as_of=cutoff.isoformat()), changed


def preserve(old, fresh, changed):
    previous = index(old['rows'], lambda r: r['features']['signal_id'])
    verified = 0
    for row in fresh['rows']:
        sid = row['features']['signal_id']
        prior = previous.pop(sid, None)
        if prior and sid not in changed:
            candidate = dict(row, label=dict(row['label'], available_at=prior['label']['available_at']))
            if candidate != prior:
                raise ValueError('PRIOR_RECORD_DRIFT')
            row['label'] = candidate['label']
            verified += 1
    if set(previous) - set(changed):
        raise ValueError('LOST_PRIOR_RECORD')
    return verified


def load_checkpoint(prev):
    raw = (prev/'prepared.json').read_bytes()
    checkpoint = json.loads((prev/'checkpoint.json').read_bytes())
    if hashlib.sha256(raw).hexdigest() != checkpoint['prepared_sha256']:
        raise ValueError('PREVIOUS_PREPARED_MISMATCH')
    return json.loads(raw)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('previous', type=Path)
    parser.add_argument('folder', type=Path)
    args = parser.parse_args()
    prev, dest = args.previous, args.folder

    def write(name, obj):
        raw = json.dumps(obj, allow_nan=False, indent=None if name == "input.json" else 2).encode()
        with (dest/name).open('xb') as file:
            file.write(raw)
        return hashlib.sha256(raw).hexdigest()

    old = load_checkpoint(prev)
    raw = (prev/'input.json').read_bytes()
    if hashlib.sha256(raw).hexdigest() != old['source_sha256']:
        raise ValueError('PREVIOUS_SOURCE_MISMATCH')
    data, changed = merge(json.loads(raw), json.loads((dest/'audit.json').read_bytes()),
                          json.loads((dest/'delta.json').read_bytes()))
    write('input.json', data)
    prepared = json.loads(subprocess.check_output([
        sys.executable, str(Path(__file__).with_name('ml_1d_prepare.py')), str(dest/'input.json'),
        '--feature-version', research.CORE_FEATURE_VERSION]))
    verified = preserve(old, prepared, changed)
    report = readiness.assess(prepared, validation_start=readiness.VALIDATION_START,
                              test_start=readiness.TEST_START)
    report['prepared_input_sha256'] = write('prepared.json', prepared)
    write('readiness.json', report)
    summary = dict(prepared, prior_rows_verified=verified, evidence_changes=changed,
                   coverage=report['coverage'], prepared_sha256=report['prepared_input_sha256'],
                   model_fitted=False)
    del summary['rows']
    write('checkpoint.json', summary)
    print(json.dumps(summary, indent=2))


if __name__ == '__main__':
    main()
