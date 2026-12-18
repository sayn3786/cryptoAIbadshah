# Scalp RF40 prospective study

The deployment sets SCALP_RF_SHADOW=1 in vercel.json. The observer also requires
both production environment labels, testnet and a matching account. Remove the
flag and redeploy to stop observation. No migrations or order permissions needed.

Count the first 50 unique new engine shorts with confirmed stops, strength at
least 105 and complete inputs. Exclude flips, adds, rejected and failed orders.
The training sample had no longs. The model estimates a positive net outcome.
Below 0.40 is tagged would_skip. Equality is retained. The threshold was selected
retrospectively. Do not interpret this score as a calibrated probability.

The model is frozen for this study. Rebuild from the reviewed 124-trade portfolio
CSV through December 17, 2026 UTC with scikit-learn 1.7.2 using
`python scripts/export_scalp_rf.py path/to/portfolio.csv`. The exporter checks the
input digest and verifies every prediction. Runtime uses only numeric trees and
the standard library. Use a new Redis key version for any change to the model
or the cohort. Storage uses an account-specific Redis list encoded as JSON with
atomic compare-and-set. A lost key loses study history. If storage or inputs
fail, observations can be missed. Never backfill with knowledge of outcomes.

After execution and lock release the observer reads the original candle inputs.
No RF output enters the trading book. GET /api/hl/scalp/rf-shadow requires admin
access. It joins observations to existing trade history at read time by short
symbol, signal slot and placement time (up to 5,000 rows over 365 days).
Unmatched or incomplete results remain unresolved. A database outage may leave
all outcomes unresolved. Only closed, matched trades enter net P&L and realized
drawdown in USD. Retained-only totals exclude skipped trades with no simulated
replacements. Review all outcomes and missing data at 50. No automatic promotion.
