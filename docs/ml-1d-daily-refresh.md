# Daily 1D research refresh

The local Codex schedule runs at 09:15 Singapore time. It needs the checkout,
the offline virtual environment, Neon read access and public exchange access.
It never invokes the trainer. Use a fresh private directory under
`artifacts/ml-1d-YYYYMMDD-HHMMSS.local` for each attempt. A successful run
writes checkpoint.json last. Preserve the last successful folder on failure.

Use the first SELECT in scripts/ml_1d_refresh.sql for audit.json (one object).
Compare its IDs with the previous input.json and use the second SELECT only
for missing UUIDs. Write the resulting row objects as an array in delta.json.
Use an empty array when nothing is new. Then run

```
.venv/bin/python scripts/ml_1d_refresh.py PREVIOUS_FOLDER NEW_FOLDER
```

The refresh retains historical snapshots, verifies receipt and void changes,
and validates hourly candles from OKX or Gate.io. Other sources need review.
Availability timestamps are carried forward for unchanged records. The
coverage report alone cannot authorize fitting. Inspect changed evidence
and missing days before interpreting progress.

## Training rehearsal

```
.venv/bin/python scripts/ml_1d_train.py --synthetic-demo
REQUIRE_ML_OFFLINE_TESTS=1 .venv/bin/python -m pytest tests/test_ml_1d*.py -q
```

Use --output with a new local JSON path to save coefficients, standardization,
class order, package versions and input and fit hashes. The synthetic CLI
accepts no external dataset. It trains on 63 fabricated publication days and
purges the overlapping day. It rejects holdout rows. The separate synthetic
evaluator checks the identical fit against two baselines. Synthetic performance
does not measure expected trading returns. Real fitting and deployment remain disabled.
