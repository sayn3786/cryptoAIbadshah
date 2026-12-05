# CryptoMonk — Signal Tracking Guide & Data Dictionary

## Superadmin profile, data owners and mainnet books (migration `028`)

`028_superadmin_and_hl_books.sql` widens the `app_users` role CHECK to add the
`superadmin` profile, adds `app_users.data_owner` (nullable, `^[a-z0-9][a-z0-9_-]{0,31}$`,
set by the account manager) and creates `hl_books`: one row per DATA OWNER, its
1D mainnet book - `account_address` (unique across books), `agent_address`,
`agent_key_enc` and `settings` (jsonb: risk, leverage, max exposure, daily loss
stop, test / on). A superadmin sees only the book of their data owner; logins
mapped to the same data owner share it; an unmapped superadmin sees none. The
agent key is AES-256-GCM encrypted with a key derived from `APP_SECRET_KEY` (or
`HL_BOOK_KEY_SECRET` if set; never in the database) and no endpoint returns it. It also creates `app_settings` (key/value set from the UI); `mainnet_owner` there
names the data owner of the owner's Vercel-configured book (the
`HL_1D_MAINNET_OWNER` env var overrides it). The account manager applies this
migration with the Users panel's "Set up mainnet books" button (idempotent). A book trades only
while at least one enabled superadmin is mapped to it. Additive: no existing
row is changed.

## Scalp order observations (migration `027`)

`027_scalp_order_observations.sql` creates the append-only testnet-only
`scalp_order_observations` journal. It requires the immutability function from
`020`. Scope is environment, account hash, symbol and setup slot; scalp identities
are not daily signal UUIDs and have no foreign key to `signals`. Events retain
correlation IDs, intent, phase, timestamps and an identity payload. Training
eligibility is constrained to false. Acknowledgements do not establish fills.
Collection remains inactive; applying this migration does not activate it.
See `docs/scalp-observation-journal.md` for buffered capture and its limitations.

## Initial exit-order observations (migration `026`)

`026_exit_order_observations.sql` adds `exit_order_observations`, an append-only
testnet journal for separately submitted initial SL, TP1 and TP2 orders. It
copies the scoped journal structure from `025`, adds its own signal foreign key
and immutability trigger, and requires `025` first. Intent stays in the hashed
payload. The persistence helper rejects opening-order intents in this table.
The hook is explicitly injected and inactive by default. An acknowledgement
is not a verified fill; manager replacements, scalp bulk orders, venue/account
verification and training promotion are not enabled by this migration.

## Prospective opening-order observations (migration `025`)

`025_opening_order_observations.sql` adds the append-only
`opening_order_observations` journal for explicitly scoped testnet opening-order
capture. Each event retains its signal UUID, environment, hashed account,
correlation ID, phase, timestamp and hashed identity payload. The journal is
separate from venue-verified order links: an acknowledgement does not prove a
fill, attribution or training eligibility.

The migration requires `signals` and the immutable-evidence trigger function
from `020`. Apply it only after approval and before explicitly wiring a durable
observer sink. Default and mainnet execution bypass this inactive hook; no
automatic migration, scheduler, backfill or ML promotion is installed. Exit-order
capture and independent venue verification remain separate activation gates.

## Scalp book history (migration `019`)

`019_scalp_trades.sql` adds `scalp_trades`: one row per scalp the testnet 15m
scalp book placed (`backend/scalp_live.py`, sweep → FVG), keyed
`(environment, symbol, setup_close_time)`. It records the setup (limit, stop,
target, R:R, size), then the outcome: `PENDING` → `OPEN` (filled) → `CLOSED`
(`exit_reason` target / stop / breakeven / timeout / other, with `pnl_usd`
after fees from Hyperliquid's own fills) or `CANCELLED` (not filled in 2h,
price through the stop, or gone from HL). It is separate from `signals`, so no
4h statistic ever includes a scalp. Additive and optional: before the
migration the book still trades and only skips recording
(`scalp_store` checks `to_regclass`). `GET /api/hl/scalp` shows the last 14
days and their totals.

## Durable publication batches (migration `018`)

Apply `018_publication_batches.sql` **before deploying this code**, then deploy
Vercel before the updated Cloudflare Worker. `publication_batches` stores the
first frozen channel decision per `(environment, slot_start)`: original
recommendations, analyses, watchlist, strategy version and creation timestamp.
The payload also freezes HL-only candidates and their analyses. Channel and
HL-extra writes commit together; an extra write failure blocks completion until
retry succeeds. Extras retain their separate strategy name and are never added
to the channel message. Telegram reads the frozen watchlist for the exact slot,
not a possibly missing or newer cache entry. Migration `018` is unchanged.
Only `completed_at` can change, once. Signal writes and completion commit in one
transaction. Failed writes leave the frozen intent available for a retry without
recomputation. A strategy-version mismatch fails closed. Legacy partial slots
without an intent remain blocked (`PUBLICATION_INTENT_MISSING`); they must not
be relabeled complete or repaired with freshly computed prices.

No production migration is automatic. On rollback, retain this additive table.

## Prospective publication evidence (migration `016`)

Migration `016` adds append-only `publication_attempts`,
`publication_attempt_signals`, and `publication_receipts`. These record Telegram
request/response timing and provider acknowledgment, not recipient delivery or
broker fills. No historical timestamps are backfilled. Monitor-generated entry
fills are separately tagged as unverified candle simulations.

`PUBLICATION_EVIDENCE_ENABLED` defaults to false. Deploy with it disabled, apply
and verify the migration, then enable only after rollout approval. When enabled,
missing persisted signal IDs or an unavailable ledger block recommendation sends.
See [publication evidence rollout](PUBLICATION_EVIDENCE.md) for failure semantics
and staged verification.

## Two-hour research transition

