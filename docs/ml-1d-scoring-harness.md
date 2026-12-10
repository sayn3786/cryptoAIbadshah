# Offline probability scoring primitives

This is the metric layer for the proposed daily evaluation protocol in PR #570.
It is independently based on merged PR #568 and does not require PR #570 to be
merged. Implementing metrics does not approve that protocol or model fitting.

`backend/ml_1d_scoring.py` accepts an explicitly supplied observation cohort and
exact ID-matched probability dictionaries. It performs no file/network/database
I/O, training, source extraction, or application imports. This change has been
exercised on synthetic fixtures only; no real daily predictions were scored.

Observation fields: `signal_id`, ISO `publication_day`, and `actual` in the fixed
class order `UP`, `DOWN`, `NEUTRAL`. Predictions map each ID to probabilities for
all three classes. Reject missing/extra IDs, duplicate observations, malformed
dates, non-finite/boolean/negative/out-of-range probabilities and sums outside
1 ± 1e-9. Never align predictions by row order or silently drop unmatched rows.

Each publication day has equal total weight, shared among its picks. Metrics:

- Multiclass log loss, with actual-class probability floored at 1e-15.
- Multiclass Brier score as an unscaled sum across three classes, range [0,2].
- Day-weighted per-class recall and balanced accuracy. Balanced accuracy is null
  when any actual class is absent; absent classes are not silently omitted.
- Fixed ten-bin probability calibration for each class. Bins are left-inclusive,
  right-exclusive, except the final bin includes 1. Empty-bin estimates are null.

Argmax ties use the documented fixed class order and tie counts are reported.
`compare` scores candidate and named baselines against the exact same cohort and
reports baseline minus candidate log loss. Positive differences are descriptive
improvements only. Input objects are not mutated. Output training_ready and
inference_enabled are always false; there is no automatic promotion threshold.

These primitives do not validate upstream receipt/candle provenance, partition
boundaries, preprocessing history, or whether predictions were made out of
sample. Those must be established by the preparation/readiness pipeline and a
separately reviewed evaluation runner. No train-derived priors, logistic model,
bootstrap, confidence interval, statistical-significance claim, or executed-P&L
calculation is implemented here. The prospective holdout remains untouched.

Validation:

```
python3 -m pytest tests/test_ml_1d_scoring.py tests/test_ml_1d_export.py tests/test_ml_1d_research.py tests/test_ml_1d_prepare.py -q
```

The 15 new tests check analytic uniform/perfect scores, unequal day sizes,
invalid evidence, zero-probability clipping, calibration, ties, missing classes,
paired-cohort rejection, immutability and disabled training/live outputs. Next
components are a reviewed prediction runner and uncertainty analysis; they are
not implied by merging these metric functions. Trading and publishing behavior
remain unchanged.
