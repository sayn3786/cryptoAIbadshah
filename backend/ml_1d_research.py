"""Offline daily publication prototype; never imported by publishing/trading.

Target is 24-hour spot direction after publication, not tracker or account P&L.
Use all qualifying published signals, irrespective of their eventual status.
"""
from datetime import datetime, timedelta, timezone
import math

FEATURE_VERSION = 'daily_stored_technicals_v1'
LABEL_VERSION = 'post_receipt_next_hour_24h_spot_20bps_v1'
FEATURES = ('rsi', 'rsi_slope', 'stoch_rsi_k', 'stoch_rsi_d',
            'bollinger_bandwidth', 'volume_ratio')
CORE_FEATURE_VERSION = 'daily_stored_technicals_core_v2'
FEATURE_PROFILES = {FEATURE_VERSION: FEATURES, CORE_FEATURE_VERSION: FEATURES[:-1]}
SOURCES = frozenset({'okx', 'binance', 'bybit', 'gateio', 'kucoin', 'mexc', 'htx', 'lbank'})
HOUR_MS = 3_600_000


class Rejected(ValueError):
    pass


def aware(value):
    try:
        t = datetime.fromisoformat(value.replace('Z', '+00:00')) if isinstance(value, str) else value
        if not isinstance(t, datetime) or t.utcoffset() is None:
            raise ValueError()
        return t.astimezone(timezone.utc)
    except (ValueError, TypeError):
        raise Rejected('INVALID_TIMESTAMP') from None


def number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise Rejected('MISSING_OR_NONFINITE_FEATURE')
    return float(value)


def feature_record(row, *, as_of, feature_version=FEATURE_VERSION):
    if feature_version not in FEATURE_PROFILES:
        raise Rejected('UNKNOWN_FEATURE_VERSION')
    cutoff = aware(as_of)
    if (row.get('environment') != 'production' or row.get('strategy_name') != 'close_top5'
            or row.get('timeframe') != '1D' or row.get('voided') is not False
            or not row.get('id') or not row.get('strategy_version')):
        raise Rejected('INVALID_SCOPE')
    generated, receipt = aware(row.get('generated_at')), aware(row.get('receipt_at'))
    snap = row.get('snapshot') or {}
    created = aware(snap.get('created_at'))
    source_times = snap.get('source_timestamps') or {}
    source = source_times.get('provider')
    closed_ms = source_times.get('last_closed_candle_ms')
    if source not in SOURCES or row.get('exchange') != source:
        raise Rejected('SOURCE_UNVERIFIED')
    if type(closed_ms) is not int or closed_ms < 0:
        raise Rejected('SOURCE_CANDLE_TIME_UNVERIFIED')
    try:
        candle_close = datetime.fromtimestamp(closed_ms / 1000, timezone.utc)
    except (OverflowError, OSError, ValueError):
        raise Rejected('SOURCE_CANDLE_TIME_UNVERIFIED') from None
    if not candle_close <= generated <= created <= receipt <= cutoff:
        raise Rejected('FEATURE_AVAILABILITY_UNVERIFIED')
    if generated - candle_close > timedelta(minutes=30):
        raise Rejected('STALE_FEATURE_CANDLE')
    flags = snap.get('data_quality_flags') or {}
    if (flags.get('data_quality') != 'good' or flags.get('stale') is not False
            or flags.get('demo_data') is not False):
        raise Rejected('INVALID_QUALITY')
    values = snap.get('indicator_values') or {}
    features = {name: number(values.get(name)) for name in FEATURE_PROFILES[feature_version]}
    if any(not 0 <= features[k] <= 100 for k in ('rsi', 'stoch_rsi_k', 'stoch_rsi_d')):
        raise Rejected('FEATURE_OUT_OF_RANGE')
    if features['bollinger_bandwidth'] < 0 or features.get('volume_ratio', 0) < 0:
        raise Rejected('FEATURE_OUT_OF_RANGE')
    entry = receipt.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    return dict(signal_id=row['id'], strategy_version=row['strategy_version'],
                feature_version=feature_version, source=source, features=features,
                publication_day=receipt.date().isoformat(), receipt_at=receipt.isoformat(),
                entry_at_ms=int(entry.timestamp()*1000),
                exit_at_ms=int((entry+timedelta(hours=24)).timestamp()*1000))