New research records use two-hour collection slots (`candles_1h_2h_slots_v3`)
and two-hour targets (`next_open_2h_20bps_v1`). Apply migration `015` BEFORE deploy.
Existing v2 snapshots/labels keep their four-hour meaning and remain labelable.
Do not combine horizons in training. See [rollout guide](docs/ml-two-hour-transition.md).
Older four-hour descriptions below document the legacy dataset, not new records.

## Manual cloud research jobs

POST `/api/research/ml/collect` and POST `/api/research/ml/label` are fail-closed,
secret-authenticated endpoints, disabled unless `ML_RESEARCH_ENABLED=true`.
They default to dry-run and are restricted to BTC/ETH, two symbols, one explicit
source and at most ten labels. Production uses namespace `research`; other
deployment environments use separate namespaces. See
[cloud research instructions](docs/ml-research-endpoints.md). No new migration,
automatic schedule or change to signal/trading rules is introduced.

## ML research dataset (migration `013`)

Migration `014` adds the separately recorded `fetch_started_at` cutoff and
`ml_label_jobs`, a mutable retry/backfill queue keyed by snapshot and label
version. `candles_1h_v2` uses the pre-fetch cutoff to admit only candles already
closed before fetching. Old v1 records are retained but excluded from the v2
labeler. Jobs retry after four hours; three failures or an expired retrieval
window route them to `backfill_needed` without deleting observations or creating
artificial outcomes.

`ml_feature_snapshots` stores immutable candle-only feature vectors, their version,
source, actual observation time, four-hour collection slot, next hourly entry
timestamp, input hash and quality/failure reason. Uniqueness is per environment,
feature version, slot and symbol. Invalid observations remain visible for coverage
analysis. `ml_labels` references a feature snapshot and stores its versioned,
four-hour future spot return from the next hourly open, UP/DOWN/NEUTRAL label,
source and availability timestamp. Labels are separate from model inputs and
are never substituted into historical features.

These tables are populated only by the explicit research CLI, not live publication.
Neither table changes signals or enables orders. See [ML research rollout](docs/ml-research-dataset.md).

## Candidate evidence update (migration `012`)

`candidate_decisions` is an additive audit table written by
`backend/decision_audit.py`. Its primary key is
`(environment, strategy_version, slot_at, symbol)`. `slot_at` is the UTC four-hour
slot; `observed_at` identifies the computation start. `payload` is bounded JSONB
containing screening status/reason, timeframe strengths, entry/stop/targets, a
2H decision snapshot and selection status. First insert wins; retrying does not
overwrite earlier evidence. Selected does not mean published, filled or profitable.
No live scoring path reads the table, and no automatic retention deletion runs.

Postmortem, analytics and paper-account endpoints now expose `sample_window`
with offset/limit, analyzed count, date bounds and possible truncation. Default
analytical limit is 500; maximum is 1,000. They are not lifetime account reports.
Strength-band filtering precedes SQL pagination. See
[deployment and evidence limitations](docs/decision-evidence-integrity.md).

How a recommendation becomes a stored trade, what every column means, and how to
query it.

Everything here is generated from the live schema (migrations `001`–`011`) and
the code that writes it. Where a column exists but nothing writes it yet, this
says so.

---

## 1. The shape of the thing

```
   generate_signal()            _compute_recommendations()        signal_publish
   indicators + patterns   ──>  rank, filter, top 3          ──>  persist_recommendation
                                                                        │
                                                                        ▼
                                                                   signals (row)
                                                                   + targets
                                                                   + snapshot
                                                                   + CREATED event
                                                                        │
   GitHub Actions, every 30 min                                         ▼
   POST /api/signals/monitor   ──>  signal_monitor.evaluate  ──>  lifecycle events
                                    (candles in, actions out)         + status
                                                                        │
   Dashboard                                                            ▼
   GET /api/signals/tracker    ──>  signal_tracker.build_row  ──>  the table you read
```

Three rules hold the whole design together:

1. **The decision is immutable.** Direction, entry, stop, targets and the
   decision snapshot are written once and never rewritten. Changes are appended
   as events.
2. **Every decision is keyed on the candle that caused it**, never on wall-clock
   time. That is what makes the monitor safe to re-run, safe to interrupt, and
   safe to run twice at once.
3. **Absence is not zero.** A missing live price, an unmeasured excursion and an
   unresolved trade are all recorded as NULL, never as `0`.

Since **v44**, `persist_recommendation` only runs on a **4H candle close** — six
publication slots a day (00, 04, 08, 12, 16, 20 SGT/UTC alike), three trades
each, so at most **eighteen** rows a day. A recompute between those bars still
serves the set but writes nothing, reporting
`persistence.skipped_reason = "NOT_A_PUBLICATION_BAR"` with `all_actionable`
still true and `error_code` null — a skip is not a failure. See
[INDICATORS.md § 4H Publication Cadence](INDICATORS.md) for the ranking change
that shipped with it.

Reading and publishing are separate paths. `/api/cron/publish` writes;
`/api/recommendations` only reads `signals` back. Nothing is served that is not
first recorded, so the recommendation cards and the Signal Tracker cannot
disagree about what was published.

---

## 2. Lifecycle

```
PENDING ──(price trades AT the entry)──> OPEN ──> PARTIAL_TP ──┬─> TP_HIT     (terminal)
   │                                       │          │        ├─> SL_HIT     (terminal)
   │                                       └──────────┴────────┼─> CLOSED     (terminal)
   │                                                           ├─> EXPIRED    (terminal)
   └──(entry never reached in 24h)──> CANCELLED (terminal) ────┘
```

| Status | Meaning | Counts as a trade? |
|---|---|---|
| `PENDING` | Published, **working order**. Price has not reached the entry. No position, no P/L. | No |
| `OPEN` | Entry filled. The trade has started. | Yes |
| `PARTIAL_TP` | At least one target banked, more remain. | Yes |
| `TP_HIT` | Final target reached. Terminal. | Yes — **WIN** |
| `SL_HIT` | Stop hit. Terminal. | Yes — **LOSS** |
| `CLOSED` | Closed manually or by rule. Terminal. | Yes — judged on the number |
| `EXPIRED` | Went sideways past `max_age_hours` (72h). Closed at the last price seen. Terminal. | Yes, but **not** win or loss |
| `CANCELLED` | Withdrawn. `close_reason = 'NEVER_FILLED'` means the entry was never reached. | **No** — never a trade |

