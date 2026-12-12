# Paired calendar-block sensitivity checks

`backend/ml_1d_uncertainty.py` adds descriptive uncertainty to the synthetic-only
runner. It does not train, refit, choose a model, read data sources, or authorize
inference. Only built-in synthetic fixtures were evaluated in this change.

## Frozen method

The comparison is baseline minus candidate multiclass log loss, using the same
1e-15 actual-class probability floor as the scoring module. First compute the
paired loss difference for each pick, then average within each publication day.
This keeps all picks from a day together and gives busy and quiet days equal
weight. Exact signal IDs, probabilities, dates and labels are validated by the
existing scoring contract before resampling.

For each replicate, draw overlapping seven-day block starts uniformly with
replacement, append complete blocks without wrapping the end of the series,
and truncate the concatenated sample to the original number of days. Use the
same sampled day indices for the candidate and every baseline. Repeat 2,000
times with a local `random.Random(568)` generator. Report the 2.5th and 97.5th
percentiles with linear interpolation at index `(n-1)*p`. The local generator
leaves the caller's global random state untouched.

This is a non-circular moving-block design, consistent with the documented
[fixed-length, non-wrapping moving-block convention](https://bashtage.github.io/arch/bootstrap/generated/arch.bootstrap.MovingBlockBootstrap.html).
The implementation uses the standard library, not the arch package; it does not
claim to match that library's RNG sequence. Non-circular blocks under-sample
endpoint days. This effect is disclosed; no endpoint correction is applied.

## Calendar and sample-size rules

Sort actual ISO publication dates. If any dates between observed days are
missing, report exact gap ranges/counts and return no interval. Do not compress
missing dates into adjacent observations, impute a no-pick day, or splice blocks
across gaps. A gap can reflect no eligible publications or missing evidence;
these primitives cannot determine its cause. Scores may still be reported, but
bootstrap status is `CALENDAR_GAPS_INTERVAL_UNAVAILABLE`.

With fewer than 14 contiguous days (two full blocks), return no interval and
`TOO_FEW_DAYS_INTERVAL_UNAVAILABLE`. Fourteen days is a conservative operational
admission rule for this wiring test, not a power calculation. Report both the
number of overlapping block starts and complete non-overlapping blocks so that
21 days are not mistaken for 2,000 independent observations.

## Output and interpretation

Available intervals carry `SENSITIVITY_INTERVAL_AVAILABLE`; the evidence status
still explicitly denies statistical/trading approval. Intervals condition on
supplied fixed predictions; the model is not refitted in bootstrap samples.
They are separate descriptive baseline comparisons, not simultaneous
multiple-testing guarantees. Serial dependence beyond seven days, regime
changes, few blocks, source quality and model-fitting variability can invalidate
stronger interpretations. A positive interval on the deliberately separable
fixture is not evidence of market performance or profitability.

Runner schema is bumped to `daily_synthetic_evaluation_runner_v2`. Each validation
and test report now includes paired sensitivity for both uniform and training-
frequency baselines. The synthetic CLI and training-only fit rules are unchanged.
All outputs retain training_ready=false and inference_enabled=false.

## Verification

```
REQUIRE_ML_OFFLINE_TESTS=1 .venv/bin/python -m pytest tests/test_ml_1d_export.py tests/test_ml_1d_research.py tests/test_ml_1d_prepare.py tests/test_ml_1d_readiness.py tests/test_ml_1d_scoring.py tests/test_ml_1d_uncertainty.py tests/test_ml_1d_evaluate.py -q
.venv/bin/python scripts/ml_1d_evaluate.py --synthetic-demo
```

92 tests pass, including 14 new uncertainty tests and two new runner checks.
Analytic tests cover zero/constant differences, sign reversal, linear percentiles,
identical paired baselines, day duplication, block geometry, reproducibility,
global-RNG isolation, input immutability and row-order invariance. Invalid or
unmatched predictions fail closed. Runner tests demonstrate a missing validation
day preserves descriptive scores but withholds that interval.

The synthetic summary is `ml-1d-synthetic-uncertainty-demo.json`; the full local
output is Git-ignored under `artifacts/ml-1d-runner.local/`. The original v1 demo
is preserved. No real-data evaluation, collector, migration, Telegram action,
production setting or order behavior changed.
