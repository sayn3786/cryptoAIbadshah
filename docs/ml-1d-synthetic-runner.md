# Synthetic-only offline evaluation runner

`scripts/ml_1d_evaluate.py` joins the prepared-record/readiness contracts,
purged chronological splits, training-only preprocessing, fixed model and
baselines, and the equal-day scoring primitives. Its CLI accepts only
`--synthetic-demo`, generates fabricated inputs internally, and has no real-data
file, network, database, credential or production-application interface.

## Run and verify

Use a dedicated environment; production requirements are unchanged:

```
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-ml-offline.txt -r requirements-test.txt
.venv/bin/python scripts/ml_1d_evaluate.py --synthetic-demo
REQUIRE_ML_OFFLINE_TESTS=1 .venv/bin/python -m pytest tests/test_ml_1d_evaluate.py -q
```

`requirements-ml-offline.txt` pins research packages. The separate CI workflow
runs all offline tests with these dependencies on Python 3.11 and 3.13, using
no production secrets or services. The normal test suite skips the optional
runner tests when scikit-learn is absent; dedicated CI requires it to be present.

## Behavior and leakage checks

The fabricated fixture contains 108 days and three picks per day. Feature centers
are deliberately aligned with the fabricated classes to make wiring failures
visible. Following boundary purges, the run has 63 training, 21 validation and
22 test days; two intervening days are purged. Source strings such as `okx` are
schema fixtures and do not represent a provider request or authentic source data.

Before fitting, require core-v2/version/identity/window/maturity checks, the
proposed 60/20/20 day floors, synthetic identity markers, exact finite feature
schemas and all three training classes. Training labels must have become
available before validation starts; validation labels before test starts.
Rows are canonically ordered. Synthetic markers are safeguards against accidental
reuse, not a security proof: callers must not relabel real data as synthetic.

Only admitted training records fit the standardizer and multinomial logistic
regression (L2, C=1, lbfgs, max_iter=1000, seed 568). Both receive sample weight
1 / picks_on_that_training_day, giving each training day total weight one. This
also fixes the effective regularization convention. Model class order is mapped
explicitly back to UP/DOWN/NEUTRAL probabilities. There is no refit or tuning on
validation or test. A convergence warning rejects the run without fallback.

Uniform and add-one-smoothed training-frequency baselines use the same cohorts
as the candidate. Frequency counts are day-weighted, with smoothing mass one per
class. Scores and calibration use the existing equal-day metric definitions.
The report preserves feature order, fixed settings, package versions, training
IDs, scaler statistics, priors, coefficients, predictions and a fit-audit hash.
Floating-point hashes are reproducibility checks within the recorded environment,
not a promise of bitwise identity across platforms or numerical libraries.

The implementation follows the pinned library's documented
[LogisticRegression](https://scikit-learn.org/1.7/modules/generated/sklearn.linear_model.LogisticRegression.html)
and [StandardScaler](https://scikit-learn.org/1.7/modules/generated/sklearn.preprocessing.StandardScaler.html)
interfaces, including sample weighting.

## Evidence and limits

`ml-1d-synthetic-runner-demo.json` records a local synthetic smoke-run summary.
The complete local report is in the Git-ignored
`artifacts/ml-1d-runner.local/synthetic-report.json`.
Synthetic scores demonstrate wiring only; they provide no evidence of real
predictive value, market returns, fills or execution profitability. No real
publication data, previously prepared artifacts or future real holdouts were
opened or fitted during this work.

Fifteen runner tests cover reproducibility/immutability, future-label and
future-feature isolation, same-day training weight invariance, boundary purges,
missing class support, insufficient days, non-finite features, duplicate IDs,
late label availability, synthetic-only admission, convergence failure and the
absence of a CLI real-input option. Together with earlier modules and paired uncertainty checks, 92 tests pass.

Every output keeps training_ready=false and inference_enabled=false: only a
synthetic model is fitted in memory, with no serialized model artifact, promotion
or live integration. Runner v2 adds the paired block sensitivity checks documented in
`ml-1d-uncertainty.md`. Statistical interpretation and a real-data prediction
runner still require separate review and authorization.
Merging this code does not enable collection, schedules, messages, migrations,
publishing filters, sizing or orders.