**Terminal means terminal.** A terminal signal can never return to a working
state, and a signal can never record both `TP_HIT` and `SL_HIT`. Enforced by
`ALLOWED_TRANSITIONS` in `backend/signal_store.py`, plus a row lock
(`SELECT … FOR UPDATE`) and compare-and-set on every update.

**Why `EXPIRED` is not a loss:** it never reached a target and was never
stopped. Counting it either way would corrupt the win rate. It is excluded from
the win-rate denominator while its P/L still counts towards the averages.

**Why `NEVER_FILLED` is not a trade:** the entry never traded, so there was no
position to win or lose. It is excluded from the win rate, the averages *and*
the P/L.

---

## 3. Data dictionary

### 3.1 `signals` — one row per published signal

| Column | Type | Null | Meaning |
|---|---|---|---|
| `id` | `uuid` | no | Primary key, `gen_random_uuid()`. |
| `symbol` | `text` | no | Upper-case ticker (`BTC`, `TAO`). CHECK enforces upper-case. |
| `exchange` | `text` | no | Where the candles came from (`binance`, `okx`). Part of the identity key. |
| `timeframe` | `text` | no | `2H` for published recommendations. |
| `direction` | `text` | no | `LONG` or `SHORT`. CHECK-constrained. |
| `strategy_name` | `text` | no | `mtf_confluence_top3`. |
| `strategy_version` | `text` | no | e.g. `v49_4h_avg`. Bumped whenever the maths changes, so old and new signals stay independently analysable. |
| `candle_open_time` | `timestamptz` | no | Open of the closed candle the decision was made on. |
| `candle_close_time` | `timestamptz` | no | Close of that candle. **Part of the idempotency key.** |
| `generated_at` | `timestamptz` | no | When the recommendation was published. Drives the batch/slot grouping. |
| `entry_price` | `numeric(30,12)` | no | The level the order works at. |
| `stop_loss` | `numeric(30,12)` | no | The ORIGINAL stop. **Never rewritten** — the only record of the risk first taken. |
| `current_stop_loss` | `numeric(30,12)` | yes | Where the stop actually sits now. NULL = never moved. |
| `stop_moved_at` | `timestamptz` | yes | When it was last moved. |
| `confidence_score` | `numeric(10,4)` | yes | Strength at publication (0–100). |
| `status` | `text` | no | See §2. |
| `entry_filled_at` | `timestamptz` | yes | When price reached the entry. NULL while `PENDING` — or on any row written before migration `003`. |
| `entry_fill_price` | `numeric(30,12)` | yes | The entry level, recorded at fill. |
| `mfe_pct` | `numeric(18,8)` | yes | **Maximum favourable excursion** — furthest the trade ran in your favour, in percent, measured from the fill. Only ever widens. |
| `mae_pct` | `numeric(18,8)` | yes | **Maximum adverse excursion** — furthest against you. Negative. Only ever widens. |
| `closed_at` | `timestamptz` | yes | When it became terminal. |
| `close_price` | `numeric(30,12)` | yes | Exit price of the final piece. |
| `realized_return_pct` | `numeric(18,8)` | yes | Realised return, **weighted across scale-outs** — each hit target takes its share at the price it was hit, the remainder closes at `close_price`. |
| `close_reason` | `text` | yes | `TARGET_HIT`, `STOP_LOSS_HIT`, `EXPIRED`, `NEVER_FILLED`, `MANUAL_CLOSE`. |
| `archived_at` | `timestamptz` | yes | Soft archive. Nothing is ever deleted. |
| `environment` | `text` | no | `production` / `preview` / `local`. Default `production`. Part of the identity key. |
| `created_at`, `updated_at` | `timestamptz` | no | Row bookkeeping. `updated_at` drives the monitor's stalest-first rotation. |

### 3.2 `signal_targets` — the take-profit ladder

| Column | Type | Null | Meaning |
|---|---|---|---|
| `id` | `uuid` | no | Primary key. |
| `signal_id` | `uuid` | no | FK → `signals(id)`, `ON DELETE CASCADE`. |
| `target_number` | `integer` | no | 1, 2, 3 — ordered away from entry. Unique per signal. |
| `target_price` | `numeric(30,12)` | no | The level. |
| `hit_at` | `timestamptz` | yes | When it was reached. NULL = still ahead. |
| `hit_price` | `numeric(30,12)` | yes | Price recorded at the hit. Can differ from `target_price` on a gap. |
| `exit_fraction` | `numeric(9,6)` | yes | Share of the position this rung takes (0–1). Written from `signal_store.SCALE_OUT_SHARES` — 0.5 / 0.3 / 0.2 on the standard three-rung ladder, which is what the dashboard tells the reader to sell. NULL = no published plan for that ladder length, split evenly. Rows written before 2026-08-02 were NULL; migration `006` fills them in and rescores the closed trades, so the whole history is now on one convention. |
| `created_at` | `timestamptz` | no | |

### 3.3 `signal_indicator_snapshots` — what the strategy saw

Exactly **one** per signal (UNIQUE on `signal_id`). This is what makes
post-trade analysis possible: it records the decision inputs, not today's market.

| Column | Type | Null | Meaning |
|---|---|---|---|
| `indicator_values` | `jsonb` | no | Allow-listed indicators: RSI, MACD, EMAs, ATR, `structure_adjustment`, `structure_factors`, `stop_liquidity`, `tp_anchor`, … |
| `market_context` | `jsonb` | no | Funding, open interest, BTC correlation, aligned timeframes, quality score, and `published_card` — see below. |
| `source_timestamps` | `jsonb` | no | Provider timestamps, so staleness is provable after the fact. |
| `input_candle_count` | `integer` | no | How many candles fed the decision. |
| `data_quality_flags` | `jsonb` | no | Degradations recorded at decision time. |

