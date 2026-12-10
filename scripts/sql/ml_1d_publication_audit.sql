-- Review-only audit. No writes, collection hook, messaging, or execution.
BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL statement_timeout = '5000ms';
WITH scoped AS (
    SELECT id, strategy_version, generated_at, status
    FROM public.signals
    WHERE environment = 'production'
      AND strategy_name = 'close_top5' AND timeframe = '1D'
      AND generated_at >= CURRENT_TIMESTAMP - INTERVAL '90 days'
      AND generated_at <= CURRENT_TIMESTAMP
)
SELECT s.strategy_version, COUNT(*) AS recorded_signals,
       COUNT(DISTINCT (s.generated_at AT TIME ZONE 'UTC')::date) AS generation_days,
       COUNT(*) FILTER (WHERE EXISTS (
           SELECT 1 FROM public.signal_indicator_snapshots snap
           WHERE snap.signal_id = s.id)) AS with_stored_snapshot,
       COUNT(*) FILTER (WHERE EXISTS (
           SELECT 1 FROM public.publication_attempt_signals link
           JOIN public.publication_attempts attempt ON attempt.id = link.attempt_id
           JOIN public.publication_receipts receipt ON receipt.attempt_id = attempt.id
           WHERE link.signal_id = s.id AND attempt.environment = 'production'
             AND receipt.outcome = 'ACCEPTED')) AS with_accepted_receipt,
       COUNT(*) FILTER (WHERE EXISTS (
           SELECT 1 FROM public.signal_voids v WHERE v.signal_id = s.id)) AS voided_signals,
       MIN(s.generated_at) AS first_generated, MAX(s.generated_at) AS last_generated
FROM scoped s GROUP BY s.strategy_version ORDER BY s.strategy_version;
ROLLBACK;
