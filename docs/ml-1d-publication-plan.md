# 1D publication ML — inactive design

Prepared December 6, 2026. This extends the ML work to daily published picks;
it does not activate collection, change publishing, select trades, train a model,
apply a migration, send Telegram messages or touch 1D execution books. The approved
December 7 BTC scalp cohort remains a separate scope.

## Existing foundation

`close_publish.py` defines `close_top5` / `v60_close_top5`, with 1D picks at the
daily 00:00 UTC close (08:00 Singapore). Its business-week and crypto-week sets
are separate timeframes and must be excluded from this initial daily cohort.
`signal_publish.persist_recommendation` already writes a signal, its indicator
snapshot, source metadata, decision levels and published card. Publication
attempts, links and receipts record prospective delivery evidence. Signal events,
targets and voids support later quality/outcome checks. Existing ML research
snapshots use a two-hour target; do not relabel or pool them with this work.

The first deliverable is a bounded read-only audit of existing daily evidence,
not another collector. `scripts/sql/ml_1d_publication_audit.sql` counts the last
90 days by recorded strategy version, including snapshot and accepted-receipt
coverage. It uses a read-only transaction, a five-second timeout and EXISTS
joins so multiple delivery attempts cannot multiply signal counts. Generation
days are not evidence of delivery cadence. No live audit result is claimed yet.
Run only against the verified production database through an authorized session;
if a required table is missing, stop rather than create it automatically.

## Frozen research boundary

Initial population: production `close_top5` signals whose exact timeframe is
`1D`, with strategy versions kept separate. Include archived records in analysis;
retain voided, missing and ambiguous records in quality counts but exclude them
from training eligibility. Deduplicate by immutable signal ID and snapshot
identity, never by ticker alone. Never merge the scalp or weekly cohorts.

Only indicators and source values actually stored at decision time may become
features. Audit field completeness, source freshness, timestamps, quality flags
and finite values before proposing a versioned feature allowlist. Exclude
postmortems, realized return, excursions, later target/stop changes, publication
status and all future fields from features. Do not reconstruct old fundamentals,
funding or news with today's APIs or infer delivery from signal creation time.

Published picks are a selected subset, not the full opportunity set. They can
support research about published-pick ranking or filtering, but cannot measure
which unpublished candidates should have been selected. That later question
requires prospective candidate snapshots, with a separately reviewed inactive
collector and its own approval. Avoid adding network or write work to the
publication critical path until its budget and failure isolation are reviewed.

## Outcomes and evaluation

Audit tracked signal outcomes separately from actual account execution. A chart
TP/SL event or tracker return is not a verified fill or account P&L. Entry timing
must begin after supported publication evidence, not at an already-closed candle's
price. Same-bar TP/SL ambiguity, missing candles, unfilled/cancelled picks, and
unknown publication timing remain explicit unresolved categories.

Before labeling, review a versioned label contract: eligible entry, maximum
holding horizon, exit policy, source-matched bars, ambiguity treatment, maturity
and costs. Do not reuse two-hour direction labels as daily profitability labels.
Open picks stay unlabeled until the chosen target matures. If execution P&L is
the target, separately establish account-scoped fills, fees and funding evidence.

Keep every coin from a publication day in the same chronological split. Purge
overlapping holding windows between train/validation/test; fit preprocessing only
on training. Compare with the current rules and simple baselines. Account for
correlated market days, changing symbol coverage, costs and drawdown; do not
promote from in-sample accuracy or a small number of selected winners.

## Next gates

1. Review and run the read-only audit; establish actual coverage and missingness.
2. Review a feature allowlist and label contract using the available evidence.
3. Build offline exports with eligibility/rejection reasons and leakage checks.
4. Only if existing data is insufficient, prepare an inactive prospective daily
   collector and request explicit activation approval for a bounded cohort.
5. Train and evaluate offline baselines, then shadow-score without changing picks.
   Any influence on publication or trading needs a separate decision and approval.

No activation or training-ready status follows from this design or its counts.

## Initial production audit — December 6, 2026

The bounded read-only query completed on production main/neondb, returning
`v60_close_top5`: 132 daily signals across 39 UTC generation dates, all 132 with
a stored snapshot, 57 with an accepted publication receipt and zero voided.
Generation timestamps span October 27 00:04:04 UTC through December 6
00:04:38 UTC. The raw aggregate is saved in
`ml-1d-publication-audit-20261206.json`. No database data was changed.