> **Never stored here:** API keys, authorization headers, connection strings,
> credentials, raw provider payloads, or per-tick data. Built from a fixed
> **allow-list** in `backend/signal_snapshot.py` — a deny-list would leak the
> first time a provider added a field.

**`market_context.published_card`** — what the dashboard rendered for this
signal, stored so `/api/recommendations` can serve the RECORDED set instead of a
cached recomputation. Same allow-list discipline: `signal_snapshot.CARD_KEYS`
names every field, and `build_card` copies nothing else.

| Group | Keys |
|---|---|
| Conviction | `strength`, `display_strength`, `h1_strength`, `h2_strength`, `avg_tf_strength`, `aligned_tfs` |
| Risk framing | `rr_ratio`, `sl_pct`, `tp_pcts`, `leverage`, `vol_tier`, `vol_tier_label` |
| BTC context | `btc_consensus`, `btc_corr`, `btc_adj`, `btc_aligned`, `btc_conflict` |
| HTF confluence | `mtf_dirs`, `mtf_adj`, `mtf_aligned`, `mtf_confirm`, `mtf_counter` |
| Why | `reasons` |
| Presentation | `view_tf`, `detected_at` |

Three things are deliberately **absent**:

| Not in the card | Because |
|---|---|
| `entry` / `sl` / `tp_targets` / `symbol` / `direction` / `timeframe` | They are real columns on `signals` and `signal_targets`. A second copy could drift from the record of the decision, so the reader fills them in from the row. |
| `quality_score` | Already stored on `market_context`. One copy, not two. |
| `targets_behind_live` | Which rungs are spent is a fact about the LIVE price — true at publication and stale by the time the slot is read back. Storing it would freeze a moving number. |

A signal published before cards were stored has no `published_card`. It renders
from its columns, with `display_strength` falling back to `confidence_score`;
missing fields stay missing rather than being invented.

### 3.35 `pattern_events` — what the detectors saw, and when

**A log, never an input.** The detectors read candles and are the only source of
truth about pattern state; if a row here ever disagreed with a recomputation,
the recomputation is right. Nothing in the scoring path reads it — the same rule
that keeps postmortem data from modifying live strategy parameters.

It exists because pattern state was otherwise entirely ephemeral: recomputed
from candles on every request, so *"this divergence was confirmed on the 4pm bar
and expired eleven candles later"* survived only while those candles stayed
inside the lookback window.

| Column | Type | Null | Meaning |
|---|---|---|---|
| `environment` | `text` | no | Which deployment observed it. |
| `symbol` / `timeframe` | `text` | no | CHECK enforces upper-case symbol. |
| `pattern_kind` | `text` | no | `rsi_divergence`, `choch`, `liquidity_grab`, `engulfing`, `flag`, `triangle`, `acc_eql_fvg` — the keys in `backend/lifecycle.py`. |
| `pattern_type` | `text` | yes | The detector's own label (`bullish`, `hidden_bearish`, …). |
| `direction` | `text` | yes | `LONG` / `SHORT` where the pattern implies one. |
| `status` | `text` | no | `forming` / `confirmed` / `expired` / `invalidated`. CHECK-constrained. |
| `candle_close_time` | `timestamptz` | no | The bar observed. **Part of the identity key.** |
| `age_candles` | `integer` | yes | Closed candles since the event that created the pattern. |
| `fresh_bars` | `integer` | yes | Its window, so a reader can see why it expired. |
| `freshness` | `numeric(6,4)` | yes | The weight the scorer used. CHECK 0–1. |
| `strength` | `numeric(18,8)` | yes | Detector's own strength where it has one. |
| `detail` | `jsonb` | no | Allow-listed: description, level, signal, type, reasons. Never a raw payload. |
| `idempotency_key` | `text` | no | UNIQUE. From `(environment, symbol, timeframe, kind, status, candle_close_time)` — the **bar**, never the clock, so recomputing an analysis records nothing new. |

Written on the **publication bar only**, and only for the **published** symbols.
Logging all 32 on every 4H bar would be ~100 rows a bar for symbols nobody acted
on; these three are the ones a postmortem actually asks about.

`GET /api/patterns/history` reads it (`symbol`, `timeframe`, `kind`, `status`,
`limit`). Empty — not an error — until migration `005` has been run.

### 3.4 `signal_events` — append-only audit trail

Never updated, never deleted in normal operation.

| Column | Type | Null | Meaning |
|---|---|---|---|
| `event_type` | `text` | no | See below. |
| `event_time` | `timestamptz` | no | When it happened in market time. |
| `price` | `numeric(30,12)` | yes | Price associated with the event. |
| `metadata` | `jsonb` | no | Event detail — e.g. `deployment` on CREATED, `from`/`reason` on STOP_MOVED. |
| `idempotency_key` | `text` | no | UNIQUE. Derived from `(signal_id, event_type, source timestamp)`. |

| `event_type` | Written when |
|---|---|
| `CREATED` | The signal is published. Metadata carries the deployment (environment, branch, sha). |
| `ENTRY_FILLED` | Price traded at the entry. |
| `TARGET_HIT` | A rung was reached. |
| `STOP_MOVED` | Stop moved — currently to breakeven after a partial. |
| `STOP_LOSS_HIT` | Stop reached. Terminal. |
| `CLOSED` / `EXPIRED` / `CANCELLED` | Terminal by rule or by hand. |
| `ANALYSIS_ADDED` / `ARCHIVED` | Postmortem attached; row soft-archived. |

### 3.5 `signal_postmortems` — post-trade analysis

One per signal. **Nothing writes this automatically yet** — it is populated only
via `POST /api/signals/<id>/postmortem`. The live MFE/MAE figures are on
`signals`, not here.

