# Daily publication receipts

The active close-report path passes original persisted signal IDs to the
public, primary private and extra-private senders. With
PUBLICATION_EVIDENCE_ENABLED=true each nonempty report records a distinct
attempt and Telegram response. ACCEPTED is provider acceptance, not human
delivery, an order fill or training eligibility.

Destination claims hash the chat ID and exact message, scoped to deployment
environment, and expire after seven days. These claims require remote KV;
there is no local-file fallback. An uncertain send retains its claim.
An accepted send remains successful if receipt persistence fails. A later
duplicate claim returns false, not a fabricated successful receipt.

This intentionally prioritizes avoiding duplicate sends over automatic
recovery. Operators must inspect unresolved attempts; do not delete claims
or resend blindly. A changed message has a different claim. This is not an
unconditional exactly-once delivery guarantee.

Empty reports retain destination dedup but cannot link to signal evidence.
The existing outer daily claim and scheduling remain unchanged. No migration,
new trading behavior, historic backfill or research promotion is included.

Pre-release: production KV variable names and production scope were confirmed
without exposing values. This is configuration evidence only, not a live
KV connectivity test. Review runtime evidence after the next normal daily send.

## Monitoring the daily close

After deployment, an operator can read GET `/api/closes/publication-health`.
It uses one PostgreSQL SELECT scoped to the current environment and seven UTC
generation dates. It makes no KV or Telegram calls. HTTP 503 means the report
is unavailable. Treat that separately from a day with no signals.

Each daily close_top5 signal counts once even with multiple destinations.
Accepted means at least one provider acceptance for that signal. Private
acceptance cannot prove public channel delivery. Rejected and unresolved
counts include signals with mixed results across destinations, so they may
overlap accepted. Counts cover generated candidates, including retries.
An unlinked candidate is not necessarily an intended final pick.

During the scheduled retry hour (08:00–09:00 SGT), incomplete coverage is
pending. Afterward, investigate no_attempt, no_acceptance or partial. For
no_signals, check the scheduler and data freshness before assuming a failure.
This reporting threshold has no effect on the publisher's own time window.

Search production logs for daily_publication on /api/cron/close. The
claim_blocked event includes a sanitized kv_category. Check provider usage
for quota or rate_limited, deployment configuration for unconfigured or
access_denied, and connectivity or service health for timeout, connection
or provider_5xx. Unknown means the available evidence is insufficient.
Duplicate claims are intentionally suppressed. For accepted_receipt_write_failed
check database health and reconcile evidence without resending. The report
is on demand and these diagnostics do not send notifications.

## December 13, 2026 investigation

Production close logs show 18 blocked destination claims across nine scheduled
runs between 08:04 and 08:49 SGT. All eight stored 1D candidates had zero
linked attempts. The durable claim failed before the attempt insert and
Telegram request. Failed claims are different from a returned duplicate.
A read-only check found 5/5 accepted on each of December 11, 12, 14, 15 and 16.

The 1D manager separately logged KVError while reading the book from 10:02
through 12:13 SGT. This supports a wider KV incident but does not establish
continuous downtime.

Provider notices confirm 90% usage on December 11 at 22:41 SGT and exhaustion
of the 500,000-command monthly limit on December 12 at 18:26 SGT. The plan
update notice arrived December 13 at 12:13:18 SGT, 16 seconds after the last
observed manager KVError. Quota exhaustion is the best-supported explanation
for the missed publication. The claim handler discarded exception details,
so individual request responses cannot be verified. HTTP 429 traces observed
during the investigation were for Hyperliquid. PR #580 reduced repeated KV
reads for closed trades. The exact share of commands from each job is unknown.
Do not clear claims, resend or create inferred receipts.