75 rows lack accepted-receipt evidence in this join. Do not treat that as proof
of failed delivery, infer their delivery time, or promote them as if timing were
known. Snapshot presence alone does not prove valid or timely features. The
next audit must inspect receipt/timestamp coverage, snapshot content/quality,
and outcome maturity before defining an eligible offline export. The 132 coin
rows are not 132 independent market days. No 1D collector was activated.

## Snapshot, timing and outcome audit — December 6, 2026

A second read-only production audit at 06:45:48 UTC found all 132 rows marked
`good`, with zero demo/stale flags, empty indicator objects, zero-input snapshots,
missing closed-candle source timestamps or generation-before-candle-close cases.
None of the available receipt timestamps preceded generation or snapshot creation.
These are recorded flags/presence checks, not proof of feature correctness.

Statuses: 9 OPEN, 2 CLOSED, 94 SL_HIT, 20 EXPIRED, 7 CANCELLED. All terminal rows
have a closed timestamp; 7 have no recorded return. Inspect cancellation/unfilled
semantics before calling missing return a defect or assigning a zero label.

48 rows have both accepted receipt evidence and a closed timestamp. For 18,
closure precedes the earliest accepted receipt. Investigate those sequences and
exclude them from publication-timed labels until resolved. At most 30 pass this
basic ordering check; that is not a count of training-eligible examples. Actual
fill attribution, finite/timely features, label maturity and daily split coverage
remain unverified. Do not rewrite history or infer earlier delivery.

The aggregate is retained in `ml-1d-quality-audit-20261206.json`, and the
repeatable query in `scripts/sql/ml_1d_quality_audit.sql`. No model was trained,
new collection activated, signal changed or order/message sent.

## Timing investigation and outcome semantics — December 6, 2026

At 07:26:01 UTC a read-only follow-up confirmed all 18 timing anomalies are
SL_HIT / STOP_LOSS_HIT. All close before generation on the generation date,
253.811098–562.016949 seconds before the earliest accepted receipt. Examples
use 00:00 UTC closure timestamps despite generation/delivery after 00:04.
A TNSR example closes at November 24 00:00 UTC but records entry fill at 03:00
UTC; this is contradictory lifecycle ordering, not a verified executable trade.

All 125 ENTRY_FILLED events in scope explicitly carry
`execution_evidence: candle_simulation`, `broker_fill_verified: false`. They
cannot be used as actual-account P&L labels. The seven missing returns are all
CANCELLED / NEVER_FILLED with no entry fill; this is expected non-execution
semantics, not seven losses or seven zero-return trades.

Code review found the monitor uses candle OPEN timestamps and filters candles
against `candle_close_time`, without imposing generation/publication time or a
previously recorded entry-fill floor in that loop. This is consistent with the
observed chronology but does not prove every historical run used current code.
A candle's high/low cannot establish whether entry or stop occurred before or
after publication within that candle. Do not merely shift the timestamps.

For offline exports, quarantine closure-before-generation, closure-before-
receipt and closure-before-fill; retain explicit rejection reasons. Keep open,
never-filled and simulated outcomes separate. Before producing daily labels,
define a source-matched post-publication entry rule and explicit intrabar
ambiguity treatment. A possible monitor repair must be a separately reviewed
change with regressions, preserving current production behavior during this
investigation. No production rows, labels or tracker rules were changed.

Evidence: `ml-1d-timing-investigation-20261206.json`.

## Offline review export implementation

`backend/ml_1d_export.py` and `scripts/ml_1d_review_export.py` now review a local
JSON array only. They import no application, database or provider clients.
Use a fixed timezone-aware cutoff and an authorized local extract normalized to
signal fields plus `voided`, earliest accepted `receipt_at`, stored `snapshot`,
`execution_evidence`, and `broker_fill_verified`. Do not export credentials or
provider payloads. The input limit is 10 MB / 10,000 rows; missing/duplicate
signal IDs fail the export rather than silently deduplicate conflicting data.

Example (local files only):

```sh
python scripts/ml_1d_review_export.py /path/to/authorized-extract.json \
  --as-of 2026-12-06T07:26:01+00:00 > /path/to/review-manifest.json
```