| Column | Type | Null | Meaning |
|---|---|---|---|
| `outcome` | `text` | no | `WIN` / `LOSS` / `BREAKEVEN` / `EXPIRED`. |
| `maximum_favorable_excursion_pct` | `numeric(18,8)` | yes | Manual figure. Distinct from `signals.mfe_pct`. |
| `maximum_adverse_excursion_pct` | `numeric(18,8)` | yes | Ditto. |
| `duration_minutes` | `integer` | yes | |
| `failed_conditions` | `jsonb` | no | Which conditions did not hold, as a list. |
| `analysis_summary` | `text` | yes | Free text. |
| `strategy_version` | `text` | no | Which rule-set is being judged. |

> Postmortem data **never** automatically modifies live strategy parameters.

#### The aggregate postmortem report

`signal_postmortems` is per-signal and hand-written. The **aggregate** read is
`GET /api/signals/postmortem-report` (pure logic in `backend/postmortem_report.py`),
and it needs nothing written first — it reads every closed signal of one
`strategy_version` together with its stored decision snapshot.

It answers the standing question — *when a trade hit its stop, what did we
already know?* — by measuring each decision-time flag (structure fought the
trade, stop sat in a sweep zone, reversal-against, chase, 1H/2H disagreement,
thin R/R, violent tape, degraded data, opposed BTC, fought the liquidation
squeeze, and the *opposed-the-trade* reads — an RSI divergence, an OBV
divergence, or an RSI swing reversal pointing the other way) as its **rate in
losers against its rate in winners**. A flag common to both is not a
discriminator, however common; only the lift between the cohorts is ranked. It
also splits the losers by whether they first ran ≥1R in your favour — which
separates a too-tight stop from a wrong signal.

Three honesty rules are built in: it refuses to call anything a discriminator
until both cohorts clear `MIN_COHORT` (5) trades; a snapshot field a row never
recorded counts as *unknown*, never as *all-clear*; and it states in its own
`caveats`, every response, that it is correlation not causation and changes no
live parameter. A change that acts on a discriminator is a separate, backtested,
human-approved strategy_version (v47 raised the R/R floor after thin_reward_to_risk
came out over-represented).

**Running it after a version bump.** Each `STRATEGY_VERSION` resets the sample —
stops, targets and strength differ across versions, so their trades are not
poolable (v48 pulled the take-profit ladder in, so it is not comparable with v47). From the first deploy of the new version, wait for both
cohorts to fill (≈15 closed for a first qualitative read, ≈30 for a quantitative
one), then:

```
GET /api/signals/postmortem-report?strategy_version=v49_4h_avg
```

Check `powered` before reading the discriminators; if it is false the sample is
still too thin to mean anything.

**The companion read-off** — `GET /api/signals/analytics` (pure logic in
`backend/signal_analytics.py`) — asks the questions the postmortem does not, off
the same closed-with-snapshot feed and equally read-only:

* **Strength calibration** — buckets the closed trades by the strength the engine
  published (Weak / Moderate / Strong / Confirmed) and reports each bucket's win
  rate and expectancy. The `monotonic` verdict is the headline: if the win rate
  does not climb with strength, the score is not sorting trades and a higher
  number is false confidence. Tiers under `MIN_BUCKET` (5) are marked `thin` and
  excluded from that judgement.
* **Excursions** — MFE/MAE split by outcome. `candidate_stop_floor_pct` is the
  winners' 75th-percentile adverse excursion: a stop tighter than that would have
  killed a quarter of the winners.
* **Target reach** — what share of trades had their peak favourable excursion
  actually touch TP1 / TP2 / TP3, from `mfe_pct` against the snapshot's ladder. A
  low `reach_rate_tp3` means the rung is priced past where price goes.
* **Timing & fill funnel** — duration to win vs loss, win rate by 4H publication
  slot, and how many published orders never filled.

Same discipline: reporting only, one `strategy_version` at a time, thin buckets
flagged rather than mined.

### 3.6 `schema_migrations`

`version` (PK), `description`, `applied_at`. Written only by
`database/migrate.py`. Current: `001`, `002`, `003`, `004`, `005`, `006`, `007`, `008`, `009`, `010`, `011`.

### 3.7 `etf_flow_daily` — durable spot-ETF net-flow history (migration `007`)

A local record of each day's spot-ETF net flow, so 6-month / 1-year analysis
reads our own accumulated history instead of the provider's rolling ~300-day
window (SoSoValue, `backend/etf_flows.py`), which lags a trading day and rolls
past any longer horizon.

| Column | Type | Null | Meaning |
|---|---|---|---|
| `id` | `uuid` | no | Primary key. |
| `environment` | `text` | no | `production` / `preview` / `local`. Part of the natural key. |
| `symbol` | `text` | no | Upper-case asset (`BTC`, `ETH`). CHECK enforces upper-case. |
| `flow_date` | `date` | no | The trading day (UTC) the figure is FOR. Natural key with `environment`+`symbol`. |
| `net_usd` | `numeric(20,2)` | no | Daily net flow in USD: positive = net inflow (buying), negative = outflow. Stored raw. |
| `source` | `text` | no | Provider the figure came from (`sosovalue`). |
| `first_seen_at` | `timestamptz` | no | When we first recorded this day. Never moves. |
| `updated_at` | `timestamptz` | no | Bumped when a provider revision changes the value. |

Written by the daily cron (`etf_store.snapshot_daily`, folded into
`/api/cron/daily`), idempotent on `(environment, symbol, flow_date)` — a changed
value updates, an unchanged one is a no-op. **A record, never an input:** nothing
in the scoring path reads it; live signals still use the fresh provider figure.
Read it via `/api/etf/history` (windowed 1m/3m/6m/1y net, total bought, total
sold). Empty until migration `007` has been run.

### 3.8 `market_metric_daily` — durable market-state history (migration `008`)

