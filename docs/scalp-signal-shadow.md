# Testnet Short setup study

GET /api/hl/scalp/signal-shadow is an admin-only, read-only report. The
SCALP_SIGNAL_SHADOW deployment flag, both production labels, testnet and
a configured account are required. Remove the flag and redeploy to pause.
The existing execution study uses its own flag, key, and 50-trade limit.

Each scan passes already fetched closed 15-minute candles and finished trading
decisions to the observer after the book and its observation hooks. No RF result
is returned to the book. A setup must be a fresh in-session engine Short scoring
at least 105 with valid levels. The engine must have produced a setup. Symbols
skipped before scoring and off-session reads are excluded. The key for a setup
is the account, symbol, Short direction and signal close timestamp. Atomic Redis
updates retain the latest 500 unique setups. The report shows the eviction count.
A storage outage can miss signals. last_update_ms advances on initialization or
state changes only. A quiet scan need not write anything.

Daily-filter rejects, admission rejects, management decisions, execution failures
and successful entries are distinguished. An unclaimed signal could reflect a
duplicate or a claim error. A missing book decision is unconfirmed. First
observation wins on retries. A quality rejection still has a score if all nine
features are present. Missing scores are separate. The frozen model was trained
on executed replay shorts, so its predictions on rejected signals are exploratory.

All results here are hypothetical even for entered signals. Simulate the open of
the next candle, which may precede actual scan completion. Keep the initial
stop and target fixed. Take the stop first on ambiguous bars, with adverse
gap pricing. Close at eight hours or 00:00 UTC, whichever comes first. Charge
6.5 bp on entry and market exits, 1.5 bp on target exits. Exclude openings
outside the bracket, invalid candles and unresolved gaps. A missing bar can
recover for up to 24 hours after the deadline. No funding, capacity constraints,
managed exits or exact fills are simulated. Overlapping setups are correlated.

Compare mean net basis points and win rates on closed observations by decision
and score below or at/above 40%. Use the execution tracker for actual P&L.
Never sum across studies or interpret per-signal results as portfolio returns.
No automatic promotion or order filtering.