The output contains signal IDs, UTC generation-day grouping, recorded strategy
version, evidence category and rejection reasons, with an input SHA256. It does
not copy feature values or assign a return label. Every row remains
`training_eligible: false`. A review candidate only passes the initial scope,
quality-flag and chronology checks; source validity, finite feature allowlist,
label maturity, costs and independent execution attribution remain gates.

The proposed research entry floor is the next full hourly bar strictly after
accepted receipt, including when receipt is exactly on an hour. This is a draft
research convention, not the existing live entry policy or proof of executable
entry. Existing outcomes are never recalculated to fit it. Invalid chronology,
open outcomes, NEVER_FILLED, missing evidence and early entries carry explicit
rejection reasons. Simulated tracker outcomes remain a separate category from
declared broker evidence; the latter still requires an independent audit.

14 offline tests passed, including the observed TNSR chronology, source-input
immutability, timestamp timezone requirements, duplicate rejection and no label
promotion. This implementation has not exported production rows or trained a
model; the next step is a bounded normalized read-only extract for review.

## Completed offline review — December 9, 2026

Browser recovery succeeded. A fresh read-only extract at 2026-12-09T12:11:33.376180+00:00
returned 147 daily records (limit 1,000), saved through Neon's JSON download.
This is a new snapshot, not a reconstruction of the interrupted December 6
132-row extract. Normalized rows were reviewed locally by
`scripts/ml_1d_review_export.py`; source and download hashes are retained in
`ml-1d-review-manifest-20261209.json`. Raw provider credentials/account data were
not queried; the full snapshot input remains local outside Git.

16 rows pass initial review across 10 generation days;
all are simulated tracker outcomes. The other 131 carry rejection reasons.
75 lack accepted receipts, 43 close before generation, 18 close before receipt,
2 close before entry, 49 enter before the proposed research floor, 23 remain
nonterminal, and 7 are never-filled cancellations. These counts overlap.
All rows remain training-ineligible with null labels. No feature/timestamp
correctness or actual execution profitability is certified by candidate status.

Next: review a finite feature allowlist and prospective daily label contract,
then test source-matched post-publication labels offline. Existing tracker
outcomes must not be silently reused or rewritten to satisfy the proposed
entry rule. The small number of correlated generation days cannot establish
model performance.

## Daily price research prototype — December 9, 2026

Implemented offline `ml_1d_research.py` and local-input CLI `ml_1d_prepare.py`.
No model fitting, provider requests, production imports or strategy changes occur.

Feature v1 allowlist: RSI, RSI slope, stochastic RSI K/D, Bollinger bandwidth,
and relative volume. All must be finite numeric values; booleans/strings/missing
values are rejected. RSI-family ranges and nonnegative bandwidth/volume are
checked. The original stored source, exchange, source-candle close, generation,
snapshot creation and accepted receipt must establish availability in order.
The closed feature candle must be at most 30 minutes old at generation. This
metadata was not included in the initial review extract; do not invent it.

Label v1 is explicitly a 24-hour gross spot direction target with a fixed
20-basis-point neutral band, not a cost estimate or executable trading return.
Entry reference is the first full hourly bar strictly after accepted receipt;
exit reference is the close of the 24th exact hourly bar. Require all 24 sorted,
consecutive, source-matched bars with valid positive finite OHLC geometry, and
an as-of cutoff after the full horizon. No TP/SL chronology is assumed or reused.

Use every published pick passing these input gates regardless of future tracker
status. The prior 16 completed-tracker review candidates are not a training
selection rule for this different price target: filtering by future completion
would bias the sample. Never-filled and open tracker rows may have a mature
price-direction target, but that says nothing about whether a trade executed.

UTC publication days stay together in splits. Purge overlapping label horizons
at train/validation/test boundaries; preprocessing/model fitting are deferred
until coverage supports evaluation. Every prepared row remains explicitly
training-ineligible. The 20 bps convention and 24-hour horizon are frozen v1
research choices, not tuned from these outcomes or claims of edge.

31 offline tests passed across review/export and feature/label/split guards.
Next required input is a bounded source-timestamp-complete daily extract plus
source-matched hourly candles; the CLI rejects missing evidence rather than
fetching or manufacturing it. Command: `python scripts/ml_1d_prepare.py INPUT.json`.

### Source-complete preparation — December 9, 2026

Read-only extraction at 23:29 Singapore returned 147 daily picks. Stored source,
snapshot creation, and accepted receipt metadata allow 30 through feature gates.
75 lack accepted receipts; 42 lack at least one required finite feature. No
imputation or selection by eventual tracker status was applied.