A daily record of the market's backdrop — funding, open interest, Fear & Greed,
and BTC on-chain cycle reads (MVRV, SOPR, realized price) — so the regime a trade
lived through is a real series, not something recomputed and discarded each
request. Every signal already snapshots its indicators at decision time; this is
the CONTINUOUS series, including the days no trade fired.

| Column | Type | Null | Meaning |
|---|---|---|---|
| `id` | `uuid` | no | Primary key. |
| `environment` | `text` | no | `production` / `preview` / `local`. Part of the natural key. |
| `metric_date` | `date` | no | The day (UTC) the reading is FOR. Natural key with `environment`+`scope`+`metric`. |
| `scope` | `text` | no | Upper-case asset (`BTC`, `ETH`) or `GLOBAL` for market-wide reads. CHECK enforces upper-case. |
| `metric` | `text` | no | `funding_rate` / `open_interest` / `fear_greed` / `mvrv` / `sopr` / `realized_price` / `reward_per_th_sats` / `reward_per_th_usd` / `next_difficulty_change_pct` / … A new metric is a new value here — never a migration. |
| `value` | `numeric(30,8)` | no | The numeric reading. |
| `detail` | `jsonb` | no | Bounded context — a label or zone (e.g. F&G `label`, MVRV `zone`). Allow-listed by the writer. |
| `source` | `text` | yes | Where the figure came from. |
| `first_seen_at`, `updated_at` | `timestamptz` | no | Recorded / last-revised bookkeeping. |