def price_label(record, candles, *, source, as_of):
    if (record.get('feature_version') not in FEATURE_PROFILES or source not in SOURCES
            or source != record.get('source')):
        raise Rejected('LABEL_SOURCE_OR_VERSION_MISMATCH')
    start, end = record.get('entry_at_ms'), record.get('exit_at_ms')
    receipt = aware(record.get('receipt_at'))
    expected_start = int((receipt.replace(minute=0, second=0, microsecond=0)
                          + timedelta(hours=1)).timestamp() * 1000)
    if (type(start) is not int or type(end) is not int or start % HOUR_MS
            or start != expected_start
            or end != start + 24*HOUR_MS
            or int(aware(as_of).timestamp()*1000) < end):
        raise Rejected('LABEL_NOT_MATURE_OR_INVALID_WINDOW')
    if not isinstance(candles, list) or len(candles) != 24:
        raise Rejected('EXPECTED_24_HOURLY_CANDLES')
    for i, c in enumerate(candles):
        if (not isinstance(c, dict) or type(c.get('timestamp')) is not int
                or c['timestamp'] != start+i*HOUR_MS):
            raise Rejected('GAPPED_DUPLICATE_OR_UNSORTED_CANDLES')
        o, h, l, close = (number(c.get(k)) for k in ('open', 'high', 'low', 'close'))
        if not 0 < l <= min(o, close) <= max(o, close) <= h:
            raise Rejected('INVALID_OHLC')
    ret = (candles[-1]['close']/candles[0]['open']-1)*10000
    if not math.isfinite(ret):
        raise Rejected('NONFINITE_LABEL_RETURN')
    direction = 'UP' if ret > 20 else 'DOWN' if ret < -20 else 'NEUTRAL'
    return dict(signal_id=record['signal_id'], label_version=LABEL_VERSION,
                source=source, entry_at_ms=start, exit_at_ms=end,
                available_at=aware(as_of).isoformat(), gross_spot_return_bps=ret,
                direction=direction, execution_pnl_verified=False)


def purged_split(records, *, validation_start, test_start):
    """Group by UTC publication day; purge outcomes overlapping the next split."""
    valid, test = aware(validation_start), aware(test_start)
    if not valid < test or any(t.time().isoformat() != '00:00:00' for t in (valid,test)):
        raise Rejected('SPLITS_REQUIRE_ORDERED_UTC_MIDNIGHTS')
    out = dict(train=[], validation=[], test=[], purged=[])
    ids=set()
    versions=set()
    for r in records:
        if r['signal_id'] in ids:
            raise Rejected('DUPLICATE_SIGNAL')
        ids.add(r['signal_id'])
        receipt=aware(r['receipt_at'])
        versions.add(r.get('feature_version'))
        expected_start = int((receipt.replace(minute=0, second=0, microsecond=0)
                              + timedelta(hours=1)).timestamp() * 1000)
        if (r.get('feature_version') not in FEATURE_PROFILES or len(versions) > 1
                or r.get('publication_day') != receipt.date().isoformat()
                or type(r.get('entry_at_ms')) is not int
                or type(r.get('exit_at_ms')) is not int
                or r['entry_at_ms'] != expected_start
                or r['exit_at_ms'] != expected_start + 24 * HOUR_MS):
            raise Rejected('INVALID_OR_MIXED_SPLIT_RECORDS')
        end=datetime.fromtimestamp(r['exit_at_ms']/1000,timezone.utc)
        if receipt < valid:
            group='train' if end < valid else 'purged'
        elif receipt < test:
            group='validation' if end < test else 'purged'
        else:
            group='test'
        out[group].append(r)
    return out
