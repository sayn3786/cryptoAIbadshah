#!/usr/bin/env python3
"""Offline preparation from local JSON only. No model fitting or production I/O.

Input: {as_of, rows, candles_by_signal: {id: {source, candles}}}.
Missing evidence is reported, never fetched or reconstructed automatically.
"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'backend'))
import ml_1d_research as research


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('input',type=Path)
    p.add_argument('--feature-version', choices=tuple(research.FEATURE_PROFILES),
                   default=research.FEATURE_VERSION)
    args=p.parse_args()
    if args.input.stat().st_size>10_000_000:p.error('Input exceeds 10 MB')
    raw=args.input.read_bytes();data=json.loads(raw)
    rows=data.get('rows');cutoff=research.aware(data.get('as_of'))
    if not isinstance(rows,list) or len(rows)>10000:p.error('Expected at most 10000 rows')
    ids=[r.get('id') if isinstance(r,dict) else None for r in rows]
    if any(not isinstance(i,str) or not i for i in ids) or len(ids)!=len(set(ids)):
        p.error('Missing or duplicate IDs')
    out=[];reasons=Counter()
    for row in rows:
        try:
            if row.get('receipt_at') is None:
                raise research.Rejected('MISSING_ACCEPTED_RECEIPT')
            features=research.feature_record(row,as_of=cutoff,feature_version=args.feature_version)
            if features['exit_at_ms'] > int(cutoff.timestamp() * 1000):
                raise research.Rejected('LABEL_NOT_MATURE')
            evidence=data.get('candles_by_signal',{}).get(row['id'],{})
            if not evidence:
                raise research.Rejected('MISSING_CANDLE_EVIDENCE')
            label=research.price_label(features,evidence.get('candles'),source=evidence.get('source'),as_of=cutoff)
            out.append({'features':features,'label':label,'training_eligible':False})
        except research.Rejected as e:reasons[str(e)]+=1
    print(json.dumps({'feature_version':args.feature_version,'label_version':research.LABEL_VERSION,
        'as_of':cutoff.isoformat(),'source_sha256':hashlib.sha256(raw).hexdigest(),
        'input_rows':len(rows),'prepared_rows':len(out),'rejected_reasons':dict(reasons),
        'training_ready':False,'rows':out},indent=2,allow_nan=False))


if __name__=='__main__':main()
