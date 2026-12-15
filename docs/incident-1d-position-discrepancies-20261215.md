# 1D Hyperliquid books: position discrepancies, duplicate orders, protection (Dec 15 2026)

Status: investigation complete from code and commit history. Fixes are on review
branch `claude/fix-unavailable-service-JJwcG`. Nothing is merged, deployed or
switched on, and no exchange action has been taken.

## 1. Live account safety: what this investigation could and could not verify

This investigation could not read the live accounts. The cloud session it ran
in cannot reach `api.hyperliquid.xyz` or the Vercel app (both are refused by the
network policy). It holds no account addresses or keys. The two other routes
were off limits: the private Telegram reports (sending is forbidden for this
task) and the GitHub Actions logs (the repository is public).

**Every per-position statement below about current exchange state is
therefore unverified.** To verify, open the new read-only page
`/dashboard/reconcile.html` once this branch is deployed. It calls
`GET /api/hl/1d/reconcile?net=mainnet|testnet` and shows stop quantity coverage
for each position, with exchange evidence.

### Mainnet stop coverage for ADA and BNB (from code, not yet verified)

**How the doubled positions were protected when they were opened.**
- Each 1D entry is sent as a `normalTpsl` bracket: a limit open plus a
  reduce-only stop and a final target (TP3), each sized to that entry.
- A duplicated entry therefore brings its own second stop. So ADA should have
  two stops of 188, which together cover all 376. BNB should have two stops of
  0.064, covering 0.128.
- The two final targets at the same price (the "repeated TP3") are what that
  mechanism produces.

**What happens to the stops after TP1.**
- The break-even manager (`hl_manage`) places one stop at entry for the whole
  remaining position.
- It places the new stop before it cancels the old ones.

**What has not been verified.** Whether both bracket stops are still resting.
The current dashboard reports that a stop exists, but not its quantity.

**What happens next (existing behaviour).** Both trades were entered on Dec 9,
during the 08:00 SGT daily close window. Their 7-day limit therefore falls on
**Dec 16, around 08:00–08:50 SGT**. At that point the bot closes the **whole**
position at market (`market_close`), including the duplicate half. This is
existing behaviour, not something this investigation did.

**Emergency protection (unchanged).** If any position has no stop for
2 minutes, `hl_manage` places a protective stop 1% beyond the mark for the
whole position.

## 2. Root causes

### Confirmed

**C1. Mainnet ADA 188 → 376 and BNB 0.064 → 0.128: duplicate entry, Dec 9.**
- The incident record is commit e29b73f / #559, written on Dec 9 at 11:21 SGT.
- Two overlapping passes both read the book before either had saved the new
  order, and both sent the entry with the **same client order id**.
- Hyperliquid refuses a repeated client id only while the first order is still
  open. Both orders filled at once, so the second one was accepted.

What has changed since:
- #559 (Dec 9) added a once-only claim on each entry.
- #574 (Dec 11) added a lock so only one pass of a book runs at a time.

Nothing corrected the existing positions. The book still records 188 / 0.064,
which is why the gap was still there on Dec 15. The reconciliation endpoint
can re-prove this: it lists the entry orders, and two orders with one client
id show as `duplicate_entry.same_cloid`.

### Confirmed code defects in production (main @ 4448681)

