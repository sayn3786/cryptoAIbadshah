"""Pure offline 1D evidence review. No DB/network/import of the application."""
from collections import Counter
from datetime import datetime, timedelta, timezone

VERSION = 'daily_publication_review_v1'


def _time(value):
    if not isinstance(value, str):
        return None
    try:
        result = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return result.astimezone(timezone.utc) if result.utcoffset() is not None else None
    except ValueError:
        return None


def assess(row, *, as_of):
    reasons = []
    if (row.get('environment') != 'production' or row.get('strategy_name') != 'close_top5'
            or row.get('timeframe') != '1D'):
        reasons.append('OUT_OF_SCOPE')
    if not isinstance(row.get('strategy_version'), str) or not row['strategy_version'].strip():
        reasons.append('MISSING_STRATEGY_VERSION')
    if row.get('voided') is not False:
        reasons.append('VOID_STATUS_UNVERIFIED')
    times = {key: _time(row.get(key)) for key in
             ('generated_at', 'candle_close_time', 'receipt_at', 'entry_filled_at', 'closed_at')}
    for key in ('generated_at', 'candle_close_time', 'receipt_at'):
        if times[key] is None:
            reasons.append('MISSING_OR_INVALID_' + key.upper())
    generated, candle, receipt, entry, closed = times.values()
    if generated and candle and generated < candle:
        reasons.append('GENERATION_BEFORE_CANDLE_CLOSE')
    if generated and receipt and receipt < generated:
        reasons.append('RECEIPT_BEFORE_GENERATION')
    if any(t and t > as_of for t in times.values()):
        reasons.append('FUTURE_EVIDENCE')
    snap = row.get('snapshot')
    if not isinstance(snap, dict) or not snap.get('indicator_values'):
        reasons.append('MISSING_SNAPSHOT')
    else:
        flags = snap.get('data_quality_flags')
        if (not isinstance(flags, dict) or flags.get('data_quality') != 'good'
                or flags.get('demo_data') is not False or flags.get('stale') is not False):
            reasons.append('SNAPSHOT_QUALITY_UNVERIFIED')
    status = row.get('status')
    if status == 'CANCELLED' and row.get('close_reason') == 'NEVER_FILLED':
        reasons.append('NEVER_FILLED_NOT_RETURN_LABEL')
    elif status in ('PENDING', 'OPEN', 'PARTIAL_TP'):
        reasons.append('OUTCOME_NOT_TERMINAL')
    elif status not in ('TP_HIT', 'SL_HIT', 'CLOSED', 'EXPIRED'):
        reasons.append('UNSUPPORTED_OUTCOME')
    if entry is None:
        reasons.append('ENTRY_TIME_UNVERIFIED')
    if closed is None:
        reasons.append('CLOSE_TIME_UNVERIFIED')
    if closed and generated and closed < generated:
        reasons.append('CLOSE_BEFORE_GENERATION')
    if closed and receipt and closed < receipt:
        reasons.append('CLOSE_BEFORE_RECEIPT')
    if closed and entry and closed < entry:
        reasons.append('CLOSE_BEFORE_ENTRY')
    # Conservative proposed research entry: first full 1H bar strictly after
    # receipt. Existing tracker outcomes are not recomputed or relabelled here.
    earliest = (receipt.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
                if receipt else None)
    if entry and earliest and entry < earliest:
        reasons.append('ENTRY_BEFORE_PROPOSED_RESEARCH_START')
    evidence = row.get('execution_evidence')
    if evidence == 'candle_simulation':
        category = 'SIMULATED_TRACKER_OUTCOME'
    elif evidence == 'broker_fill' and row.get('broker_fill_verified') is True:
        category = 'DECLARED_BROKER_EVIDENCE_REQUIRES_AUDIT'
    else:
        category = 'EXECUTION_EVIDENCE_UNVERIFIED'
        reasons.append('EXECUTION_EVIDENCE_UNVERIFIED')
    return {'signal_id': row.get('id'), 'strategy_version': row.get('strategy_version'),
            'generation_day_utc': generated.date().isoformat() if generated else None,
            'category': category, 'review_candidate': not reasons,
            'rejection_reasons': reasons,
            'proposed_research_entry_not_before': earliest.isoformat() if earliest else None,
            'training_eligible': False, 'label': None}


def review_export(rows, *, as_of):
    if as_of.utcoffset() is None:
        raise ValueError('AS_OF_MUST_BE_TIMEZONE_AWARE')
    if not isinstance(rows, list) or len(rows) > 10000:
        raise ValueError('EXPECTED_AT_MOST_10000_ROWS')
    ids = [r.get('id') if isinstance(r, dict) else None for r in rows]
    if any(not isinstance(i, str) or not i.strip() for i in ids) or len(ids) != len(set(ids)):
        raise ValueError('MISSING_OR_DUPLICATE_SIGNAL_ID')
    results = [assess(row, as_of=as_of) for row in rows]
    return {'version': VERSION, 'as_of': as_of.isoformat(), 'training_ready': False,
            'rows': results, 'counts': {'total': len(results),
            'review_candidates': sum(r['review_candidate'] for r in results),
            'rejection_reasons': dict(Counter(x for r in results for x in r['rejection_reasons']))}}