Long/narrow by design: one row per `(scope, metric, day)`. Written by the daily
snapshot (`market_metrics_store.snapshot_daily`, ridden on `/api/cron/tao-snapshot`
with a standalone `/api/cron/market-snapshot`), idempotent on
`(environment, scope, metric, metric_date)`. **A record, never an input:** nothing
in the scoring path reads it. Read via `/api/market-metrics` (latest value per
metric, plus a metric's time series when `scope`+`metric` are given). Empty until
migration `008` has been run.

### 3.9 `app_users` — dashboard login accounts (migration `009`)

Accounts for the dashboard's username/password login. Passwords are stored only
as a `werkzeug` PBKDF2 hash — never plaintext, never returned by any endpoint.

| Column | Type | Null | Meaning |
|---|---|---|---|
| `id` | `uuid` | no | Primary key. |
| `username` | `text` | no | Login name. Case-insensitive and unique via a `lower(username)` index. |
| `password_hash` | `text` | no | `werkzeug.security` PBKDF2 hash. Never leaves `user_store`. |
| `role` | `text` | no | `user` (charts/analysis only), `user_admin` (manages user accounts only — migration `011`), or `admin` (the operator: trades, publish, Hyperliquid; not user management). CHECK-constrained. Separation of duties. |
| `disabled` | `boolean` | no | A disabled account cannot sign in. |
| `created_at` | `timestamptz` | no | When the account was created. |
| `last_login_at` | `timestamptz` | yes | Last successful sign-in (best-effort). |
| `session_version` | `integer` | no | Bumped on every password change (migration `010`). Baked into the session cookie at login and revalidated each request, so a reset invalidates all previously issued cookies. Read defensively — 0 everywhere until migration `010` runs. |

Written by `backend/user_store.py`. Login is a signed-cookie session (`backend/auth.py`);
enforcement is the default-OFF `AUTH_REQUIRED` switch, so this table can exist
before the app gates on it. Endpoints: `/api/auth/{login,logout,me,users}`. Empty
until migration `009` has been run.

---

## 4. Identity and idempotency

One published signal per instrument, per strategy, per closed candle, per
environment:

```
UNIQUE (environment, symbol, exchange, timeframe,
        strategy_name, strategy_version, candle_close_time)
```

| Why each part | |
|---|---|
| `environment` | A preview deploy sharing the database cannot claim a candle and make production's write look like a duplicate. |
| `candle_close_time` | The next closed candle is a NEW signal — so a symbol legitimately produces several rows a day. Since v44 only the **4H** closes publish, so that is at most six rows a day per symbol, not twelve. |
| `strategy_version` | Old and new rules can be evaluated on the same candles without colliding. |
| **`direction` is deliberately absent** | If it were in the key, a re-evaluation that flipped LONG→SHORT would insert a second row for the same candle, leaving two contradictory live signals. Excluding it means the first published decision for that candle stands. |

**Events** have their own `idempotency_key`, derived from the source candle —
never wall-clock time, or a replay a second later would look like a new event.

### Indexes

| Index | Serves |
|---|---|
| `signals_idempotency_env_uidx` | The uniqueness rule above. |
| `signals_pending_idx` | The monitor's "everything unresolved" query. Partial: `PENDING`/`OPEN`/`PARTIAL_TP`. |
| `signals_active_idx` | Unarchived by status + recency. |
| `signals_closed_idx` | Outcome history. Partial: `closed_at IS NOT NULL`. |
| `signals_environment_generated_idx` | Per-environment listing. |
| `signals_symbol_history_idx` | "Every signal for TAO". |
| `signals_strategy_analysis_idx` | Comparing rule-sets: version × timeframe × direction × status. |
| `signals_instrument_idx` | Exchange + symbol + timeframe. |
| `signals_archived_idx` | Finding soft-archived rows. |
| `signal_events_signal_time_idx` | The trail for one signal, in order. |
| `signal_postmortems_outcome_idx` | Postmortems grouped by outcome × rule-set. |

---

## 5. Conventions that matter

**Money is `numeric`, never float.** Binary floating point cannot represent
decimal prices exactly, and silent rounding on an entry or a stop is a real-money
error. `numeric(30,12)` for prices, `numeric(18,8)` for percentages. Python side:
`Decimal(str(value))`, never `Decimal(float)`. Serialised with `format(v, "f")`
so a sub-satoshi price does not leave the API as `1.2345E-8`.

**Every timestamp is `timestamptz`, stored UTC.** A naive datetime is *rejected*,
not assumed — guessing the zone of a candle silently shifts every stored signal.

**MFE/MAE only ever widen.** The monitor recomputes from whatever candles the
provider still returns; a shorter window must not shrink a high-water mark that
was already observed.

**`DATABASE_URL` is server-side only.** Never returned from an API, never logged,
never prefixed `NEXT_PUBLIC_`/`VITE_`. `db.sanitize_db_error()` strips connection
strings, passwords and bare hostnames from any driver exception before it reaches
a log or a response. `/api/db/health` returns an error *code* only.

---

## 6. API surface

Reads are public. **Every mutation requires `CRON_SECRET`** via
`Authorization: Bearer <secret>` or `x-cron-secret`. With no secret configured,
mutation endpoints stay **closed**, not open.

| Method | Route | Auth | Returns |
|---|---|---|---|
| GET | `/api/patterns/history` | public | The pattern lifecycle log. `symbol`, `timeframe`, `kind`, `status`, `limit`. Empty until migration 005. |
| GET | `/api/etf/history` | public | Durable ETF-flow record from `etf_flow_daily` with 1m/3m/6m/1y windows (net, total bought, total sold). `symbol` (BTC/ETH), `days`, `environment`, `limit`. Empty until migration 007. |
| GET | `/api/market-metrics` | public | Durable market-state record from `market_metric_daily`: latest value per metric, plus a metric's time series when `scope`+`metric` given. `scope` (BTC/ETH/GLOBAL), `metric`, `days`, `environment`, `limit`. Empty until migration 008. |
| GET | `/api/recommendations` | public | The set RECORDED for the current 4H slot, read back from `signals`. Never computes, never publishes. `published: false` + `reason` when the slot is empty. |
| GET/POST | `/api/cron/publish` | internal | The publication driver — computes and persists, sends nothing. Runs at :05 past all six 4H boundaries. |
| GET | `/api/signals/tracker` | public | The dashboard view. `days` (default 3, max 30), `environment`. |
| GET | `/api/signals/active` | public | Working signals. |
| GET | `/api/signals/history` | public | Paginated. `symbol`, `timeframe`, `direction`, `status`×N, `strategy_version`, `exchange`, `include_archived=1`, `environment`, `limit`, `offset`. |
| GET | `/api/signals/outcomes` | public | Terminal signals only. |
| GET | `/api/signals/postmortems` | public | Per-signal post-trade analyses, newest first. |
| GET | `/api/signals/postmortem-report` | public | Aggregate across CLOSED signals of a `strategy_version`: ranks decision-time flags by how much more often they preceded a loss than a win. Read-only; never tunes. `strategy_version`, `environment`, `limit`. |
| GET | `/api/signals/cadence` | public | How fast the closed-trade sample is filling for a `strategy_version`, and when ~15 and ~30 closed land at the current rate. Read-only estimate. `strategy_version`, `environment`, `limit`. |
| GET | `/api/signals/indicator-attribution` | admin | Per-indicator attribution on CLOSED signals: each signal's 2H score breakdown (stored in `market_context.score_breakdown` since this was added) against its realised return — per section, the return when it pushed with the trade vs against / silent, and the edge; live-only sections (funding, order book, long/short, OI, sentiment, macro) listed first. Pure logic in `backend/live_attribution.py`. Read-only; never tunes. `limit`, `min_with`, `strategy_version`. |
| GET | `/api/signals/analytics` | public | Read-off across CLOSED signals of a `strategy_version`: strength calibration (does a higher published strength win more?), MFE/MAE excursions, TP-rung reach rates, duration and per-slot win rate, and the fill funnel. Pure logic in `backend/signal_analytics.py`. Read-only; never tunes. `strategy_version`, `environment`, `limit`. |
| GET | `/api/signals/timing-report` | public | When and on what timeframe the trades work, POOLED across every `strategy_version` (timeframe and time-of-day are structural, not a property of one rule-set): timeframe efficiency (win rate, expectancy, expectancy per day of capital at risk) and session/hour performance. Pure logic in `backend/signal_analytics.py`. Read-only; never tunes. `environment`, `limit`. |
| GET | `/api/paper/account` | public | Paper account — what auto-executing the closed signals would have made/lost at a fixed notional, net of taker fees. Pure preview in `backend/paper_account.py`: no keys, no orders, no exchange. Flags when the paper size is below Hyperliquid's ~$10 live minimum. `trade_size_usd`, `start_balance_usd`, `fee_bps`, `strategy_version`, `environment`, `limit`. |
| GET | `/api/signals/<id>` | public | One signal with targets, snapshot, events, postmortem. |
| POST | `/api/signals/monitor` | internal | Advance the lifecycle. `max_age_hours`, `fill_window_hours`, `limit`. |
| POST | `/api/signals/<id>/archive` | internal | |
| POST | `/api/signals/<id>/void` | internal | Void a CLOSED signal whose outcome came from bad data (e.g. demo candles): every statistic (analytics, postmortem, weekly report, paper account, tracker history) leaves it out. The signal row is unchanged; the void is an append-only row in `signal_voids` (migration `017`). Body: `reason` (3–300 chars). Idempotent. |
| POST | `/api/signals/<id>/postmortem` | internal | |
| GET | `/api/db/health` | public | Code only — no DSN, host or user. |
| GET | `/api/db/usage` | internal | Storage and row counts, split by environment. |

### Tracker payload (`/api/signals/tracker`)

```jsonc
{
  "live":   [ /* rows */ ],  "closed": [ /* rows */ ],
  "live_batches": [ /* grouped */ ], "closed_batches": [ /* grouped */ ],
  "summary": { … }, "window_days": 3, "environment": "production"
}
```

Row fields that are **derived, not stored**:

| Field | Meaning |
|---|---|
| `state` | `pending` / `live` / `closed`. |
| `move_pct` | Terminal: the realised (weighted) return. Live: move from entry to the live price, in the trade's favour. `null` while `PENDING`. |
| `r_multiple` | Move ÷ original risk. |
| `stop_distance_pct` | **Cushion**: how far price sits the safe side of the stop. Negative = already through it. |
| `entry_distance_pct` | `PENDING` only — how far price still has to travel to fill. |
| `risk_free` | Stop is at entry or better. |
| `targets[].distance_pct` | Per rung: how far to go. Negative = price already through it. |
| `republished` / `signal_ids` | One setup published on several candles is shown once; this is how many rows are behind it. Merged when symbol, timeframe, direction and status match and both entry and stop agree to within `MERGE_TOLERANCE_PCT` (0.25%) — levels are re-derived each candle, so an unchanged setup returns a few basis points off. |
| `slot` | The publication batch (`Jul 30 · 8:00 PM SGT`) — one of the six 4H slots: 12AM, 4AM, 8AM, 12PM, 4PM, 8PM SGT. |
| `frontend_build` | Top-level, not per row: the `?v=` stamp of the dashboard bundle this deploy ships. The page compares it with its own and warns when they differ. |
| `remark` / `action` | Plain-language state, and the next course of action. |
| `outcome` | `WIN` / `LOSS` / `BREAKEVEN` / `EXPIRED` / `CANCELLED`. |

Summary: `wins`, `losses`, `decided`, `win_rate_pct`, `expired`, `cancelled`,
`never_filled`, `breakeven`, `avg_move_pct`, `best_pct`, `worst_pct`, `closed`.
**`win_rate_pct` counts only decided trades** and is `null` — not `0` — when
nothing has been decided.

---

## 7. Queries worth knowing

Read-only; safe against production. More in `database/verify_signals.sql`.

**Are the stops too tight, or the entries wrong?** The question nine straight
losses should raise:

```sql
SELECT symbol, direction, realized_return_pct, mfe_pct, mae_pct, close_reason
FROM   signals
WHERE  status = 'SL_HIT' AND mfe_pct IS NOT NULL
ORDER  BY closed_at DESC;
```
High `mfe_pct` before a stop-out → stop placement. `mfe_pct` near zero → the
entry was wrong.

**Scoreboard by rule-set:**

```sql
SELECT strategy_version,
       count(*) FILTER (WHERE status = 'TP_HIT')                    AS wins,
       count(*) FILTER (WHERE status = 'SL_HIT')                    AS losses,
       count(*) FILTER (WHERE close_reason = 'NEVER_FILLED')        AS never_filled,
       round(avg(realized_return_pct), 2)                           AS avg_pct
FROM   signals
GROUP  BY strategy_version
ORDER  BY strategy_version;
```

**How long does a fill take?**

```sql
SELECT symbol,
       round(EXTRACT(epoch FROM entry_filled_at - generated_at) / 60) AS minutes_to_fill
FROM   signals
WHERE  entry_filled_at IS NOT NULL
ORDER  BY generated_at DESC LIMIT 20;
```

**The full trail for one trade:**

```sql
SELECT event_type, event_time, price, metadata
FROM   signal_events WHERE signal_id = 'PASTE-ID'
ORDER  BY event_time, created_at;
```

**Who wrote what** (production vs a preview deploy):

```sql
SELECT environment, count(*), max(generated_at) FROM signals GROUP BY environment;
```

---

## 8. Where the code lives

| File | Responsibility |
|---|---|
| `backend/db.py` | Engine, config, error sanitising, health. **Server-side only.** |
| `backend/signal_store.py` | All signal SQL. Route handlers never build queries. |
| `backend/signal_snapshot.py` | Allow-listed decision snapshot. |
| `backend/signal_publish.py` | Recommendation → stored signal. |
| `backend/signal_monitor.py` | `evaluate` (pure: candles in, actions out) + `run_monitor`. |
| `backend/signal_tracker.py` | View model. Pure: rows in, table out. |
| `backend/deploy_context.py` | Which deployment am I. |
| `database/migrations/` | `001`–`008`, plus review-only rollbacks. |
| `database/migrate.py` | Explicit CLI runner. Never automatic. |

Migration `024` adds `execution_pilot_slots`, the operational admission ledger
for the disabled-by-default, testnet-only cloud observation pilot. The primary
key is `(pilot_id, slot)`; slots are bounded to 1–96 and run IDs are unique.
`STARTED` claims commit before venue reads; evidence and `COMPLETE` commit
together. `FAILED`, unresolved claims, and missing earlier slots block further
collection. This table is mutable operational state, not an outcome label;
the linked execution evidence remains append-only. Apply it explicitly before
enabling the dedicated pilot flag. See `cloudflare/execution-pilot/README.md`.

Migration `020` adds the opt-in append-only execution evidence ledger:
`execution_evidence_runs`, `execution_fill_evidence`, and `execution_order_links`.
It must run before enabling collector writes. These observations are quarantined,
not certified trade outcomes; funding and full position reconciliation remain
required. See [execution evidence](docs/execution-evidence.md) for rollout gates.

Migration `021` adds `execution_funding_evidence` and
`execution_account_observations`. Current position snapshots carry venue and
request/response timestamps; they are never backdated to a historical fill window.
It requires `020` and is needed only for opt-in account-evidence writes.

Migration `022` adds `manager_execution_observations`, an append-only intent and
response journal for manager-created exits. It requires the trigger function
from `020`. `MANAGER_EXECUTION_EVIDENCE_ENABLED=true` is a separate opt-in;
journal failure never blocks a protective action and does not prove attribution.

Migration `023` adds `manager_order_observations`, immutable independent order
status evidence linked to a manager journal row by account/network-scoped foreign
key. It requires `022`; the explicit persistence helper requires this table and
does not auto-migrate or silently discard a failed write. The read-only loader
requires a repeatable-read or serializable transaction. This infrastructure is
not yet enabled in production and does not make trade labels ML-eligible.

**Deploy order depends on the migration. `018` must run before this code.** Every
migration is written so the running code probes for what it needs and degrades
rather than failing. `002` is the exception that proves the rule — it replaces an
index the older code named directly, so migrating ahead of the deploy breaks
writes. Each migration's header states its own constraint.