| ID | Severity | Defect | Effect |
|---|---|---|---|
| D1 | CRITICAL | Case mismatch on 1,000-unit coins (`kSHIB`). Positions are keyed upper-case (`KSHIB`), but records keep `kSHIB`, so the checks `coin in positions` and `coin in busy` never match. Reproduced in simulation (test `test_k_coin_*`). | On the first pass after the trade opens, the record is marked closed **and `cancel_exits` removes its stop and targets** while the position is still open. The busy check also fails, so a later pick can add to the position. SHIB has been in the universe since Dec 7 (#553). |
| D2 | HIGH | The entry claim fails open. `hx.claim_order` → `kv.claim` falls back to a local file when KV errors. That file is empty on every new serverless instance. | A KV error at claim time lets a pick be sent again. |
| D3 | HIGH | An entry whose outcome is unknown is treated as rejected. If `place` raises (for example a timeout) or the reply is unreadable, the claim is released, and the next pass re-sends **the same client id**. | If the first order had already filled, the exchange accepts the re-send: the position doubles. |
| D4 | HIGH | Book saves cannot fail. `kv.set_value` returns True after it falls back to the local file. | After a successful order, a failed save loses the record silently. Combined with D2, this means a re-send. |
| D5 | MEDIUM | A null or partial `clearinghouseState` reply (HTTP 200, but no `assetPositions`) parses as "no positions". | Every open record is marked closed and `cancel_exits` runs on every coin. An HTTP error, by contrast, raises and is safe. |
| D6 | MEDIUM | The dashboard shows that a stop exists, not its quantity. | Partial protection is invisible. |

### Probable (needs the endpoint's evidence)

**Testnet GRAM: 174 recorded, 834 held (4.79×), 20 take-profit orders at two prices.**
- The ratio is not a whole number, and there are 10 TP orders at each of the
  TP1 and TP2 prices. That points to **several entries of the same pick**
  (same levels) with partial fills, each fill getting its own TP1/TP2 orders.
- The most likely route is the same as C1 (from before #559 and #574 landed),
  or D2 + D4 while KV was failing during the Dec 12–13 request-quota outage.
- The endpoint's `entry_orders` (oid → client id) settles it:
  - one shared client id points to C1 / D2 / D3;
  - no client ids or different ones point to orders from outside this book
    (manual trades or another strategy on the same account).

### Unknown

Whether any manual or external trades were made on either account. Only the
fills and client ids can show that.

### Ruled out (from code)

- **Expired lock.** The pass lock lasts 300 s, the same as the function's
  maximum run time, and it is released in a `finally` block. A pass killed at
  300 s can't overlap a live one.
- **The position manager creating take-profits.** `hl_manage` only places
  stops, closes positions and cancels orders. It never places take-profits.
- **The manager cancelling the old stop before the new one is confirmed.** It
  places first and cancels only after the placement is accepted.
- **Cross-network or cross-account interference.** Claims are keyed per account
  with `1d` / `1dm` prefixes, and each book has its own KV key.

## 3. Fixes on the review branch

All of these are covered by tests (`tests/test_hl_1d_safety.py`, plus the
endpoint test in `tests/test_hl_1d_mainnet.py`).

1. **Read-only reconciliation** (always available, changes nothing):
   - `backend/hl_reconcile.py`: pure reconciliation plus `entry_gate`;
   - `GET /api/hl/1d/reconcile`, with the same access rules as `/api/hl/1d`;
   - `dashboard/reconcile.html`, with separate mainnet and testnet views.

   For each position it shows:
   - recorded vs filled vs remaining size;
   - the unexplained difference;
   - duplicate entries, and whether they share one client id;
   - stop quantity coverage, trigger side and position-wide stops;
   - repeated or excessive take-profits (a price the plan itself lists twice is
     treated as legitimate);
   - orphan orders and positions;
   - margin;
   - data that could not be read, shown as unavailable and never as empty.

2. **Fix for D1** (the 1,000-unit coin case mismatch). This is a correctness
   fix with no switch: every position lookup uses one upper-case key.

3. **`HL_1D_SAFETY_GUARD`, off by default.** When on, it adds the following:
   - **Account read must be verified.** If not, the pass does nothing (fixes D5).
   - **A missing position must be confirmed flat** by a second read before the
     record is closed and its exits are cancelled.
   - **The entry claim fails closed** (`claim_strict` → `kv.claim_durable`). If
     KV is unavailable, the pick is skipped as `CLAIM_UNAVAILABLE` (fixes D2).
   - **An unknown entry outcome is never re-sent.** The claim is kept and the
     record is marked `outcome_unknown`. It is then reconciled by client id:
     - open or filled: adopted;
     - not on the exchange after 10 minutes: cancelled, not re-sent;
     - rejected: cancelled.

     Only an explicit exchange rejection releases the claim (fixes D3).
   - **The pre-entry gate runs** with results PASS / WARNING / BLOCK / UNKNOWN:
     - **UNKNOWN** when the account state or margin can't be read;
     - **BLOCK** when a position is larger than recorded, or an entry outcome is
       still unknown;
     - **WARNING** when there is a position with no record.

     BLOCK and UNKNOWN stop new entries only. Open trades are still managed:
     closes, the fast-drop exit, TP1 watch and 7-day closes all keep running.

Not changed: D4 (`kv.set_value` silently falling back to a file). With the guard
on, the fail-closed claim plus the client-id lookup recovers a lost record
without a re-send. A follow-up should make book saves strict and alert on
failure.

## 4. Controlled activation and rollback

1. Review and merge. The guard stays off. Going live then are the read-only
   endpoint and page, and the `kSHIB` fix.
2. Open `/dashboard/reconcile.html` for mainnet, then testnet. Before
   08:00 SGT, confirm that ADA and BNB show stop coverage of 100%.
3. Set `HL_1D_SAFETY_GUARD=1` in Vercel. Watch one day of passes: skip reasons
   `SAFETY_GATE_*` and `CLAIM_UNAVAILABLE`, and the `gate` and `unknown` fields
   in each pass result.
4. **Rollback:**
   - to turn the guard off, remove the variable (takes effect on the next pass,
     no deploy);
   - for the code, revert the PR.

## 5. Existing discrepancies: recommendations, each needing your approval

None of these has been done.

**Mainnet ADA and BNB.**
1. Check stop coverage first. If coverage is below 100%, the priority is a stop
   for the uncovered quantity.
2. Then choose one:
   - **(a)** Leave both for the automatic 7-day close (~08:00–08:50 SGT Dec 16),
     which closes everything.
   - **(b)** Reduce each by the duplicate quantity (188 ADA, 0.064 BNB) at
     market now.

**Testnet GRAM.**
1. Review the endpoint's entry orders.
2. Then reduce the position back to 174 or close it.
3. Cancel the take-profit orders above the position size, choosing them by
   order id after review, never in bulk.

**If an open `kSHIB` trade exists**, check its stop on the page right away
(defect D1).
