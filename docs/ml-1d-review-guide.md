# Offline daily publication research review

Daily `close_top5` publications already have stored indicator snapshots and
accepted delivery receipts. This package turns those records into auditable,
local-only research inputs. It does not fit a model or connect research output
to publishing, order execution, or collection.

## Review entry points

- `backend/ml_1d_export.py`: conservative review of existing tracker evidence;
  simulated tracker outcomes remain distinct from broker-confirmed execution.
- `backend/ml_1d_research.py`: versioned feature allowlists, strict availability
  checks, post-receipt 24-hour gross spot labels and purged chronological splits.
- `scripts/ml_1d_prepare.py`: bounded local JSON preparation with explicit
  rejection reasons and a SHA-256 input fingerprint. Six-feature v1 is default;
  five-feature core v2 must be selected explicitly. Every record is ineligible
  for training by this package.
- `scripts/ml_1d_review_export.py`: bounded local tracker-evidence review.
- `scripts/sql/ml_1d_*.sql`: manual, bounded, read-only database extracts/audits.
- `tests/test_ml_1d_*.py`: synthetic tests; no production data or credentials needed.

## Validate locally

```
python3 -m pytest tests/test_ml_1d_export.py tests/test_ml_1d_research.py tests/test_ml_1d_prepare.py -q
```

The JSON-input CLIs require an explicit timezone-aware cutoff. No raw source or
candle datasets are committed. Existing local datasets remain in the original
working checkout's Git-ignored `artifacts/ml-1d-20261209.local/` directory.
The aggregate reports and candle manifests preserve counts, cutoffs, request
provenance and hashes; they do not replace the raw inputs for reproduction.

## Evidence and limitations

The frozen December 9 extract contains 147 daily picks. Seventy-five lack an
accepted publication receipt and remain excluded. With the December 10 outcome
cutoff, core v2 prepares 72 records across 21 publication days. The final counts
and review fixes are in `ml-1d-review-checkpoint-20261210.json`.

Core v2 removes the conditional `volume_ratio` feature: the producer emits this
ratio only when qualifying volume activity is detected, or null when inputs are
insufficient. Requiring it selected a narrower cohort. Nulls are not filled,
backfilled or replaced with a differently defined breakout-volume measure.
The choice follows missingness and producer semantics, not outcome performance.

The target is 24-hour gross spot direction with a fixed 20 bps neutral band,
starting at the first full hourly bar after accepted publication. It measures
neither executed-trade P&L nor fees, slippage, or model quality. Vendor history
is retrieved later and cannot prove historical revision-free data. Twenty-one
publication days are insufficient for a reliable product-quality conclusion.

This PR requires no migration, environment variable, scheduler, Telegram action,
production rollout, collector activation, or order placement. Review and merge
of these offline files does not authorize any such action. Existing simulation
chronology findings are documented; the tracker behavior is unchanged.
