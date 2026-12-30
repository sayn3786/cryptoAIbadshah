# Testnet Short forward comparison

Disabled by default. Only SCALP_BTC_FAST_SHADOW=1 on production with the configured testnet account enables capture. The admin-only GET /api/hl/scalp/btc-fast-shadow reads the separate account and model scoped journal. Disabling the flag hides the report and preserves observations for resumption.

Count the first 50 unique new engine Shorts with confirmed stops, valid V1 features and five consecutive closed BTC 15-minute bars ending at the entry slot. There is no backfill. Missing or stale BTC windows produce a warning and do not consume a slot. No extra market requests. Compare V1 probability >= 0.40 with no fast reversal against all matched actual entries. A reversal means the penultimate close is below the hour-ago close and the latest close is above the penultimate close.

At 50 captured entries, wait for all outcomes. Match closed Shorts by symbol, setup close and placement timestamp. Compare net after fees, win rate, fees, realized drawdown, missed winners and avoided losses. Retained-only results omit skipped trades without simulating replacements or changes in capital availability. Verify capture against protected entry records before interpreting any result. No automatic execution or promotion.
