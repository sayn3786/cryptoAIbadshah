BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL statement_timeout = '5000ms';
WITH scoped AS (
 SELECT s.*, snap.indicator_values, snap.source_timestamps, snap.data_quality_flags,
        snap.input_candle_count, snap.created_at AS snapshot_created_at,
        (SELECT MIN(r.response_received_at) FROM publication_attempt_signals l
         JOIN publication_attempts a ON a.id=l.attempt_id
         JOIN publication_receipts r ON r.attempt_id=a.id
         WHERE l.signal_id=s.id AND a.environment='production'
           AND r.outcome='ACCEPTED') AS receipt_at
 FROM signals s LEFT JOIN signal_indicator_snapshots snap ON snap.signal_id=s.id
 WHERE s.environment='production' AND s.strategy_name='close_top5' AND s.timeframe='1D'
   AND s.generated_at BETWEEN CURRENT_TIMESTAMP-INTERVAL '90 days' AND CURRENT_TIMESTAMP
)
SELECT jsonb_build_object(
 'checked_at',CURRENT_TIMESTAMP,
 'status_counts',(SELECT jsonb_object_agg(status,n) FROM (SELECT status,COUNT(*) n FROM scoped GROUP BY status)t),
 'quality_counts',(SELECT jsonb_object_agg(quality,n) FROM (SELECT COALESCE(data_quality_flags->>'data_quality','missing') quality,COUNT(*) n FROM scoped GROUP BY 1)t),
 'flags',(SELECT jsonb_build_object(
   'total',COUNT(*),'demo',COUNT(*) FILTER(WHERE data_quality_flags->>'demo_data'='true'),
   'stale',COUNT(*) FILTER(WHERE data_quality_flags->>'stale'='true'),
   'empty_indicators',COUNT(*) FILTER(WHERE indicator_values IS NULL OR indicator_values='{}'::jsonb),
   'zero_input_candles',COUNT(*) FILTER(WHERE input_candle_count IS NULL OR input_candle_count=0),
   'missing_closed_candle_source',COUNT(*) FILTER(WHERE source_timestamps->>'last_closed_candle_ms' IS NULL),
   'generated_before_candle_close',COUNT(*) FILTER(WHERE generated_at<candle_close_time),
   'snapshot_created_after_receipt',COUNT(*) FILTER(WHERE snapshot_created_at>receipt_at),
   'receipt_before_generation',COUNT(*) FILTER(WHERE receipt_at<generated_at),
   'terminal_without_closed_at',COUNT(*) FILTER(WHERE status IN ('TP_HIT','SL_HIT','CLOSED','EXPIRED','CANCELLED') AND closed_at IS NULL),
   'terminal_without_return',COUNT(*) FILTER(WHERE status IN ('TP_HIT','SL_HIT','CLOSED','EXPIRED','CANCELLED') AND realized_return_pct IS NULL),
   'closed_before_receipt',COUNT(*) FILTER(WHERE closed_at<receipt_at),
   'with_accepted_receipt_and_closed_at',COUNT(*) FILTER(WHERE receipt_at IS NOT NULL AND closed_at IS NOT NULL)
 ) FROM scoped),
 'source_timestamp_example',(SELECT source_timestamps FROM scoped ORDER BY generated_at DESC LIMIT 1),
 'quality_flag_example',(SELECT data_quality_flags FROM scoped ORDER BY generated_at DESC LIMIT 1)
) AS audit;
ROLLBACK;