Public, unauthenticated historical GET requests obtained 24 consecutive hourly
bars for 25 picks across 10 publication days (22 OKX, 3 Gate). Five requests
returned HTTP 429; they were not retried or substituted with another exchange.
The CLI reports those absent candle packages as LABEL_SOURCE_OR_VERSION_MISMATCH;
this generic rejection is not evidence of a stored exchange mismatch.

The actual offline CLI prepared 25 feature/label records, all training-ineligible.
See `ml-1d-preparation-summary-20261209.json` and the candle request/hash manifest.
Raw source, combined input and prepared records are retained locally under the
Git-ignored `artifacts/ml-1d-20261209.local/` directory. Reproduce preparation:

```
python3 scripts/ml_1d_prepare.py artifacts/ml-1d-20261209.local/input.json
```

The preparation cutoff predates retrieval; labels use only already-closed bars
before that cutoff, while request retrieval timestamps disclose when history was
actually obtained. Historical vendor corrections are not reconstructable here.
31 offline tests pass. No production configuration or execution behavior changed.
Next work: review missing-feature coverage and collect more independent daily
publication cohorts before fitting or evaluating a predictive model. Ten days
cannot support a reliable train/validation/test assessment of product value.

### Conditional-volume coverage correction — December 9, 2026

The required v1 `volume_ratio` is not an always-present relative-volume measure.
`calculate_volume_signal` emits a ratio only for qualifying directional activity
or sustained accumulation/distribution; it returns null for no qualifying signal
and for insufficient/invalid volume baselines. `signal_snapshot` stores that
conditional output. All 42 feature exclusions among accepted publications are
missing this field alone. Do not interpret null as zero or substitute the
separate breakout-volume calculation, which has different semantics.

Added explicit `daily_stored_technicals_core_v2`, retaining RSI, RSI slope,
stochastic K/D and Bollinger bandwidth. This choice follows producer semantics
and missingness, without comparing target returns. Original v1 remains default;
no production snapshot, indicator or trading calculation changed.

Core v2 admits all 72 receipt-backed picks across 21 publication days. Source-
matched historical candles now support 67 mature labels across 20 days (46 OKX,
21 Gate). Five December 9 picks mature December 10 at 09:00 Singapore and remain
unlabelled. The five earlier rate-limited requests succeeded on this later pass.
The six-feature v1 now prepares 30 rows across 11 days using the expanded candle
cache. These profiles must remain separately versioned in any future evaluation.

Reproduce the core result from the locally retained input:

```
python3 scripts/ml_1d_prepare.py artifacts/ml-1d-20261209.local/core-input.json --feature-version daily_stored_technicals_core_v2
```

Coverage, expanded preparation and candle hash manifests are saved alongside
this plan. The CLI now distinguishes missing accepted receipts, immature labels,
and missing candle evidence. 34 offline tests pass; every output stays training-
ineligible. This improves pipeline coverage, not demonstrated prediction quality.
Next milestone is a review of the offline implementation and a larger span of
independent publication days for a credible time-ordered baseline evaluation.
No new collector, migration, messaging, model fitting or live inference enabled.

### Offline code review and matured checkpoint — December 10, 2026

The five pending outcomes matured and their public source-matched hourly candles
were retrieved successfully. Core v2 now prepares 72 records across 21 publication
days from the same frozen 147-row December 9 source extract. This is not a fresh
December 10 database extraction. All 75 receipt-less rows remain excluded.
Source extraction time and the later label cutoff are recorded separately.

Review fixes reject unrepresentable source timestamps, enforce the exact label
window after receipt, handle malformed candles, reject non-finite returns, and
prevent mixed feature profiles or altered horizons from entering purged splits.
38 offline tests pass. No publishing/trading module imports the research modules.
All prepared records remain training-ineligible; no model fitting was performed.

The checkpoint summary and incremental candle provenance are saved in
`ml-1d-review-checkpoint-20261210.json` and
`ml-1d-mature-candle-manifest-20261210.json`. Reproduce:

```
python3 scripts/ml_1d_prepare.py artifacts/ml-1d-20261209.local/mature-input-20261210.json --feature-version daily_stored_technicals_core_v2
```

Next: package the offline changes for code review, then expand prospective daily
publication coverage before making predictive-quality or trading-value claims.
Additional rows from the same dates do not provide more independent market days.
