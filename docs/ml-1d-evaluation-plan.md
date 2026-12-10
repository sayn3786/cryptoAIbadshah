# Proposed offline daily evaluation protocol v1

Status: proposed for review; no model fitting or live activation authorized by
this document. Scope is published production `close_top5`, timeframe `1D`, with
accepted delivery receipts, not all scanned coins or simulated tracker fills.

## Decision and frozen inputs

Question: do the five stored technical features improve prediction of the next
24-hour spot direction after publication compared with simple probability
baselines? This is a research comparison, not a profitability or sizing study.

Use `daily_stored_technicals_core_v2` and
`post_receipt_next_hour_24h_spot_20bps_v1` unchanged. Preserve the six-feature v1
as a distinct historical profile; do not pool profiles or select one from test
performance. Retain source/strategy versions, input hashes, availability cutoffs
and exclusion counts. Never select rows by future tracker completion or P&L.

Existing 72 records span November 19–December 9, 2026: 21 publication days.
These records are development evidence already inspected during pipeline work;
they cannot subsequently be described as an untouched holdout. Do not recreate
missing historical receipts or features from present-day state.

## Proposed chronological partitions

All times UTC (08:00 Singapore). Proposed validation starts January 20, 2027
at 00:00 UTC; proposed test starts February 10, 2027 at 00:00 UTC. All rows from
the same publication date stay in one partition. Purge training outcomes ending
at or after validation start, and validation outcomes ending at or after test
start. Require mature, source-matched hourly labels through the chosen cutoff.

Proposed coverage floors AFTER purging: 60 training publication days, 20
validation days and 20 test days. These are operational pilot floors chosen
before prospective outcomes, not a power calculation or proof of independence.
Correlated days and overlapping market regimes can require substantially more
history. If coverage is missing, report not ready; do not shift boundaries after
inspecting target values. A boundary change needs a new reviewed protocol
version, preserving the previous plan and results. These dates are not a product
completion promise and do not schedule a job or authorize data collection.

## Baselines, candidate and evaluation proposal

Before any fitting, review this protocol and implement/verify the evaluation
harness separately. Proposed first comparison only:

- Uniform three-class probabilities.
- Training-only class frequencies with add-one smoothing for UP/DOWN/NEUTRAL.
- One multinomial logistic regression with fixed L2 regularization C=1,
  training-only standardization, max_iter=1000, and deterministic random seed 568.

Do not tune model families, features, neutral thresholds, lookback horizons or
hyperparameters on the test partition. Convergence failure or missing class
support must be reported; do not silently substitute another model. Fit
preprocessing and class priors on training records only. A future refit policy
must be specified before opening the test set; this first proposal uses no refit.

Primary metric: multiclass log loss; secondary diagnostics: Brier score,
balanced accuracy, per-class coverage and calibration. Give each publication
day equal aggregate weight, dividing that day's weight among its picks. Report
both row and day counts, excluded/purged counts and source/strategy mix. Do not
publish only the best metric or hide performance by class/source.

Proposed uncertainty analysis uses paired seven-day moving-block bootstrap
samples, 2,000 resamples, seed 568, comparing the candidate with BOTH baselines
on the same held-out days. Preserve within-day groups. This interval is a
sensitivity check under serial dependence, not a guarantee of statistical power;
20 test days contain few blocks. Report the actual calendar gaps and how they
affect resampling before implementation. Do not treat non-significance as proof
that the model has no value, or improvement on this small sample as generality.

A claim of predictive improvement requires lower held-out primary loss than
both baselines and an uncertainty review showing that the evidence supports the
claim. Failing this yields inconclusive/no demonstrated improvement, not a
post-hoc search for a better-looking target. Predictive improvement alone never
authorizes publishing, filtering, sizing, order placement or a profitability claim.

## Current readiness and next actions

`ml-1d-evaluation-readiness-20261211.json` was generated from the frozen December
10 prepared artifact, not a fresh December 11 database extract. All 72 records
currently fall in training: 21 days versus the proposed 60-day floor, with zero
validation or test coverage. The readiness CLI reads no return/direction values,
performs no fitting, and always reports training_ready=false and plan_approved=false.
It measures calendar coverage, not the correctness of upstream source evidence.

```
python3 scripts/ml_1d_readiness.py PREPARED.json --validation-start 2027-01-20T00:00:00Z --test-start 2027-02-10T00:00:00Z
```

Next review: approve/revise the protocol, then build the synthetic evaluation
harness and expand authorized read-only snapshots of existing publications.
No new production collector, migration, schedule, credentials, messaging or
execution behavior is introduced. Raw datasets remain local and Git-ignored.
