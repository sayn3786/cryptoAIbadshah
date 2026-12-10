#!/usr/bin/env python3
"""Review an authorized local JSON export; no database or provider connection."""
import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from ml_1d_export import review_export


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path)
    parser.add_argument('--as-of', required=True, help='Fixed timezone-aware evidence cutoff')
    args = parser.parse_args()
    if args.input.stat().st_size > 10_000_000:
        parser.error('Input exceeds 10 MB')
    raw = args.input.read_bytes()
    try:
        result = review_export(json.loads(raw), as_of=datetime.fromisoformat(args.as_of))
    except (ValueError, TypeError):
        parser.error('Invalid input: require unique signal IDs and a timezone-aware cutoff')
    result['source_sha256'] = hashlib.sha256(raw).hexdigest()
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
