# Scalp observation pilot — approval draft

Current status, 2026-12-05: PR #481 merged as `ea7c114` and deployed; migration
027 was applied with owner approval on 2026-11-30 and verified with an empty
journal, all constraints/indexes and the enabled immutability trigger. Current
verified preflight deployment is `1c9a9ee` (PR #524). No cohort is constructed or supplied by production;
collection remains inactive. Historical release gates below describe the
pre-release review, not a pending migration approval.

The prospective draft `scalp-observation-cohort-20261207.json` proposes one BTC
setup at the 2026-12-07 13:00 UTC candle close, observed only until 13:15 UTC
(21:00–21:15 Singapore). This is Monday inside the default scalp session, not
a weekend trial. `slot_ms` is the causing candle CLOSE, not its opening time.
The normal scheduler's 13:01 pass may consider that setup; later slots do not
qualify. If BTC is ineligible or already held, the journal stays EMPTY. Do not
lower filters, place a test trade, rerun execution or extend the cohort.

The owner corrected the public scalp account address on 2026-12-05. The manifest
now binds its lowercase SHA256. An authenticated production preflight on deployment
`dpl_FUpgS7p6NqxetuPYLgmESTTMBzWH` (`1c9a9ee`) returned `ok: true`, with all
five checks true: production environment, testnet network, original scalp context,
valid configured address and exact account match. The result was recorded at
15:08:04 UTC. No collection was activated.

The earlier 13:59:02 UTC venue check and the first failed account comparison
concerned a different address; neither supplies venue evidence for this corrected
cohort. Recheck positions and venue state for the corrected account before any
approved capture. Configuration consistency does not prove ownership. No raw
address or signing key is stored in the draft. The operator remains unassigned.
The separately configured 1D books are outside this cohort. The draft has no
production loader, schedules nothing and does not authorize invocation.

## Read-only runtime account comparison

PR #524 deployed the HL-admin-only diagnostic:
`GET /api/hl/scalp/observation-preflight?account_hash=<lowercase-address-SHA256>`.
Use an existing authorized operator session or the existing server-side admin
authentication. Do not weaken application login or copy admin tokens into URLs.
The normal production deployment must contain the reviewed endpoint before
using it; a local or preview result cannot verify production configuration.

It returns booleans for production environment, testnet network, unoverridden
scalp account context, valid configured address and exact hash match. It never
returns the configured address or digest, reads a signing key, contacts the
venue/database, claims Redis admission or invokes a pilot. Responses are
`Cache-Control: no-store`. Invalid digests return 400; unavailable checks return
a sanitized 503; completed comparisons return 200 with `ok` and their checks.

Record a production response with all checks true before considering this
cohort ready for collection approval. This check is configuration consistency,
not account ownership, venue state, schema verification or durable-store
availability. It does not activate collection and does not replace the pilot's
per-call account/window guards. The successful production result is recorded above and in the manifest.

Prepared 2026-11-28. Inactive. This is the scalp order journal pilot, separate
from the account-info runner in `testnet-observation-pilot.md`.

Updated 2026-11-29: `scalp_observation_pilot.PilotCaller` implements an explicit
caller with an immutable `PilotScope`, one-hour maximum window, durable cohort
claim, atomic post-protection flush and optional local status callback. It is
not imported or constructed by any production caller or scheduler.

Updated 2026-11-30: `_scalp_run` and `_scalp_hl` accept an explicit optional
`observation_pilot`. The value is forwarded only when supplied. The book offers
only new engine-market entries after its existing gates to `run_market`;
the pilot then performs its own account/window/cohort admission. Limits, held
positions, management, adds and flips are outside this observation path. The
HTTP cron route supplies no pilot, and no environment variable constructs one.
The tests exercise the real book, caller and capture with a synthetic executor,
and verify that duplicate/failed observation admission preserves trade sizing
and results. No live order, claim or persistence is performed by those tests.

## Release gate

PR #481 passed review and CI, merged and deployed. Its preview provisioning
failure was traced to Neon's branch quota, resolved by deleting one explicitly
approved archived preview branch, and the retry reached READY. Production
migration 027 was then separately approved, applied and catalog-verified.
The new read-only preflight endpoint and prospective cohort draft require their
own review and deployment validation. Do not treat passing local tests as a
verified production account match. No collection approval is supplied here.

## Proposed first cohort

One explicitly selected testnet account, one symbol, one setup slot and one
capture instance; at most eight events. Propose a one-hour UTC window (the
adapter's hard ceiling is 24 hours). Capture only an already eligible market
scalp and its initial SL/TP orders. If no eligible scalp occurs, finish EMPTY;
do not manufacture a trade, loosen a trading filter or extend the window.

Before activation the owner and operator must record these concrete values:

| Field | Required value before approval |
| --- | --- |
| Code | Reviewed deployed commit containing the integration |
| Schema | Verified migration 027 ledger entry and catalog checks |
| Environment | Explicit deployment namespace |
| Network | testnet |
| Account | Privately verified execution address; lowercase-address SHA256 in journal |
| Symbol and slot | One supported symbol and existing eligible setup slot in milliseconds |
| Window | Exact timezone-aware UTC start/end, no more than one hour proposed |
| Operator | One named operator observing completion; no concurrent instance |

No address, credentials, scheduled start or slot has been selected here.
The application does not construct a capture today. Explicit forwarding is
implemented; selecting and constructing an actual cohort still needs approval
and review before activation. The inactive caller uses
`kv.claim_durable` (Redis NX, no local-file fallback) to admit at most one
capture per environment/account/symbol/slot across processes. The claim lives
48 hours, longer than the whole one-hour window, and is never released or
retried. Changing the configured window does not change its key. Duplicate or
failed admission preserves the original market workflow without observation;
this claim is not a trade deduplication mechanism. A claim consumed by a crash
or rejected workflow is not reusable. Redis loss/eviction is outside this
guarantee; use the reviewed durable store and stop the pilot on store incidents.

## Schema approval and verification

Follow `scalp-observation-review.md` for read-only preflight and migration
dependencies. Obtain explicit approval to apply 027 to the verified target.
Apply the exact reviewed SQL once, then inspect its version entry, checks,
scope index and immutable trigger. Do not insert synthetic production evidence.
Schema approval does not approve collection, deployment or test trades.

## Inactive integration contract

The approved future caller will pass a fresh `BufferedCapture` through
`_scalp_market(..., observation_capture=capture)`. The complete existing
workflow, including emergency protection, must remain inside that call.
Supply a fresh testnet account snapshot and the reviewed fixed scope. The
scope check verifies configuration consistency; independently verify venue
account identity before approving collection.

`PilotCaller.run_market(market, setup, acct=acct, **kwargs)` supplies that capture
to the existing market function only after checking the configured deployment,
network, account, symbol, slot and window. It rechecks scope after the durable
claim. Capture itself rechecks account/window before observed sends. Construct
the caller only with an explicit reviewed engine; construction performs no I/O.
The optional report callback runs after the workflow and receives only
`admission`, `flush_status` and `event_count`. Its failure cannot replace the
workflow result/exception. `event_count` counts events handed to flush, not
committed rows; FAILED may have an ambiguous commit outcome. This callback is
not a durable completion ledger or a Telegram notifier.

The flush callback must have this transaction shape (illustration only;
not connected to a scheduler, engine or exchange):

```python
def flush(batch):
    with engine.begin() as connection:
        for event in batch:
            persist(event, connection)
```

The engine must be supplied explicitly by the reviewed caller; never create
a connection or persist within an order hook. Never catch individual insert
errors and continue the transaction. Never retry a failed/ambiguous batch or
the trading workflow to recreate evidence. A failed transaction must leave
zero rows from that batch; the disposable PostgreSQL test covers this.

## Completion and stop conditions

The operator records workflow protection outcome and `flush_status` separately.

| Status | Interpretation and action |
| --- | --- |
| EMPTY | No captured events; inspect eligibility/scope/window without retrying trades |
| FLUSHED | Callback returned; read back the scoped batch before accepting storage completeness |
| FAILED | Transaction failed or outcome ambiguous; stop further capture and reconcile read-only |
| OVERFLOW | More than eight events; whole batch discarded; stop and inspect scope |
| NOT_RUN | No completed capture invocation; investigate without assuming orders occurred |

Stop further observation on account mismatch, unexpected symbol/slot/network,
duplicate invocation, expiry, incomplete batch or persistence failure. Leave
existing trading/protection running unchanged; never cancel protection to stop
observation. Account mismatch/expiry may suppress individual events without
discarding earlier ones, so FLUSHED does not establish a complete cohort.
Process loss before flush may leave no journal; do not reconstruct missing rows.

## Evidence acceptance

Read back only the approved environment/account/symbol/slot/window. Group by
correlation ID; each observed call should have INTENT plus RESPONSE or UNKNOWN.
Document gaps and UNKNOWN outcomes explicitly. Match deterministic client IDs,
venue order IDs, sides and timestamps against independent venue orders/fills
before claiming attribution. Acknowledgments alone do not prove execution.

Record expected calls versus observed pairs, missing/ambiguous calls, batch
commit status and protection outcome. A single cohort only validates plumbing;
it cannot establish reliability rates or profitability. All rows remain
`training_eligible=false` and attribution unverified; no automatic promotion.
This pilot does not collect full lifecycle exits, manager replacements, manual
closes or complete costs, so it cannot yet produce trustworthy ML P&L labels.

After review, the next deliverable is a complete, independently verified
trade-lifecycle dataset with costs and coverage reporting, followed by offline
comparison against unchanged trading decisions. No ML trading change belongs
in this pilot.

## Approval boundary

Release and migration 027 are complete. Still pending: corrected-account venue recheck,
operator, final deployed-state checks, reviewed construction/invocation of this
exact cohort and separate explicit collection approval. The caller and optional
forwarding exist, but no production caller constructs a configured pilot. No
Telegram delivery, order placement or collection activation is performed by
this document, draft manifest or tests. If the proposed window passes before
approval, discard the draft and review a new future cohort; never backfill it.

## Corrected-account venue and invocation review — 2026-12-05

The testnet `clearinghouseState` endpoint returned a valid state for the corrected
account at 15:09:11.943402 UTC: zero open positions and no BTC position. This is
a point-in-time read-only observation; recheck before an approved capture.

The cron route still calls `_scalp_run()` without a pilot. No production loader
constructs `PilotCaller`. Optional forwarding reaches only new engine market
entries after existing admission gates. Do not manually invoke `_scalp_run` to
test observation: it can send private Telegram messages and execute trades.

Activation review remains incomplete. The prepared patch now checks
`hl_account.scope_tag() == ""` inside `PilotCaller._in_scope`, both before and
after the durable claim. An overridden 1D context cannot capture even if its
address matches. Eight regression cases cover testnet/mainnet book contexts,
changes during admission, and unchanged market results or exceptions. All 180
focused tests passed. Review and deployment of this guard remain pending; the
preflight context check alone is not a substitute for the deployed per-call guard.
No production claim, journal write, message or order was performed in this review.

## Production readiness review — 2026-12-05

PR #527 merged as `2f0682fe0aa39ea3609f729b2e4e72e1d52a5023` and its
production deployment `dpl_6xjPXmXGKeE3Vjuo6g1r9TTHrhjf` reached READY.
The site returned 200, anonymous preflight returned 401, and the initial runtime
error/fatal query returned no groups. The per-call context guard is deployed.

Authenticated read-only checks through the earlier production deployment
`1c9a9ee` returned database health `ok`, reachable and migrated, with migration
ledger 001–028 including 027, TLS and environment tagging enabled. This is a
shared production database health result, not a fresh catalog verification of
027 constraints/trigger or a result from the newest deployment. The prior
catalog verification remains dated 2026-11-30.

The same deployment's `/api/hl/auto-status` reported `durable_dedupe: true`.
This establishes configured shared KV credentials only. `kv_enabled()` does not
contact Redis; `get_value()` can silently fall back locally. Neither proves
Redis connectivity, command permissions or successful NX admission. Add a
sanitized, admin-only direct read-only Redis probe without fallback before
claiming live storage readiness. A read-only probe still cannot prove write
permissions; do not consume the cohort claim as a readiness test.

The actual invocation remains unimplemented and unapproved: the cron route
calls `_scalp_run()` without a pilot. A future reviewed integration must attach
the exact immutable cohort to the normal scheduled pass, preserve all existing
trading and notification gates, reject expired/unapproved configuration, and
never manually replay the trading runner. An operator and explicit approval
are required before activation. The manifest alone does not schedule anything.

## Direct Redis diagnostic patch (not deployed)

`GET /api/hl/scalp/observation-storage-preflight` uses the existing HL admin
policy and returns no-store, sanitized results. It calls the configured Redis
REST transport with exactly `PING` and requires `PONG`; it never uses local
fallback, inspects a cohort key, claims admission or writes data. Missing config,
unexpected responses and transport failures return 503. It does not verify
SET/NX permissions, database schema or collection readiness. No live result is
recorded until the reviewed patch is deployed and invoked by an authorized
operator. All 185 focused tests passed, including direct-command, no-fallback,
no-write, unauthorized-request and exception-redaction checks.

## Inactive scheduler integration patch (not deployed)

The normal authenticated scalp cron now optionally obtains `configured_pilot()`.
With `SCALP_OBSERVATION_COHORT_JSON` absent, it calls `_scalp_run()` with exactly
its original arguments. This change sets no environment variable and performs no
scheduler invocation. Request parameters cannot configure a cohort.

The server-side JSON must explicitly contain boolean true `collection_enabled`,
`activation_approved` and `scheduled`, a nonempty `operator` and
`approval_reference`, production/testnet scope, integer limits of one workflow
and eight events, required migration 027, and `training_eligible: false`.
The existing draft deliberately does not satisfy these activation requirements.
Only a currently open window of at most 15 minutes beginning exactly at the
15-minute candle-close slot is accepted, with the account preflight passing.
Malformed configuration or construction failure returns no pilot and preserves
the existing runner. Construction does not claim or connect; the existing caller
still checks scope before and after durable admission and flushes after protection.

This loader trusts operator-managed server configuration; an approval string is
an audit reference, not proof of user approval. Do not provision the variable
until the exact cohort and operator have separate explicit owner approval.
Redis PING was verified successfully on production after PR #528 deployed as
`eca6ed24d6067434a95cf4c99747617baff41fef`; claim write permissions remain
unverified. Review, deployment, schema readiness and final approval remain gates.

## Temporary claim permission probe patch (not deployed)

The owner approved the December 7 cohort on December 6 (Singapore), named
Santosh and Onkar as operators, and authorized a separate temporary readiness
key probe. Collection remains disabled pending final readiness.

The prepared admin-only POST `/api/hl/scalp/observation-claim-probe` requires
JSON `{"probe":"temporary-60s-key"}`. It creates one random
`scalp-readiness-probe:<uuid>` key using SET/NX/EX 60, confirms TTL is positive
and at most 60 seconds, then requires a repeated NX SET to be rejected. It
never touches `scalp-observation:*`, retries, deletes, falls back locally,
places orders, or enables collection. Redis removes the probe by expiry.
Errors are sanitized and responses are no-store. This establishes permissions
at the time of the probe only. No live probe result has been recorded yet.

## December 7 follow-up and proposed diagnostics

The production scalp endpoint returned HTTP 200 at 21:01:33 Singapore time
inside the approved BTC window. No corresponding trade or journal record
was found. HTTP success alone cannot establish pilot admission or a fill.
The window expired. Do not replay it or extend its approval.

For a future separately approved slot, check for the scheduled request and
the [scalp-observation] log after the execution pass. The patch emits only
stage and, where applicable, admission, flush status and event count. It
adds no Redis claims, storage writes or outbound notifications.

- SYMBOL_SKIPPED or NO_MATCHING_SETUP means the scan supplied no matching
  candidate. This includes missing or failed market data.
- SESSION_OR_LEAN_FILTER, SIGNAL_NOT_CLAIMED, ENTRY_REJECTED and
  EXISTING_POSITION distinguish subsequent gates. Never relax them to
  produce observations.
- RUNNER_SKIPPED, RUNNER_ERROR and NO_MARKET_CALLBACK require runner review.
- MARKET_CALLED reports the target callback only. Check admission before
  interpreting a flush. Event count is a batch size, not proof of commit.
  Verify the matching journal independently and keep training disabled.

No stage line is expected when the loader returns no pilot. An absent line
can also mean an early return, interruption or log failure. Check the
deployment, account, window and scheduler before interpreting silence.
