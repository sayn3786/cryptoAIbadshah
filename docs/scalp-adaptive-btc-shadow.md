# Adaptive BTC Short study

The study defaults to off. Only SCALP_ADAPTIVE_BTC_SHADOW=1 on a production deployment with the configured testnet account permits observation. Disabling the flag preserves the separate account-scoped KV journal. Enabling again resumes the same study.

After execution and lock release, the first 50 distinct newly entered, stop-confirmed engine Shorts with matching setups and 97 consecutive closed BTC 15-minute candles qualify. A missing or stale window skips observation. No historical backfill, execution veto, ML or CHOP gate applies. All three decisions share one record per symbol and setup slot.

For each threshold of 1%, 1.5% and 2%, compare the latest closed BTC price with the close 96 bars earlier. Above the positive threshold skip, below the negative threshold keep. Inside the band including both endpoints, skip only if the penultimate close was below the fifth-last close and the latest close rose from the penultimate close.

Admin GET /api/hl/scalp/adaptive-btc-shadow returns actual results and thresholds keyed by 1, 1.5 and 2. Compare retained net, fees, realized drawdown, avoided losses and missed winners. would_skip includes unresolved observations. Financial totals use only closed Shorts matching symbol, setup time and placement time. The report looks back 365 days over up to 5,000 recent trade records. Investigate unmatched outcomes before drawing conclusions. The study completes after 50 settlements. These comparisons exclude hypothetical replacement trades and do not simulate changes to portfolio capacity.
