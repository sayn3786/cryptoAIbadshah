-- Read-only. Keep early publication days even after they age past 90 days.
WITH evidence AS (
  SELECT s.id, s.generated_at, EXISTS (
    SELECT 1 FROM signal_voids v WHERE v.signal_id=s.id
  ) AS voided, min(r.response_received_at) AS receipt_at
  FROM signals s
  LEFT JOIN publication_attempt_signals l ON l.signal_id=s.id
  LEFT JOIN publication_attempts a ON a.id=l.attempt_id
    AND a.environment=s.environment AND a.channel='telegram'
  LEFT JOIN publication_receipts r ON r.attempt_id=a.id AND r.outcome='ACCEPTED'
  WHERE s.environment='production' AND s.strategy_name='close_top5'
    AND s.timeframe='1D' AND s.generated_at >= '2026-10-27T00:00:00Z'
    AND s.generated_at <= now()
  GROUP BY s.id,s.generated_at
)
SELECT to_json(now()) AS cutoff, json_agg(evidence ORDER BY generated_at,id) AS data
FROM evidence;

-- Replace NEW_IDS with quoted UUIDs from the audit absent from previous input.
SELECT json_build_object('id',s.id,'symbol',s.symbol,'environment',s.environment,
  'strategy_name',s.strategy_name,'strategy_version',s.strategy_version,
  'timeframe',s.timeframe,'exchange',s.exchange,'generated_at',s.generated_at,
  'snapshot',json_build_object('created_at',i.created_at,'indicator_values',i.indicator_values,
    'source_timestamps',i.source_timestamps,'data_quality_flags',i.data_quality_flags)) AS row
FROM signals s LEFT JOIN signal_indicator_snapshots i ON i.signal_id=s.id
WHERE s.environment='production' AND s.strategy_name='close_top5'
  AND s.timeframe='1D' AND s.id IN (NEW_IDS)
ORDER BY s.generated_at,s.id;
