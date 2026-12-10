-- Bounded offline research input; read-only and no tracker outcome selection.
BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL statement_timeout = '5000ms';
WITH rows AS (
    SELECT s.id::text, s.symbol, s.exchange, s.environment,
           s.strategy_name, s.strategy_version, s.timeframe, s.generated_at,
           EXISTS (SELECT 1 FROM signal_voids v WHERE v.signal_id = s.id) AS voided,
           (SELECT MIN(r.response_received_at)
            FROM publication_attempt_signals l
            JOIN publication_attempts a ON a.id = l.attempt_id
            JOIN publication_receipts r ON r.attempt_id = a.id
            WHERE l.signal_id = s.id AND a.environment = 'production'
              AND r.outcome = 'ACCEPTED') AS receipt_at,
           jsonb_build_object(
               'created_at', snap.created_at,
               'source_timestamps', snap.source_timestamps,
               'indicator_values', snap.indicator_values,
               'data_quality_flags', snap.data_quality_flags) AS snapshot
    FROM signals s
    LEFT JOIN signal_indicator_snapshots snap ON snap.signal_id = s.id
    WHERE s.environment = 'production'
      AND s.strategy_name = 'close_top5' AND s.timeframe = '1D'
      AND s.generated_at BETWEEN now() - interval '90 days' AND now()
    ORDER BY s.generated_at, s.id LIMIT 1000
)
SELECT jsonb_build_object('as_of', now(), 'rows',
                         COALESCE(jsonb_agg(to_jsonb(rows)), '[]'::jsonb)) AS extract
FROM rows;
ROLLBACK;
